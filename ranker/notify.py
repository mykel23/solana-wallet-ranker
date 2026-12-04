"""Deliver results to Marcus.

If the Cloudflare bot (worker/) is connected, results go to it and it sends
the alert with full menu buttons. Otherwise the alert goes straight to
Telegram with tap-to-open wallet buttons.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time

import requests

from . import state, views
from .telegram import STATE_FILE, Telegram, TelegramError

log = logging.getLogger(__name__)


def derived_secret(bot_token: str, purpose: str) -> str:
    """A shared secret both GitHub and the Cloudflare bot can work out from the
    bot token alone, so Marcus never has to make or paste another key."""
    return hmac.new(bot_token.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def saved_chat_id():
    return os.environ.get("TELEGRAM_CHAT_ID", "").strip() or state.load(STATE_FILE).get("chat_id")


def send_to_bot(tg: Telegram, base: str, kind: str, data: dict | None = None, chat_id=None) -> bool:
    body = {"kind": kind, "data": data or {}, "chat_id": chat_id or saved_chat_id()}
    try:
        r = requests.post(f"{base}/ingest", json=body, timeout=60,
                          headers={"X-Ranker-Auth": derived_secret(tg.token, "ranker-ingest")})
    except requests.RequestException as exc:
        log.warning("couldn't reach the Cloudflare bot (%s)", type(exc).__name__)
        return False
    if r.status_code != 200:
        log.warning("Cloudflare bot answered HTTP %s: %s", r.status_code, r.text[:200])
        return False
    try:
        reply = r.json()
    except ValueError:
        reply = {}
    if reply.get("sent") is False:
        log.warning("Cloudflare bot saved the results but couldn't message you yet: %s", reply.get("reason"))
        print("::warning::Not delivered yet: send your bot any message in Telegram so it knows your chat.")
    else:
        log.info("handed to the Cloudflare bot")
    return True


def bot_base_url(tg: Telegram) -> str:
    url = tg.webhook_url()
    return url.rsplit("/telegram", 1)[0] if url.endswith("/telegram") else ""


def deliver(kind: str, data: dict, tg: Telegram | None = None) -> str:
    """kind is "ranking" or "test". Returns "bot" or "direct"."""
    tg = tg or Telegram()
    base = bot_base_url(tg)
    if base and send_to_bot(tg, base, kind, data):
        return "bot"
    if kind == "ranking":
        text, buttons = views.top_screen(data)
    elif kind == "backtest":
        text, buttons = backtest_message(data), []
    else:
        text, buttons = test_message(data), []
    if base:
        text += "\n\n<i>(The menu bot didn't answer, so this came the backup way.)</i>"
    tg.send(text, buttons=buttons or None)
    return "direct"


def deliver_text(text: str, tg: Telegram | None = None) -> str:
    """Send a ready-made HTML message, through the bot if it's connected."""
    tg = tg or Telegram()
    base = bot_base_url(tg)
    if base and send_to_bot(tg, base, "message", {"text": text}):
        return "bot"
    tg.send(text)
    return "direct"


def test_message(data: dict) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(data.get("ts") or time.time()))
    lines = ["✅ <b>Test alert from your Solana wallet ranker</b>", "",
             "If you can read this, GitHub can reach your Telegram.", f"Sent {stamp}."]
    for check, ok in (data.get("checks") or {}).items():
        lines.append(f"{'✅' if ok else '❌'} {check}")
    return "\n".join(lines)


def backtest_message(r: dict) -> str:
    lines = [f"🧪 <b>Backtest</b>: {r['weeks']} weeks, {r['trades']} copied trades",
             f"Won {r['win_pct']:.0f}% · 2x+ {r['hit_2x_pct']:.0f}% · ~zero {r['near_zero_pct']:.0f}%"]
    for b in r["balances"]:
        lines.append(f"${b['start_usd']:,} → ${b['end_usd']:,.0f} (worst week ${b['worst_week_usd']:,.0f})")
    return "\n".join(lines)


__all__ = ["deliver", "deliver_text", "derived_secret", "send_to_bot", "test_message", "TelegramError"]
