"""The 'build on top' SDK.

This is the whole pitch of a Company Brain: it shouldn't just answer chat
questions, it should be a substrate anyone can write a five-line tool
against. `@tool` registers a plain Python function; the registry is what
the CLI, the HTTP API, and (in production) a Slack bot would all share.

Two things make a tool "automatically wired" the moment it's registered,
with zero extra code anywhere else:

  1. The registry introspects the function's parameter names
     (`inspect.signature`) so `list_tools()` can tell any caller — the
     web UI, a Slack bot, another agent — exactly what arguments a tool
     needs, without that caller having any prior knowledge of it.
  2. Every generic tool below is built on two primitives that exist for
     ANY document set, regardless of what a company actually uploads:
     `ask()` (semantic search over chunk text) and `sqlstore.query()`
     (structured lookups over frontmatter fields: team, doc_type,
     sensitivity, owner, updated, related). Neither one knows or cares
     what's IN a document — a tool that filters by `sensitivity` works
     identically whether the corpus is cricket strategy notes or legal
     contracts, because `sensitivity` is a schema field, not content.

Tool invocation is gated behind editor auth in server.py (`/api/tools`
and `/api/tools/<name>` both call `_require_editor()`) — same rule as
uploads and edits: it's a capability for people with the right
credentials, not something open to every anonymous visitor.
"""

from __future__ import annotations

import inspect
from typing import Callable

from . import linker, sqlstore, versions
from .feedback import load_all as load_feedback
from .qa import ask, get_index

_REGISTRY: dict[str, dict] = {}


def _annotation_name(annotation) -> str:
    """`from __future__ import annotations` (this module included) makes
    every annotation a bare string ('int', 'float', ...) at runtime rather
    than the actual type object, so this has to handle both forms."""
    if annotation is inspect.Parameter.empty:
        return "str"
    if isinstance(annotation, str):
        return annotation
    return getattr(annotation, "__name__", str(annotation))


def tool(name: str, description: str):
    def decorator(fn: Callable):
        params = []
        for pname, p in inspect.signature(fn).parameters.items():
            params.append({
                "name": pname,
                "type": _annotation_name(p.annotation),
                "default": None if p.default is inspect.Parameter.empty else p.default,
            })
        _REGISTRY[name] = {"fn": fn, "description": description, "params": params}
        return fn
    return decorator


def list_tools() -> list[dict]:
    """Each param carries {name, type, default} — read off the function's
    own signature and type hints, so the UI can show a sane placeholder
    (e.g. 'days (int, default 90)') without a tool author writing any
    extra metadata by hand."""
    return [
        {"name": name, "description": spec["description"], "params": spec["params"]}
        for name, spec in _REGISTRY.items()
    ]


def invoke_tool(name: str, **kwargs) -> dict:
    if name not in _REGISTRY:
        raise KeyError(f"no such tool: {name}. known tools: {list(_REGISTRY)}")
    return _REGISTRY[name]["fn"](**kwargs)


# --- three tools written against actual document content, kept as the
# original "5 lines, shaped question" example (still doc-set-specific —
# they only make sense while the corpus is IPL docs) ---

@tool("squad_lookup", "Get the current squad, captain, and strategy notes for a team (e.g. 'Mumbai Indians').")
def squad_lookup(team: str) -> dict:
    result = ask(f"Who is the captain and current squad of {team}, and what does their strategy note say?", team=None, k=6)
    result["tool"] = "squad_lookup"
    return result


@tool("workload_lookup", "Check who's under player workload/injury monitoring for a team, and the HITL sign-off process.")
def workload_lookup(team: str) -> dict:
    result = ask(f"Which player is under workload monitoring at {team}, and who has to sign off before a rest decision?", team=None, k=5)
    result["tool"] = "workload_lookup"
    return result


@tool("purse_lookup", "Get remaining auction purse and compliance notes for a team.")
def purse_lookup(team: str) -> dict:
    result = ask(f"How much purse does {team} have remaining, and what are their compliance obligations?", team=None, k=5)
    result["tool"] = "purse_lookup"
    return result


# --- generic tools: built on schema fields every document has (team,
# doc_type, sensitivity, owner, updated, related), not on what any
# particular document says. Upload a different company's docs tomorrow
# and every one of these keeps working, unchanged. ---

@tool("stale_docs", "List documents that haven't been updated in N days — a freshness/governance check.")
def stale_docs(days: int = 90) -> dict:
    result = sqlstore.query(
        "SELECT title, team, doc_type, updated FROM documents "
        "WHERE updated < date('now', ?) OR updated = '' ORDER BY updated ASC",
        params=(f"-{int(days)} days",),
    )
    result["tool"] = "stale_docs"
    return result


@tool("sensitivity_audit", "List every document at a given sensitivity level (e.g. 'restricted', 'internal', 'public').")
def sensitivity_audit(level: str = "restricted") -> dict:
    result = sqlstore.query(
        "SELECT title, team, doc_type, owner, updated FROM documents WHERE sensitivity = ? ORDER BY team",
        params=(level,),
    )
    result["tool"] = "sensitivity_audit"
    return result


