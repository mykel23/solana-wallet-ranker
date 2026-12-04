"""Paper sniper for pump.fun: fake money only, nothing is ever bought or signed.

    python -m ranker.sniper            # watch for SNIPER_WATCH_MINUTES, then report

Watches PumpPortal's free live feed of pump.fun launches, trades and
graduations (no Helius credits), and pretends to put a fixed dollar amount
into each pick, paying fees and slippage, then sells by fixed rules.

Three fake wallets are compared:
  blind     - buys every new coin a couple of seconds after launch
  filtered  - buys at 10 seconds only coins that pass safety checks
  graduated - buys coins 30 seconds after they graduate to PumpSwap

Each run's trades are saved in sniper_state/ (GitHub Actions cache), and a
summary of the run plus the running total goes to Telegram.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests

log = logging.getLogger("sniper")

FEED = "wss://pumpportal.fun/api/data"
SUPPLY = 1_000_000_000          # every pump.fun coin has 1B tokens

# ------------------------------------------------------------------ settings
BET_USD = 5.0
WATCH_MINUTES = float(os.environ.get("SNIPER_WATCH_MINUTES", "60"))
STOP_BUYING_BEFORE_END_MIN = min(15.0, WATCH_MINUTES / 4)  # last stretch: only selling

NETWORK_FEE_SOL = 0.0003         # base + priority fee per transaction
CURVE_FEE = 0.0125               # pump.fun fee per side on the bonding curve
AMM_FEE = 0.005                  # PumpSwap fee per side (rounded up)
SLIPPAGE = 0.01                  # extra 1% worse price on every fill
SELL_DELAY_S = 2.0               # we notice a sell signal, then sell 2s later

STRATEGIES = {
    "blind": {"label": "Buy every launch (2s)", "entry_delay": 2.0,
              "take_profit": 1.0, "stop_loss": 0.4, "max_hold_s": 600},
    "filtered": {"label": "Launches that pass checks (10s)", "entry_delay": 10.0,
                 "take_profit": 1.0, "stop_loss": 0.4, "max_hold_s": 600},
    "graduated": {"label": "Buy after graduation (30s)", "entry_delay": 30.0,
                  "take_profit": 0.5, "stop_loss": 0.3, "max_hold_s": 900},
}

BLIND_SAMPLE = 0.25              # blind wallet tries 1 in 4 launches (feed load)
MAX_TRACKED = 600                # coins followed at once

# filtered checks (all must pass at 10s)
F_MAX_DEV_BUY_PCT = 5.0          # dev bought at most 5% of supply at launch
F_EARLY_WINDOW_S = 1.5           # buys this soon after launch = snipers/bundles
F_MAX_EARLY_PCT = 10.0           # ...holding at most 10% of supply
F_MIN_BUYERS = 3                 # at least 3 other wallets bought by 10s
F_MAX_PUMP = 2.0                 # price not already 2x from launch


def price_sol(msg: dict) -> float | None:
    """SOL per token, from the market cap PumpPortal reports with every event."""
    mc = msg.get("marketCapSol")
    try:
        mc = float(mc)
    except (TypeError, ValueError):
        return None
    return mc / SUPPLY if mc > 0 else None


@dataclass
class Coin:
    mint: str
    symbol: str
    born: float
    dev: str
    dev_buy_pct: float
    launch_price: float | None
    has_meta: bool
    graduated_at: float | None = None
    price: float | None = None
    pool: str = "pump"
    last_trade: float = 0.0
    trades: int = 0
    buyers: set = field(default_factory=set)
    early_tokens: float = 0.0
    dev_sold: bool = False
    wanted: set = field(default_factory=set)       # strategies waiting to buy it


@dataclass
class Position:
    strategy: str
    mint: str
    symbol: str
    opened: float
    entry_price: float           # SOL per token we paid, after slippage
    tokens: float
    cost_sol: float              # SOL spent incl. fees
    pool: str
    exit_due: float | None = None
    exit_reason: str = ""
    closed: float | None = None
    exit_price: float | None = None
    proceeds_sol: float = 0.0

    @property
    def pnl_sol(self) -> float:
        return self.proceeds_sol - self.cost_sol


def fee_for(pool: str) -> float:
    return CURVE_FEE if pool == "pump" else AMM_FEE


def checks(coin: Coin) -> list[str]:
    """Reasons the filtered wallet skips this coin (empty = buy)."""
    bad = []
    if not coin.has_meta:
        bad.append("no name/picture")
    if coin.dev_buy_pct > F_MAX_DEV_BUY_PCT:
        bad.append("dev bought too much")
    if coin.dev_sold:
        bad.append("dev sold")
    if coin.early_tokens / SUPPLY * 100 > F_MAX_EARLY_PCT:
        bad.append("snipers/bundles hold too much")
    if len(coin.buyers) < F_MIN_BUYERS:
        bad.append("too few buyers")
    if coin.launch_price and coin.price and coin.price > coin.launch_price * F_MAX_PUMP:
        bad.append("already pumped")
    return bad


class PaperSniper:
    """All the decisions, fed events and clock ticks. No network in here."""

    def __init__(self, sol_usd: float, start: float, rng: random.Random | None = None):
        self.sol_usd = sol_usd
        self.bet_sol = BET_USD / sol_usd
        self.start = start
        self.stop_buying = start + (WATCH_MINUTES - STOP_BUYING_BEFORE_END_MIN) * 60
        self.coins: dict[str, Coin] = {}
        self.open: list[Position] = []
        self.closed: list[Position] = []
        self.skips: dict[str, int] = {}
        self.stats = {"launches": 0, "graduations": 0, "trades_seen": 0, "not_tracked": 0,
                      "graduated_no_price": 0}
        self.rng = rng or random.Random()
        self.subscribe: list[str] = []      # mints the runner should subscribe to
        self.unsubscribe: list[str] = []

    # ------------------------------------------------------------- events
    def on_message(self, m: dict, now: float) -> None:
        kind = m.get("txType")
        if kind == "create":
            self._on_create(m, now)
        elif kind in ("buy", "sell"):
            self._on_trade(m, now)
        elif kind == "migrate" or (m.get("mint") and "pool" in m and kind is None):
            self._on_migrate(m, now)

    def _on_create(self, m: dict, now: float) -> None:
        mint = m.get("mint")
        if not mint or mint in self.coins:
            return
        self.stats["launches"] += 1
        if now > self.stop_buying:
            return
        if len(self.coins) >= MAX_TRACKED:
            self.stats["not_tracked"] += 1
            return
        dev_buy = float(m.get("initialBuy") or 0)
        coin = Coin(mint=mint, symbol=str(m.get("symbol") or "?")[:20], born=now,
                    dev=m.get("traderPublicKey") or "", dev_buy_pct=dev_buy / SUPPLY * 100,
                    launch_price=price_sol(m), has_meta=bool(m.get("name") and m.get("symbol") and m.get("uri")))
        coin.price = coin.launch_price
        coin.wanted.add("filtered")
        if self.rng.random() < BLIND_SAMPLE:
            coin.wanted.add("blind")
        self.coins[mint] = coin
        self.subscribe.append(mint)

    def _on_trade(self, m: dict, now: float) -> None:
        coin = self.coins.get(m.get("mint"))
        if not coin:
            return
        self.stats["trades_seen"] += 1
        p = price_sol(m)
        if p:
            coin.price = p
        coin.pool = m.get("pool") or coin.pool
        coin.last_trade = now
        coin.trades += 1
        trader = m.get("traderPublicKey") or ""
        if m.get("txType") == "buy" and trader != coin.dev:
            coin.buyers.add(trader)
            if now - coin.born <= F_EARLY_WINDOW_S:
                coin.early_tokens += float(m.get("tokenAmount") or 0)
        if m.get("txType") == "sell" and trader == coin.dev and coin.dev:
            coin.dev_sold = True
            for pos in self.open:
                if pos.mint == coin.mint and pos.strategy == "filtered" and pos.exit_due is None:
                    pos.exit_due, pos.exit_reason = now + SELL_DELAY_S, "dev sold"

    def _on_migrate(self, m: dict, now: float) -> None:
        mint = m.get("mint")
        if not mint:
            return
        self.stats["graduations"] += 1
        if now > self.stop_buying:
            return
        coin = self.coins.get(mint)
        if coin is None:
            if len(self.coins) >= MAX_TRACKED:
                self.stats["not_tracked"] += 1
                return
            coin = Coin(mint=mint, symbol=str(m.get("symbol") or "?")[:20], born=now, dev="",
                        dev_buy_pct=0, launch_price=None, has_meta=True)
            self.coins[mint] = coin
            self.subscribe.append(mint)
        coin.graduated_at = now
        coin.price = None            # curve price no longer counts; wait for a PumpSwap trade
        coin.pool = "pump-amm"
        coin.wanted.add("graduated")

    # --------------------------------------------------------------- clock
    def tick(self, now: float) -> None:
        for coin in list(self.coins.values()):
            for strat in list(coin.wanted):
                self._maybe_buy(strat, coin, now)
        for pos in list(self.open):
            self._manage(pos, now)
        self._forget_old(now)

    def _maybe_buy(self, strat: str, coin: Coin, now: float) -> None:
        cfg = STRATEGIES[strat]
        t0 = coin.graduated_at if strat == "graduated" else coin.born
        if now < t0 + cfg["entry_delay"]:
            return
        coin.wanted.discard(strat)
        if strat == "graduated":
            if coin.price is None or coin.last_trade < coin.graduated_at:
                self.stats["graduated_no_price"] += 1
                return
        if now > self.stop_buying:
            return
        if strat == "filtered":
            bad = checks(coin)
            if bad:
                for b in bad:
                    self.skips[b] = self.skips.get(b, 0) + 1
                return
        if not coin.price:
            return
        fee = fee_for(coin.pool)
        entry = coin.price * (1 + SLIPPAGE)
        tokens = self.bet_sol * (1 - fee) / entry
        self.open.append(Position(strategy=strat, mint=coin.mint, symbol=coin.symbol, opened=now,
                                  entry_price=entry, tokens=tokens,
                                  cost_sol=self.bet_sol + NETWORK_FEE_SOL, pool=coin.pool))

    def _manage(self, pos: Position, now: float) -> None:
        coin = self.coins.get(pos.mint)
        price = coin.price if coin else None
        cfg = STRATEGIES[pos.strategy]
        if pos.exit_due is None and price:
            change = price / pos.entry_price - 1
            if change >= cfg["take_profit"]:
                pos.exit_due, pos.exit_reason = now + SELL_DELAY_S, "take profit"
            elif change <= -cfg["stop_loss"]:
                pos.exit_due, pos.exit_reason = now + SELL_DELAY_S, "stop loss"
        if pos.exit_due is None and now - pos.opened >= cfg["max_hold_s"]:
            pos.exit_due, pos.exit_reason = now, "time limit"
        if pos.exit_due is not None and now >= pos.exit_due:
            self._sell(pos, price, now)

    def _sell(self, pos: Position, price: float | None, now: float) -> None:
        coin = self.coins.get(pos.mint)
        pool = coin.pool if coin else pos.pool
        exit_price = (price or 0) * (1 - SLIPPAGE)
        pos.exit_price = exit_price
        pos.proceeds_sol = max(0.0, pos.tokens * exit_price * (1 - fee_for(pool)) - NETWORK_FEE_SOL)
        pos.closed = now
        self.open.remove(pos)
        self.closed.append(pos)

    def close_all(self, now: float) -> None:
        for pos in list(self.open):
            coin = self.coins.get(pos.mint)
            pos.exit_reason = pos.exit_reason or "end of run"
            self._sell(pos, coin.price if coin else None, now)

    def _forget_old(self, now: float) -> None:
        busy = {p.mint for p in self.open}
        for mint, coin in list(self.coins.items()):
            if mint in busy or coin.wanted:
                continue
            if now - max(coin.born, coin.graduated_at or 0) > 30:
                del self.coins[mint]
                self.unsubscribe.append(mint)

    # -------------------------------------------------------------- report
    def summary(self) -> dict:
        out = {"sol_usd": self.sol_usd, "bet_usd": BET_USD, "stats": dict(self.stats),
               "skips": dict(sorted(self.skips.items(), key=lambda kv: -kv[1])), "strategies": {}}
        for name in STRATEGIES:
            ps = [p for p in self.closed if p.strategy == name]
            out["strategies"][name] = tally(ps, self.sol_usd)
        return out


def tally(ps: list[Position], sol_usd: float) -> dict:
    n = len(ps)
    pnl = sum(p.pnl_sol for p in ps)
    wins = sum(1 for p in ps if p.pnl_sol > 0)
    doubled = sum(1 for p in ps if p.proceeds_sol >= 2 * p.cost_sol)
    dead = sum(1 for p in ps if p.proceeds_sol <= 0.1 * p.cost_sol)
    return {"trades": n, "pnl_usd": round(pnl * sol_usd, 2),
            "win_pct": round(100 * wins / n, 1) if n else 0.0,
            "double_pct": round(100 * doubled / n, 1) if n else 0.0,
            "dead_pct": round(100 * dead / n, 1) if n else 0.0}


# ====================================================================== runner
STATE = Path(os.environ.get("SNIPER_STATE_DIR", "sniper_state"))


def sol_price() -> float:
    urls = [("https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd",
             lambda j: j["solana"]["usd"]),
            ("https://lite-api.jup.ag/price/v3?ids=So11111111111111111111111111111111111111112",
             lambda j: j["So11111111111111111111111111111111111111112"]["usdPrice"])]
    for url, pick in urls:
        try:
            return float(pick(requests.get(url, timeout=20).json()))
        except Exception as exc:  # noqa: BLE001 - any failure means try the next source
            log.warning("SOL price from %s failed (%s)", url.split("/")[2], type(exc).__name__)
    raise RuntimeError("couldn't get the SOL price")


async def watch(sniper: PaperSniper, end: float) -> None:
    import websockets

    while time.time() < end:
        try:
            async with websockets.connect(FEED, ping_interval=20, max_size=2**22) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                await ws.send(json.dumps({"method": "subscribeMigration"}))
                if sniper.coins:
                    await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": list(sniper.coins)}))
                last_tick = 0.0
                while time.time() < end:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        msg = json.loads(raw)
                        if isinstance(msg, dict):
                            sniper.on_message(msg, time.time())
                    except asyncio.TimeoutError:
                        pass
                    now = time.time()
                    if now - last_tick >= 0.25:
                        sniper.tick(now)
                        last_tick = now
                    if sniper.subscribe:
                        keys, sniper.subscribe = sniper.subscribe, []
                        await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": keys}))
                    if sniper.unsubscribe:
                        keys, sniper.unsubscribe = sniper.unsubscribe, []
                        await ws.send(json.dumps({"method": "unsubscribeTokenTrade", "keys": keys}))
        except Exception as exc:  # noqa: BLE001 - reconnect on any feed problem
            log.warning("feed dropped (%s), reconnecting", type(exc).__name__)
            await asyncio.sleep(3)


def save_run(summary: dict, positions: list[Position]) -> dict:
    """Keep this run, and return the running total of every run so far."""
    STATE.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%dT%H%MZ", time.gmtime())
    trades = []
    for p in positions:
        d = asdict(p)
        d["opened_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(p.opened))
        d["closed_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(p.closed or p.opened))
        d["pnl_sol"] = p.pnl_sol
        trades.append(d)
    (STATE / f"run-{day}.json").write_text(json.dumps({"summary": summary, "trades": trades}, indent=1))
    totals = {name: {"trades": 0, "pnl_usd": 0.0, "wins": 0.0, "doubled": 0.0, "dead": 0.0}
              for name in STRATEGIES}
    runs = 0
    for f in sorted(STATE.glob("run-*.json")):
        try:
            s = json.loads(f.read_text())["summary"]
        except (OSError, ValueError, KeyError):
            continue
        runs += 1
        for name, r in s["strategies"].items():
            t = totals.setdefault(name, {"trades": 0, "pnl_usd": 0.0, "wins": 0.0, "doubled": 0.0, "dead": 0.0})
            t["trades"] += r["trades"]
            t["pnl_usd"] += r["pnl_usd"]
            t["wins"] += r["win_pct"] * r["trades"] / 100
            t["doubled"] += r["double_pct"] * r["trades"] / 100
            t["dead"] += r["dead_pct"] * r["trades"] / 100
    return {"runs": runs, "strategies": totals}


def report(summary: dict, totals: dict, minutes: float) -> str:
    def money(x):
        return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"

    st = summary["stats"]
    lines = [f"🎯 <b>Paper sniper</b> (fake ${summary['bet_usd']:.0f} bets, {minutes:.0f} min watched)",
             f"{st['launches']:,} launches, {st['graduations']} graduations seen.", ""]
    for name, cfg in STRATEGIES.items():
        r = summary["strategies"][name]
        t = totals["strategies"].get(name, {})
        line = f"<b>{cfg['label']}</b>\n  Today: {r['trades']} buys, {money(r['pnl_usd'])}"
        if r["trades"]:
            line += f" · won {r['win_pct']:.0f}% · 2x {r['double_pct']:.0f}% · ~zero {r['dead_pct']:.0f}%"
        if totals["runs"] > 1 and t.get("trades"):
            line += f"\n  All {totals['runs']} runs: {t['trades']} buys, {money(t['pnl_usd'])}"
        lines.append(line)
    if summary["skips"]:
        top = ", ".join(f"{k} ({v})" for k, v in list(summary["skips"].items())[:3])
        lines += ["", f"Most common reasons to skip: {top}."]
    if st["graduated_no_price"]:
        lines.append(f"{st['graduated_no_price']} graduated coins had no price feed, so they were skipped.")
    lines += ["", "<i>Fake money only. Includes pump.fun fees, network fees and 1% slippage each way.</i>"]
    return "\n".join(lines)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    end_date = os.environ.get("SNIPER_LAST_DAY", "")
    if end_date and time.strftime("%Y-%m-%d", time.gmtime()) > end_date:
        log.info("The paper test ended on %s. Nothing to do.", end_date)
        return 0
    sol_usd = sol_price()
    start = time.time()
    sniper = PaperSniper(sol_usd, start)
    log.info("SOL $%.2f, fake bet %.4f SOL, watching %.0f min", sol_usd, sniper.bet_sol, WATCH_MINUTES)
    asyncio.run(watch(sniper, start + WATCH_MINUTES * 60))
    sniper.close_all(time.time())
    summary = sniper.summary()
    log.info("summary: %s", json.dumps(summary))
    if WATCH_MINUTES >= 30:
        totals = save_run(summary, sniper.closed)
    else:  # short check run: report it, but keep it out of the week's totals
        totals = {"runs": 0, "strategies": {}}
    text = report(summary, totals, WATCH_MINUTES)
    if WATCH_MINUTES < 30:
        text = "🔧 <b>Short check run</b> (not counted in the week's totals)\n" + text
    print(text)
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        from .telegram import Telegram, TelegramError
        try:
            Telegram().send(text)
        except TelegramError as exc:
            print(f"::error::{exc}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
