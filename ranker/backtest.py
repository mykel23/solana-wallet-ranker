"""Backtest: how would copying the ranker's picks have done over past weeks?

    python -m ranker.backtest            # GitHub: Actions -> Backtest -> Run workflow

Walk-forward, so it can't peek at the future:
  for each past week W
    1. score every wallet in the pool using ONLY its trades from the 2 weeks before W
    2. pick the best few that pass the filters
    3. copy the trades they opened during W: buy 5 s after them, sell 5 s after
       they sell, at real prices from the same pool, with slippage, price impact
       and fixed fees
Then replay those copied trades with different starting balances.

Everything fetched (wallet histories, prices) is cached in state/backtest/,
so a re-run only pays for new data. Analysis only: nothing is traded.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections import Counter

from . import config, state
from .copysim import MAX_RETURN, price_after
from .gecko import sol_price_usd
from .helius import BudgetExceeded, Helius, HeliusError
from .scoring import HARD_FLAGS, build_positions, score_wallet
from .swaps import Swap, parse_swap

log = logging.getLogger("backtest")
WEEK = 7 * 86400
# Loose mode keeps only the "never copy this" filters, to measure what copying
# the best-looking wallets would have done even when none pass every check.
LOOSE_FLAGS = {"bot", "insider", "too_few_trades", "not_profitable"}
HISTORY_DIR = "backtest/history"
PRICES_FILE = "backtest/prices.json"
RESULT_FILE = "backtest/result.json"


# ------------------------------------------------------------------ data
def wallet_pool(limit: int) -> list[str]:
    """Wallets the ranker has found as early buyers (never as insiders)."""
    st = state.load("ranker/ranker.json")
    rows = []
    for w, mints in (st.get("sightings") or {}).items():
        clean = [v for v in mints.values() if not v.get("insider")]
        if clean:
            rows.append((-len(clean), min(v["rank"] for v in clean), w))
    rows.sort()
    return [w for *_, w in rows[:limit]]


def load_swaps(helius: Helius, wallet: str, since: int) -> list[Swap]:
    """Wallet's swaps since `since`, fetching only what isn't cached yet."""
    name = f"{HISTORY_DIR}/{wallet}.json"
    cached = state.load(name)
    if cached.get("bot"):
        return []
    if not cached:
        times = helius.recent_times(wallet)            # cheap look first: skip bots
        if times and len(times) >= 1000 and (max(times) - min(times)) < config.BACKTEST_BOT_SKIP_DAYS * 86400:
            state.save(name, {"bot": True, "until": int(time.time())})
            return []
    if cached and cached.get("from", 1 << 62) <= since:
        swaps = [Swap(**s) for s in cached.get("swaps", [])]
        fetch_from, start = cached["until"], cached["from"]        # only what's new
    else:
        swaps, fetch_from, start = [], since, since
    txs = helius.transactions_for_address(wallet, config.BACKTEST_TXS_PER_WALLET, oldest_first=False,
                                          include_token_accounts=True, since_ts=fetch_from)
    seen = {s.signature for s in swaps}
    for t in txs:
        s = parse_swap(t, wallet=wallet)
        if s and s.signature not in seen:
            swaps.append(s)
            seen.add(s.signature)
    swaps.sort(key=lambda s: (s.slot, s.ts))
    state.save(name, {"from": start, "until": int(time.time()), "swaps": [s.to_dict() for s in swaps]})
    return swaps


class CachedPrices:
    def __init__(self, helius: Helius):
        self.helius = helius
        self.data = state.load(PRICES_FILE)

    def get(self, vault, mint, ts, side, exclude):
        key = f"{vault}|{ts}|{side}|{config.COPY_DELAY_SECONDS}|pool"
        if key not in self.data:
            self.data[key] = price_after(self.helius, vault, mint, ts, side, exclude)
        return self.data[key]

    def save(self):
        state.save(PRICES_FILE, self.data)


# ------------------------------------------------------------------ steps
def pick_wallets(histories: dict[str, list[Swap]], week_start: int) -> list[str]:
    """Best wallets using only trades from before week_start."""
    lo = week_start - config.BACKTEST_LOOKBACK_DAYS * 86400
    ranked = []
    why: Counter = Counter()
    for w, swaps in histories.items():
        train = [s for s in swaps if lo <= s.ts < week_start]
        if not train:
            why["no trades yet"] += 1
            continue
        sc = score_wallet(w, train)
        bad = set(sc.flags) & (HARD_FLAGS if config.BACKTEST_STRICT else LOOSE_FLAGS)
        why.update(bad)
        if bad:
            continue
        if sc.pnl_sol < (config.MIN_PROFIT_SOL / 2 if config.BACKTEST_STRICT else 0.0):
            why["profit too small"] += 1
            continue
        ranked.append((sc.pnl_sol * sc.win_rate * (0.5 + sc.consistency), w))
    ranked.sort(reverse=True)
    log.info("  picks for %s: %d qualify; ruled out: %s", time.strftime("%Y-%m-%d", time.gmtime(week_start)),
             len(ranked), dict(why.most_common(8)))
    return [w for _, w in ranked[:config.BACKTEST_PICKS_PER_WEEK]]


def week_trades(swaps: list[Swap], week_start: int, now: int) -> list[dict]:
    """Positions opened during the week, with what's needed to copy them.

    Positions the wallet never sold are included too, valued at the pool's
    price a week later (a dead coin = a total loss), so rugs aren't hidden.
    """
    later = [s for s in swaps if s.ts >= week_start]
    out = []
    for p in build_positions(later).values():
        if not (week_start <= p.first_buy_ts < week_start + WEEK) or not p.buy_vault or p.bought_tokens <= 0:
            continue
        if p.closed and p.main_sell_vault:
            out.append({"mint": p.mint, "opened_ts": p.first_buy_ts, "buy_vault": p.buy_vault,
                        "exit_ts": p.main_sell_ts, "sell_vault": p.main_sell_vault, "held": False})
        elif not p.closed and now - p.first_buy_ts > 3 * 86400:
            out.append({"mint": p.mint, "opened_ts": p.first_buy_ts, "buy_vault": p.buy_vault,
                        "exit_ts": min(p.first_buy_ts + WEEK, now - 3600), "sell_vault": p.buy_vault,
                        "held": True})
    out.sort(key=lambda t: t["opened_ts"])
    return out[:config.BACKTEST_MAX_TRADES_PER_WALLET_WEEK]


def gross_return(entry: float, exit_: float, extra_slip: float) -> float:
    slip = config.COPY_SLIPPAGE + config.COPY_DEX_FEE + extra_slip
    return min(MAX_RETURN, (exit_ * (1 - slip)) / (entry * (1 + slip)) - 1)


def simulate(trades: list[dict], start_usd: float, sol_usd: float, weeks: list[int]) -> dict:
    """Replay copied trades with one starting balance. Bets are 10% of the
    balance (at least $5), only while there's cash for them."""
    cash = start_usd
    fee_usd = 2 * config.COPY_FIXED_FEE_SOL * sol_usd
    open_pos: list[tuple[int, float, float]] = []   # (exit_ts, bet, payout)
    weekly = {w: 0.0 for w in weeks}
    fees = 0.0
    taken = 0
    events = sorted(trades, key=lambda t: t["opened_ts"])

    def settle(until):
        nonlocal cash
        for p in sorted([p for p in open_pos if p[0] <= until]):
            cash += p[2]
            open_pos.remove(p)

    first_bet = None
    for t in events:
        settle(t["opened_ts"])
        equity = cash + sum(p[1] for p in open_pos)
        bet = max(config.BACKTEST_MIN_BET_USD, config.BACKTEST_BET_FRACTION * equity)
        if bet > cash or bet <= fee_usd:
            continue                          # no free cash: skip, like a real bot would
        first_bet = first_bet or bet
        impact = min(config.BACKTEST_MAX_IMPACT, bet * config.BACKTEST_IMPACT_PER_USD)
        r = gross_return(t["entry"], t["exit"], impact)
        payout = max(0.0, bet * (1 + r) - fee_usd)
        cash -= bet
        open_pos.append((t["exit_ts"], bet, payout))
        fees += fee_usd
        taken += 1
        wk = t["week"]
        weekly[wk] = weekly.get(wk, 0.0) + payout - bet
    settle(float("inf"))
    series = [round(weekly[w], 2) for w in weeks]
    return {"start_usd": start_usd, "bet_usd": round(first_bet or 0, 2), "end_usd": round(cash, 2),
            "weekly": series, "worst_week_usd": min(series) if series else 0.0,
            "best_week_usd": max(series) if series else 0.0, "fees_usd": round(fees, 2), "trades_taken": taken}


