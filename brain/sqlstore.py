"""The structured layer: a real, queryable relational mirror of the
corpus, rebuilt every time the index rebuilds.

This is the other half of the earlier design discussion — the retrieval
index (index.py) answers "what's relevant to this question" via TF-IDF
similarity; this answers the questions TF-IDF is bad at: "every document
where sensitivity = 'restricted'", "how many chunks per team", joins,
counts, exact filters. Structured questions get a structured tool, same
principle as "don't index a live database as text, give the model a
query tool" from the architecture discussion — this prototype's version
of that tool is real SQL, via stdlib sqlite3.

Built as a genuine file-backed SQLite database (var/index.db), not a
hand-rolled query parser, so it supports actual SQL — WHERE, JOIN, GROUP
BY, aggregates — rather than a toy subset.

Read-only is enforced twice: a keyword check here (fast, gives a clear
error message), and — the real enforcement — the reader connection is
opened with `PRAGMA query_only = ON`, so a write that slips past the
keyword check is still rejected by SQLite itself, not by string matching
that a slightly different query could dodge.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

from .store import Chunk

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
DB_PATH = VAR_DIR / "index.db"

_lock = threading.Lock()
_writer: sqlite3.Connection | None = None
_reader: sqlite3.Connection | None = None

SCHEMA = """
DROP VIEW IF EXISTS documents_visible;
DROP VIEW IF EXISTS chunks_visible;
DROP TABLE IF EXISTS chunks;
DROP TABLE IF EXISTS documents;

CREATE TABLE documents (
    doc_id TEXT PRIMARY KEY,
    title TEXT,
    team TEXT,
    doc_type TEXT,
    sensitivity TEXT,
    owner TEXT,
    updated TEXT,
    source_path TEXT,
    related TEXT,
    chunk_count INTEGER
);

CREATE TABLE chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT,
    title TEXT,
    heading TEXT,
    text TEXT,
    kind TEXT,
    trust REAL,
    team TEXT,
    sensitivity TEXT
);

