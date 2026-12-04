import random

from ranker import sniper
from ranker.sniper import PaperSniper, SUPPLY


def create(mint, t_dev="dev1", mc=30.0, dev_buy=20_000_000, meta=True):
    m = {"txType": "create", "mint": mint, "traderPublicKey": t_dev, "initialBuy": dev_buy,
         "marketCapSol": mc, "symbol": "TST", "pool": "pump"}
    if meta:
        m.update(name="Test", uri="https://x")
    return m


def trade(mint, kind, who, mc, tokens=1_000_000, pool="pump"):
    return {"txType": kind, "mint": mint, "traderPublicKey": who, "marketCapSol": mc,
            "tokenAmount": tokens, "pool": pool}


class AlwaysBlind(random.Random):
    def random(self):
        return 0.0


def make(start=1000.0, rng=None):
    return PaperSniper(sol_usd=100.0, start=start, rng=rng or random.Random(1))


def test_filtered_buys_good_coin_and_takes_profit():
    s = make()
    s.on_message(create("A"), 1000)
    for i, who in enumerate(["w1", "w2", "w3"]):
        s.on_message(trade("A", "buy", who, 31 + i), 1003 + i)
    s.tick(1010)
    pos = [p for p in s.open if p.strategy == "filtered"]
    assert len(pos) == 1
    s.on_message(trade("A", "buy", "w4", 80), 1020)   # >2x
    s.tick(1020)
    s.tick(1022)
    assert not s.open
    p = s.closed[0]
    assert p.exit_reason == "take profit"
    assert p.pnl_sol > 0
    # fees: buying and selling at the same price would lose money
    assert p.proceeds_sol < p.tokens * 80 / SUPPLY


def test_filtered_skips_heavy_dev_buy_and_bundles():
    s = make()
    s.on_message(create("A", dev_buy=100_000_000), 1000)
    s.on_message(create("B"), 1000)
    s.on_message(trade("B", "buy", "sniper", 35, tokens=150_000_000), 1000.5)
    for who in ["w1", "w2", "w3"]:
        s.on_message(trade("A", "buy", who, 31), 1005)
        s.on_message(trade("B", "buy", who, 36), 1005)
    s.tick(1010)
    assert not [p for p in s.open if p.strategy == "filtered"]
    assert s.skips["dev bought too much"] == 1
    assert s.skips["snipers/bundles hold too much"] == 1


def test_blind_buys_and_stop_loss_after_dump():
    s = make(rng=AlwaysBlind())
    s.on_message(create("A"), 1000)
    s.tick(1002)
    assert [p.strategy for p in s.open] == ["blind"]
    s.on_message(trade("A", "sell", "dev1", 5), 1003)
    s.tick(1003)
    s.on_message(trade("A", "sell", "x", 3), 1004)
    s.tick(1005)
    closed = [p for p in s.closed if p.strategy == "blind"]
    assert closed and closed[0].exit_reason == "stop loss"
    assert closed[0].pnl_sol < -0.8 * s.bet_sol   # sold 2s later, at the worse price


def test_graduated_waits_for_pumpswap_price():
    s = make()
    s.on_message({"txType": "migrate", "mint": "G", "pool": "pump-amm"}, 1000)
    s.on_message(trade("G", "buy", "w", 400, pool="pump-amm"), 1010)
    s.tick(1030)
    assert [p.strategy for p in s.open] == ["graduated"]
    s.tick(1030 + 900)
    assert s.closed[0].exit_reason == "time limit"

    s2 = make()
    s2.on_message({"txType": "migrate", "mint": "H", "pool": "pump-amm"}, 1000)
    s2.tick(1030)
    assert not s2.open and s2.stats["graduated_no_price"] == 1


def test_no_new_buys_in_last_stretch_and_summary(tmp_path, monkeypatch):
    s = make(start=0)
    late = (sniper.WATCH_MINUTES - 5) * 60
    s.on_message(create("A"), late)
    s.tick(late + 20)
    assert not s.open
    sm = s.summary()
    assert set(sm["strategies"]) == set(sniper.STRATEGIES)
    monkeypatch.setattr(sniper, "STATE", tmp_path)
    totals = sniper.save_run(sm, [])
    assert totals["runs"] == 1
    text = sniper.report(sm, totals, 60)
    assert "Paper sniper" in text
