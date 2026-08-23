"""Small persisted user preferences — currently just one: whether
uploading a new document automatically re-runs the similarity-based
auto-linker across the whole corpus.

This exists because of a real conflict: linker.auto_link() runs on every
upload by design (a new doc can change who's related to existing docs,
not just itself) — but if you've deliberately cleared every link to build
the graph by hand, that same "helpful" behavior silently overwrites your
manual-only state the next time you upload anything. Kept separate from
manual_links.py (which tracks *which* links are manual) because this is
a workflow preference, not linkage data.
"""

from __future__ import annotations

import json
from pathlib import Path

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
PATH = VAR_DIR / "settings.json"

DEFAULTS = {"auto_link_on_upload": True}


def load() -> dict:
    if not PATH.exists():
        return dict(DEFAULTS)
    with PATH.open(encoding="utf-8") as f:
        data = json.load(f)
    return {**DEFAULTS, **data}


def set_value(key: str, value) -> dict:
    data = load()
    data[key] = value
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with PATH.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return data
