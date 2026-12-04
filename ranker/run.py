"""One ranker run: find runners -> collect early buyers -> score wallets -> alert.

    python -m ranker.run              # normal run (GitHub Actions does this)
    python -m ranker.run --dry-run    # print results instead of sending them

Analysis only. This never trades and never touches a private key.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

from . import config, seeds, state
from .gecko import Runner, find_runners
from .helius import BudgetExceeded, Helius, HeliusError
from .copysim import COPY_VERSION, copy_check
from .scoring import finalize, prelim_rank, score_wallet
from .swaps import parse_swap, signer

log = logging.getLogger("ranker")
STATE_FILE = "ranker/ranker.json"
LATEST_FILE = "ranker/latest.json"


# ------------------------------------------------------------------ step 1
def early_buyers(helius: Helius, runner: Runner) -> tuple[list[dict], bool]:
    """First distinct buyers of a runner token, oldest first.

    Returns (buyers, reached_launch). Each buyer: wallet, slot, rank, insider.
    """
    txs = []
    for address in (runner.pool, runner.mint):
        if not address:
            continue
        txs = helius.transactions_for_address(address, config.EARLY_TXS_PER_TOKEN, oldest_first=True)
        if any(parse_swap(t, mint=runner.mint) for t in txs):
            break
    if not txs:
        return [], False
    txs.sort(key=lambda t: (t.get("slot") or 0))
    first_slot = txs[0].get("slot") or 0
    first_ts = txs[0].get("blockTime") or 0
    reached_launch = not runner.pool_created_ts or first_ts <= runner.pool_created_ts + 600
    creator = signer(txs[0])
    buyers, seen = [], set()
    for tx in txs:
        s = parse_swap(tx, mint=runner.mint)
        if s is None or s.side != "buy" or s.wallet in seen:
            continue
        seen.add(s.wallet)
        insider = s.wallet == creator or (reached_launch and s.slot - first_slot <= config.INSIDER_LAUNCH_SLOTS)
        buyers.append({"wallet": s.wallet, "slot": s.slot, "rank": len(buyers) + 1, "insider": insider})
        if len(buyers) >= config.EARLY_BUYERS_PER_TOKEN:
            break
    return buyers, reached_launch


# ------------------------------------------------------------------ helpers
def prune(st: dict, now: float) -> None:
    cutoff = now - config.STATE_KEEP_DAYS * 86400
    for w in list(st["sightings"]):
        st["sightings"][w] = {m: v for m, v in st["sightings"][w].items() if v["ts"] >= cutoff}
        if not st["sightings"][w]:
            del st["sightings"][w]
    # (records from before the copy-profit upgrade lack "steady_score": score them again)
    st["analysed"] = {w: v for w, v in st["analysed"].items() if v["ts"] >= cutoff and "steady_score" in v}
    for sc in st["analysed"].values():
        if sc.get("copy") and sc["copy"].get("v") != COPY_VERSION:
            sc["copy"] = None                  # priced the old way: check again
            finalize(sc)
    st["tokens_done"] = {m: ts for m, ts in st["tokens_done"].items() if ts >= cutoff}


def hits(st: dict, wallet: str) -> tuple[int, int]:
    seen = st["sightings"].get(wallet, {}).values()
    return sum(1 for v in seen if not v["insider"]), sum(1 for v in seen if v["insider"])


def source_of(st: dict, wallet: str) -> str:
    """Where a wallet came from: "runner" (bought a runner early) and/or a seed list."""
    parts = []
    if hits(st, wallet)[0]:
        parts.append("runner")
    seed = st.get("seeds", {}).get(wallet)
    if seed:
        parts.append(seed["source"])
    return "+".join(parts) or "runner"


def pick_candidates(st: dict, now: float, limit: int) -> list[str]:
    fresh = now - config.REANALYSE_AFTER_HOURS * 3600
    ranked = []
    for w, mints in st["sightings"].items():
        clean, insider = hits(st, w)
        if clean == 0:
            continue                       # only ever seen as an insider/sniper
        if st["analysed"].get(w, {}).get("ts", 0) >= fresh:
            continue
        last = max(v["ts"] for v in mints.values())
        best_rank = min(v["rank"] for v in mints.values())
        ranked.append((-clean, -last, best_rank, w))
    ranked.sort()
    return [w for *_, w in ranked[:limit]]


# ------------------------------------------------------------------ the run
def run(dry_run: bool = False, max_tokens: int | None = None, max_wallets: int | None = None) -> dict:
    now = time.time()
    st = state.load(STATE_FILE)
    for key in ("sightings", "analysed", "tokens_done"):
        st.setdefault(key, {})
    prune(st, now)
    warnings: list[str] = []
    helius = Helius()
    analysed_now = copied_now = 0

    runners = find_runners()
    if max_tokens is not None:
        runners = runners[:max_tokens]
    if not runners:
        warnings.append("no runner tokens met the rules this time")

    try:
        for r in runners:
            if r.mint in st["tokens_done"]:
                continue
            buyers, complete = early_buyers(helius, r)
            if not complete:
                warnings.append(f"{r.symbol}: launch not reached, early buyers may be late")
            for b in buyers:
                st["sightings"].setdefault(b["wallet"], {})[r.mint] = {
                    "ts": now, "rank": b["rank"], "insider": b["insider"], "symbol": r.symbol}
            st["tokens_done"][r.mint] = now
            log.info("%s: %d early buyers (%d flagged insider)", r.symbol, len(buyers),
                     sum(b["insider"] for b in buyers))

        limit = config.MAX_WALLETS_ANALYSED_PER_RUN if max_wallets is None else max_wallets
        seeds_added = seeds.refresh(st, now, warnings)
        if seeds_added:
            log.info("seed lists: %d new wallets suggested", seeds_added)
        seeded = seeds.pick(st, now, min(config.SEED_WALLETS_PER_RUN, limit))
        # seeded wallets first (at most SEED_WALLETS_PER_RUN), then early buyers of runners
        candidates = seeded + [w for w in pick_candidates(st, now, limit) if w not in seeded][:limit - len(seeded)]
        copy_reserve = config.COPY_WALLETS_PER_RUN * 2 * config.COPY_TRADES_CHECKED * 10
        for w in candidates:
            if helius.credits_used > helius.max_credits - copy_reserve:
                warnings.append("wallet scoring paused to leave credits for copy checks")
                break
            txs = helius.transactions_for_address(w, config.WALLET_TXS_TO_ANALYSE, oldest_first=False,
                                                  include_token_accounts=True)
            swaps = [s for s in (parse_swap(t, wallet=w) for t in txs) if s]
            clean, insider = hits(st, w)
            sc = score_wallet(w, swaps, runner_hits=clean, insider_hits=insider).to_dict()
            sc["trades"] = sc["trades"][-30:]
            sc["ts"] = now
            sc["source"] = source_of(st, w)
            st["analysed"][w] = sc
            analysed_now += 1

        # Copy check for the most promising wallets that haven't had one.
        queue = [sc for sc in st["analysed"].values()
                 if sc.get("copy") is None and "copy_pending" in sc["flags"]]
        queue.sort(key=prelim_rank, reverse=True)
        for sc in queue[:config.COPY_WALLETS_PER_RUN]:
            sc["copy"] = copy_check(helius, sc)
            finalize(sc)
            copied_now += 1
    except BudgetExceeded as exc:
        warnings.append(f"stopped early: {exc}")
    except HeliusError as exc:
        warnings.append(f"Helius problem: {exc}")
        log.error("Helius: %s", exc)

    # refresh runner hits (a wallet may have been seen on new runners since its score)
    passing, steady = [], []
    for w, sc in st["analysed"].items():
        clean, insider = hits(st, w)
        sc["runner_hits"], sc["insider_hits"] = clean, insider
        if insider and "insider" not in sc["flags"]:
            sc["flags"].append("insider")
        finalize(sc)
        if sc["passed"]:
            passing.append(sc)
        if sc["steady"]:
            steady.append(sc)
    passing.sort(key=lambda s: (s["score"], s["pnl_sol"]), reverse=True)
    steady.sort(key=lambda s: (s["steady_score"], s["closed_trades"]), reverse=True)
    pending = sum(1 for sc in st["analysed"].values() if "copy_pending" in sc["flags"])

    latest = {
        "finished_ts": int(time.time()),
        "runners": [r.to_dict() for r in runners],
        "wallets_analysed": analysed_now,
        "wallets_tracked": len(st["sightings"]),
        "seed_wallets": len(st.get("seeds", {})),
        "passing": len(passing),
        "steady_count": len(steady),
        "copy_checked": copied_now,
        "copy_pending": pending,
        "credits_used": helius.credits_used,
        "credit_budget": config.MAX_CREDITS_PER_RUN,
        "warnings": warnings,
        "top": [slim(s) for s in passing[:config.TOP_WALLETS_IN_ALERT]],
        "steady": [slim(s) for s in steady[:config.TOP_WALLETS_IN_ALERT]],
    }
    state.save(STATE_FILE, st)
    state.save(LATEST_FILE, latest)
    # Full list for the paper-copy stage (stage 2) to read.
    state.save_ranking_snapshot({**latest, "top": passing, "steady": steady})

    summary(latest)
    if dry_run:
        print(json.dumps(latest, indent=1)[:20000])
    else:
        from .notify import deliver
        how = deliver("ranking", latest)
        log.info("alert sent (%s)", how)
    return latest


def slim(sc: dict) -> dict:
    """What Telegram needs for one wallet (keeps the message to the bot small)."""
    keep = ("mint", "sol_spent", "pnl_sol", "closed_ts", "copy_return")
    return {**{k: v for k, v in sc.items() if k != "trades"},
            "trades": [{k: t.get(k) for k in keep} for t in sc["trades"][-5:]]}


def summary(latest: dict) -> None:
    """Counts only (no wallet addresses) for the GitHub run page."""
    text = (f"### Wallet ranker run\n"
            f"- Runner tokens: {len(latest['runners'])}\n"
            f"- Wallets suggested by top-trader lists: {latest.get('seed_wallets', 0)}\n"
            f"- Wallets scored this run: {latest['wallets_analysed']}\n"
            f"- Copy checks done this run: {latest['copy_checked']} ({latest['copy_pending']} waiting)\n"
            f"- Top wallets: {latest['passing']} · Steady traders: {latest['steady_count']}\n"
            f"- Helius credits used: {latest['credits_used']} of {latest['credit_budget']}\n")
    for name, key in (("top", "top"), ("steady", "steady")):
        for i, w in enumerate(latest[key][:5], 1):   # stats only, no addresses
            c = w.get("copy") or {}
            text += (f"- {name} #{i}: score {w['score'] if key == 'top' else w['steady_score']}, "
                     f"{w['closed_trades']} trades, {w['win_rate'] * 100:.0f}% wins, {w['pnl_sol']:+.2f} SOL, "
                     f"copy avg {c.get('avg_return', 0) * 100:+.0f}% ({c.get('priced', 0)} priced, "
                     f"own {c.get('own_avg_return', 0) * 100:+.0f}%), days {w['active_days']}, "
                     f"consistency {w['consistency']:.2f}, avg bet {w['avg_size_sol']:.2f}\n")
    if latest["warnings"]:
        text += "- Notes: " + "; ".join(latest["warnings"]) + "\n"
    log.info(text.replace("### ", "").replace("\n- ", " | "))
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true", help="print results, don't send to Telegram")
    p.add_argument("--max-tokens", type=int)
    p.add_argument("--max-wallets", type=int)
    a = p.parse_args(argv)
    run(dry_run=a.dry_run, max_tokens=a.max_tokens, max_wallets=a.max_wallets)
    return 0


if __name__ == "__main__":
    sys.exit(main())
