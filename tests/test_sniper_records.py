import subprocess
import time

import pytest

from ranker import ledger, sniper
from ranker import sniper_records as rec
from ranker.sniper import PaperSniper, Position

# Sat 2026-12-12 18:30 UTC = 12:30 PM Chicago
T0 = 1797100200.0


def pos(opened, pnl_sol, rule="trail"):
    p = Position(strategy="filtered", rule=rule, mint="M" * 44, symbol="TST", opened=opened,
                 entry_price=1e-8, tokens=1, cost_sol=0.08, pool="pump")
    p.proceeds_sol = 0.08 + pnl_sol
    p.closed = opened + 60
    p.exit_price = 1e-8
    p.exit_reason = "trailing stop"
    return p


def test_trade_row_has_chicago_day_and_hour():
    r = rec.trade_row(pos(T0, 0.01), 60.0, "1")
    assert r["day"] == "Saturday" and r["hour"] == 12 and r["date_chicago"] == "2026-12-12"
    assert float(r["pnl_usd"]) == pytest.approx(0.6)


def test_findings_and_message_rank_hours():
    rows = [rec.trade_row(pos(T0 + 3600 * h, 0.01 if h % 2 else -0.01), 60, "1")
            for h in range(4) for _ in range(rec.MIN_BUYS_FOR_RANK)]
    hours = [{"day": "Saturday", "hour": 12 + h, "date_chicago": "2026-12-12", "minutes": 60} for h in range(4)]
    md = rec.findings(rows, hours, T0 + 4 * 3600)
    assert "By day of week" in md and "| Saturday | 4.0 | 40 |" in md
    assert "Best hours so far" in md and "1 PM" in md
    msg = rec.hourly_message(T0, T0 + 1800, rows[:3], 3, 50, rows, "Helius credits: 0.")
    assert "Paper sniper" in msg and "Best hours so far: 1 PM" in msg and "Helius" in msg


def git(*a, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                   capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work.mkdir()
    git("init", "-q", "-b", "main", cwd=work)
    git("commit", "-q", "--allow-empty", "-m", "x", cwd=work)
    git("remote", "add", "origin", str(remote), cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    monkeypatch.chdir(work)
    monkeypatch.setenv("BOT_DATA_FORCE", "1")
    monkeypatch.setattr(ledger, "DIR", work / "bot_data")
    return remote


def test_ledger_records_credits_on_branch(repo):
    ledger.record_helius_credits(6500)
    ledger.record_helius_credits(100)
    u = ledger.helius_usage()
    assert u == {"last_6h": 6600, "month": 6600}
    out = subprocess.run(["git", "--git-dir", str(repo), "show", "bot-data:usage/helius.csv"],
                         capture_output=True, text=True, check=True).stdout
    assert "6500" in out


def test_reporter_saves_trades_and_findings(repo, monkeypatch):
    monkeypatch.setattr(sniper, "BUY_DELAY_S", 0.0)
    s = PaperSniper(sol_usd=60.0, start=T0)
    s.closed = [pos(T0 + 10, 0.02), pos(T0 + 20, -0.01)]
    r = sniper.HourlyReporter(s, "run1", send=False)
    r.flush(T0 + 3600)
    trades = ledger.read_csv(rec.TRADES_CSV)
    assert len(trades) == 2 and trades[0]["day"] == "Saturday"
    assert (ledger.DIR / rec.FINDINGS_MD).read_text().startswith("# Paper sniper findings")
    hours = ledger.read_csv(rec.HOURS_CSV)
    assert hours[0]["closed"] == "2" and hours[0]["hour"] == "12"
    r.flush(T0 + 7200)       # nothing new: nothing double counted
    assert len(ledger.read_csv(rec.TRADES_CSV)) == 2
