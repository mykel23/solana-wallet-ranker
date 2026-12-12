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
import base64
import json
import struct
import logging
import os
import random
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests

log = logging.getLogger("sniper")

FEED = "wss://pumpportal.fun/api/data"      # launches + graduations (free)
# Two free public nodes stream the same trades; whichever is up fills the other's gaps.
TRADES_RPCS = os.environ.get(
    "SNIPER_TRADES_WS", "wss://api.mainnet-beta.solana.com,wss://solana-rpc.publicnode.com").split(",")
PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TRADE_EVENT = bytes.fromhex("bddb7fd34ee661ee")   # pump.fun's TradeEvent tag in program logs
DEXSCREENER = "https://api.dexscreener.com/tokens/v1/solana/"   # graduated coins' prices
MIN_POOL_LIQ_USD = 3000          # the real graduated pool starts with ~$10k
SUPPLY = 1_000_000_000          # every pump.fun coin has 1B tokens

# ------------------------------------------------------------------ settings
BET_USD = 5.0
WATCH_MINUTES = float(os.environ.get("SNIPER_WATCH_MINUTES", "60"))
STOP_BUYING_BEFORE_END_MIN = min(11.0, WATCH_MINUTES / 4)  # last stretch: only selling (max hold is 10 min)

NETWORK_FEE_SOL = 0.0003         # base + priority fee per transaction
CURVE_FEE = 0.0125               # pump.fun fee per side on the bonding curve
AMM_FEE = 0.005                  # PumpSwap fee per side (rounded up)
SLIPPAGE = 0.01                  # extra 1% worse price on every fill
SELL_DELAY_S = 2.0               # we notice a sell signal, then sell 2s later
BUY_DELAY_S = 1.5                # we decide to buy, and the buy lands 1.5s later

STRATEGIES = {
    "blind": {"label": "Buy every launch (2s)", "entry_delay": 2.0, "max_hold_s": 600},
    "filtered": {"label": "Launches that pass checks (10s)", "entry_delay": 10.0, "max_hold_s": 600},
    "graduated": {"label": "Buy after graduation (30s)", "entry_delay": 30.0, "max_hold_s": 900},
}

# Ways to take profit. Every buy is run through each of them separately, so we
# can compare them on exactly the same coins. Numbers are fractions: 1.0 = +100%.
#   stop      sell everything if down this much from our buy price
#   tp        sell `tp_part` of the bag when up this much
#   trail     after `trail_from` gain, sell the rest if it drops this much from its top
EXIT_RULES = {
    "2x": {"label": "Sell all at 2x", "stop": 0.4, "tp": 1.0, "tp_part": 1.0},
    "half": {"label": "Half at 2x, trail the rest", "stop": 0.4, "tp": 1.0, "tp_part": 0.5,
             "trail": 0.3, "trail_from": 1.0},
    "trail": {"label": "Trailing stop 30%", "stop": 0.4, "trail": 0.3, "trail_from": 0.3},
    "quick": {"label": "Quick +30% / -20% / 3 min", "stop": 0.2, "tp": 0.3, "tp_part": 1.0,
              "max_hold_s": 180},
}

# SNIPER_ONLY="filtered:trail" limits the run to one entry and one exit rule.
_only = os.environ.get("SNIPER_ONLY", "").strip()
if _only:
    _e, _, _x = _only.partition(":")
    STRATEGIES = {k: v for k, v in STRATEGIES.items() if k in _e.split("+")}
    EXIT_RULES = {k: v for k, v in EXIT_RULES.items() if k in _x.split("+")} if _x else EXIT_RULES

PEAK_WATCH_S = 600               # follow sampled launches 10 min to find their top

BLIND_SAMPLE = 0.5               # blind wallet tries 1 in 2 launches
MAX_TRACKED = 600                # coins followed at once