# ------------------------------------------------------------------ run
def run(send: bool = True) -> dict:
    now = int(time.time())
    weeks = [now - (k + 1) * WEEK for k in range(config.BACKTEST_WEEKS)]   # newest first
    since = weeks[-1] - config.BACKTEST_LOOKBACK_DAYS * 86400
    helius = Helius(max_credits=config.BACKTEST_MAX_CREDITS)
    prices = CachedPrices(helius)
    notes: list[str] = []
    histories: dict[str, list[Swap]] = {}
    copied: list[dict] = []
    weeks_done: list[int] = []
    used_wallets: set[str] = set()

    pool = wallet_pool(config.BACKTEST_WALLET_POOL)
    log.info("wallet pool: %d", len(pool))
    spans = []
    try:
        for w in pool:
            histories[w] = load_swaps(helius, w, since)
            if histories[w]:
                spans.append((now - histories[w][0].ts) / 86400)
            else:
                spans.append(-1)                               # bot, skipped
        log.info("histories loaded, %d credits so far; days of history per wallet: %s", helius.credits_used,
                 sorted(round(x) for x in spans))
        for ws in weeks:                                        # newest week first
            picks = pick_wallets(histories, ws)
            for w in picks:
                for t in week_trades(histories[w], ws, now):
                    entry = prices.get(t["buy_vault"], t["mint"], t["opened_ts"], "buy", w)
                    if not entry:
                        continue                    # couldn't see a price to copy at: skip
                    exit_ = prices.get(t["sell_vault"], t["mint"], t["exit_ts"], "sell", w)
                    if exit_ is None:
                        if not t["held"]:
                            continue
                        exit_ = 0.0                 # held and nobody trades it any more: dead coin
                    copied.append({"week": ws, "opened_ts": t["opened_ts"] + config.COPY_DELAY_SECONDS,
                                   "exit_ts": t["exit_ts"] + config.COPY_DELAY_SECONDS,
                                   "entry": entry, "exit": exit_, "held": t["held"]})
                    used_wallets.add(w)
            weeks_done.append(ws)
            log.info("week %s: %d picks, %d copied trades so far, %d credits",
                     time.strftime("%Y-%m-%d", time.gmtime(ws)), len(picks), len(copied), helius.credits_used)
    except BudgetExceeded:
        notes.append(f"Stopped at the {config.BACKTEST_MAX_CREDITS:,}-credit limit; "
                     f"{len(weeks_done)} of {len(weeks)} weeks tested. Running it again continues from the cache.")
    except HeliusError as exc:
        notes.append(f"Helius problem: {exc}")
    finally:
        prices.save()

    weeks_done = sorted(weeks_done)
    copied = [c for c in copied if c["week"] in weeks_done]
    sol_usd = sol_price_usd() or 140.0
    rets = [gross_return(c["entry"], c["exit"], 0.0) for c in copied]
    result = {
        "finished_ts": int(time.time()),
        "weeks": len(weeks_done),
        "delay_s": config.COPY_DELAY_SECONDS,
        "sol_usd": round(sol_usd, 2),
        "wallets_used": len(used_wallets),
        "trades": len(copied),
        "hit_2x_pct": round(100 * sum(r >= 1.0 for r in rets) / len(rets), 1) if rets else 0.0,
        "near_zero_pct": round(100 * sum(r <= -0.9 for r in rets) / len(rets), 1) if rets else 0.0,
        "win_pct": round(100 * sum(r > 0 for r in rets) / len(rets), 1) if rets else 0.0,
        "avg_return": round(sum(rets) / len(rets), 4) if rets else 0.0,
        "balances": [simulate(copied, b, sol_usd, weeks_done) for b in config.BACKTEST_START_BALANCES_USD],
        "credits_used": helius.credits_used,
        "notes": notes + [
            f"Fees: about ${2 * config.COPY_FIXED_FEE_SOL * sol_usd:.2f} per round trip, so a $5 bet starts "
            f"{100 * 2 * config.COPY_FIXED_FEE_SOL * sol_usd / 5:.0f}% down.",
            "Wallet pool comes from recent runner tokens, which can flatter results a little.",
            ("Picks had to pass every ranker check." if config.BACKTEST_STRICT else
             "Picks were the most profitable wallets before each week that weren't bots or insiders "
             "(not every ranker check, since too few wallets passed them all)."),
            f"Wallets were picked from their last {config.BACKTEST_LOOKBACK_DAYS} days before each week "
            "(most early buyers are only days or weeks old).",
            "Weeks with no qualifying wallets count as $0.",
            f"{sum(c['held'] for c in copied)} copies were coins the wallet never sold; "
            "those are valued a week later (dead coin = total loss).",
        ],
    }
    state.save(RESULT_FILE, result)
    report(result)
    if send and result["trades"]:
        from .notify import deliver
        deliver("backtest", result)
    return result


