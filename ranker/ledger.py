"""Permanent records kept on the repository's `bot-data` branch.

The Actions cache forgets things after a week, so anything worth keeping
(every paper trade, hourly results, findings, Helius credits used) is
committed to a separate branch instead. The branch has no code on it, only
data files, and nothing secret ever goes there.

Only works inside GitHub Actions (it uses the checkout's push credentials);
everywhere else these functions quietly do nothing.
"""
from __future__ import annotations

import csv
import logging
import os
import subprocess
import time
from pathlib import Path

log = logging.getLogger(__name__)

BRANCH = "bot-data"
DIR = Path(os.environ.get("BOT_DATA_DIR", "bot_data"))
HELIUS_CSV = "usage/helius.csv"


def enabled() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("BOT_DATA_FORCE") == "1"


def _git(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=ranker-bot", "-c", "user.email=ranker-bot@users.noreply.github.com",
                           *args], cwd=cwd, check=check, capture_output=True, text=True)


def checkout() -> Path | None:
    """Make DIR a worktree of the bot-data branch, up to date. None if unavailable."""
    if not enabled():
        return None
    try:
        if (DIR / ".git").exists():
            _git("pull", "-q", "--rebase", "origin", BRANCH, cwd=DIR, check=False)
            return DIR
        have = _git("fetch", "-q", "--depth=50", "origin", f"{BRANCH}:refs/remotes/origin/{BRANCH}", check=False)
        if have.returncode == 0:
            _git("worktree", "add", "-q", "-B", BRANCH, str(DIR), f"origin/{BRANCH}")
        else:
            _git("worktree", "add", "-q", "--orphan", "-b", BRANCH, str(DIR))
        return DIR
    except (subprocess.CalledProcessError, OSError) as exc:
        log.warning("couldn't open the %s branch (%s)", BRANCH, getattr(exc, "stderr", exc))
        return None


def push(message: str) -> bool:
    if not (DIR / ".git").exists():
        return False
    _git("add", "-A", cwd=DIR)
    if _git("diff", "--cached", "--quiet", cwd=DIR, check=False).returncode == 0:
        return True
    _git("commit", "-q", "-m", message, cwd=DIR)
    for _ in range(4):
        if _git("push", "-q", "origin", f"HEAD:{BRANCH}", cwd=DIR, check=False).returncode == 0:
            return True
        _git("pull", "-q", "--rebase", "origin", BRANCH, cwd=DIR, check=False)
        time.sleep(2)
    log.warning("couldn't save to the %s branch", BRANCH)
    return False


def append_csv(rel: str, header: list[str], rows: list[dict]) -> None:
    path = DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def read_csv(rel: str) -> list[dict]:
    path = DIR / rel
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def record_helius_credits(credits: int) -> None:
    """Called once when a job that used Helius finishes."""
    if credits <= 0 or checkout() is None:
        return
    append_csv(HELIUS_CSV, ["ts", "utc", "workflow", "credits"],
               [{"ts": int(time.time()), "utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime()),
                 "workflow": os.environ.get("GITHUB_WORKFLOW", "local"), "credits": credits}])
    push(f"Helius credits: {credits}")


def helius_usage(now: float | None = None) -> dict:
    """Credits used in the last 6 hours and this calendar month (UTC), from the ledger."""
    now = now or time.time()
    month = time.strftime("%Y-%m", time.gmtime(now))
    six = month_total = 0
    for r in read_csv(HELIUS_CSV):
        try:
            ts, c = int(r["ts"]), int(r["credits"])
        except (KeyError, ValueError):
            continue
        if time.strftime("%Y-%m", time.gmtime(ts)) == month:
            month_total += c
        if now - ts <= 6 * 3600:
            six += c
    return {"last_6h": six, "month": month_total}