# filtered checks (all must pass at 10s)
F_MAX_DEV_BUY_PCT = 5.0          # dev bought at most 5% of supply at launch
F_EARLY_WINDOW_S = 1.5           # buys this soon after launch = snipers/bundles
F_MAX_EARLY_PCT = 10.0           # ...holding at most 10% of supply
F_MIN_BUYERS = 3                 # at least 3 other wallets bought by 10s
F_MAX_PUMP = 2.0                 # price not already 2x from launch
F_MAX_ONE_HOLDER_PCT = 10.0      # no single wallet (dev included) holds over 10%
F_MAX_TOP10_PCT = 35.0           # the 10 biggest wallets hold at most 35%
# Not checked because pump.fun rules them out for every coin it launches:
# mint and freeze authority (pump.fun keeps neither, so no new tokens and no
# frozen wallets), honeypots (the bonding curve always lets anyone sell), and
# pulled liquidity (at graduation pump.fun locks and burns the PumpSwap LP).


def price_sol(msg: dict) -> float | None:
    """SOL per token, from the market cap PumpPortal reports with every event."""
    mc = msg.get("marketCapSol")
    try:
        mc = float(mc)
    except (TypeError, ValueError):
        return None
    return mc / SUPPLY if mc > 0 else None


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def parse_trade_logs(logs: list[str]) -> list[dict]:
    """pump.fun TradeEvents from a transaction's logs, shaped like feed messages."""
    out = []
    for line in logs or []:
        if not line.startswith("Program data: "):
            continue
        try:
            raw = base64.b64decode(line[14:])
        except ValueError:
            continue
        if len(raw) < 8 + 32 + 8 + 8 + 1 + 32 + 8 + 8 + 8 or raw[:8] != TRADE_EVENT:
            continue
        mint = b58(raw[8:40])
        sol, tok, is_buy = struct.unpack_from("<QQ?", raw, 40)
        user = b58(raw[57:89])
        _ts, v_sol, v_tok = struct.unpack_from("<qQQ", raw, 89)
        if not v_tok:
            continue
        price = (v_sol / 1e9) / (v_tok / 1e6)          # SOL per token
        out.append({"txType": "buy" if is_buy else "sell", "mint": mint, "traderPublicKey": user,
                    "tokenAmount": tok / 1e6, "solAmount": sol / 1e9,
                    "marketCapSol": price * SUPPLY, "pool": "pump"})
    return out


@dataclass
class Coin:
    mint: str
    symbol: str
    born: float
    dev: str
    dev_buy_pct: float
    launch_price: float | None
    has_meta: bool
    track_until: float = 0.0
    peak_price: float = 0.0
    peak_at: float = 0.0
    graduated_at: float | None = None
    price: float | None = None
    pool: str = "pump"
    last_trade: float = 0.0
    trades: int = 0
    buyers: set = field(default_factory=set)
    holdings: dict = field(default_factory=dict)   # wallet -> tokens, from every trade seen
    early_tokens: float = 0.0
    dev_sold: bool = False
    wanted: set = field(default_factory=set)       # strategies waiting to buy it