def report(r: dict) -> None:
    lines = [f"### Backtest: {r['weeks']} weeks, {r['trades']} copied trades from {r['wallets_used']} wallets",
             f"- Won {r['win_pct']}%, 2x+ {r['hit_2x_pct']}%, ~zero {r['near_zero_pct']}%, "
             f"avg {r['avg_return'] * 100:+.1f}% per trade (before fixed fees)",
             f"- Helius credits used: {r['credits_used']:,}"]
    for b in r["balances"]:
        avg = sum(b["weekly"]) / len(b["weekly"]) if b["weekly"] else 0
        lines.append(f"- ${b['start_usd']:,} start (${b['bet_usd']} bets): end ${b['end_usd']:,}, "
                     f"avg week ${avg:,.2f}, worst ${b['worst_week_usd']:,.2f}, best ${b['best_week_usd']:,.2f}, "
                     f"fees ${b['fees_usd']:,.2f}, {b['trades_taken']} trades")
    lines += [f"- Note: {n}" for n in r["notes"]]
    text = "\n".join(lines) + "\n"
    log.info(text.replace("\n", " | "))
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--no-send", action="store_true", help="don't send the result to Telegram")
    a = p.parse_args(argv)
    run(send=not a.no_send)
    return 0


if __name__ == "__main__":
    sys.exit(main())
