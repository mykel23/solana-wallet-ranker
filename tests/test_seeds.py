"""Seed lists: Solana Tracker / GMGN wallets added to the candidates."""
from ranker import config, run as run_mod, seeds
from tests.test_run import setup, wallet_history  # noqa: F401  (fixture)

NOW = 1_800_000_000


class Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        if "solanatracker" in url:
            if params["sort"] == "realized":
                return Resp({"traders": [
                    {"wallet": "Whale", "counts": {"trades": 300}, "period": {"tradingDays": 20}},
                    {"wallet": "BotW", "counts": {"trades": 40000}, "period": {"tradingDays": 30}}]})
            return Resp({"traders": [{"wallet": "Calm", "counts": {"trades": 60}, "period": {"tradingDays": 25}}]})
        if url.endswith("/smartmoney"):
            return Resp({"code": 0, "data": {"list": [{"maker": "Smart1"}, {"maker": "Whale"}]}})
        return Resp({"code": 1, "error": "PLAN_UPGRADE_REQUIRED"})


def test_no_keys_means_no_calls(monkeypatch):
    monkeypatch.delenv("SOLANATRACKER_API_KEY", raising=False)
    monkeypatch.delenv("GMGN_API_KEY", raising=False)
    st, s, warns = {}, FakeSession(), []
    assert seeds.refresh(st, NOW, warns, session=s) == 0
    assert s.calls == [] and "seeds_fetched_ts" not in st


def test_refresh_filters_bots_and_survives_a_failing_list(monkeypatch):
    monkeypatch.setenv("SOLANATRACKER_API_KEY", "st-secret")
    monkeypatch.setenv("GMGN_API_KEY", "gm-secret")
    st, s, warns = {}, FakeSession(), []
    added = seeds.refresh(st, NOW, warns, session=s)
    assert set(st["seeds"]) == {"Whale", "Calm", "Smart1"}      # BotW dropped, KOL list failed
    assert added == 3
    assert not any("secret" in w for w in warns)
    st_call = s.calls[0]
    assert st_call[2]["x-api-key"] == "st-secret" and st_call[1]["minTrades"] == config.SEED_MIN_TRADES
    # fetched once a day only
    n = len(s.calls)
    seeds.refresh(st, NOW + 3600, warns, session=s)
    assert len(s.calls) == n


def test_errors_never_show_the_key(monkeypatch):
    monkeypatch.delenv("GMGN_API_KEY", raising=False)
    monkeypatch.setenv("SOLANATRACKER_API_KEY", "st-secret")

    class Boom(FakeSession):
        def get(self, *a, **k):
            raise RuntimeError("bad url ?key=st-secret")
    st, warns = {}, []
    seeds.refresh(st, NOW, warns, session=Boom())
    assert warns and "st-secret" not in warns[0] and "Solana Tracker" in warns[0]


def test_pick_takes_turns_between_lists():
    st = {"analysed": {"A2": {"ts": NOW}}, "seeds": {
        "A1": {"ts": NOW, "source": "solanatracker", "list": "top profit"},
        "A2": {"ts": NOW, "source": "solanatracker", "list": "top profit"},
        "A3": {"ts": NOW, "source": "solanatracker", "list": "top profit"},
        "S1": {"ts": NOW, "source": "solanatracker", "list": "steady"}}}
    got = seeds.pick(st, NOW, 2)
    assert sorted(got) == ["A1", "S1"]                      # A2 scored recently, one from each list


def test_seeded_wallet_is_scored_in_a_run(setup, monkeypatch):  # noqa: F811
    setup.history["Seedy"] = wallet_history("Seedy", 8)
    monkeypatch.setenv("SOLANATRACKER_API_KEY", "k")

    def fake_refresh(st, now, warnings, session=None):
        st.setdefault("seeds", {})["Seedy"] = {"ts": now, "source": "solanatracker", "list": "steady"}
        return 1
    monkeypatch.setattr(seeds, "refresh", fake_refresh)
    run_mod.run(dry_run=True)
    from ranker import state
    analysed = state.load(run_mod.STATE_FILE)["analysed"]
    assert analysed["Seedy"]["source"] == "solanatracker"
    assert analysed["Good"]["source"] == "runner"