@dataclass
class Position:
    strategy: str
    rule: str
    mint: str
    symbol: str
    opened: float
    entry_price: float           # SOL per token we paid, after slippage
    tokens: float
    cost_sol: float              # SOL spent incl. fees
    pool: str
    tokens_left: float = 0.0
    peak_price: float = 0.0
    took_profit: bool = False
    exit_due: float | None = None
    exit_part: float = 1.0       # share of what's left to sell when exit_due comes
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
    sizes = sorted(coin.holdings.values(), reverse=True)
    if sizes and sizes[0] / SUPPLY * 100 > F_MAX_ONE_HOLDER_PCT:
        bad.append("one wallet holds too much")
    if sum(sizes[:10]) / SUPPLY * 100 > F_MAX_TOP10_PCT:
        bad.append("top 10 wallets hold too much")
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
        self.peaks: list[dict] = []
        self.pending: list[tuple[float, str, str]] = []   # (fill time, strategy, mint)          # how high sampled launches went, and when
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
        elif kind == "price":
            coin = self.coins.get(m.get("mint"))
            p = price_sol(m)
            if coin and p:
                coin.price, coin.last_trade = p, now
                if now <= coin.track_until and p > coin.peak_price:
                    coin.peak_price, coin.peak_at = p, now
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
        if coin.dev and dev_buy:
            coin.holdings[coin.dev] = dev_buy
        if "filtered" in STRATEGIES:
            coin.wanted.add("filtered")
        if self.rng.random() < BLIND_SAMPLE:
            if "blind" in STRATEGIES:
                coin.wanted.add("blind")
            coin.track_until = now + PEAK_WATCH_S
            coin.peak_price, coin.peak_at = coin.launch_price or 0.0, now
        self.coins[mint] = coin
        self.subscribe.append(mint)

    def _on_trade(self, m: dict, now: float) -> None:
        coin = self.coins.get(m.get("mint"))
        if not coin:
            return
        self.stats["trades_seen"] += 1
        if coin.graduated_at and m.get("pool") == "pump":
            return                    # curve is closed; graduated prices come from PumpSwap
        p = price_sol(m)
        if p:
            coin.price = p
            if now <= coin.track_until and p > coin.peak_price:
                coin.peak_price, coin.peak_at = p, now
        coin.pool = m.get("pool") or coin.pool
        coin.last_trade = now
        coin.trades += 1
        trader = m.get("traderPublicKey") or ""
        amount = float(m.get("tokenAmount") or 0)
        if trader:
            held = coin.holdings.get(trader, 0.0) + (amount if m.get("txType") == "buy" else -amount)
            coin.holdings[trader] = max(0.0, held)
        if m.get("txType") == "buy" and trader != coin.dev:
            coin.buyers.add(trader)
            if now - coin.born <= F_EARLY_WINDOW_S:
                coin.early_tokens += float(m.get("tokenAmount") or 0)
        if m.get("txType") == "sell" and trader == coin.dev and coin.dev:
            coin.dev_sold = True
            for pos in self.open:
                if pos.mint == coin.mint and pos.strategy == "filtered" and pos.exit_due is None:
                    pos.exit_due, pos.exit_part, pos.exit_reason = now + SELL_DELAY_S, 1.0, "dev sold"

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
        if "graduated" in STRATEGIES:
            coin.wanted.add("graduated")

    # --------------------------------------------------------------- clock
    def tick(self, now: float) -> None:
        for coin in list(self.coins.values()):
            for strat in list(coin.wanted):
                self._maybe_buy(strat, coin, now)
        due = [x for x in self.pending if x[0] <= now]
        self.pending = [x for x in self.pending if x[0] > now]
        for _, strat, mint in due:
            if mint in self.coins:
                self._fill(strat, self.coins[mint], now)
        for pos in list(self.open):
            self._manage(pos, now)
        self._forget_old(now)

    def _maybe_buy(self, strat: str, coin: Coin, now: float) -> None:
        cfg = STRATEGIES[strat]
        t0 = coin.graduated_at if strat == "graduated" else coin.born
        if now < t0 + cfg["entry_delay"]:
            return
        if strat == "graduated" and (coin.price is None or coin.last_trade < coin.graduated_at):
            if now < t0 + cfg["entry_delay"] + 60:
                return                 # price sites can lag; wait up to a minute more
            coin.wanted.discard(strat)
            self.stats["graduated_no_price"] += 1
            return
        coin.wanted.discard(strat)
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
        self.pending.append((now + BUY_DELAY_S, strat, coin.mint))

    def _fill(self, strat: str, coin: Coin, now: float) -> None:
        if not coin.price:
            return
        fee = fee_for(coin.pool)
        entry = coin.price * (1 + SLIPPAGE)
        tokens = self.bet_sol * (1 - fee) / entry
        for rule in EXIT_RULES:
            self.open.append(Position(strategy=strat, rule=rule, mint=coin.mint, symbol=coin.symbol,
                                      opened=now, entry_price=entry, tokens=tokens, tokens_left=tokens,
                                      cost_sol=self.bet_sol + NETWORK_FEE_SOL, pool=coin.pool,
                                      peak_price=entry))

    def _manage(self, pos: Position, now: float) -> None:
        coin = self.coins.get(pos.mint)
        price = coin.price if coin else None
        rule = EXIT_RULES[pos.rule]
        max_hold = rule.get("max_hold_s", STRATEGIES[pos.strategy]["max_hold_s"])
        if price:
            pos.peak_price = max(pos.peak_price, price)
        if pos.exit_due is None and price:
            change = price / pos.entry_price - 1
            top = pos.peak_price / pos.entry_price - 1
            if change <= -rule["stop"]:
                pos.exit_due, pos.exit_part, pos.exit_reason = now + SELL_DELAY_S, 1.0, "stop loss"
            elif "tp" in rule and not pos.took_profit and change >= rule["tp"]:
                pos.exit_due, pos.exit_part, pos.exit_reason = now + SELL_DELAY_S, rule["tp_part"], "take profit"
            elif ("trail" in rule and top >= rule["trail_from"]
                  and (pos.took_profit or "tp" not in rule)
                  and price <= pos.peak_price * (1 - rule["trail"])):
                pos.exit_due, pos.exit_part, pos.exit_reason = now + SELL_DELAY_S, 1.0, "trailing stop"
        if pos.exit_due is None and now - pos.opened >= max_hold:
            pos.exit_due, pos.exit_part, pos.exit_reason = now, 1.0, "time limit"
        if pos.exit_due is not None and now >= pos.exit_due:
            self._sell(pos, price, now)

    def _sell(self, pos: Position, price: float | None, now: float) -> None:
        coin = self.coins.get(pos.mint)
        pool = coin.pool if coin else pos.pool
        exit_price = (price or 0) * (1 - SLIPPAGE)
        part = pos.tokens_left if pos.exit_part >= 1 else pos.tokens_left * pos.exit_part
        pos.proceeds_sol += max(0.0, part * exit_price * (1 - fee_for(pool)) - NETWORK_FEE_SOL)
        pos.tokens_left -= part
        pos.exit_price = exit_price
        pos.exit_due = None
        if pos.exit_part < 1 and pos.tokens_left > 0:
            pos.took_profit = True          # keep the rest and let the trailing stop handle it
            return
        pos.closed = now
        self.open.remove(pos)
        self.closed.append(pos)
        if pos.rule == "2x":
            log.info("%s %s %s: in %.3g out %.3g SOL/token after %.0fs (%s) pnl %+.4f SOL",
                     pos.strategy, pos.symbol, pos.mint[:6], pos.entry_price, exit_price,
                     now - pos.opened, pos.exit_reason, pos.pnl_sol)

    def close_all(self, now: float) -> None:
        for pos in list(self.open):
            coin = self.coins.get(pos.mint)
            pos.exit_reason, pos.exit_part = "end of run", 1.0
            self._sell(pos, coin.price if coin else None, now)
        for coin in self.coins.values():
            self._record_peak(coin)
        self.coins = {}

    def _forget_old(self, now: float) -> None:
        busy = {p.mint for p in self.open} | {m for _, _, m in self.pending}
        for mint, coin in list(self.coins.items()):
            if mint in busy or coin.wanted or now < coin.track_until:
                continue
            if now - max(coin.born, coin.graduated_at or 0) > 30:
                self._record_peak(coin)
                del self.coins[mint]
                self.unsubscribe.append(mint)

    def _record_peak(self, coin: Coin) -> None:
        if coin.track_until and coin.launch_price and coin.peak_price:
            self.peaks.append({"peak_x": coin.peak_price / coin.launch_price,
                               "peak_mc_sol": coin.peak_price * SUPPLY,
                               "peak_after_s": coin.peak_at - coin.born,
                               "launch_mc_sol": coin.launch_price * SUPPLY})
            coin.track_until = 0.0

    # -------------------------------------------------------------- report
    def summary(self) -> dict:
        out = {"sol_usd": self.sol_usd, "bet_usd": BET_USD, "stats": dict(self.stats),
               "skips": dict(sorted(self.skips.items(), key=lambda kv: -kv[1])), "strategies": {}}
        for name in STRATEGIES:
            out["strategies"][name] = {
                rule: tally([p for p in self.closed if p.strategy == name and p.rule == rule], self.sol_usd)
                for rule in EXIT_RULES}
        out["peaks"] = peak_stats(self.peaks, self.sol_usd)
        return out


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def peak_stats(peaks: list[dict], sol_usd: float) -> dict:
    n = len(peaks)
    if not n:
        return {"coins": 0}
    xs = [p["peak_x"] for p in peaks]
    return {"coins": n,
            "median_launch_mc_usd": round(_median([p["launch_mc_sol"] for p in peaks]) * sol_usd),
            "median_peak_mc_usd": round(_median([p["peak_mc_sol"] for p in peaks]) * sol_usd),
            "median_peak_x": round(_median(xs), 2),
            "median_peak_after_s": round(_median([p["peak_after_s"] for p in peaks])),
            "pct_2x": round(100 * sum(x >= 2 for x in xs) / n, 1),
            "pct_5x": round(100 * sum(x >= 5 for x in xs) / n, 1),
            "pct_10x": round(100 * sum(x >= 10 for x in xs) / n, 1),
            "pct_never_up": round(100 * sum(x <= 1.0001 for x in xs) / n, 1)}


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


