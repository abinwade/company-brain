"""Persisted set of user-drawn links from the graph view.

These have to survive `linker.auto_link()` recomputing everything from
scratch — otherwise a connection you deliberately drew by hand would get
silently erased the next time anyone clicks "Re-link all documents" (or
uploads a new file, which triggers the same recompute). This module is
the reason that doesn't happen: it's a small, independent store that both
linker.py and graph.py read/write, with no dependency on either of them,
so there's no import cycle.
"""

from __future__ import annotations

import json
from pathlib import Path

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
PATH = VAR_DIR / "manual_links.json"


def _key(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted([a, b]))


def load() -> set[tuple[str, str]]:
    if not PATH.exists():
        return set()
    with PATH.open(encoding="utf-8") as f:
        pairs = json.load(f)
    return {tuple(p) for p in pairs}


def save(pairs: set[tuple[str, str]]) -> None:
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with PATH.open("w", encoding="utf-8") as f:
        json.dump([list(p) for p in sorted(pairs)], f, indent=2)


def add(a: str, b: str) -> bool:
    """Returns True if this was a new link, False if it already existed."""
    pairs = load()
    key = _key(a, b)
    if key in pairs:
        return False
    pairs.add(key)
    save(pairs)
    return True


def remove(a: str, b: str) -> bool:
    pairs = load()
    key = _key(a, b)
    if key not in pairs:
        return False
    pairs.discard(key)
    save(pairs)
    return True


def for_doc(doc_id: str) -> set[str]:
    """Every doc manually linked to this one."""
    out = set()
    for a, b in load():
        if a == doc_id:
            out.add(b)
        elif b == doc_id:
            out.add(a)
    return out


def all_pairs() -> set[tuple[str, str]]:
    return load()