@tool("team_digest", "Every document tagged to a given team/department, grouped by type.")
def team_digest(team: str) -> dict:
    result = sqlstore.query(
        "SELECT title, doc_type, sensitivity, owner, updated, chunk_count FROM documents "
        "WHERE team = ? ORDER BY doc_type, title",
        params=(team,),
    )
    result["tool"] = "team_digest"
    return result


@tool("doc_health", "One-glance health check for a document: freshness, size, sensitivity, owner, and whether it has human corrections on record.")
def doc_health(doc_id: str) -> dict:
    result = sqlstore.query(
        "SELECT doc_id, title, team, doc_type, sensitivity, owner, updated, chunk_count, related "
        "FROM documents WHERE doc_id = ?",
        params=(doc_id,),
    )
    result["corrections_on_record"] = sum(
        1 for e in load_feedback()
        if e.get("rating") == "down" and e.get("chunk_id", "").startswith(f"{doc_id}::")
    )
    result["tool"] = "doc_health"
    return result


@tool("owner_lookup", "Find who owns a document and which team it belongs to.")
def owner_lookup(doc_id: str) -> dict:
    result = sqlstore.query("SELECT title, owner, team FROM documents WHERE doc_id = ?", params=(doc_id,))
    result["tool"] = "owner_lookup"
    return result


@tool("related_docs", "Show what a document is linked to (auto-linked by similarity, or drawn manually in the graph view) and how similar each link is.")
def related_docs(doc_id: str) -> dict:
    result = sqlstore.query("SELECT title, related FROM documents WHERE doc_id = ?", params=(doc_id,))
    neighbors = dict(linker.similarity_matrix().get(doc_id, []))
    linked_ids = [r.strip() for r in (result["rows"][0][1] if result["rows"] else "").split(",") if r.strip()]
    result["related"] = [{"doc_id": rid, "similarity": round(neighbors.get(rid, 0.0), 3)} for rid in linked_ids]
    result["tool"] = "related_docs"
    return result


@tool("duplicate_finder", "Flag pairs of documents that are unusually similar in content — possible duplicates or redundant docs worth merging.")
def duplicate_finder(threshold: float = 0.5) -> dict:
    sim = linker.similarity_matrix()
    seen: set[tuple[str, str]] = set()
    pairs = []
    for doc_id, neighbors in sim.items():
        for other, score in neighbors:
            key = tuple(sorted((doc_id, other)))
            if key in seen or score < float(threshold):
                continue
            seen.add(key)
            pairs.append({"doc_a": key[0], "doc_b": key[1], "similarity": round(score, 3)})
    pairs.sort(key=lambda p: p["similarity"], reverse=True)
    return {"tool": "duplicate_finder", "threshold": float(threshold), "pairs": pairs}


@tool("compare", "Pull the full text of two documents side by side — useful for manually spotting inconsistencies between related docs.")
def compare(doc_a: str, doc_b: str) -> dict:
    index = get_index()
    def doc_text(doc_id: str) -> str:
        chunks = [c for c in index.chunks if c.kind == "doc" and c.doc_id == doc_id]
        return "\n\n".join(f"## {c.heading or 'intro'}\n{c.text}" for c in chunks)
    return {
        "tool": "compare",
        "doc_a": doc_a, "doc_a_text": doc_text(doc_a),
        "doc_b": doc_b, "doc_b_text": doc_text(doc_b),
    }


@tool("who_changed", "Show the edit history for one document — every version, when, and via which activity entry.")
def who_changed(doc_id: str) -> dict:
    path_result = sqlstore.query("SELECT source_path FROM documents WHERE doc_id = ?", params=(doc_id,))
    if not path_result["rows"]:
        return {"tool": "who_changed", "doc_id": doc_id, "history": [], "error": "no such document"}
    path = path_result["rows"][0][0]
    return {"tool": "who_changed", "doc_id": doc_id, "path": path, "history": versions.history_for(path)}


@tool("corrections_digest", "Recent human-verified corrections logged through feedback — a running record of what people have fixed.")
def corrections_digest(limit: int = 10) -> dict:
    entries = [e for e in load_feedback() if e.get("rating") == "down" and e.get("correction")]
    entries.sort(key=lambda e: e.get("ts", 0), reverse=True)
    return {"tool": "corrections_digest", "corrections": entries[: int(limit)]}


@tool("explain", "Ask any question across the whole knowledge base — the same engine behind the chat box, callable as a tool.")
def explain(topic: str) -> dict:
    result = ask(topic, team=None, k=5)
    result["tool"] = "explain"
    return result


# --- written live to demonstrate "anyone can build a tool in a few minutes" ---
# Uncomment and this is registered exactly like every tool above, no other
# wiring needed — the CLI, the HTTP API, and the UI all pick it up from
# the shared registry automatically, params and all.
#
# @tool("sponsor_lookup", "Get title/jersey sponsor and fan membership program for a team.")
# def sponsor_lookup(team: str) -> dict:
#     result = ask(f"Who sponsors {team} and what is their fan membership program?", team=None, k=5)
#     result["tool"] = "sponsor_lookup"
#     return result