_samples: dict[str, int] = {}


def sample(msg: dict) -> None:
    """Log the first few messages of each kind, so feed changes are easy to spot."""
    kind = str(msg.get("txType") or ("message" if "message" in msg else "other"))
    if _samples.get(kind, 0) < (8 if kind in ("message", "other") else 2):
        _samples[kind] = _samples.get(kind, 0) + 1
        log.info("feed %s: %s", kind, json.dumps(msg)[:400])


async def watch_launches(sniper: PaperSniper, end: float) -> None:
    import websockets

    while time.time() < end:
        try:
            async with websockets.connect(FEED, ping_interval=20, max_size=2**22) as ws:
                await ws.send(json.dumps({"method": "subscribeNewToken"}))
                await ws.send(json.dumps({"method": "subscribeMigration"}))
                while time.time() < end:
                    try:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=1))
                    except asyncio.TimeoutError:
                        continue
                    if isinstance(msg, dict):
                        sample(msg)
                        sniper.on_message(msg, time.time())
        except Exception as exc:  # noqa: BLE001 - reconnect on any feed problem
            log.warning("launch feed dropped (%s), reconnecting", type(exc).__name__)
            await asyncio.sleep(3)


_seen: dict[str, None] = {}


def first_time(sig: str) -> bool:
    """True the first time a transaction shows up (it can come from both nodes)."""
    if not sig or sig in _seen:
        return not sig
    _seen[sig] = None
    if len(_seen) > 200_000:
        for old in list(_seen)[:100_000]:
            del _seen[old]
    return True


