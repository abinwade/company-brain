"""The HITL flywheel: capture human feedback/corrections and persist them
so they outlive the process and get re-applied to the index on every
startup. This is the prototype's stand-in for "verification specialist
corrections improve the payer-quirk table" described in the docs —
corrections here become first-class, high-trust retrievable chunks.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .store import Chunk, correction_chunk

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
FEEDBACK_LOG = VAR_DIR / "feedback.jsonl"


def record(question: str, chunk_id: str, rating: str, correction: str = "", team: str = "unknown") -> dict:
    """rating: 'up' | 'down'. correction: free text, required for a durable 'down'."""
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": time.time(),
        "question": question,
        "chunk_id": chunk_id,
        "rating": rating,
        "correction": correction,
        "team": team,
    }
    with FEEDBACK_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def load_all() -> list[dict]:
    if not FEEDBACK_LOG.exists():
        return []
    entries = []
    with FEEDBACK_LOG.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries


def correction_chunks() -> list[Chunk]:
    """Every logged correction with actual replacement text, as indexable chunks."""
    chunks = []
    for entry in load_all():
        if entry.get("rating") == "down" and entry.get("correction"):
            chunks.append(
                correction_chunk(
                    question=entry["question"],
                    correction_text=entry["correction"],
                    team=entry.get("team", "unknown"),
                    source_chunk_id=entry["chunk_id"],
                )
            )
    return chunks
