from ranker import backtest, config
from ranker.swaps import Swap

W = "Wal"
T0 = 1_700_000_000
WEEK = backtest.WEEK


def roundtrip(i, t, spent, got, hold=900, wallet=W):
    m = f"M{i}"
    return [Swap(f"b{i}", t, t, wallet, m, "buy", 1000, spent, "V" + m),
            Swap(f"s{i}", t + hold, t + hold, wallet, m, "sell", 1000, got, "V" + m)]


def history(start, n, spent=1, got=1.5, gap=86400 // 2, wallet=W):
    out = []
    for i in range(n):
        out += roundtrip(f"{start}-{i}", start + i * gap, spent, got, wallet=wallet)
    return out


def test_picks_use_only_the_past():
    week = T0 + 30 * 86400
    good_before = history(week - 5 * 86400 + 60, 10)                  # great just before the week
    good_only_after = history(week + 3600, 12, wallet="Later")         # great only during the week
    picks = backtest.pick_wallets({W: good_before, "Later": good_only_after}, week)
    assert picks == [W]


def test_week_trades_include_unsold_coins():
    week = T0
    sw = roundtrip("a", week + 100, 1, 2) + [Swap("b2", week + 200, week + 200, W, "Dead", "buy", 1000, 1, "VDead")]
    trades = backtest.week_trades(sw, week, now=week + 30 * 86400)
    held = [t for t in trades if t["held"]]
    assert len(trades) == 2 and len(held) == 1 and held[0]["mint"] == "Dead"


def test_simulate_fees_and_cash():
    sol_usd = 100.0
    fee = 2 * config.COPY_FIXED_FEE_SOL * sol_usd
    trades = [{"week": T0, "opened_ts": T0 + 10, "exit_ts": T0 + 100, "entry": 1.0, "exit": 2.0},
              {"week": T0, "opened_ts": T0 + 20, "exit_ts": T0 + 200, "entry": 1.0, "exit": 0.0}]
    r = backtest.simulate(trades, 50, sol_usd, [T0])
    assert r["bet_usd"] == 5 and r["trades_taken"] == 2
    c = config.COPY_SLIPPAGE + config.COPY_DEX_FEE + 5 / 20000
    win = 5 * (2 * (1 - c) / (1 + c)) - fee
    assert abs(r["end_usd"] - (50 - 10 + win)) < 0.02
    assert abs(r["fees_usd"] - 2 * fee) < 0.01
    assert r["worst_week_usd"] == r["weekly"][0]


def test_no_cash_no_trade():
    trades = [{"week": T0, "opened_ts": T0 + i, "exit_ts": T0 + 10_000, "entry": 1.0, "exit": 1.0} for i in range(20)]
    r = backtest.simulate(trades, 50, 100.0, [T0])
    assert r["trades_taken"] == 10        # $5 bets, $50: the 11th has no cash until exits come back
