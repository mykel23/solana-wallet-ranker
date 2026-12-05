"""Read-only arbitrage scanner: looks for price gaps between Solana pools.

    python -m ranker.arbscan          # watch for ARB_WATCH_MINUTES, then report

Nothing is ever bought, signed or sent. No Helius credits are used.

Two free, keyless sources:
  DexScreener  the busiest pools of ~45 tokens, priced every few seconds. For each
               token we pair its cheapest pool with its priciest one and work
               out what a fixed-size trade would keep after pool fees, price
               impact and the network fee. A gap only counts as "catchable"
               if it stays profitable for ARB_MIN_LAST_S seconds, because a
               small bot can't land a trade faster than that.
  Jupiter      Jupiter's router sees every DEX. A round trip SOL -> token -> SOL
               that returns more SOL than it started with (after its own fees
               and price impact) is an arbitrage Jupiter itself can find. We
               ask for a few tokens every minute, and again whenever
               DexScreener reports a catchable gap, as a second opinion.

DexScreener prices can lag the chain by a little, so it overstates gaps;
Jupiter's quotes are the closer check. Each run is saved in arb_state/
(GitHub Actions cache) and a short summary goes to Telegram.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests

log = logging.getLogger("arbscan")

# ------------------------------------------------------------------ settings
BET_USD = 50.0                      # size of each pretend trade
WATCH_MINUTES = float(os.environ.get("ARB_WATCH_MINUTES", "45"))
POLL_S = 3.0                        # seconds between DexScreener sweeps
MIN_LIQ_USD = 10_000.0              # ignore pools thinner than this
MIN_LAST_S = float(os.environ.get("ARB_MIN_LAST_S", "5"))   # catchable = still there after this
MIN_POLLS = 2                       # ...and seen in at least this many sweeps
NETWORK_FEE_SOL = 0.0003            # one atomic arbitrage transaction, base + priority fee
MAX_TOKENS = 45
MAX_GAP = 0.15                      # pools priced 15%+ away from the token's middle price are ignored
POOLS_PER_TOKEN = 4                 # busiest pools per token we compare

SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWJd5AufqSSqeM2qJ1KdcBUBrjDXZ1y3v2hEgjjpw"

# Well-known tokens with several busy pools. Trending tokens are added at run time.
CORE_TOKENS = {
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",
    "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
    "JTO": "jtojtomepa8beP8AuQc6eXt5FriJwfFMwQx2v2f9mCL",
    "PYTH": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
    "TRUMP": "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN",
    "FARTCOIN": "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump",
    "mSOL": "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So",
    "jitoSOL": "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yyac6Y7kGCPn",
    "USDT": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    "SOL": SOL,
}
JUP_ROUND_TRIP = ["JUP", "BONK", "WIF", "POPCAT", "RAY", "TRUMP", "FARTCOIN", "USDC"]
JUP_EVERY_S = 60.0
JUP_MAX_PER_MIN = 30                # stay well under the free limit

DEXSCREENER = "https://api.dexscreener.com"
JUP_QUOTE = os.environ.get("JUP_QUOTE_URL", "https://lite-api.jup.ag/swap/v1/quote")


def pool_fee(pair: dict) -> float:
    """Pool fee per swap. DexScreener doesn't publish fees, so these are typical values.

    Concentrated-liquidity pools (CLMM, Whirlpool, DLMM) often charge less and
    sometimes more; 0.1% is a middle guess. Constant-product pools mostly 0.25-0.3%.
    """
    dex = (pair.get("dexId") or "").lower()
    labels = {str(x).upper() for x in (pair.get("labels") or [])}
    if labels & {"CLMM", "DLMM", "WHIRLPOOL", "DYN2"} or dex in {"orca", "meteora"}:
        return 0.001
    return 0.0025 if dex.startswith("raydium") else 0.003


def impact(bet_usd: float, liq_usd: float) -> float:
    """Rough price impact of one trade: half the pool's liquidity sits on each side."""
    return bet_usd / max(liq_usd / 2.0, 1.0)


@dataclass
class Gap:
    mint: str
    symbol: str
    buy_pool: str
    buy_dex: str
    sell_pool: str
    sell_dex: str
    gross_pct: float
    net_usd: float


