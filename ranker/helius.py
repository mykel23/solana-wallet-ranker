"""Small Helius RPC client with a rate limit and a credit budget.

Reads only. It never signs or sends a transaction.
"""
from __future__ import annotations

import atexit
import logging
import os
import re
import time

import requests

from . import config

log = logging.getLogger(__name__)


def clean_key(raw: str) -> str:
    """Accept the bare key, or a whole Helius URL pasted by mistake."""
    raw = (raw or "").strip()
    m = re.search(r"api[-_]key=([A-Za-z0-9-]+)", raw)
    return m.group(1) if m else raw


class BudgetExceeded(RuntimeError):
    pass


class HeliusError(RuntimeError):
    pass


_clients: list = []


def _record_usage() -> None:
    """When the job ends, add the credits it used to the permanent ledger."""
    import sys
    if "pytest" in sys.modules:
        return
    total = sum(c.credits_used for c in _clients)
    try:
        from .ledger import record_helius_credits
        record_helius_credits(total)
    except Exception as exc:  # noqa: BLE001 - never fail a run over bookkeeping
        log.warning("couldn't record Helius usage (%s)", exc)


class Helius:
    def __init__(self, api_key: str | None = None, max_credits: int = config.MAX_CREDITS_PER_RUN,
                 session: requests.Session | None = None):
        self.api_key = clean_key(api_key or os.environ.get("HELIUS_API_KEY", ""))
        if not self.api_key:
            raise HeliusError("HELIUS_API_KEY is not set")
        self.session = session or requests.Session()
        self.max_credits = max_credits
        self.credits_used = 0
        self._last_call = 0.0
        self._gtfa_supported: bool | None = None  # getTransactionsForAddress
        if not _clients:
            atexit.register(_record_usage)
        _clients.append(self)

    # ------------------------------------------------------------ plumbing
    def _rpc(self, method: str, params: list, credits: int):
        if self.credits_used + credits > self.max_credits:
            raise BudgetExceeded(f"run budget of {self.max_credits} credits reached")
        gap = 1.0 / config.HELIUS_REQUESTS_PER_SECOND
        wait = self._last_call + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        for attempt in range(5):
            self._last_call = time.monotonic()
            try:
                r = self.session.post(config.HELIUS_RPC, params={"api-key": self.api_key},
                                      json=body, timeout=60)
            except requests.RequestException as exc:  # network blip
                log.warning("%s network error (%s), retrying", method, type(exc).__name__)
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            try:
                data = r.json()
            except ValueError:
                hint = " (the Helius key looks wrong)" if r.status_code in (401, 403) else ""
                raise HeliusError(f"{method}: HTTP {r.status_code}{hint}") from None
            if "error" in data:
                raise HeliusError(f"{method}: {data['error'].get('message', data['error'])}")
            self.credits_used += credits
            return data.get("result")
        raise HeliusError(f"{method}: gave up after retries")

    # ------------------------------------------------------------ history
    def transactions_for_address(self, address: str, limit: int, oldest_first: bool,
                                 include_token_accounts: bool = False, since_ts: int | None = None) -> list[dict]:
        """Up to `limit` successful transactions touching `address`, parsed.

        Uses Helius' getTransactionsForAddress (10 credits per 100 transactions)
        and falls back to the standard getSignaturesForAddress + getTransaction
        (1 credit each) if the plan doesn't offer it.
        """
        if self._gtfa_supported is not False:
            try:
                txs = self._gtfa(address, limit, oldest_first, include_token_accounts, since_ts)
                self._gtfa_supported = True
                return txs
            except HeliusError as exc:
                if self._gtfa_supported is None:
                    log.warning("getTransactionsForAddress unavailable (%s); using fallback", exc)
                    self._gtfa_supported = False
                else:
                    raise
        return self._fallback(address, limit, oldest_first)

    def recent_times(self, address: str) -> list[int] | None:
        """Block times of up to 1,000 newest transactions (10 credits, no details)."""
        if self._gtfa_supported is False:
            return None
        opts = {"transactionDetails": "signatures", "sortOrder": "desc", "limit": 1000,
                "filters": {"status": "succeeded"}}
        res = self._rpc("getTransactionsForAddress", [address, opts], credits=10)
        return [d.get("blockTime") or 0 for d in (res or {}).get("data") or []]

    def transactions_after(self, address: str, ts: int, limit: int = 10) -> list[dict] | None:
        """First few successful transactions touching `address` at or after `ts`.

        Needs getTransactionsForAddress; returns None if the plan doesn't have it.
        """
        if self._gtfa_supported is False:
            return None
        opts = {"transactionDetails": "full", "sortOrder": "asc", "limit": limit,
                "encoding": "jsonParsed", "maxSupportedTransactionVersion": 1,
                "filters": {"status": "succeeded", "blockTime": {"gte": int(ts)}}}
        try:
            res = self._rpc("getTransactionsForAddress", [address, opts], credits=10)
        except HeliusError as exc:
            if self._gtfa_supported is None:
                self._gtfa_supported = False
                log.warning("getTransactionsForAddress unavailable (%s); copy check skipped", exc)
                return None
            raise
        self._gtfa_supported = True
        return (res or {}).get("data") or []

    def _gtfa(self, address, limit, oldest_first, include_token_accounts, since_ts=None):
        out: list[dict] = []
        token = None
        while len(out) < limit:
            page = min(100, limit - len(out))
            opts = {
                "transactionDetails": "full",
                "sortOrder": "asc" if oldest_first else "desc",
                "limit": page,
                "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": 1,   # v0 and v1 transactions
                "filters": {"status": "succeeded"},
            }
            if include_token_accounts:
                opts["filters"]["tokenAccounts"] = "balanceChanged"
            if since_ts:
                opts["filters"]["blockTime"] = {"gte": int(since_ts)}
            if token:
                opts["paginationToken"] = token
            res = self._rpc("getTransactionsForAddress", [address, opts], credits=10)
            items = (res or {}).get("data") or []
            out.extend(items)
            token = (res or {}).get("paginationToken")
            if not token or not items:
                break
        return out[:limit]

    def _fallback(self, address, limit, oldest_first, max_sig_pages: int = 30):
        sigs: list[dict] = []
        before = None
        pages = 0
        while True:
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            batch = self._rpc("getSignaturesForAddress", [address, opts], credits=1) or []
            pages += 1
            sigs.extend(s for s in batch if s.get("err") is None)
            if len(batch) < 1000:
                break
            if not oldest_first and len(sigs) >= limit:
                break
            if pages >= max_sig_pages:
                log.warning("history of %s too long; earliest trades not reached", address)
                break
            before = batch[-1]["signature"]
        chosen = sigs[::-1][:limit] if oldest_first else sigs[:limit]
        txs = []
        for s in chosen:
            try:
                tx = self._rpc("getTransaction", [s["signature"], {
                    "encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}], credits=1)
            except HeliusError as exc:     # e.g. a newer transaction version: skip it
                log.debug("skip %s: %s", s["signature"][:8], exc)
                continue
            if tx:
                txs.append(tx)
        return txs
