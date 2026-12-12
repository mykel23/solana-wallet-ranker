"""Hourly records, findings and Telegram updates for the paper sniper.

Every fake trade and every hour's result is written to the `bot-data` branch
(see ledger.py) with its day of week and hour in Chicago time, and
FINDINGS.md there is rebuilt each hour so patterns are easy to read.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from . import ledger

log = logging.getLogger("sniper")
CHI = ZoneInfo("America/Chicago")
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

TRADES_CSV = "sniper/trades.csv"
HOURS_CSV = "sniper/hours.csv"
FINDINGS_MD = "sniper/FINDINGS.md"
TRADE_COLS = ["opened_utc", "closed_utc", "day", "hour", "date_chicago", "strategy", "rule", "symbol", "mint",
              "entry_price_sol", "exit_price_sol", "cost_sol", "proceeds_sol", "pnl_sol", "pnl_usd",
              "exit_reason", "sol_usd", "run_id"]
HOUR_COLS = ["hour_start_utc", "day", "hour", "date_chicago", "minutes", "launches", "buys", "closed",
             "pnl_usd", "wins", "feed_drops", "run_id"]
MIN_BUYS_FOR_RANK = 10          # an hour of day needs this many buys before we call it best/worst


def chi(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(CHI)


def hour_label(h: int) -> str:
    return f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}"


def trade_row(p, sol_usd: float, run_id: str) -> dict:
    o = chi(p.opened)
    return {"opened_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(p.opened)),
            "closed_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(p.closed or p.opened)),
            "day": DAYS[o.weekday()], "hour": o.hour, "date_chicago": o.strftime("%Y-%m-%d"),
            "strategy": p.strategy, "rule": p.rule, "symbol": p.symbol, "mint": p.mint,
            "entry_price_sol": f"{p.entry_price:.6g}", "exit_price_sol": f"{(p.exit_price or 0):.6g}",
            "cost_sol": f"{p.cost_sol:.6f}", "proceeds_sol": f"{p.proceeds_sol:.6f}",
            "pnl_sol": f"{p.pnl_sol:.6f}", "pnl_usd": f"{p.pnl_sol * sol_usd:.4f}",
            "exit_reason": p.exit_reason, "sol_usd": f"{sol_usd:.2f}", "run_id": run_id}


def group(rows: list[dict], key) -> dict:
    out: dict = {}
    for r in rows:
        g = out.setdefault(key(r), {"buys": 0, "pnl": 0.0, "wins": 0})
        pnl = float(r["pnl_usd"])
        g["buys"] += 1
        g["pnl"] += pnl
        g["wins"] += pnl > 0
    return out


def money(x: float) -> str:
    return f"{'+' if x >= 0 else '-'}${abs(x):,.2f}"


def hours_watched(hours: list[dict], key) -> dict:
    out: dict = {}
    for h in hours:
        out[key(h)] = out.get(key(h), 0.0) + float(h.get("minutes") or 0) / 60
    return out


def ranked_hours(trades: list[dict]) -> list[tuple[int, dict]]:
    by = group(trades, lambda r: int(r["hour"]))
    good = [(h, g) for h, g in by.items() if g["buys"] >= MIN_BUYS_FOR_RANK]
    return sorted(good, key=lambda hg: -hg[1]["pnl"] / hg[1]["buys"])


def findings(trades: list[dict], hours: list[dict], now: float) -> str:
    n = len(trades)
    pnl = sum(float(r["pnl_usd"]) for r in trades)
    wins = sum(float(r["pnl_usd"]) > 0 for r in trades)
    watched = sum(float(h.get("minutes") or 0) for h in hours) / 60
    lines = ["# Paper sniper findings", "",
             "Fake $5 buys of new pump.fun coins that pass the safety checks, sold with a 30% trailing stop.",
             "Buys land 1.5s and sells 2s after the signal; pump.fun fees, network fees and 1% slippage each way.",
             f"Updated {chi(now).strftime('%a %b %d, %I:%M %p')} Chicago time. Every trade is in trades.csv,"
             " every hour in hours.csv.", "",
             f"**Total:** {n} buys over {watched:.1f} hours watched, {money(pnl)}"
             + (f" ({money(pnl / n)} per buy, {100 * wins / n:.0f}% winners)" if n else ""), ""]

    def table(title, by, watched_by, order, label):
        lines.extend([f"## {title}", "", "| | Hours watched | Buys | Profit | Per buy | Winners |",
                      "|---|---|---|---|---|---|"])
        for k in order:
            g = by.get(k)
            if not g and not watched_by.get(k):
                continue
            g = g or {"buys": 0, "pnl": 0.0, "wins": 0}
            per = money(g["pnl"] / g["buys"]) if g["buys"] else "-"
            win = f"{100 * g['wins'] / g['buys']:.0f}%" if g["buys"] else "-"
            lines.append(f"| {label(k)} | {watched_by.get(k, 0):.1f} | {g['buys']} | {money(g['pnl'])} | {per} | {win} |")
        lines.append("")

    table("By day of week (Chicago)", group(trades, lambda r: r["day"]),
          hours_watched(hours, lambda h: h["day"]), DAYS, str)
    table("By hour of day (Chicago, hour the coin was bought)", group(trades, lambda r: int(r["hour"])),
          hours_watched(hours, lambda h: int(h["hour"])), range(24), hour_label)
    table("By date", group(trades, lambda r: r["date_chicago"]),
          hours_watched(hours, lambda h: h["date_chicago"]),
          sorted({r["date_chicago"] for r in trades} | {h["date_chicago"] for h in hours}), str)
    ranked = ranked_hours(trades)
    if len(ranked) >= 2:
        best = ", ".join(f"{hour_label(h)} ({money(g['pnl'] / g['buys'])}/buy)" for h, g in ranked[:3])
        worst = ", ".join(f"{hour_label(h)} ({money(g['pnl'] / g['buys'])}/buy)" for h, g in ranked[-3:][::-1])
        lines += [f"**Best hours so far** (at least {MIN_BUYS_FOR_RANK} buys): {best}",
                  f"**Worst hours so far:** {worst}", ""]
    lines.append("_Fake money only. Small samples can look like patterns by luck: trust an hour or day "
                 "only once it has many buys over several weeks._")
    return "\n".join(lines) + "\n"


def github_hours_this_month(now: float) -> float | None:
    """Total run time of this repository's workflows this month, in hours."""
    token, repo = os.environ.get("GH_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    month = time.strftime("%Y-%m-01", time.gmtime(now))
    total = 0.0
    try:
        for page in range(1, 20):
            r = requests.get(f"https://api.github.com/repos/{repo}/actions/runs",
                             params={"created": f">={month}", "per_page": 100, "page": page},
                             headers={"Authorization": f"Bearer {token}"}, timeout=20)
            runs = r.json().get("workflow_runs", [])
            for run in runs:
                start = run.get("run_started_at")
                if not start:
                    continue
                t0 = datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
                t1 = now if run.get("status") != "completed" else \
                    datetime.fromisoformat(run["updated_at"].replace("Z", "+00:00")).timestamp()
                total += max(0.0, t1 - t0)
            if len(runs) < 100:
                break
    except Exception as exc:  # noqa: BLE001
        log.warning("couldn't read GitHub run time (%s)", type(exc).__name__)
        return None
    return total / 3600


def usage_line(now: float) -> str:
    u = ledger.helius_usage(now)
    month = chi(now).strftime("%b")
    line = f"Helius credits: {u['last_6h']:,} in the last 6 hours, {u['month']:,} so far in {month} (of 1,000,000)"
    if month == "Dec":
        line += ", counted since Dec 12"
    gh = github_hours_this_month(now)
    if gh is not None:
        line += f". GitHub run time this month: {gh:,.0f} hours (free on a public repo)"
    return line + "."


def hourly_message(seg_start: float, seg_end: float, closed: list[dict], buys: int, launches: int,
                   all_trades: list[dict], usage: str) -> str:
    s, e = chi(seg_start), chi(seg_end)
    pnl = sum(float(r["pnl_usd"]) for r in closed)
    wins = sum(float(r["pnl_usd"]) > 0 for r in closed)
    today = [r for r in all_trades if r["date_chicago"] == e.strftime("%Y-%m-%d")]
    t_pnl = sum(float(r["pnl_usd"]) for r in today)
    a_pnl = sum(float(r["pnl_usd"]) for r in all_trades)
    lines = [f"🎯 <b>Paper sniper</b> · {s.strftime('%a')} {s.strftime('%I:%M').lstrip('0')}"
             f"–{e.strftime('%I:%M %p').lstrip('0')} Chicago",
             f"This hour: {buys} buys, {len(closed)} sold, {money(pnl)} ({wins} winners) · {launches} launches seen",
             f"Today: {len(today)} sold, {money(t_pnl)} · Since Dec 12: {len(all_trades)} sold, {money(a_pnl)}"]
    ranked = ranked_hours(all_trades)
    if len(ranked) >= 2:
        best = ", ".join(hour_label(h) for h, _ in ranked[:3])
        worst = ", ".join(hour_label(h) for h, _ in ranked[-2:][::-1])
        lines.append(f"Best hours so far: {best} · worst: {worst}")
    lines += [usage, "<i>Fake money. Safety checks + 30% trailing stop, $5 a buy.</i>"]
    return "\n".join(lines)
