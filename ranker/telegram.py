"""Telegram, used directly only until the Cloudflare bot (worker/) is connected.

Once the bot is connected, Telegram sends every message to it and this module
only asks Telegram for the bot's address (getWebhookInfo).

Chat ID order: TELEGRAM_CHAT_ID secret -> chat ID saved earlier -> the newest
private chat that messaged the bot (getUpdates). Once found it is saved in the
state folder (GitHub Actions cache, never the repository) and reused, so a
stranger messaging the bot later can't take over the alerts.
"""
from __future__ import annotations

import html
import logging
import os

import requests

from . import state

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"
STATE_FILE = "telegram/telegram.json"



class TelegramError(RuntimeError):
    pass


def esc(text) -> str:
    return html.escape(str(text), quote=False)


def mask(value) -> None:
    """Hide a value in GitHub Actions logs."""
    if os.environ.get("GITHUB_ACTIONS") == "true" and value:
        print(f"::add-mask::{value}", flush=True)


class Telegram:
    def __init__(self, token: str | None = None, session: requests.Session | None = None):
        self.token = (token or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
        if not self.token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not set")
        self.session = session or requests.Session()
        self._chat_id = None

    def call(self, method: str, **payload):
        try:
            r = self.session.post(API.format(token=self.token, method=method), json=payload, timeout=40)
        except requests.RequestException as exc:
            # don't let the exception text (which contains the URL and token) reach logs
            raise TelegramError(f"{method}: network error ({type(exc).__name__})") from None
        try:
            data = r.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {r.status_code}") from None
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'failed')}")
        return data.get("result")

    # --------------------------------------------------------------- chat ID
    def chat_id(self) -> int | str:
        if self._chat_id:
            return self._chat_id
        env = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if env:
            self._chat_id = env
            return env
        saved = state.load(STATE_FILE).get("chat_id")
        if saved:
            mask(saved)
            self._chat_id = saved
            return saved
        found = chat_id_from_updates(self.call("getUpdates", limit=100, timeout=0) or [])
        if not found:
            raise TelegramError(
                "No chat ID yet. Open your bot in Telegram, send it any message "
                "(like 'hi'), then run this again within 24 hours.")
        mask(found)
        remember_chat_id(found)
        self._chat_id = found
        return found

    # ------------------------------------------------------------- sending
    def send(self, text: str, buttons: list[list[dict]] | None = None,
             chat_id=None):
        payload = {"chat_id": chat_id or self.chat_id(), "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return self.call("sendMessage", **payload)

    def webhook_url(self) -> str:
        """The Cloudflare bot's address, if it's connected (Telegram remembers it)."""
        try:
            return (self.call("getWebhookInfo") or {}).get("url", "") or ""
        except TelegramError:
            return ""


def chat_id_from_updates(updates: list[dict]):
    """Newest private chat that wrote to the bot."""
    for u in reversed(updates):
        msg = u.get("message") or u.get("edited_message") or (u.get("callback_query") or {}).get("message")
        chat = (msg or {}).get("chat") or {}
        if chat.get("type") == "private" and chat.get("id"):
            return chat["id"]
    return None


def remember_chat_id(chat_id) -> None:
    data = state.load(STATE_FILE)
    data["chat_id"] = chat_id
    state.save(STATE_FILE, data)


def wallet_links(wallet: str) -> list[dict]:
    return [{"text": "Solscan", "url": f"https://solscan.io/account/{wallet}"},
            {"text": "GMGN", "url": f"https://gmgn.ai/sol/address/{wallet}"},
            {"text": "📋 Copy", "copy_text": {"text": wallet}}]
