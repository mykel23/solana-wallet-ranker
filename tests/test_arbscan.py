from ranker import arbscan
from ranker.arbscan import Scanner, best_gap, report

MINT = "TokenMint111"


def pool(addr, price, liq=1_000_000, dex="raydium", labels=None, base=MINT):
    return {"chainId": "solana", "dexId": dex, "labels": labels or [], "pairAddress": addr,
            "baseToken": {"address": base, "symbol": "TST"}, "priceUsd": str(price),
            "liquidity": {"usd": liq}}


def test_no_gap_when_prices_match():
    g = best_gap([pool("a", 1.0), pool("b", 1.0)], MINT, 50, 0.05)
    assert g is None


def test_small_gap_is_eaten_by_fees():
    # 0.3% apart, but two raydium fees are 0.5%
    g = best_gap([pool("a", 1.0), pool("b", 1.003)], MINT, 50, 0.05)
    assert g.net_usd < 0


def test_big_gap_pays_and_picks_right_direction():
    g = best_gap([pool("a", 1.0), pool("b", 1.02), pool("c", 1.01)], MINT, 50, 0.05)
    assert (g.buy_pool, g.sell_pool) == ("a", "b")
    # 2% gross - 0.5% fees - impact 2 * 50/500k - $0.05
    assert abs(g.net_usd - (50 * (0.02 - 0.005 - 0.0002) - 0.05)) < 1e-3


def test_thin_and_foreign_pools_ignored():
    pairs = [pool("a", 1.0), pool("thin", 2.0, liq=500), pool("other", 2.0, base="X")]
    assert best_gap(pairs, MINT, 50, 0.05) is None


def test_gap_must_last_to_count():
    sc = Scanner(50, 0.05)
    good = {MINT: [pool("a", 1.0), pool("b", 1.02)]}
    flat = {MINT: [pool("a", 1.0), pool("b", 1.0)]}
    # blip: one sweep only
    sc.sweep(good, 0.0)
    sc.sweep(flat, 3.0)
    # lasting gap: 0s, 3s, 6s
    sc.sweep(good, 10.0)
    sc.sweep(good, 13.0)
    newly = sc.sweep(good, 16.0)
    assert len(newly) == 1
    newly[0].jupiter = {"ok": True, "profit_usd": 0.3}
    sc.finish()
    s = sc.summary()
    assert s["profitable_blips"] == 2
    assert s["blips_gone_fast"] == 1
    assert s["catchable"] == 1
    assert s["confirmed_by_jupiter"] == 1
    text = report(s | {"minutes": 45}, {"runs": 1})
    assert "Real when Jupiter checked: 1 of 1" in text


class FakeResp:
    def __init__(self, code, data=None):
        self.status_code, self._d = code, data

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(response=self)


class FakeSession:
    def __init__(self, outs):
        self.outs, self.headers = list(outs), {}

    def get(self, url, params=None, timeout=None):
        return self.outs.pop(0)


def test_jupiter_round_trip_profit_and_failure():
    src = arbscan.Sources(FakeSession([FakeResp(200, {"outAmount": "1000"}),
                                       FakeResp(200, {"outAmount": "1001000000"})]))
    r = src.round_trip(MINT, "TST", 1_000_000_000, 100.0, "routine")
    # +0.001 SOL back, minus 0.0003 network fee = 0.0007 SOL = $0.07
    assert r["ok"] and abs(r["profit_usd"] - 0.07) < 1e-9
    src = arbscan.Sources(FakeSession([FakeResp(401, {})]))
    r = src.round_trip(MINT, "TST", 1_000_000_000, 100.0, "routine")
    assert not r["ok"] and r["error"] == "HTTP 401"
    assert not src._jup_allowed(arbscan.time.time())


def test_pool_discovery_then_prices(monkeypatch):
    pools_resp = [pool("small", 1.0, liq=20_000), pool("big", 1.0, liq=900_000),
                  pool("tiny", 1.0, liq=100), pool("other", 1.0, base="X")]
    prices = {"pairs": [pool("big", 1.0), pool("small", 1.03, liq=20_000)]}
    src = arbscan.Sources(FakeSession([FakeResp(200, pools_resp), FakeResp(200, prices)]))
    monkeypatch.setattr(arbscan.time, "sleep", lambda s: None)
    pools = src.pools([MINT])
    assert pools == {MINT: ["big", "small"]}
    by_mint = src.pairs(pools)
    assert len(by_mint[MINT]) == 2
    g = best_gap(by_mint[MINT], MINT, 50, 0.05)
    assert (g.buy_pool, g.sell_pool) == ("big", "small")


def test_wildly_mispriced_pool_is_ignored():
    g = best_gap([pool("a", 1.0), pool("b", 1.01), pool("broken", 4000.0)], MINT, 50, 0.05)
    assert g.sell_pool == "b"
