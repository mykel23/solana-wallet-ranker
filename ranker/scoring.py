"""Score a wallet from its own swaps, and flag the kinds we don't want to copy.

Two rankings come out of this:
- Top wallets: what YOU would have made copying them a few seconds late, after
  fees ("copy profit"), plus real profit size and steadiness.
- Steady traders: high win rate, profitable day after day, many trades, and
  still profitable to copy, even if the bets are small.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from statistics import median

from . import config
from .swaps import Swap

# Any of these keeps a wallet off both lists.
HARD_FLAGS = {"bot", "insider", "airdrop_funded", "wash", "bait_or_flipper",
              "too_few_trades", "low_win_rate", "not_profitable", "one_hit_wonder"}


@dataclass
class Position:
    mint: str
    bought_tokens: float = 0.0
    sold_tokens: float = 0.0
    sol_spent: float = 0.0
    sol_received: float = 0.0
    first_buy_ts: int = 0
    last_sell_ts: int = 0
    free_tokens: float = 0.0          # tokens that arrived without paying (airdrop / dev)
    buy_slots: set = field(default_factory=set)
    sell_slots: set = field(default_factory=set)
    buy_vault: str = ""
    main_sell_ts: int = 0             # the sell that moved the most tokens
    main_sell_tokens: float = 0.0
    main_sell_vault: str = ""

    @property
    def closed(self) -> bool:
        return self.bought_tokens > 0 and self.sold_tokens >= config.CLOSED_IF_SOLD_FRACTION * self.bought_tokens

    @property
    def pnl(self) -> float:
        """Realized profit in SOL, fees included."""
        if self.bought_tokens <= 0:
            return 0.0
        share = min(1.0, self.sold_tokens / self.bought_tokens)
        return self.sol_received - self.sol_spent * share

    @property
    def hold_seconds(self) -> int:
        return max(0, self.last_sell_ts - self.first_buy_ts)


def build_positions(swaps: list[Swap]) -> dict[str, Position]:
    pos: dict[str, Position] = {}
    sold_before_buy: set[str] = set()
    for s in sorted(swaps, key=lambda s: (s.slot, s.ts)):
        p = pos.setdefault(s.mint, Position(mint=s.mint))
        if s.side == "buy":
            if p.bought_tokens == 0:
                p.first_buy_ts = s.ts
                p.buy_vault = s.vault
            p.bought_tokens += s.tokens
            p.sol_spent += s.sol
            p.buy_slots.add(s.slot)
        elif s.side == "sell":
            if p.bought_tokens == 0 and p.free_tokens == 0:
                sold_before_buy.add(s.mint)   # bought before our window: can't judge
            p.sold_tokens += s.tokens
            p.sol_received += s.sol
            p.last_sell_ts = max(p.last_sell_ts, s.ts)
            p.sell_slots.add(s.slot)
            if s.tokens > p.main_sell_tokens:
                p.main_sell_tokens, p.main_sell_ts, p.main_sell_vault = s.tokens, s.ts, s.vault
        elif s.side == "transfer_in":
            p.free_tokens += s.tokens
    for m in sold_before_buy:
        pos.pop(m, None)
    return pos


def peak_swaps_per_minute(swaps: list[Swap]) -> int:
    times = sorted(s.ts for s in swaps if s.side in ("buy", "sell") and s.ts)
    best, j = 0, 0
    for i, t in enumerate(times):
        while times[j] < t - 59:
            j += 1
        best = max(best, i - j + 1)
    return best


def consistency_of(closed: list[Position]) -> tuple[float, int]:
    """Share of trading days that made money (or of time thirds, if under 3 days)."""
    by_day: dict[int, float] = defaultdict(float)
    for p in closed:
        by_day[p.last_sell_ts // 86400] += p.pnl
    if len(by_day) >= 3:
        return sum(1 for v in by_day.values() if v > 0) / len(by_day), len(by_day)
    pnls = [p.pnl for p in closed]
    if len(pnls) < 3:
        return 0.0, len(by_day)
    k = math.ceil(len(pnls) / 3)
    thirds = [sum(pnls[i:i + k]) for i in range(0, len(pnls), k)]
    return sum(1 for t in thirds if t > 0) / len(thirds), len(by_day)


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


@dataclass
class WalletScore:
    wallet: str
    score: float                      # top-wallets score (0-100), needs copy check
    steady_score: float               # steady-traders score (0-100)
    passed: bool                      # on the top list
    steady: bool                      # on the steady list
    flags: list
    closed_trades: int
    wins: int
    win_rate: float
    pnl_sol: float
    profit_factor: float
    top_win_share: float
    median_hold_s: float
    avg_size_sol: float
    peak_swaps_per_min: int
    consistency: float
    active_days: int
    runner_hits: int
    insider_hits: int
    last_trade_ts: int
    copy: dict | None                 # copy-trade check results, once done
    trades: list                      # closed positions, for the paper-copy stage

    def to_dict(self):
        return asdict(self)


def score_wallet(wallet: str, swaps: list[Swap], runner_hits: int = 0, insider_hits: int = 0) -> WalletScore:
    positions = build_positions(swaps)
    closed = sorted((p for p in positions.values() if p.closed), key=lambda p: p.last_sell_ts)
    pnls = [p.pnl for p in closed]
    wins = [x for x in pnls if x > 0]
    losses = [-x for x in pnls if x < 0]
    gross_win, gross_loss = sum(wins), sum(losses)
    n = len(closed)
    win_rate = len(wins) / n if n else 0.0
    pnl = sum(pnls)
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float(gross_win > 0) * 10.0)
    top_share = (max(wins) / gross_win) if gross_win > 0 else 1.0
    holds = [p.hold_seconds for p in closed]
    med_hold = median(holds) if holds else 0.0
    sizes = [p.sol_spent for p in closed]
    peak = peak_swaps_per_minute(swaps)
    consistency, active_days = consistency_of(closed)

    trade_swaps = [s for s in swaps if s.side in ("buy", "sell") and s.ts]
    span_days = max(1.0, (max((s.ts for s in trade_swaps), default=0) - min((s.ts for s in trade_swaps), default=0)) / 86400)
    flat = sum(1 for p in closed if p.sol_spent > 0 and abs(p.pnl) / p.sol_spent < config.WASH_FLAT_PNL_FRACTION)
    same_slot = sum(1 for p in positions.values() if p.buy_slots & p.sell_slots)
    got_free_then_sold = any(p.free_tokens > 0 and p.sold_tokens > 0 for p in positions.values())
    free_mints = sum(1 for p in positions.values() if p.free_tokens > 0)

    flags = []
    if peak > config.BOT_MAX_SWAPS_PER_MINUTE or len(trade_swaps) / span_days > config.BOT_MAX_SWAPS_PER_DAY:
        flags.append("bot")
    if insider_hits > 0 or got_free_then_sold:
        flags.append("insider")
    if free_mints >= config.AIRDROP_MAX_FREE_TOKENS:
        flags.append("airdrop_funded")
    if n < config.MIN_CLOSED_TRADES:
        flags.append("too_few_trades")
    elif top_share > config.ONE_HIT_MAX_SHARE:
        flags.append("one_hit_wonder")
    if n >= config.MIN_CLOSED_TRADES and med_hold < config.BAIT_MAX_MEDIAN_HOLD_SECONDS:
        flags.append("bait_or_flipper")
    if (n and flat / n > config.WASH_MAX_FLAT_SHARE) or same_slot >= config.WASH_MAX_SAME_SLOT_ROUNDTRIPS:
        flags.append("wash")
    if pnl <= 0:
        flags.append("not_profitable")
    if n and win_rate < config.MIN_WIN_RATE:
        flags.append("low_win_rate")

    trades = [{
        "mint": p.mint, "sol_spent": round(p.sol_spent, 4), "sol_received": round(p.sol_received, 4),
        "pnl_sol": round(p.pnl, 4), "opened_ts": p.first_buy_ts, "closed_ts": p.last_sell_ts,
        "buy_vault": p.buy_vault, "sell_ts": p.main_sell_ts, "sell_vault": p.main_sell_vault,
        "own_return": round(p.pnl / p.sol_spent, 4) if p.sol_spent else 0.0,
    } for p in closed]
    last_ts = max((s.ts for s in swaps), default=0)
    sc = WalletScore(
        wallet=wallet, score=0.0, steady_score=0.0, passed=False, steady=False, flags=flags,
        closed_trades=n, wins=len(wins), win_rate=round(win_rate, 3), pnl_sol=round(pnl, 4),
        profit_factor=round(min(pf, 99.0), 2), top_win_share=round(top_share, 3),
        median_hold_s=round(med_hold, 1), avg_size_sol=round(sum(sizes) / n, 4) if n else 0.0,
        peak_swaps_per_min=peak, consistency=round(consistency, 3), active_days=active_days,
        runner_hits=runner_hits, insider_hits=insider_hits, last_trade_ts=last_ts, copy=None, trades=trades,
    )
    d = sc.to_dict()
    finalize(d)
    for k in ("score", "steady_score", "passed", "steady", "flags"):
        setattr(sc, k, d[k])
    return sc


def prelim_rank(sc: dict) -> tuple:
    """Order in which wallets get the (credit-costly) copy check."""
    return (sc["pnl_sol"] * sc["win_rate"], sc["consistency"], sc["closed_trades"])


def finalize(sc: dict) -> dict:
    """Work out both scores and list membership from a wallet's stats and its
    copy check (sc["copy"]). Safe to run again whenever anything changes."""
    flags = [f for f in sc.get("flags", []) if f not in ("copy_pending", "copy_unprofitable",
                                                         "small_profit", "small_bets")]
    copy = sc.get("copy") or None
    hard = bool(set(flags) & HARD_FLAGS)
    n = sc["closed_trades"]
    trades_part = _clip(math.log1p(n) / math.log1p(30))

    if copy and copy.get("priced", 0) >= config.COPY_MIN_PRICED_TRADES:
        avg_ret, copy_wr = copy["avg_return"], copy["win_rate"]
        if avg_ret < config.COPY_MIN_AVG_RETURN:
            flags.append("copy_unprofitable")
    else:
        avg_ret, copy_wr = 0.0, 0.0
        if not hard:
            flags.append("copy_pending")

    if sc["pnl_sol"] < config.MIN_PROFIT_SOL:
        flags.append("small_profit")
    if sc["avg_size_sol"] < config.MIN_AVG_SIZE_SOL:
        flags.append("small_bets")

    sc["score"] = round(
        40 * _clip(avg_ret / 0.30)
        + 15 * copy_wr
        + 15 * _clip(math.log1p(max(sc["pnl_sol"], 0)) / math.log1p(20))
        + 15 * sc["consistency"]
        + 10 * trades_part
        + 5 * min(sc.get("runner_hits", 0), 3) / 3, 1)
    sc["steady_score"] = round(
        35 * sc["win_rate"]
        + 30 * sc["consistency"]
        + 15 * min(sc["profit_factor"], 4.0) / 4.0
        + 10 * _clip(math.log1p(n) / math.log1p(50))
        + 10 * copy_wr, 1)

    copy_ok = "copy_pending" not in flags and "copy_unprofitable" not in flags
    sc["passed"] = not hard and copy_ok and "small_profit" not in flags and "small_bets" not in flags
    sc["steady"] = (not hard and copy_ok and n >= config.STEADY_MIN_TRADES
                    and sc["win_rate"] >= config.STEADY_MIN_WIN_RATE
                    and sc["consistency"] >= config.STEADY_MIN_CONSISTENCY)
    sc["flags"] = flags
    return sc
