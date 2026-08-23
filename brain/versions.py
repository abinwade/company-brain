"""Dedicated version-history log — separate from the activity/command log.

`activity.jsonl` is the audit trail of every *command* (what was asked,
when, whether it succeeded). This file, `versions.jsonl`, is the audit
trail of every *file change* — one record per file per edit, holding the
actual before/after text. They're linked by `activity_id`, but they
answer different questions:

  - "what did I ask/run, and when?"        -> activity.jsonl
  - "what did this specific file look like -> versions.jsonl,
     at each point, and who/what changed      filtered by path
     it?"

Splitting them matters once you start asking questions that only make
sense per-file — like tracing every edit made to one document and
everything `related:` to it, across a mix of trades, replaces, inserts,
and reverts that also touched a dozen unrelated files. That's a filter on
this log, not a scan of the whole command history.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
LOG_PATH = VAR_DIR / "versions.jsonl"


def _read_all() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    out = []
    with LOG_PATH.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _next_id(entries: list[dict]) -> int:
    return (max((e["id"] for e in entries), default=0)) + 1


def record(activity_id: int, path: str, before: str, after: str) -> dict:
    entries = _read_all()
    v = {
        "id": _next_id(entries),
        "activity_id": activity_id,
        "path": path,
        "before": before,
        "after": after,
        "ts": time.time(),
        "ts_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
    }
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(v) + "\n")
    return v


def for_activity(activity_id: int) -> list[dict]:
    """Every file-version row written by one activity entry, in the order
    they were recorded (matches the order files were touched)."""
    return [v for v in _read_all() if v["activity_id"] == activity_id]


def history_for(path: str) -> list[dict]:
    """Every version of one file, oldest first — the actual undo/redo
    timeline for that document, independent of anything else that was
    edited around the same time."""
    return [v for v in _read_all() if v["path"] == path]


def list_versions(limit: int = 100) -> list[dict]:
    return list(reversed(_read_all()))[:limit]
