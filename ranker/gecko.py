"""Find Solana tokens that ran up big, from GeckoTerminal's free keyless API."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, asdict
from datetime import datetime

import requests

from . import config

log = logging.getLogger(__name__)


@dataclass
class Runner:
    mint: str
    symbol: str
    pool: str
    dex: str
    price_change_pct: float
    liquidity_usd: float
    fdv_usd: float
    pool_created_ts: int

    def to_dict(self):
        return asdict(self)


class Gecko:
    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()
        self._last = 0.0

    def get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(4):
            wait = self._last + config.GECKO_SECONDS_BETWEEN_CALLS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.get(config.GECKO_BASE + path, params=params,
                                     headers={"Accept": "application/json"}, timeout=30)
            except requests.RequestException:
                time.sleep(10 * (attempt + 1))
                continue
            if r.status_code == 429:
                time.sleep(30 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"GeckoTerminal {path}: gave up")


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _ts(iso: str | None) -> int:
    if not iso:
        return 0
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def pick_runners(pools: list[dict], included: list[dict], now: float | None = None) -> list[Runner]:
    """Apply the runner rules from config to GeckoTerminal pool objects."""
    now = now or time.time()
    symbols = {i.get("id"): (i.get("attributes") or {}).get("symbol", "?")
               for i in included or [] if i.get("type") == "token"}
    best: dict[str, Runner] = {}
    for p in pools:
        a = p.get("attributes") or {}
        rel = p.get("relationships") or {}
        base_id = ((rel.get("base_token") or {}).get("data") or {}).get("id", "")
        quote_id = ((rel.get("quote_token") or {}).get("data") or {}).get("id", "")
        mint = base_id.split("_", 1)[1] if "_" in base_id else ""
        if not mint or not quote_id.endswith("So11111111111111111111111111111111111111112"):
            continue  # only SOL-quoted pools; that's where meme trading happens
        chg = a.get("price_change_percentage") or {}
        change = max(_f(chg.get("h24")), _f(chg.get("h6")))
        liq, fdv = _f(a.get("reserve_in_usd")), _f(a.get("fdv_usd"))
        created = _ts(a.get("pool_created_at"))
        age_h = (now - created) / 3600 if created else 1e9
        if (change < config.RUNNER_MIN_PRICE_CHANGE_PCT or liq < config.RUNNER_MIN_LIQUIDITY_USD
                or fdv < config.RUNNER_MIN_FDV_USD or age_h > config.RUNNER_MAX_POOL_AGE_HOURS):
            continue
        r = Runner(mint=mint, symbol=symbols.get(base_id, a.get("name", "?").split(" /")[0]),
                   pool=a.get("address", ""),
                   dex=((rel.get("dex") or {}).get("data") or {}).get("id", ""),
                   price_change_pct=change, liquidity_usd=liq, fdv_usd=fdv, pool_created_ts=created)
        if mint not in best or r.liquidity_usd > best[mint].liquidity_usd:
            best[mint] = r
    return sorted(best.values(), key=lambda r: r.price_change_pct, reverse=True)


def find_runners(gecko: Gecko | None = None) -> list[Runner]:
    gecko = gecko or Gecko()
    pools, included = [], []
    for duration in config.GECKO_DURATIONS:
        for page in range(1, config.GECKO_TRENDING_PAGES + 1):
            try:
                data = gecko.get("/networks/solana/trending_pools",
                                 {"include": "base_token,quote_token,dex", "page": page, "duration": duration})
            except Exception as exc:  # keep going with what we have
                log.warning("trending page %s/%s failed: %s", duration, page, exc)
                continue
            pools += data.get("data") or []
            included += data.get("included") or []
    runners = pick_runners(pools, included)
    log.info("scanned %d trending pools, %d runners", len(pools), len(runners))
    return runners[:config.MAX_RUNNER_TOKENS_PER_RUN]


def sol_price_usd(gecko: Gecko | None = None) -> float | None:
    """Current SOL price in USD (for turning SOL results into dollars)."""
    try:
        data = (gecko or Gecko()).get("/networks/solana/tokens/So11111111111111111111111111111111111111112")
        return _f(((data.get("data") or {}).get("attributes") or {}).get("price_usd")) or None
    except Exception as exc:  # fall back to a fixed price
        log.warning("SOL price unavailable: %s", exc)
        return None
