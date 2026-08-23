"""Backend for the visual document graph — tiles you can drag, and
connections you can draw by hand between them.

A node is one document; an edge is a `related:` relationship. Tile
positions are cosmetic and persisted separately in `var/layout.json` (they
have no effect on retrieval or ranking, purely so the canvas doesn't
re-shuffle itself every time you reload). Drawing an edge by hand calls
add_link(), which does two things: writes `related:` into both documents'
frontmatter immediately (so the effect is visible right away, same as any
other edit — logged, diffable, revertible), and records the pair in
manual_links.py so a future auto-relink can't silently erase it.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import activity, manual_links, qa
from .store import DATA_DIR, update_related

VAR_DIR = Path(__file__).resolve().parent.parent / "var"
LAYOUT_PATH = VAR_DIR / "layout.json"

TILE_W, TILE_H = 220, 120
GRID_COLS = 4
GRID_GAP_X, GRID_GAP_Y = 60, 60


def _doc_index() -> tuple[dict[str, dict], dict[str, str]]:
    """doc_id -> {title, team, chunks, related: set[str]}, doc_id -> source_path"""
    index = qa.get_index()
    nodes: dict[str, dict] = {}
    paths: dict[str, str] = {}
    for c in index.chunks:
        if c.kind != "doc":
            continue
        if c.doc_id not in nodes:
            nodes[c.doc_id] = {"title": c.title, "team": c.team, "chunks": 0, "related": set()}
            paths[c.doc_id] = c.source_path
        nodes[c.doc_id]["chunks"] += 1
        nodes[c.doc_id]["related"].update(c.metadata.get("related", []))
    return nodes, paths


def get_layout() -> dict[str, dict]:
    if not LAYOUT_PATH.exists():
        return {}
    with LAYOUT_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def save_position(doc_id: str, x: float, y: float) -> None:
    layout = get_layout()
    layout[doc_id] = {"x": x, "y": y}
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with LAYOUT_PATH.open("w", encoding="utf-8") as f:
        json.dump(layout, f, indent=2)


def get_graph() -> dict:
    nodes_map, paths = _doc_index()
    layout = get_layout()

    nodes = []
    for i, doc_id in enumerate(sorted(nodes_map)):
        n = nodes_map[doc_id]
        pos = layout.get(doc_id)
        if pos is None:
            pos = {
                "x": 40 + (i % GRID_COLS) * (TILE_W + GRID_GAP_X),
                "y": 40 + (i // GRID_COLS) * (TILE_H + GRID_GAP_Y),
            }
        nodes.append({
            "id": doc_id, "title": n["title"], "team": n["team"],
            "chunks": n["chunks"], "x": pos["x"], "y": pos["y"],
        })

    edge_set = set()
    edges = []
    manual_pairs = manual_links.all_pairs()
    for doc_id, n in nodes_map.items():
        for other in n["related"]:
            if other not in nodes_map:
                continue
            key = tuple(sorted([doc_id, other]))
            if key in edge_set:
                continue
            edge_set.add(key)
            edges.append({"a": key[0], "b": key[1], "manual": key in manual_pairs})

    return {"nodes": nodes, "edges": edges}


def _link_titles(doc_a: str, doc_b: str) -> tuple[dict, dict]:
    nodes_map, paths = _doc_index()
    if doc_a not in nodes_map or doc_b not in nodes_map:
        raise KeyError(f"unknown document: {doc_a if doc_a not in nodes_map else doc_b}")
    return nodes_map, paths


def clear_all_links() -> dict:
    """Wipe every related: link across the whole corpus, and empty the
    manual-links store too — a genuine blank slate, for when you want to
    build the graph by hand from nothing rather than starting from
    whatever the auto-linker last computed.
    """
    nodes_map, paths = _doc_index()
    changed = []
    for doc_id, n in nodes_map.items():
        if not n["related"]:
            continue
        abs_path = DATA_DIR.parent / paths[doc_id]
        before = abs_path.read_text(encoding="utf-8")
        update_related(abs_path, [])
        changed.append({"path": paths[doc_id], "before": before, "after": abs_path.read_text(encoding="utf-8")})

    manual_links.save(set())

    if changed:
        qa.refresh_index()
        activity.log_entry(
            command="clear all links",
            intent="clear_links",
            summary=f"Removed every related: link from {len(changed)} document(s). Manual link store cleared.",
            files=changed,
        )

    return {"ok": True, "cleared": len(changed)}


def add_link(doc_a: str, doc_b: str) -> dict:
    if doc_a == doc_b:
        raise ValueError("can't link a document to itself")
    nodes_map, paths = _link_titles(doc_a, doc_b)

    changed = []
    for x, y in ((doc_a, doc_b), (doc_b, doc_a)):
        rel = nodes_map[x]["related"]
        if y in rel:
            continue
        new_rel = list(rel) + [y]
        abs_path = DATA_DIR.parent / paths[x]
        before = abs_path.read_text(encoding="utf-8")
        update_related(abs_path, new_rel)
        changed.append({"path": paths[x], "before": before, "after": abs_path.read_text(encoding="utf-8")})

    manual_links.add(doc_a, doc_b)

    if changed:
        qa.refresh_index()
        activity.log_entry(
            command=f"link {nodes_map[doc_a]['title']} <-> {nodes_map[doc_b]['title']}",
            intent="manual_link",
            summary=f"Manually linked '{nodes_map[doc_a]['title']}' and '{nodes_map[doc_b]['title']}'.",
            files=changed,
        )

    return {"ok": True, "a": doc_a, "b": doc_b, "already_linked": not changed}


def remove_link(doc_a: str, doc_b: str) -> dict:
    nodes_map, paths = _link_titles(doc_a, doc_b)

    changed = []
    for x, y in ((doc_a, doc_b), (doc_b, doc_a)):
        rel = nodes_map[x]["related"]
        if y not in rel:
            continue
        new_rel = [r for r in rel if r != y]
        abs_path = DATA_DIR.parent / paths[x]
        before = abs_path.read_text(encoding="utf-8")
        update_related(abs_path, new_rel)
        changed.append({"path": paths[x], "before": before, "after": abs_path.read_text(encoding="utf-8")})

    manual_links.remove(doc_a, doc_b)

    if changed:
        qa.refresh_index()
        activity.log_entry(
            command=f"unlink {nodes_map[doc_a]['title']} <-> {nodes_map[doc_b]['title']}",
            intent="manual_unlink",
            summary=f"Removed the link between '{nodes_map[doc_a]['title']}' and '{nodes_map[doc_b]['title']}'.",
            files=changed,
        )

    return {"ok": True, "a": doc_a, "b": doc_b, "was_linked": bool(changed)}