async def watch_trades(sniper: PaperSniper, end: float, url: str) -> None:
    """Every pump.fun bonding-curve trade, read from the program's logs."""
    import websockets

    host = url.split("/")[2]

    sub = {"jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
           "params": [{"mentions": [PUMP_PROGRAM]}, {"commitment": "processed"}]}
    while time.time() < end:
        try:
            async with websockets.connect(url, ping_interval=20, max_size=2**23) as ws:
                await ws.send(json.dumps(sub))
                while time.time() < end:
                    try:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=1))
                    except asyncio.TimeoutError:
                        continue
                    value = ((msg.get("params") or {}).get("result") or {}).get("value") or {}
                    if not value:
                        if "error" in msg:
                            log.warning("trade feed: %s", json.dumps(msg)[:300])
                        continue
                    sniper.stats["trade_txs"] = sniper.stats.get("trade_txs", 0) + 1
                    if value.get("err") or not first_time(value.get("signature", "")):
                        continue
                    now = time.time()
                    for t in parse_trade_logs(value.get("logs") or []):
                        sniper.on_message(t, now)
        except Exception as exc:  # noqa: BLE001
            drops = sniper.stats.setdefault("feed_drops", {})
            drops[host] = drops.get(host, 0) + 1
            log.warning("trade feed %s dropped (%s), reconnecting", host, type(exc).__name__)
            await asyncio.sleep(0.5)


async def watch_graduated(sniper: PaperSniper, end: float) -> None:
    """Prices of graduated coins on PumpSwap, from DexScreener (free, 300 calls/min)."""
    loop = asyncio.get_running_loop()
    session = requests.Session()
    while time.time() < end:
        await asyncio.sleep(3)
        mints = [c.mint for c in sniper.coins.values() if c.graduated_at][:30]
        if not mints:
            continue
        try:
            r = await loop.run_in_executor(None, lambda: session.get(DEXSCREENER + ",".join(mints), timeout=10))
            pairs = r.json() if r.status_code == 200 else []
        except Exception as exc:  # noqa: BLE001
            log.warning("DexScreener failed (%s)", type(exc).__name__)
            continue
        best: dict[str, dict] = {}
        for pair in pairs if isinstance(pairs, list) else []:
            mint = (pair.get("baseToken") or {}).get("address")
            if (pair.get("dexId") != "pumpswap" or mint not in mints
                    or (pair.get("quoteToken") or {}).get("symbol") not in ("SOL", "WSOL")):
                continue
            liq = (pair.get("liquidity") or {}).get("usd") or 0
            if liq < MIN_POOL_LIQ_USD:
                continue          # anyone can open a tiny side pool with a junk price
            if mint not in best or liq > ((best[mint].get("liquidity") or {}).get("usd") or 0):
                best[mint] = pair
        now = time.time()
        for mint, pair in best.items():
            try:
                p = float(pair.get("priceNative") or 0)
            except ValueError:
                continue
            if p > 0:
                sniper.on_message({"txType": "price", "mint": mint, "marketCapSol": p * SUPPLY}, now)


