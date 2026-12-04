"""Connect Telegram to the Cloudflare bot. The "Deploy Telegram bot" workflow runs this.

    python -m ranker.connect_bot https://solana-wallet-ranker-bot.<name>.workers.dev

1. Finds Marcus's chat (before the switch, while Telegram still holds his "hi").
2. Points Telegram at the bot, protected by a secret only GitHub and the bot know.
3. Sets the bot's command menu.
4. Introduces Marcus's chat to the bot and has it send a welcome with the menu,
   then a test alert.
"""
from __future__ import annotations

import logging
import sys
import time

from .notify import derived_secret, saved_chat_id, send_to_bot
from .telegram import Telegram, TelegramError, mask, remember_chat_id
from .test_alert import checks

log = logging.getLogger("connect_bot")


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if len(argv) != 1 or not argv[0].startswith("https://"):
        print("usage: python -m ranker.connect_bot https://<worker>.workers.dev")
        return 2
    base = argv[0].rstrip("/")
    tg = Telegram()

    chat_id = None
    already = tg.webhook_url() == f"{base}/telegram"
    if not tg.webhook_url():
        try:
            chat_id = tg.chat_id()
        except TelegramError as exc:
            log.warning("%s The bot will adopt the first chat that messages it.", exc)
    else:
        chat_id = saved_chat_id()
    if chat_id:
        mask(chat_id)
        remember_chat_id(chat_id)

    tg.call("setWebhook", url=f"{base}/telegram",
            secret_token=derived_secret(tg.token, "telegram-webhook"),
            allowed_updates=["message", "callback_query"])
    log.info("Telegram now sends messages to the Cloudflare bot")
    tg.call("setMyCommands", commands=[
        {"command": "top", "description": "Top wallets by copy profit"},
        {"command": "steady", "description": "Steady, consistent traders"},
        {"command": "backtest", "description": "How copying would have done"},
        {"command": "status", "description": "Last ranker run"},
        {"command": "runners", "description": "Tokens that ran up"},
        {"command": "menu", "description": "Show the menu buttons"},
        {"command": "help", "description": "What this bot does"},
    ])

    if already:
        log.info("bot was already connected: updated quietly, no welcome or test message")
        return 0

    # a new Worker can take a few seconds to answer on its workers.dev address
    for attempt in range(6):
        if send_to_bot(tg, base, "hello", chat_id=chat_id):
            break
        time.sleep(10)
    else:
        print("::error::The Cloudflare bot didn't answer. Check the deploy step above.")
        return 1
    send_to_bot(tg, base, "test", {"ts": time.time(), "checks": checks()}, chat_id=chat_id)
    if not chat_id:
        print("::warning::Bot connected, but no chat yet. Send the bot any message in Telegram "
              "and it will answer with the menu.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
