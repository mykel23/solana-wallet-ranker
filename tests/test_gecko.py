from ranker.gecko import pick_runners

NOW = 1_800_000_000
SOL = "solana_So11111111111111111111111111111111111111112"


def pool(mint, change="250", liq="50000", fdv="500000", created="2027-01-15T00:00:00Z", quote=SOL, addr="PoolA"):
    return {"id": f"solana_{addr}", "type": "pool",
            "attributes": {"address": addr, "name": "MEME / SOL", "price_change_percentage": {"h24": change, "h6": "5"},
                           "reserve_in_usd": liq, "fdv_usd": fdv, "pool_created_at": created},
            "relationships": {"base_token": {"data": {"id": f"solana_{mint}", "type": "token"}},
                              "quote_token": {"data": {"id": quote, "type": "token"}},
                              "dex": {"data": {"id": "pumpswap", "type": "dex"}}}}


def test_runner_rules():
    included = [{"id": "solana_MintA", "type": "token", "attributes": {"symbol": "MEME"}}]
    pools = [pool("MintA"), pool("MintB", change="20"), pool("MintC", liq="100"),
             pool("MintD", created="2026-01-01T00:00:00Z"), pool("MintE", quote="solana_USDC")]
    runners = pick_runners(pools, included, now=NOW)
    assert [r.mint for r in runners] == ["MintA"]
    assert runners[0].symbol == "MEME" and runners[0].pool == "PoolA"


def test_same_token_keeps_deepest_pool():
    runners = pick_runners([pool("MintA", liq="20000", addr="P1"), pool("MintA", liq="90000", addr="P2")], [], now=NOW)
    assert len(runners) == 1 and runners[0].pool == "P2"
