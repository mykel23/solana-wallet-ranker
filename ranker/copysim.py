"""Copy check: what would YOU have made copying a wallet's trades?

For each trade, find the first real trade in the same pool a few seconds after
the wallet bought (your buy price) and a few seconds after it sold (your sell
price), measured on the pool's own balances, make both worse by slippage and
the DEX's trading fee, and take off fixed fees. That's
"copy profit": always worse than the wallet's own profit, and the number that
matters.
"""
from __future__ import annotations

import logging
from statistics import median

from . import config
from .helius import Helius
from .swaps import parse_swap, pool_price

log = logging.getLogger(__name__)
COPY_VERSION = 2   # bump when the pricing method changes, so old checks are redone
MAX_RETURN = 20.0   # cap a single trade at +2000% so one freak trade can't dominate


def price_after(helius: Helius, vault: str, mint: str, ts: int, side: str, exclude: str) -> float | None:
    """SOL per token of the first trade by someone else, `delay` seconds after ts."""
    if not vault or not ts:
        return None
    start = ts + config.COPY_DELAY_SECONDS
    txs = helius.transactions_after(vault, start, limit=10)
    if not txs:
        return None
    fallback = None
    for tx in txs:
        if (tx.get("blockTime") or 0) > start + config.COPY_MAX_PRICE_WAIT_SECONDS:
            break
        s = parse_swap(tx, mint=mint)
        if s is not None and s.wallet == exclude:
            continue
        got = pool_price(tx, vault, mint)
        if got is None:
            continue
        got_side, price = got
        if got_side == side:
            return price
        fallback = fallback or price
    return fallback


def copy_return(entry: float, exit_: float, bet_sol: float) -> float:
    """Return on one copied trade after slippage and fixed fees."""
    cost = config.COPY_SLIPPAGE + config.COPY_DEX_FEE
    gross = (exit_ * (1 - cost)) / (entry * (1 + cost)) - 1
    fees = 2 * config.COPY_FIXED_FEE_SOL / bet_sol
    return min(MAX_RETURN, gross - fees)


def copy_check(helius: Helius, sc: dict) -> dict:
    """Price the wallet's most recent closed trades as copies. Updates sc["trades"]."""
    returns, own = [], []
    trades = [t for t in sc.get("trades", []) if t.get("buy_vault") and t.get("sell_vault")]
    for t in trades[-config.COPY_TRADES_CHECKED:]:
        entry = price_after(helius, t["buy_vault"], t["mint"], t["opened_ts"], "buy", sc["wallet"])
        exit_ = price_after(helius, t["sell_vault"], t["mint"], t.get("sell_ts") or t["closed_ts"], "sell",
                            sc["wallet"]) if entry else None
        if not entry or not exit_:
            continue
        r = copy_return(entry, exit_, config.COPY_CHECK_BET_SOL)
        t["copy_entry_price"], t["copy_exit_price"], t["copy_return"] = entry, exit_, round(r, 4)
        returns.append(r)
        own.append(t.get("own_return", 0.0))
    if not returns:
        return {"v": COPY_VERSION, "priced": 0, "avg_return": 0.0, "median_return": 0.0, "win_rate": 0.0,
                "own_avg_return": 0.0}
    return {
        "v": COPY_VERSION,
        "priced": len(returns),
        "avg_return": round(sum(returns) / len(returns), 4),
        "median_return": round(median(returns), 4),
        "win_rate": round(sum(1 for r in returns if r > 0) / len(returns), 3),
        "own_avg_return": round(sum(own) / len(own), 4),
    }
