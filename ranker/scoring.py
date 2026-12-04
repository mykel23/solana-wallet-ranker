"""Score a wallet from its own swaps, and flag the kinds we don't want to copy."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from statistics import median

from . import config
from .swaps import Swap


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


@dataclass
class WalletScore:
    wallet: str
    score: float
    passed: bool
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
    runner_hits: int
    insider_hits: int
    last_trade_ts: int
    trades: list                       # closed positions, for the paper-copy stage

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

    # consistency: share of chronological thirds that made money
    thirds = []
    if n >= 3:
        k = math.ceil(n / 3)
        thirds = [sum(pnls[i:i + k]) for i in range(0, n, k)]
    consistency = (sum(1 for t in thirds if t > 0) / len(thirds)) if thirds else 0.0

    flat = sum(1 for p in closed if p.sol_spent > 0 and abs(p.pnl) / p.sol_spent < config.WASH_FLAT_PNL_FRACTION)
    same_slot = sum(1 for p in positions.values() if p.buy_slots & p.sell_slots)
    got_free_then_sold = any(p.free_tokens > 0 and p.sold_tokens > 0 for p in positions.values())

    flags = []
    if peak > config.BOT_MAX_SWAPS_PER_MINUTE:
        flags.append("bot")
    if insider_hits > 0 or got_free_then_sold:
        flags.append("insider")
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

    score = (
        35 * win_rate
        + 25 * min(pf, 4.0) / 4.0
        + 20 * consistency
        + 10 * min(1.0, math.log1p(n) / math.log1p(30))
        + 10 * min(runner_hits, 3) / 3.0
    )
    trades = [{
        "mint": p.mint, "sol_spent": round(p.sol_spent, 4), "sol_received": round(p.sol_received, 4),
        "pnl_sol": round(p.pnl, 4), "opened_ts": p.first_buy_ts, "closed_ts": p.last_sell_ts,
    } for p in closed]
    last_ts = max((s.ts for s in swaps), default=0)
    return WalletScore(
        wallet=wallet, score=round(score, 1), passed=not flags, flags=flags,
        closed_trades=n, wins=len(wins), win_rate=round(win_rate, 3), pnl_sol=round(pnl, 4),
        profit_factor=round(min(pf, 99.0), 2), top_win_share=round(top_share, 3),
        median_hold_s=round(med_hold, 1), avg_size_sol=round(sum(sizes) / n, 4) if n else 0.0,
        peak_swaps_per_min=peak, consistency=round(consistency, 3), runner_hits=runner_hits,
        insider_hits=insider_hits, last_trade_ts=last_ts, trades=trades,
    )