-- Role-scoped views: anything not editor gets routed to these instead of
-- the real tables (see query()'s _restrict_to_visible), so a 'restricted'
-- row is never even in the result set for a non-editor caller, not just
-- filtered by convention.
CREATE VIEW documents_visible AS SELECT * FROM documents WHERE sensitivity IN ('public', 'internal');
CREATE VIEW chunks_visible AS SELECT * FROM chunks WHERE sensitivity IN ('public', 'internal');
"""

_VISIBLE_TABLE_RE = re.compile(r"\b(documents|chunks)\b", re.IGNORECASE)


def _restrict_to_visible(sql: str) -> str:
    """Rewrite bare 'documents'/'chunks' identifiers to the sensitivity-
    filtered views for non-editor callers. Safe here specifically because
    the schema only ever has these two table names — a user query has no
    legitimate reason to reference the literal word 'documents' or
    'chunks' as anything other than the table (no columns or aliases share
    those names), so a blind word-boundary substitution can't misfire.
    """
    return _VISIBLE_TABLE_RE.sub(lambda m: m.group(1).lower() + "_visible", sql)

FORBIDDEN_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|attach|detach|pragma|create|vacuum|reindex)\b"
    r"|\breplace\s+into\b",
    re.IGNORECASE,
)


def _ensure_connections() -> None:
    global _writer, _reader
    if _writer is not None:
        return
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    _writer = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    _reader = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    _reader.execute("PRAGMA query_only = ON")


def rebuild(chunks: list[Chunk]) -> dict:
    """Repopulate the SQL mirror from the current chunk list. Called every
    time the retrieval index rebuilds — 'indexed' means both the TF-IDF
    vectors and this table got refreshed together, not just one of them.
    """
    _ensure_connections()
    with _lock:
        _writer.executescript(SCHEMA)

        doc_rows: dict[str, dict] = {}
        chunk_rows = []
        for c in chunks:
            if c.kind == "doc":
                if c.doc_id not in doc_rows:
                    doc_rows[c.doc_id] = {
                        "doc_id": c.doc_id, "title": c.title, "team": c.team,
                        "doc_type": c.doc_type, "sensitivity": c.sensitivity,
                        "owner": c.metadata.get("owner", ""),
                        "updated": c.updated, "source_path": c.source_path,
                        "related": ", ".join(c.metadata.get("related", [])),
                        "chunk_count": 0,
                    }
                doc_rows[c.doc_id]["chunk_count"] += 1
            chunk_rows.append((
                c.id, c.doc_id, c.title, c.heading, c.text, c.kind, c.trust, c.team, c.sensitivity,
            ))

        if doc_rows:
            _writer.executemany(
                "INSERT INTO documents "
                "(doc_id, title, team, doc_type, sensitivity, owner, updated, source_path, related, chunk_count) "
                "VALUES (:doc_id, :title, :team, :doc_type, :sensitivity, :owner, :updated, :source_path, :related, :chunk_count)",
                list(doc_rows.values()),
            )
        if chunk_rows:
            _writer.executemany(
                "INSERT INTO chunks (chunk_id, doc_id, title, heading, text, kind, trust, team, sensitivity) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                chunk_rows,
            )
        _writer.commit()

    return {"documents": len(doc_rows), "chunks": len(chunk_rows)}


def _looks_like_stacked_queries(sql: str) -> bool:
    """Catches the common paste mistake of two queries in one box with no
    ';' between them (e.g. two example queries pasted together) — without
    this, SQLite's real error for that is a cryptic 'near "SELECT": syntax
    error' that gives no hint what actually went wrong.
    """
    starts = [ln for ln in sql.splitlines() if re.match(r"^\s*(select|with)\b", ln, re.IGNORECASE)]
    return len(starts) > 1


def query(sql: str, limit: int = 200, params: tuple = (), role: str = "editor") -> dict:
    """Run a read-only SELECT (or WITH ... SELECT) against the mirror.

    `params` are bound with sqlite3's normal '?' placeholders — tools built
    on top of this (tools.py) should always pass user-supplied values this
    way rather than interpolating them into the SQL string.

    `role != "editor"` (anonymous or viewer) gets transparently routed to
    documents_visible/chunks_visible instead of the real tables, so
    'restricted' rows are excluded from the actual result set — not just
    hidden by a WHERE clause a differently-shaped query could dodge.
    """
    _ensure_connections()
    stripped = sql.strip().rstrip(";")

    if ";" in stripped:
        return {"ok": False, "error": "only a single statement is allowed (no ';' inside the query)"}
    if not re.match(r"^\s*(select|with)\b", stripped, re.IGNORECASE):
        return {"ok": False, "error": "only SELECT queries are allowed"}
    if FORBIDDEN_RE.search(stripped):
        return {"ok": False, "error": "only read-only SELECT queries are allowed (no INSERT/UPDATE/DELETE/DROP/etc.)"}
    if _looks_like_stacked_queries(stripped):
        return {"ok": False, "error": "looks like more than one query is in the box — only one SELECT/WITH statement runs at a time. Run them one after another."}

    if role != "editor":
        stripped = _restrict_to_visible(stripped)

    try:
        with _lock:
            cur = _reader.execute(stripped, params)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchmany(limit + 1)
    except sqlite3.Error as e:
        return {"ok": False, "error": str(e)}

    truncated = len(rows) > limit
    rows = rows[:limit]
    return {
        "ok": True,
        "columns": cols,
        "rows": [list(r) for r in rows],
        "row_count": len(rows),
        "truncated": truncated,
    }


def schema_summary() -> str:
    return (
        "documents(doc_id, title, team, doc_type, sensitivity, owner, updated, source_path, related, chunk_count)\n"
        "chunks(chunk_id, doc_id, title, heading, text, kind, trust, team, sensitivity)"
    )
