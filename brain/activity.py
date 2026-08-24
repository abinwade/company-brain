"""The command audit trail: every command (ask or edit) gets one entry,
timestamped, in `var/activity.jsonl`. This log is deliberately lean — it
records *what happened* (command text, intent, a one-line summary, which
file paths were touched) but not the actual before/after file content.
That content lives in `versions.py` / `var/versions.jsonl` instead, a
separate log purpose-built for "what did this file look like at each
point" questions rather than "what did I run and when" ones. See
versions.py for why that split matters.

This module still gives you the full workflow — the split is internal:
  - a command audit log ("what was asked, and when")   -> list_entries
  - revert ("undo entry #12")                            -> revert_entry
  - revert everything at once                            -> revert_all
  - diff ("what changed in entry #12")                   -> diff_entry
(all of the last three delegate the actual before/after lookup to versions.py)

Revert doesn't rewrite history — it appends a *new* entry (intent="revert")
that restores the old content. The log stays append-only and honest: you
can always see that a revert happened and when, not just that the file
quietly changed back.
"""

from __future__ import annotations

import contextvars
import difflib
import json
import time
from pathlib import Path

from . import versions

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
LOG_PATH = VAR_DIR / "activity.jsonl"

# Set once per request (server.py, right before router.route()) so
# log_entry() can stamp who ran a command without every router.py
# function threading a username parameter through. ThreadingHTTPServer
# gives each request its own fresh thread, and contextvars snapshot per
# thread at spawn, so this never leaks between concurrent requests.
_CURRENT_USERNAME: contextvars.ContextVar[str] = contextvars.ContextVar("current_username", default="")


def set_current_username(username: str) -> None:
    _CURRENT_USERNAME.set(username or "")


def get_current_username() -> str:
    return _CURRENT_USERNAME.get()


def _read_all() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    entries = []
    with LOG_PATH.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries


def _write_all(entries: list[dict]) -> None:
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def _append(entry: dict) -> None:
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _next_id(entries: list[dict]) -> int:
    return (max((e["id"] for e in entries), default=0)) + 1


def log_entry(
    command: str,
    intent: str,
    summary: str,
    citations: list[dict] | None = None,
    files: list[dict] | None = None,
    revert_of: int | None = None,
) -> dict:
    """files: list of {"path": str, "before": str, "after": str} for edit-type
    entries. The heavy before/after content is written to versions.jsonl,
    keyed by this entry's id — only the bare list of paths is persisted
    here. The returned dict still carries the full `files` (with content)
    though, so the immediate caller — router.py, server.py rendering the
    result right after the command ran — doesn't need a second lookup.
    """
    entries = _read_all()
    entry_id = _next_id(entries)
    files = files or []

    for f in files:
        versions.record(entry_id, f["path"], f["before"], f["after"])

    entry = {
        "id": entry_id,
        "ts": time.time(),
        "ts_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "command": command,
        "intent": intent,
        "summary": summary,
        "citations": citations or [],
        "paths": [f["path"] for f in files],
        "reverted": False,
        "revert_of": revert_of,
        "username": get_current_username(),
    }
    _append(entry)

    return {**entry, "files": files}


def list_entries(limit: int = 50) -> list[dict]:
    entries = _read_all()
    return list(reversed(entries))[:limit]


def get_entry(entry_id: int) -> dict | None:
    for e in _read_all():
        if e["id"] == entry_id:
            return e
    return None


def diff_entry(entry_id: int) -> dict[str, str]:
    """Unified diff per file for an edit-type entry: {path: diff_text}."""
    vlist = versions.for_activity(entry_id)
    if not vlist:
        return {}
    out = {}
    for v in vlist:
        before_lines = v["before"].splitlines(keepends=True)
        after_lines = v["after"].splitlines(keepends=True)
        diff = difflib.unified_diff(
            before_lines, after_lines,
            fromfile=v["path"] + " (before)",
            tofile=v["path"] + " (after)",
        )
        out[v["path"]] = "".join(diff) or "(no textual difference)"
    return out