def best_gap(pairs: list[dict], mint: str, bet_usd: float, network_usd: float) -> Gap | None:
    """Cheapest pool to buy in vs. priciest pool to sell in, for one token."""
    pools = []
    for p in pairs:
        if (p.get("chainId") or "solana") != "solana":
            continue
        if (p.get("baseToken") or {}).get("address") != mint:
            continue
        try:
            price = float(p.get("priceUsd") or 0)
            liq = float((p.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0 or liq < MIN_LIQ_USD:
            continue
        pools.append((price, liq, p))
    if len(pools) < 2:
        return None
    # A pool priced far from the others is bad data (a broken or spoofed pool), not a gap.
    mid = sorted(p for p, _, _ in pools)[len(pools) // 2]
    pools = [x for x in pools if abs(x[0] / mid - 1.0) <= MAX_GAP]
    if len(pools) < 2:
        return None
    best = None
    for pb, lb, buy in pools:
        for ps, ls, sell in pools:
            if buy is sell or ps <= pb:
                continue
            gross = ps / pb - 1.0
            cost = pool_fee(buy) + pool_fee(sell) + impact(bet_usd, lb) + impact(bet_usd, ls)
            net = bet_usd * (gross - cost) - network_usd
            if best is None or net > best.net_usd:
                best = Gap(mint, (buy.get("baseToken") or {}).get("symbol") or mint[:6],
                           buy.get("pairAddress", ""), buy.get("dexId", ""),
                           sell.get("pairAddress", ""), sell.get("dexId", ""),
                           round(100 * gross, 3), round(net, 4))
    return best


@dataclass
class Episode:
    """One profitable gap, from first sweep it appeared in to the last."""
    mint: str
    symbol: str
    route: str
    first: float
    last: float
    polls: int = 1
    best_net_usd: float = 0.0
    best_gross_pct: float = 0.0
    jupiter: dict | None = None

    @property
    def lasted_s(self) -> float:
        return self.last - self.first

    def catchable(self) -> bool:
        return self.polls >= MIN_POLLS and self.lasted_s >= MIN_LAST_S


@dataclass
class Scanner:
    bet_usd: float
    network_usd: float
    open: dict = field(default_factory=dict)        # key -> Episode
    closed: list = field(default_factory=list)
    sweeps: int = 0
    tokens_watched: int = 0
    tokens_compared: int = 0
    gross_over_half_pct: int = 0                    # gaps of 0.5%+ before costs
    jupiter: list = field(default_factory=list)
    errors: dict = field(default_factory=dict)

    def note_error(self, what: str) -> None:
        self.errors[what] = self.errors.get(what, 0) + 1

    def sweep(self, pairs_by_mint: dict[str, list[dict]], now: float) -> list[Episode]:
        """Feed one sweep. Returns episodes that just became catchable."""
        self.sweeps += 1
        seen = set()
        newly = []
        for mint, pairs in pairs_by_mint.items():
            g = best_gap(pairs, mint, self.bet_usd, self.network_usd)
            if g is None:
                continue
            self.tokens_compared += 1
            if g.gross_pct >= 0.5:
                self.gross_over_half_pct += 1
            if g.net_usd <= 0:
                continue
            key = (mint, g.buy_pool, g.sell_pool)
            seen.add(key)
            ep = self.open.get(key)
            if ep is None:
                ep = self.open[key] = Episode(mint, g.symbol, f"{g.buy_dex} → {g.sell_dex}", now, now)
            else:
                was = ep.catchable()
                ep.last = now
                ep.polls += 1
                if ep.catchable() and not was:
                    newly.append(ep)
            ep.best_net_usd = max(ep.best_net_usd, g.net_usd)
            ep.best_gross_pct = max(ep.best_gross_pct, g.gross_pct)
        for key in [k for k in self.open if k not in seen]:
            self.closed.append(self.open.pop(key))
        return newly

    def finish(self) -> None:
        self.closed.extend(self.open.values())
        self.open.clear()

    def summary(self) -> dict:
        eps = self.closed
        catch = [e for e in eps if e.catchable()]
        jup_ok = [j for j in self.jupiter if j.get("ok")]
        jup_win = [j for j in jup_ok if j["profit_usd"] > 0]
        confirmed = [e for e in catch if e.jupiter and e.jupiter.get("ok") and e.jupiter["profit_usd"] > 0]
        top = sorted(catch, key=lambda e: e.best_net_usd, reverse=True)[:5]
        return {
            "bet_usd": self.bet_usd,
            "sweeps": self.sweeps,
            "tokens_watched": self.tokens_watched,
            "token_checks": self.tokens_compared,
            "gross_over_half_pct": self.gross_over_half_pct,
            "profitable_blips": len(eps),
            "blips_gone_fast": len(eps) - len(catch),
            "catchable": len(catch),
            "catchable_profit_usd": round(sum(e.best_net_usd for e in catch), 2),
            "confirmed_by_jupiter": len(confirmed),
            "confirmed_profit_usd": round(sum(e.jupiter["profit_usd"] for e in confirmed), 2),
            "median_catchable_s": _median([e.lasted_s for e in catch]),
            "top": [{"symbol": e.symbol, "route": e.route, "net_usd": round(e.best_net_usd, 2),
                     "gross_pct": e.best_gross_pct, "lasted_s": round(e.lasted_s, 1),
                     "jupiter": e.jupiter} for e in top],
            "jupiter_checks": len(jup_ok),
            "jupiter_failed": len(self.jupiter) - len(jup_ok),
            "jupiter_profitable": len(jup_win),
            "jupiter_best_usd": round(max((j["profit_usd"] for j in jup_ok), default=0.0), 4),
            "jupiter_median_usd": _median([j["profit_usd"] for j in jup_ok]),
            "errors": self.errors,
        }


def _median(xs):
    xs = sorted(xs)
    if not xs:
        return 0.0
    n = len(xs)
    m = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    return round(m, 4)


# ================================================================ data sources
class Sources:
    def __init__(self, session: requests.Session | None = None):
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = "arb-scanner/1.0"
        self.jup_calls: list[float] = []
        self.jup_dead_until = 0.0

    def trending(self) -> list[str]:
        """Solana tokens people are paying to promote right now (busy, often several pools)."""
        out = []
        for path in ("/token-boosts/top/v1", "/token-boosts/latest/v1"):
            try:
                for t in self.s.get(DEXSCREENER + path, timeout=20).json() or []:
                    if t.get("chainId") == "solana" and t.get("tokenAddress") not in out:
                        out.append(t["tokenAddress"])
            except Exception as exc:  # noqa: BLE001 - trending is optional
                log.warning("trending list failed (%s)", type(exc).__name__)
        return out

    def pools(self, mints: list[str], per_token: int = POOLS_PER_TOKEN) -> dict[str, list[str]]:
        """Each token's busiest pools (one call per token, so only every 15 minutes)."""
        out: dict[str, list[str]] = {}
        for m in mints:
            try:
                r = self.s.get(f"{DEXSCREENER}/token-pairs/v1/solana/{m}", timeout=15)
                r.raise_for_status()
                ps = [p for p in (r.json() or []) if (p.get("baseToken") or {}).get("address") == m
                      and float((p.get("liquidity") or {}).get("usd") or 0) >= MIN_LIQ_USD]
            except Exception as exc:  # noqa: BLE001 - skip this token
                log.warning("pools for %s failed (%s)", m[:6], type(exc).__name__)
                continue
            ps.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
            if len(ps) >= 2:
                out[m] = [p["pairAddress"] for p in ps[:per_token]]
            time.sleep(0.25)
        return out

    def pairs(self, pools: dict[str, list[str]]) -> dict[str, list[dict]]:
        """Fresh prices for the chosen pools, 30 pools per call."""
        by_mint: dict[str, list[dict]] = {m: [] for m in pools}
        addrs = [a for lst in pools.values() for a in lst]
        for i in range(0, len(addrs), 30):
            chunk = addrs[i:i + 30]
            r = self.s.get(f"{DEXSCREENER}/latest/dex/pairs/solana/{','.join(chunk)}", timeout=15)
            r.raise_for_status()
            d = r.json() or {}
            for p in d.get("pairs") or ([d["pair"]] if d.get("pair") else []):
                base = (p.get("baseToken") or {}).get("address")
                if base in by_mint:
                    by_mint[base].append(p)
        return by_mint

    def _jup_allowed(self, now: float) -> bool:
        if now < self.jup_dead_until:
            return False
        self.jup_calls = [t for t in self.jup_calls if now - t < 60]
        return len(self.jup_calls) + 2 <= JUP_MAX_PER_MIN

    def quote(self, inp: str, out: str, amount: int) -> int:
        self.jup_calls.append(time.time())
        r = self.s.get(JUP_QUOTE, params={"inputMint": inp, "outputMint": out, "amount": str(amount),
                                          "slippageBps": "50"}, timeout=15)
        if r.status_code in (401, 403):
            self.jup_dead_until = time.time() + 3600
        if r.status_code == 429:
            self.jup_dead_until = time.time() + 60
        r.raise_for_status()
        return int(r.json()["outAmount"])

    def round_trip(self, mint: str, symbol: str, lamports: int, sol_usd: float, why: str) -> dict:
        """SOL -> token -> SOL through Jupiter's best routes. Profit after the network fee."""
        now = time.time()
        rec = {"symbol": symbol, "mint": mint, "why": why, "utc": time.strftime("%H:%M:%S", time.gmtime(now))}
        if not self._jup_allowed(now):
            rec.update(ok=False, error="skipped (rate limit)")
            return rec
        try:
            tokens = self.quote(SOL, mint, lamports)
            back = self.quote(mint, SOL, tokens)
        except Exception as exc:  # noqa: BLE001 - record and carry on
            code = getattr(getattr(exc, "response", None), "status_code", None)
            rec.update(ok=False, error=f"HTTP {code}" if code else type(exc).__name__)
            return rec
        profit_sol = (back - lamports) / 1e9 - NETWORK_FEE_SOL
        rec.update(ok=True, profit_usd=round(profit_sol * sol_usd, 4),
                   pct=round(100 * (back - lamports) / lamports, 4))
        return rec


# ====================================================================== runner
STATE = Path(os.environ.get("ARB_STATE_DIR", "arb_state"))


def run(sources: Sources, sol_usd: float, minutes: float) -> Scanner:
    sc = Scanner(BET_USD, NETWORK_FEE_SOL * sol_usd)
    lamports = int(BET_USD / sol_usd * 1e9)
    mints = list(CORE_TOKENS.values())
    pools: dict[str, list[str]] = {}
    trend_at = 0.0
    jup_at = 0.0
    end = time.time() + minutes * 60
    while time.time() < end:
        t0 = time.time()
        if t0 - trend_at > 900:
            trend_at = t0
            extra = [m for m in sources.trending() if m not in mints]
            mints = (list(CORE_TOKENS.values()) + extra)[:MAX_TOKENS]
            pools = sources.pools(mints)
            sc.tokens_watched = max(sc.tokens_watched, len(pools))
            log.info("watching %d tokens with 2+ pools (%d pools)", len(pools), sum(map(len, pools.values())))
        try:
            pairs = sources.pairs(pools)
        except Exception as exc:  # noqa: BLE001 - skip this sweep
            code = getattr(getattr(exc, "response", None), "status_code", None)
            sc.note_error(f"dexscreener {code or type(exc).__name__}")
            time.sleep(10 if code == 429 else POLL_S)
            continue
        for ep in sc.sweep(pairs, time.time()):
            if ep.mint != SOL:
                ep.jupiter = sources.round_trip(ep.mint, ep.symbol, lamports, sol_usd, "gap")
                sc.jupiter.append(ep.jupiter)
        if time.time() - jup_at >= JUP_EVERY_S:
            jup_at = time.time()
            for sym in JUP_ROUND_TRIP:
                mint = USDC if sym == "USDC" else CORE_TOKENS[sym]
                sc.jupiter.append(sources.round_trip(mint, sym, lamports, sol_usd, "routine"))
        time.sleep(max(0.0, POLL_S - (time.time() - t0)))
    sc.finish()
    return sc


def save_run(summary: dict, sc: Scanner) -> dict:
    """Keep this run, and return totals across every run so far."""
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H%MZ", time.gmtime())
    (STATE / f"run-{stamp}.json").write_text(json.dumps({
        "summary": summary,
        "episodes": [asdict(e) | {"lasted_s": e.lasted_s, "catchable": e.catchable()} for e in sc.closed],
        "jupiter": sc.jupiter}, indent=1))
    keys = ("sweeps", "profitable_blips", "catchable", "catchable_profit_usd", "confirmed_by_jupiter",
            "confirmed_profit_usd", "jupiter_checks", "jupiter_profitable")
    tot = {k: 0 for k in keys} | {"runs": 0, "minutes": 0.0}
    for f in sorted(STATE.glob("run-*.json")):
        try:
            s = json.loads(f.read_text())["summary"]
        except (OSError, ValueError, KeyError):
            continue
        tot["runs"] += 1
        tot["minutes"] += s.get("minutes", 0)
        for k in keys:
            tot[k] += s.get(k, 0)
    return tot


def money(x: float, places: int = 2) -> str:
    return f"{'+' if x > 0 else '-' if x < 0 else ''}${abs(x):,.{places}f}"


def report(s: dict, tot: dict) -> str:
    lines = [f"🔎 <b>Arbitrage scan</b> ({s['minutes']:.0f} min, pretend ${s['bet_usd']:.0f} trades, read-only)", ""]
    if s["jupiter_checks"]:
        lines += [f"<b>Real quotes (Jupiter)</b>: {s['jupiter_checks']} round trips SOL→token→SOL,"
                  f" {s['jupiter_profitable']} would have made money.",
                  f"  Typical result {money(s['jupiter_median_usd'], 3)}, best {money(s['jupiter_best_usd'], 3)}."]
    else:
        lines.append("Jupiter's free quotes weren't reachable this run, so nothing was double-checked.")
    lines += ["", f"<b>Price-site gaps (DexScreener)</b>, {s.get('tokens_watched', 0)} tokens in 2+ pools,"
                  f" {s['sweeps']} sweeps:",
              f"  Looked profitable after fees: {s['profitable_blips']}"
              f" ({s['blips_gone_fast']} gone within {MIN_LAST_S:.0f}s)",
              f"  Real when Jupiter checked: {s['confirmed_by_jupiter']} of {s['catchable']}"
              f" (${s['confirmed_profit_usd']:.2f} total)",
              "  <i>Most of these are old prices on quiet pools, not real gaps.</i>"]
    if tot.get("runs", 0) > 1:
        lines += ["", f"<b>All {tot['runs']} runs ({tot['minutes']:.0f} min)</b>: Jupiter round trips"
                      f" {tot['jupiter_profitable']}/{tot['jupiter_checks']} made money;"
                      f" price-site gaps real {tot['confirmed_by_jupiter']}/{tot['catchable']}"
                      f" (${tot['confirmed_profit_usd']:.2f})."]
    lines += ["", "<i>Nothing was bought. Includes pool fees, price impact and the network fee.</i>"]
    return "\n".join(lines)


def main() -> int:
    from .sniper import sol_price

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    end_date = os.environ.get("ARB_LAST_DAY", "")
    if end_date and time.strftime("%Y-%m-%d", time.gmtime()) > end_date:
        log.info("The scan ended on %s. Nothing to do.", end_date)
        return 0
    sol_usd = sol_price()
    log.info("SOL $%.2f, pretend trade $%.0f, watching %.0f min", sol_usd, BET_USD, WATCH_MINUTES)
    sc = run(Sources(), sol_usd, WATCH_MINUTES)
    summary = sc.summary() | {"minutes": WATCH_MINUTES, "sol_usd": sol_usd}
    log.info("summary: %s", json.dumps(summary))
    tot = save_run(summary, sc) if WATCH_MINUTES >= 20 else {"runs": 0}
    text = report(summary, tot)
    if WATCH_MINUTES < 20:
        text = "🔧 <b>Short check run</b> (not counted)\n" + text
    print(text)
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("ARB_TELEGRAM", "1") == "1":
        from .notify import deliver_text
        from .telegram import TelegramError
        try:
            deliver_text(text)
        except TelegramError as exc:
            print(f"::error::{exc}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
