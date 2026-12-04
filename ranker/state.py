"""Files the ranker keeps between runs.

They live in ./state (or $RANKER_STATE_DIR). On GitHub Actions that folder is
saved with actions/cache, not committed, so rankings and the chat ID never
land in the repository.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


def state_dir() -> Path:
    d = Path(os.environ.get("RANKER_STATE_DIR", "state"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(name: str, default=None):
    p = state_dir() / name
    if not p.exists():
        return {} if default is None else default
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {} if default is None else default


def save(name: str, data) -> None:
    p = state_dir() / name
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(p)


def save_ranking_snapshot(data: dict, keep: int = 60) -> Path:
    """One file per run in state/rankings/, for the paper-copy stage to read."""
    folder = state_dir() / "rankings"
    folder.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y-%m-%dT%H%M%SZ", time.gmtime()) + ".json"
    path = folder / name
    path.write_text(json.dumps(data, indent=1))
    for old in sorted(folder.glob("*.json"))[:-keep]:
        old.unlink()
    return path
