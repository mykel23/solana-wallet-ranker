"""Turn raw Solana transactions into simple buy/sell events.

Works from balance changes, not from any one DEX's instruction format, so it
covers pump.fun, PumpSwap, Raydium, Meteora, Jupiter routes and so on.
A swap is: the wallet's balance of one token goes up while its SOL goes down
(buy), or the other way round (sell). SOL figures include network fees and
tips, because they come from the wallet's real SOL balance change.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

WSOL = "So11111111111111111111111111111111111111112"
STABLES = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BnZBVNb",  # USDT
}
LAMPORTS = 1_000_000_000
# SOL moves smaller than this are fees/rent, not a trade.
DUST_SOL = 0.003


@dataclass
class Swap:
    signature: str
    slot: int
    ts: int
    wallet: str
    mint: str
    side: str          # "buy", "sell", "transfer_in", "transfer_out"
    tokens: float      # token amount (positive)
    sol: float         # SOL paid or received (positive), fees included
    vault: str = ""    # the pool's token account on the other side (used to price copies)

    def to_dict(self):
        return asdict(self)


def _account_keys(tx: dict) -> list[str]:
    msg = (tx.get("transaction") or {}).get("message") or {}
    keys = []
    for k in msg.get("accountKeys") or []:
        keys.append(k["pubkey"] if isinstance(k, dict) else k)
    # jsonParsed already lists lookup-table accounts; plain json does not.
    loaded = (tx.get("meta") or {}).get("loadedAddresses") or {}
    if loaded and len(keys) < len((tx.get("meta") or {}).get("preBalances") or []):
        keys += list(loaded.get("writable") or []) + list(loaded.get("readonly") or [])
    return keys


def signer(tx: dict) -> str | None:
    keys = _account_keys(tx)
    return keys[0] if keys else None


def _token_deltas(meta: dict, wallet: str) -> dict[str, float]:
    totals: dict[str, float] = {}
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(field) or []:
            if b.get("owner") != wallet:
                continue
            ui = b.get("uiTokenAmount") or {}
            amt = ui.get("uiAmount")
            if amt is None:
                try:
                    amt = int(ui.get("amount", "0")) / (10 ** int(ui.get("decimals", 0)))
                except (TypeError, ValueError):
                    amt = 0.0
            totals[b["mint"]] = totals.get(b["mint"], 0.0) + sign * float(amt)
    return totals


def _vault(meta: dict, keys: list[str], wallet: str, mint: str, wallet_delta: float) -> str:
    """The token account (not the wallet's) whose balance of `mint` moved the
    opposite way by the most: that's the pool's vault."""
    moves: dict[int, float] = {}
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(field) or []:
            if b.get("mint") != mint or b.get("owner") == wallet:
                continue
            ui = b.get("uiTokenAmount") or {}
            amt = ui.get("uiAmount") or 0.0
            moves[b.get("accountIndex", -1)] = moves.get(b.get("accountIndex", -1), 0.0) + sign * float(amt)
    best, best_move = "", 0.0
    for idx, d in moves.items():
        if d * wallet_delta < 0 and abs(d) > best_move and 0 <= idx < len(keys):
            best, best_move = keys[idx], abs(d)
    return best


def parse_swap(tx: dict, wallet: str | None = None, mint: str | None = None) -> Swap | None:
    """Return the wallet's swap in this transaction, or None.

    wallet defaults to the fee payer. If mint is given, only that token counts.
    """
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return None
    keys = _account_keys(tx)
    if not keys:
        return None
    wallet = wallet or keys[0]
    try:
        idx = keys.index(wallet)
    except ValueError:
        idx = None
    pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
    sol = 0.0
    if idx is not None and idx < len(pre) and idx < len(post):
        sol = (post[idx] - pre[idx]) / LAMPORTS
    deltas = _token_deltas(meta, wallet)
    sol += deltas.pop(WSOL, 0.0)          # wrapped SOL is SOL
    if any(abs(deltas.get(s, 0.0)) > 0 for s in STABLES):
        return None                       # stablecoin trade, skip
    moved = {m: d for m, d in deltas.items() if abs(d) > 0}
    if mint is not None:
        moved = {m: d for m, d in moved.items() if m == mint}
    if len(moved) != 1:
        return None                       # nothing, or a multi-token shuffle
    (m, d), = moved.items()
    if d > 0 and sol < -DUST_SOL:
        side = "buy"
    elif d < 0 and sol > DUST_SOL:
        side = "sell"
    elif d > 0:
        side = "transfer_in"
    else:
        side = "transfer_out"
    sig = ((tx.get("transaction") or {}).get("signatures") or [""])[0]
    vault = _vault(meta, keys, wallet, m, d) if side in ("buy", "sell") else ""
    return Swap(signature=sig, slot=int(tx.get("slot") or 0), ts=int(tx.get("blockTime") or 0),
                wallet=wallet, mint=m, side=side, tokens=abs(d), sol=abs(sol), vault=vault)


def pool_price(tx: dict, vault: str, mint: str) -> tuple[str, float] | None:
    """Price paid in this transaction, measured on the pool's side.

    Returns ("buy" or "sell", SOL per token) or None. Using the pool's own
    balances leaves out the trader's fees, tips and account rent, which can
    swamp the price of a small trade.
    """
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return None
    keys = _account_keys(tx)
    if vault not in keys:
        return None
    vi = keys.index(vault)
    owner, dt = None, 0.0
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(field) or []:
            if b.get("accountIndex") == vi and b.get("mint") == mint:
                owner = b.get("owner") or owner
                dt += sign * float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0.0)
    if not owner or dt == 0:
        return None
    # The pool's SOL side: a wrapped-SOL account it owns, or SOL held directly
    # (pump.fun's bonding curve).
    dsol = 0.0
    found = False
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for b in meta.get(field) or []:
            if b.get("owner") == owner and b.get("mint") == WSOL:
                dsol += sign * float((b.get("uiTokenAmount") or {}).get("uiAmount") or 0.0)
                found = True
    if not found and owner in keys:
        oi = keys.index(owner)
        pre, post = meta.get("preBalances") or [], meta.get("postBalances") or []
        if oi < len(pre) and oi < len(post):
            dsol = (post[oi] - pre[oi]) / LAMPORTS
    if dsol == 0 or (dsol > 0) == (dt > 0):
        return None                    # not a plain swap against this pool
    side = "buy" if dt < 0 else "sell"  # pool gave tokens away = someone bought
    return side, abs(dsol) / abs(dt)
