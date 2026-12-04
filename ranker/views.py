"""The alert text used when the Cloudflare bot isn't connected yet.

Once the bot (worker/) is live it builds every screen itself, with menu buttons.
"""
from __future__ import annotations

import time

from .telegram import esc, wallet_links

FLAG_NAMES = {  # also used in logs
    "bot": "trades like a bot", "insider": "insider / launch sniper", "too_few_trades": "too few trades",
    "one_hit_wonder": "one lucky hit", "bait_or_flipper": "dumps within seconds",
    "wash": "wash trading", "not_profitable": "not profitable", "low_win_rate": "low win rate",
}


def short(addr: str) -> str:
    return f"{addr[:4]}…{addr[-4:]}" if len(addr) > 10 else addr


def ago(ts: int | float | None, now: float | None = None) -> str:
    if not ts:
        return "never"
    s = int((now or time.time()) - ts)
    if s < 3600:
        return f"{max(1, s // 60)} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def sol(x: float) -> str:
    return f"{x:+.2f} SOL"


def top_screen(latest: dict) -> tuple[str, list[list[dict]]]:
    wallets = (latest or {}).get("top") or []
    if not wallets:
        text = ("🏆 <b>Top wallets</b>\n\nNo wallet has passed all the checks yet. "
                "That's normal at the start: the list fills up as the ranker sees "
                "the same wallets win on more tokens.")
        if latest and latest.get("finished_ts"):
            text += f"\n\nLast run: {ago(latest['finished_ts'])}."
        return text, []
    lines = [f"🏆 <b>Top {len(wallets)} wallets</b> (paper analysis only, no trading)\n"]
    buttons = []
    for i, w in enumerate(wallets, 1):
        lines.append(
            f"{i}. <code>{esc(short(w['wallet']))}</code>  score <b>{w['score']:.0f}</b>\n"
            f"    {w['closed_trades']} trades · {w['win_rate'] * 100:.0f}% wins · {sol(w['pnl_sol'])}"
            f" · hit {w['runner_hits']} runner{'s' if w['runner_hits'] != 1 else ''}")
        buttons.append([{"text": f"{i}. {short(w['wallet'])}", "url": f"https://solscan.io/account/{w['wallet']}"},
                        wallet_links(w["wallet"])[1], wallet_links(w["wallet"])[2]])
    if latest.get("finished_ts"):
        lines.append(f"\nUpdated {ago(latest['finished_ts'])}. Tap a wallet to open it on Solscan.")
    return "\n".join(lines), buttons


