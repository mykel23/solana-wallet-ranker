from ranker.scoring import finalize, peak_swaps_per_minute, score_wallet
from ranker.swaps import Swap

W = "Wallet1111"


def trade(i, spent, got, hold=600, slot_gap=0):
    t0 = 1_700_000_000 + i * 10_000
    m = f"Mint{i}"
    return [Swap(f"b{i}", t0, t0, W, m, "buy", 1000, spent),
            Swap(f"s{i}", t0 + hold + slot_gap, t0 + hold, W, m, "sell", 1000, got)]


def swaps_for(results, **kw):
    out = []
    for i, (spent, got) in enumerate(results):
        out += trade(i, spent, got, **kw)
    return out


GOOD_COPY = {"priced": 7, "avg_return": 0.15, "median_return": 0.1, "win_rate": 0.7, "own_avg_return": 0.3}


def test_good_trader_needs_copy_check_then_passes():
    sc = score_wallet(W, swaps_for([(1, 1.5), (1, 0.8), (1, 1.4), (1, 1.6), (1, 1.3), (1, 0.9), (1, 1.5)]),
                      runner_hits=2).to_dict()
    assert sc["closed_trades"] == 7 and sc["wins"] == 5
    assert abs(sc["pnl_sol"] - 2.0) < 1e-6
    assert sc["flags"] == ["copy_pending"] and not sc["passed"]
    sc["copy"] = GOOD_COPY
    finalize(sc)
    assert sc["passed"], sc["flags"]
    assert sc["score"] > 50


def test_copying_must_pay():
    sc = score_wallet(W, swaps_for([(1, 1.5)] * 3 + [(1, 1.4)] * 4)).to_dict()
    sc["copy"] = {**GOOD_COPY, "avg_return": -0.05}
    finalize(sc)
    assert "copy_unprofitable" in sc["flags"] and not sc["passed"] and not sc["steady"]


def test_small_bets_can_still_be_steady():
    days = []
    for i in range(12):   # 12 trades over 12 days, 10 winners, tiny bets
        days += trade(i * 9, 0.05, 0.07 if i % 6 else 0.04)
    sc = score_wallet(W, days).to_dict()
    sc["copy"] = GOOD_COPY
    finalize(sc)
    assert "small_bets" in sc["flags"] and "small_profit" in sc["flags"] and not sc["passed"]
    assert sc["steady"], sc
    assert sc["active_days"] == 12 and sc["consistency"] >= 0.8


def test_airdrop_funded():
    s = [Swap(f"t{i}", i, i, W, f"Air{i}", "transfer_in", 1000, 0) for i in range(3)]
    sc = score_wallet(W, s + swaps_for([(1, 1.5)] * 6))
    assert "airdrop_funded" in sc.flags


def test_one_hit_wonder():
    sc = score_wallet(W, swaps_for([(1, 20), (1, 1.05), (1, 1.05), (1, 0.9), (1, 1.05), (1, 0.9)]))
    assert "one_hit_wonder" in sc.flags and not sc.passed


def test_too_few_trades():
    sc = score_wallet(W, swaps_for([(1, 2), (1, 2)]))
    assert "too_few_trades" in sc.flags


def test_fast_dumper_flagged():
    sc = score_wallet(W, swaps_for([(1, 1.3)] * 6, hold=5))
    assert "bait_or_flipper" in sc.flags


def test_wash_trader_flagged():
    sc = score_wallet(W, swaps_for([(1, 1.001)] * 4 + [(1, 1.5), (1, 1.4)]))
    assert "wash" in sc.flags


def test_insider_flag():
    sc = score_wallet(W, swaps_for([(1, 1.5)] * 6), insider_hits=1)
    assert "insider" in sc.flags


def test_free_tokens_sold_is_insider():
    s = [Swap("t", 1, 1, W, "M", "transfer_in", 1000, 0), Swap("s", 2, 100, W, "M", "sell", 1000, 5)]
    sc = score_wallet(W, s + swaps_for([(1, 1.5)] * 6))
    assert "insider" in sc.flags


def test_bot_detection():
    s = [Swap(f"x{i}", i, 1_700_000_000 + i * 2, W, f"M{i}", "buy", 1, 0.1) for i in range(15)]
    assert peak_swaps_per_minute(s) == 15
    assert "bot" in score_wallet(W, s).flags


def test_sell_without_buy_in_window_ignored():
    s = [Swap("s", 1, 1, W, "Old", "sell", 1000, 50)]
    sc = score_wallet(W, s + swaps_for([(1, 1.5)] * 6))
    assert sc.closed_trades == 6 and abs(sc.pnl_sol - 3.0) < 1e-6
