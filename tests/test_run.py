"""Whole run with fake Helius and GeckoTerminal."""
import pytest

from ranker import run as run_mod, state
from ranker.gecko import Runner
from tests.helpers import tx

MINT_A, MINT_B = "MintA", "MintB"
CREATED = 1_700_000_000


class FakeHelius:
    max_credits = 7000

    def __init__(self, history):
        self.history, self.credits_used, self.calls = history, 0, []

    def transactions_after(self, address, ts, limit=10):
        self.calls.append(address)
        self.credits_used += 10
        txs = sorted(self.history.get(address, []), key=lambda t: t["blockTime"])
        return [t for t in txs if t["blockTime"] >= ts][:limit]

    def transactions_for_address(self, address, limit, oldest_first, include_token_accounts=False):
        self.calls.append(address)
        self.credits_used += 10
        return list(self.history.get(address, []))[:limit]


def pool_history(mint, buyers):
    txs = [tx("Dev", mint, 0, 1_000_000, -0.02, slot=1000, ts=CREATED)]   # creation by the dev
    for i, w in enumerate(buyers):
        txs.append(tx(w, mint, 0, 1000, -0.5, slot=1001 if w == "Sniper" else 1010 + i * 3, ts=CREATED + 5 + i * 60, sig=f"{mint}{w}"))
    return txs


def copier_trades(wallet, n_trades):
    """Other people trading the same tokens just after `wallet`, so copies can be priced."""
    out = []
    for i in range(n_trades):
        m = f"Tok{wallet}{i}"
        out.append(tx(f"Other{i}", m, 0, 1000, -1.1, slot=5001 + i * 100, ts=CREATED + i * 3600 + 10))
        out.append(tx(f"Other{i}", m, 1000, 0, 1.5, slot=5051 + i * 100, ts=CREATED + i * 3600 + 910))
    return out


def wallet_history(wallet, n_trades, win=True):
    out = []
    for i in range(n_trades):
        m = f"Tok{wallet}{i}"
        out.append(tx(wallet, m, 0, 1000, -1.0, slot=5000 + i * 100, ts=CREATED + i * 3600))
        out.append(tx(wallet, m, 1000, 0, 1.6 if win or i % 3 == 0 else 0.6, slot=5050 + i * 100,
                      ts=CREATED + i * 3600 + 900))
    return list(reversed(out))     # newest first, like the API


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("RANKER_STATE_DIR", str(tmp_path))
    runners = [Runner(MINT_A, "AAA", "PoolA", "pumpswap", 300, 50000, 500000, CREATED),
               Runner(MINT_B, "BBB", "PoolB", "pumpswap", 200, 50000, 500000, CREATED)]
    history = {
        "PoolA": pool_history(MINT_A, ["Sniper", "Good", "Loser", "OneTrade"]),
        "PoolB": pool_history(MINT_B, ["Good", "Loser"]),
        "Good": wallet_history("Good", 8),
        "Loser": wallet_history("Loser", 8, win=False),
        "OneTrade": wallet_history("OneTrade", 1),
        "Sniper": wallet_history("Sniper", 8),
        "Pool111": copier_trades("Good", 8),
    }
    fake = FakeHelius(history)
    monkeypatch.setattr(run_mod, "Helius", lambda: fake)
    monkeypatch.setattr(run_mod, "find_runners", lambda: runners)
    return fake


def test_full_run(setup):
    latest = run_mod.run(dry_run=True)
    tops = [w["wallet"] for w in latest["top"]]
    assert tops == ["Good"]
    good = latest["top"][0]
    assert good["runner_hits"] == 2 and good["closed_trades"] == 8
    st = state.load(run_mod.STATE_FILE)
    assert st["sightings"]["Sniper"][MINT_A]["insider"] is True      # bought 1 slot after launch
    assert "Sniper" not in st["analysed"]                              # never spent credits on it
    assert "not_profitable" in st["analysed"]["Loser"]["flags"] or "low_win_rate" in st["analysed"]["Loser"]["flags"]
    assert "too_few_trades" in st["analysed"]["OneTrade"]["flags"]
    assert latest["credits_used"] == setup.credits_used
    assert good["copy"]["priced"] == 5 or good["copy"]["priced"] == 8
    assert good["copy"]["avg_return"] > 0.2


def test_second_run_reuses_work(setup):
    run_mod.run(dry_run=True)
    before = len(setup.calls)
    latest = run_mod.run(dry_run=True)
    assert len(setup.calls) == before          # tokens done, wallets fresh: no new calls
    assert [w["wallet"] for w in latest["top"]] == ["Good"]
