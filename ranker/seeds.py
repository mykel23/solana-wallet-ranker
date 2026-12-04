"""Extra wallets to check, taken from public "top trader" lists.

These lists only suggest names. Every seeded wallet still goes through the
same checks as any other (bots, insiders, one-hit wonders, copy profit after
fees), so a wallet on a public list gets no free pass.

Sources (each one is used only if its key is saved as a GitHub secret):
- Solana Tracker top-traders leaderboard (SOLANATRACKER_API_KEY). Free plan:
  2,500 requests a month; we use 2 a day.
- GMGN smart money and KOL trades (GMGN_API_KEY). We take the wallets behind
  their latest trades; 2 requests a day.

Read-only. Nothing here trades or signs.
"""
from __future__ import annotations

import logging
import os
import time
import uuid

import requests

from . import config

log = logging.getLogger(__name__)

ST_URL = "https://data.solanatracker.io/v2/pnl/leaderboard/top"
GMGN_HOST = "https://openapi.gmgn.ai"


def _key(*names: str) -> str:
    for n in names:
        v = (os.environ.get(n) or "").strip()
        if v:
            return v
    return ""


def solana_tracker(api_key: str, session=requests) -> list[dict]:
    """Two leaderboards: biggest cashed-out profit, and highest win rate."""
    base = {
        "days": config.SEED_DAYS, "limit": config.SEED_PER_LIST,
        "minTrades": config.SEED_MIN_TRADES, "minDays": config.SEED_MIN_ACTIVE_DAYS,
        "maxSingleTokenPct": config.SEED_MAX_SINGLE_TOKEN_PCT,
        "minWinRate": config.SEED_MIN_WIN_RATE_PCT, "excludeArbitrage": "true", "pnlMode": "strict",
    }
    out = []
    for sort, label in (("realized", "top profit"), ("win_percentage", "steady")):
        r = session.get(ST_URL, params={**base, "sort": sort}, headers={"x-api-key": api_key}, timeout=30)
        r.raise_for_status()
        for t in r.json().get("traders") or []:
            wallet = t.get("wallet")
            counts, period = t.get("counts") or {}, t.get("period") or {}
            days = max(1, period.get("tradingDays") or 1)
            if not wallet:
                continue
            if (counts.get("trades") or 0) / days > config.BOT_MAX_SWAPS_PER_DAY:
                continue                       # trades like a bot: don't spend credits on it
            out.append({"wallet": wallet, "source": "solanatracker", "list": label})
    return out


def gmgn(api_key: str, session=requests) -> list[dict]:
    """Wallets behind GMGN's latest smart-money and KOL trades on Solana."""
    out = []
    for path, label in (("/v1/user/smartmoney", "smart money"), ("/v1/user/kol", "kol")):
        params = {"chain": "sol", "limit": 200, "timestamp": int(time.time()), "client_id": str(uuid.uuid4())}
        r = session.get(GMGN_HOST + path, params=params,
                        headers={"X-APIKEY": api_key, "Content-Type": "application/json"}, timeout=30)
        r.raise_for_status()
        body = r.json()
        if body.get("code") != 0:
            err = f"{label} list: {body.get('error') or body.get('message')}"
            if not out and label == "kol":
                raise RuntimeError(err)
            log.warning("GMGN %s", err)          # keep what the other list gave
            continue
        for item in (body.get("data") or {}).get("list") or []:
            if item.get("maker"):
                out.append({"wallet": item["maker"], "source": "gmgn", "list": label})
    return out


def refresh(st: dict, now: float, warnings: list[str], session=requests) -> int:
    """Fetch the lists at most once every SEED_REFRESH_HOURS. Returns new wallets added."""
    seeds = st.setdefault("seeds", {})
    cutoff = now - config.SEED_KEEP_DAYS * 86400
    for w in [w for w, v in seeds.items() if v["ts"] < cutoff]:
        del seeds[w]
    if now - st.get("seeds_fetched_ts", 0) < config.SEED_REFRESH_HOURS * 3600:
        return 0
    found = []
    sources = (("Solana Tracker", solana_tracker, ("SOLANATRACKER_API_KEY", "SOLANATRACKER")),
               ("GMGN", gmgn, ("GMGN_API_KEY", "GMGN")))
    tried = False
    for name, fetch, names in sources:
        key = _key(*names)
        if not key:
            continue
        tried = True
        try:
            got = fetch(key, session=session)
            log.info("%s: %d wallets suggested", name, len(got))
            found += got
        except Exception as exc:  # noqa: BLE001  (one list failing must not stop the run)
            msg = str(exc).replace(key, "***")
            warnings.append(f"{name} list unavailable: {msg[:120]}")
            log.warning("%s list failed: %s", name, msg)
    if not tried:
        return 0
    st["seeds_fetched_ts"] = now
    added = 0
    for f in found:
        if f["wallet"] not in seeds:
            added += 1
        seeds[f["wallet"]] = {"ts": now, "source": f["source"], "list": f["list"]}
    return added


def pick(st: dict, now: float, limit: int) -> list[str]:
    """Seeded wallets not scored in the last REANALYSE_AFTER_HOURS, newest first,
    taking turns between lists so the steady list isn't crowded out."""
    fresh = now - config.REANALYSE_AFTER_HOURS * 3600
    by_list: dict[str, list[str]] = {}
    for w, v in sorted(st.get("seeds", {}).items(), key=lambda kv: -kv[1]["ts"]):
        if st["analysed"].get(w, {}).get("ts", 0) >= fresh:
            continue
        by_list.setdefault(f"{v['source']}:{v['list']}", []).append(w)
    out: list[str] = []
    queues = list(by_list.values())
    while len(out) < limit and any(queues):
        for q in queues:
            if q and len(out) < limit:
                w = q.pop(0)
                if w not in out:
                    out.append(w)
    return out
