"""Send one test alert so Marcus can see the setup works.

    python -m ranker.test_alert

Also checks that the Helius key works (one cheap call) and says which
secrets are present, without ever printing them.
"""
from __future__ import annotations

import logging
import os
import sys
import time

from .helius import Helius, HeliusError
from .notify import deliver
from .telegram import Telegram, TelegramError

log = logging.getLogger("test_alert")


def checks() -> dict[str, bool]:
    out = {
        "Helius key saved": bool(os.environ.get("HELIUS_API_KEY")),
        "Telegram bot token saved": bool(os.environ.get("TELEGRAM_BOT_TOKEN")),
    }
    if out["Helius key saved"]:
        try:
            Helius(max_credits=5)._rpc("getSlot", [], credits=1)
            out["Helius key works"] = True
        except HeliusError as exc:
            log.error("Helius check failed: %s", exc)
            out["Helius key works"] = False
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    results = checks()
    for k, v in results.items():
        log.info("%s: %s", k, "yes" if v else "NO")
    try:
        how = deliver("test", {"ts": time.time(), "checks": results}, Telegram())
    except TelegramError as exc:
        log.error("%s", exc)
        print(f"::error::{exc}")
        return 1
    log.info("test alert sent (%s)", "through the Cloudflare bot" if how == "bot" else "directly")
    if not all(results.values()):
        print("::error::Telegram works, but a check failed. See the lines above.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