def revert_entry(entry_id: int) -> dict:
    """Restore every file touched by `entry_id` back to its `before` state,
    and log that restoration as a brand-new entry.
    """
    entry = get_entry(entry_id)
    if entry is None:
        raise KeyError(f"no activity entry #{entry_id}")
    vlist = versions.for_activity(entry_id)
    if not vlist:
        raise ValueError(f"entry #{entry_id} is a '{entry['intent']}' — nothing to revert")

    from .store import DATA_DIR

    revert_files = []
    for v in vlist:
        abs_path = DATA_DIR.parent / v["path"]
        current = abs_path.read_text(encoding="utf-8") if abs_path.exists() else ""
        abs_path.write_text(v["before"], encoding="utf-8")
        revert_files.append({"path": v["path"], "before": current, "after": v["before"]})

    entries = _read_all()
    for e in entries:
        if e["id"] == entry_id:
            e["reverted"] = True
    _write_all(entries)

    from . import qa
    qa.refresh_index()

    return log_entry(
        command=f"revert #{entry_id} ({entry['command']!r})",
        intent="revert",
        summary=f"Reverted entry #{entry_id} — restored {len(revert_files)} file(s) to their prior state.",
        files=revert_files,
        revert_of=entry_id,
    )


EDIT_INTENTS = {
    "trade", "replace", "insert", "instruction",
    "line_edit", "line_move", "manual_link", "manual_unlink", "clear_links",
}


def most_recent_undoable(username: str = "") -> dict | None:
    """The newest not-yet-reverted edit-type entry, optionally scoped to
    one username — this is what a bare 'undo' reverts, so it only ever
    touches your own last change rather than reaching further back into
    history the way picking an arbitrary #N or 'revert all' can.
    """
    for e in reversed(_read_all()):  # newest first
        if e["intent"] not in EDIT_INTENTS or e["reverted"]:
            continue
        if username and e.get("username", "") != username:
            continue
        return e
    return None


def revert_all(command: str = "revert all") -> dict:
    """Undo every not-yet-reverted edit in the log, in one shot.

    For each file touched by more than one edit, this restores it to the
    *earliest* recorded 'before' — i.e. its content before any edit this
    session touched it — not just the most recent one. That's the correct
    behavior for "put everything back the way it was," as opposed to
    calling revert_entry() once per entry (which would also work, just
    less efficiently and with more log noise for one user action).

    Deliberately does not touch upload/relink entries — undoing an upload
    is a different, more drastic operation (it'd mean emptying a file
    someone deliberately added) than undoing an edit, and "revert all the
    edits" reads as being about edits specifically.
    """
    entries = _read_all()
    earliest_before: dict[str, str] = {}
    touched_ids: list[int] = []

    for e in entries:  # oldest first, since the log is append-only
        if e["intent"] not in EDIT_INTENTS or e["reverted"]:
            continue
        vlist = versions.for_activity(e["id"])
        if not vlist:
            continue
        touched_ids.append(e["id"])
        for v in vlist:
            if v["path"] not in earliest_before:
                earliest_before[v["path"]] = v["before"]

    if not earliest_before:
        raise ValueError("no un-reverted edits to revert")

    from .store import DATA_DIR

    restored = []
    for path, original in earliest_before.items():
        abs_path = DATA_DIR.parent / path
        current = abs_path.read_text(encoding="utf-8") if abs_path.exists() else ""
        abs_path.write_text(original, encoding="utf-8")
        restored.append({"path": path, "before": current, "after": original})

    for e in entries:
        if e["id"] in touched_ids:
            e["reverted"] = True
    _write_all(entries)

    from . import qa
    qa.refresh_index()

    return log_entry(
        command=command,
        intent="revert_all",
        summary=f"Reverted {len(touched_ids)} edit(s) across {len(restored)} file(s) back to their original content.",
        files=restored,
    )