async def ticker(sniper: PaperSniper, end: float) -> None:
    while time.time() < end:
        sniper.tick(time.time())
        sniper.subscribe.clear()
        sniper.unsubscribe.clear()
        await asyncio.sleep(0.25)


async def watch(sniper: PaperSniper, end: float, extra=()) -> None:
    await asyncio.gather(watch_launches(sniper, end),
                         *(watch_trades(sniper, end, u.strip()) for u in TRADES_RPCS if u.strip()),
                         watch_graduated(sniper, end), ticker(sniper, end), *extra)


class HourlyReporter:
    """At each clock hour: save that hour's trades for good and message Telegram."""

    def __init__(self, sniper: PaperSniper, run_id: str, send: bool):
        self.sniper, self.run_id, self.send = sniper, run_id, send
        self.seg_start = sniper.start
        self.done = 0
        self.launches = 0
        self.drops = 0

    def flush(self, now: float) -> None:
        from . import ledger
        from . import sniper_records as rec

        sn = self.sniper
        closed = sn.closed[self.done:]
        self.done += len(closed)
        first_rule = next(iter(EXIT_RULES))
        buys = sum(1 for p in sn.open + sn.closed
                   if p.rule == first_rule and self.seg_start <= p.opened < now)
        launches, self.launches = sn.stats["launches"] - self.launches, sn.stats["launches"]
        drops_now = sum((sn.stats.get("feed_drops") or {}).values())
        drops, self.drops = drops_now - self.drops, drops_now
        rows = [rec.trade_row(p, sn.sol_usd, self.run_id) for p in closed]
        c = rec.chi(self.seg_start)
        hour = {"hour_start_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(self.seg_start)),
                "day": rec.DAYS[c.weekday()], "hour": c.hour, "date_chicago": c.strftime("%Y-%m-%d"),
                "minutes": round((now - self.seg_start) / 60, 1), "launches": launches, "buys": buys,
                "closed": len(rows), "pnl_usd": round(sum(float(r["pnl_usd"]) for r in rows), 4),
                "wins": sum(float(r["pnl_usd"]) > 0 for r in rows), "feed_drops": drops, "run_id": self.run_id}
        all_trades = rows
        if ledger.checkout() is not None:
            ledger.append_csv(rec.TRADES_CSV, rec.TRADE_COLS, rows)
            ledger.append_csv(rec.HOURS_CSV, rec.HOUR_COLS, [hour])
            all_trades = ledger.read_csv(rec.TRADES_CSV)
            (ledger.DIR / rec.FINDINGS_MD).write_text(
                rec.findings(all_trades, ledger.read_csv(rec.HOURS_CSV), now))
            ledger.push(f"Paper sniper: {hour['date_chicago']} {rec.hour_label(c.hour)} Chicago, "
                        f"{len(rows)} trades, {rec.money(hour['pnl_usd'])}")
        log.info("hour %s: %s", hour["hour_start_utc"], json.dumps(hour))
        if self.send and hour["minutes"] >= 20:
            text = rec.hourly_message(self.seg_start, now, rows, buys, launches, all_trades, rec.usage_line(now))
            try:
                from .notify import deliver_text
                deliver_text(text)
            except Exception as exc:  # noqa: BLE001 - keep watching even if Telegram hiccups
                log.warning("hourly message not sent (%s)", exc)
        self.seg_start = now

    async def run(self, end: float) -> None:
        loop = asyncio.get_running_loop()
        while True:
            nxt = (int(time.time() // 3600) + 1) * 3600
            if nxt >= end - 60:
                return
            await asyncio.sleep(max(0.0, nxt - time.time()))
            await loop.run_in_executor(None, self.flush, time.time())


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
    totals: dict = {}
    peaks: list[dict] = []
    runs = 0
    first = os.environ.get("SNIPER_FIRST_DAY", "")
    for f in sorted(STATE.glob("run-*.json")):
        if first and f.name[4:14] < first:
            continue
        try:
            s = json.loads(f.read_text())["summary"]
        except (OSError, ValueError, KeyError):
            continue
        runs += 1
        if s.get("peaks", {}).get("coins"):
            peaks.append(s["peaks"])
        for name, rules in s["strategies"].items():
            for rule, r in rules.items():
                t = totals.setdefault(name, {}).setdefault(rule, {"trades": 0, "pnl_usd": 0.0})
                t["trades"] += r["trades"]
                t["pnl_usd"] += r["pnl_usd"]
    return {"runs": runs, "strategies": totals}


def report(summary: dict, totals: dict, minutes: float) -> str:
    def money(x):
        return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"

    st = summary["stats"]
    lines = [f"🎯 <b>Paper sniper</b> (fake ${summary['bet_usd']:.0f} bets, {minutes:.0f} min watched)",
             f"{st['launches']:,} launches, {st['graduations']} graduations seen.", ""]
    pk = summary.get("peaks") or {}
    if pk.get("coins"):
        lines += [f"<b>How high new coins went</b> ({pk['coins']} followed for 10 min)",
                  f"  Typical: ${pk['median_launch_mc_usd']:,} at launch → top ${pk['median_peak_mc_usd']:,}"
                  f" ({pk['median_peak_x']}x), {pk['median_peak_after_s']}s after launch",
                  f"  Reached 2x {pk['pct_2x']:.0f}% · 5x {pk['pct_5x']:.0f}% · 10x {pk['pct_10x']:.0f}%"
                  f" · never went up {pk['pct_never_up']:.0f}%", ""]
    for name, cfg in STRATEGIES.items():
        rules = summary["strategies"][name]
        buys = max((r["trades"] for r in rules.values()), default=0)
        lines.append(f"<b>{cfg['label']}</b>: {buys} buys")
        for rule, r in rules.items():
            if not r["trades"]:
                continue
            line = (f"  {EXIT_RULES[rule]['label']}: {money(r['pnl_usd'])}"
                    f" · won {r['win_pct']:.0f}% · ~zero {r['dead_pct']:.0f}%")
            t = totals["strategies"].get(name, {}).get(rule, {})
            if totals["runs"] > 1 and t.get("trades"):
                line += f" · all {totals['runs']} runs {money(t['pnl_usd'])}"
            lines.append(line)
        lines.append("")
    if summary["skips"]:
        top = ", ".join(f"{k} ({v})" for k, v in list(summary["skips"].items())[:3])
        lines.append(f"Top reasons the checks said no: {top}.")
    if st["graduated_no_price"]:
        lines.append(f"{st['graduated_no_price']} graduated coins had no price feed, so they were skipped.")
    if st.get("feed_drops"):
        d = ", ".join(f"{h.split('.')[-2]} {n}" for h, n in st["feed_drops"].items())
        lines.append(f"Price feed drops this hour ({d}). Two feeds run side by side, so one covers for the other.")
    lines += ["", "<i>Fake money only. Buys land 1.5s and sells 2s after the signal, with pump.fun fees, network fees and 1% slippage each way.</i>"]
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
    if os.environ.get("SNIPER_HOURLY") and not os.environ.get("SNIPER_QUIET") and WATCH_MINUTES >= 60:
        reporter = HourlyReporter(sniper, os.environ.get("GITHUB_RUN_ID", "local"),
                                  send=bool(os.environ.get("TELEGRAM_BOT_TOKEN")))
        end = start + WATCH_MINUTES * 60
        asyncio.run(watch(sniper, end, extra=(reporter.run(end),)))
        sniper.close_all(time.time())
        reporter.flush(time.time())
        log.info("summary: %s", json.dumps(sniper.summary()))
        return 0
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
    if os.environ.get("TELEGRAM_BOT_TOKEN") and not os.environ.get("SNIPER_QUIET"):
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
