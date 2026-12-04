"""Build fake Solana transactions shaped like getTransaction(jsonParsed)."""
LAMPORTS = 1_000_000_000
WSOL = "So11111111111111111111111111111111111111112"


def tb(owner, mint, amount, decimals=6, index=1):
    return {"accountIndex": index, "mint": mint, "owner": owner,
            "uiTokenAmount": {"amount": str(int(amount * 10 ** decimals)), "decimals": decimals,
                              "uiAmount": amount if amount else None}}


def tx(wallet, mint, token_before, token_after, sol_change, slot=100, ts=1_700_000_000,
       sig="sig", err=None, extra_keys=("Pool111",), wsol_change=0.0, vault=True):
    pre_sol = 10 * LAMPORTS
    post_sol = pre_sol + int(sol_change * LAMPORTS)
    pre_tb, post_tb = [], []
    if token_before:
        pre_tb.append(tb(wallet, mint, token_before, index=9))
    if token_after:
        post_tb.append(tb(wallet, mint, token_after, index=9))
    if wsol_change:
        pre_tb.append(tb(wallet, WSOL, 5.0, 9, 2))
        post_tb.append(tb(wallet, WSOL, 5.0 + wsol_change, 9, 2))
    if vault and extra_keys:   # the pool's token account moves the other way
        d = token_after - token_before
        pre_tb.append(tb("PoolOwner", mint, 1_000_000, index=1))
        post_tb.append(tb("PoolOwner", mint, 1_000_000 - d, index=1))
    others = list(extra_keys)
    pre_others, post_others = [0] * len(others), [0] * len(others)
    if vault and extra_keys:   # the pool holds SOL directly, like pump.fun's bonding curve
        others.append("PoolOwner")
        pre_others.append(100 * LAMPORTS)
        post_others.append(100 * LAMPORTS - int(sol_change * LAMPORTS))
    keys = [{"pubkey": wallet, "signer": True}] + [{"pubkey": k, "signer": False} for k in others]
    return {
        "slot": slot, "blockTime": ts,
        "transaction": {"signatures": [sig], "message": {"accountKeys": keys}},
        "meta": {"err": err, "preBalances": [pre_sol] + pre_others,
                 "postBalances": [post_sol] + post_others,
                 "preTokenBalances": pre_tb, "postTokenBalances": post_tb},
    }
