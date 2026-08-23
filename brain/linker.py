"""Auto-linking: figure out which documents are 'about the same thing'
and write that back as `related:` in each file's frontmatter.

Reuses the exact TF-IDF vectors the retrieval index already built for
search — no separate embedding step. Each document's chunks get summed
into one document-level vector (then renormalized), and cosine similarity
between document vectors is the same math `Index.search` already does
between a query and a chunk. This is the honest reason it's cheap: the
corpus is small enough that recomputing this on every upload is fine; a
production version would do this incrementally instead of from scratch.
"""

from __future__ import annotations

import math
from pathlib import Path

from . import activity, manual_links, qa
from .store import DATA_DIR, update_related

DEFAULT_TOP_K = 3
DEFAULT_MIN_SIMILARITY = 0.04


def _doc_vectors() -> dict[str, dict[str, float]]:
    index = qa.get_index()
    sums: dict[str, dict[str, float]] = {}
    for chunk, vec in zip(index.chunks, index._vectors):  # noqa: SLF001 - same-package internals
        if chunk.kind != "doc":
            continue
        acc = sums.setdefault(chunk.doc_id, {})
        for term, weight in vec.items():
            acc[term] = acc.get(term, 0.0) + weight
    normed = {}
    for doc_id, vec in sums.items():
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        normed[doc_id] = {t: v / norm for t, v in vec.items()}
    return normed


def _doc_paths() -> dict[str, str]:
    index = qa.get_index()
    paths = {}
    for chunk in index.chunks:
        if chunk.kind == "doc" and chunk.doc_id not in paths:
            paths[chunk.doc_id] = chunk.source_path
    return paths


def _doc_titles() -> dict[str, str]:
    index = qa.get_index()
    titles = {}
    for chunk in index.chunks:
        if chunk.kind == "doc" and chunk.doc_id not in titles:
            titles[chunk.doc_id] = chunk.title
    return titles


def similarity_matrix() -> dict[str, list[tuple[str, float]]]:
    """doc_id -> [(other_doc_id, cosine_similarity), ...] sorted descending."""
    vectors = _doc_vectors()
    doc_ids = list(vectors)
    out: dict[str, list[tuple[str, float]]] = {d: [] for d in doc_ids}
    for i, a in enumerate(doc_ids):
        for b in doc_ids[i + 1:]:
            common = set(vectors[a]) & set(vectors[b])
            sim = sum(vectors[a][t] * vectors[b][t] for t in common)
            if sim <= 0:
                continue
            out[a].append((b, sim))
            out[b].append((a, sim))
    for d in out:
        out[d].sort(key=lambda pair: pair[1], reverse=True)
    return out


def auto_link(
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_MIN_SIMILARITY,
    log: bool = True,
    command: str = "relink",
) -> dict:
    """Recompute related: for every document in the corpus. Returns a report:
    {"links": {doc_id: [related_doc_id, ...]}, "changed_files": [source_path, ...]}

    `log=False` is used when this runs as a side-effect of another logged
    action (e.g. an upload) so the activity trail doesn't get a redundant
    second entry for the same user action.
    """
    sim = similarity_matrix()
    paths = _doc_paths()
    titles = _doc_titles()

    links: dict[str, list[str]] = {}
    changed_files: list[dict] = []

    for doc_id, neighbors in sim.items():
        computed = [other for other, score in neighbors if score >= min_similarity][:top_k]
        # Manual links from the graph view are never dropped by a recompute —
        # union them in even if they'd score below the similarity threshold.
        manual = [m for m in manual_links.for_doc(doc_id) if m in paths]
        top = list(dict.fromkeys(computed + manual))  # dedupe, keep first-seen order
        links[doc_id] = top
        path = DATA_DIR.parent / paths[doc_id]
        before = path.read_text(encoding="utf-8")
        if update_related(path, top):
            changed_files.append({"path": paths[doc_id], "before": before, "after": path.read_text(encoding="utf-8")})

    if changed_files:
        qa.refresh_index()

    report = {
        "links": {titles.get(d, d): [titles.get(o, o) for o in v] for d, v in links.items()},
        "changed_files": [f["path"] for f in changed_files],
        "docs_considered": len(sim),
    }

    if log:
        activity.log_entry(
            command=command,
            intent="relink",
            summary=f"Re-linked {report['docs_considered']} documents by content similarity; "
            f"updated related: on {len(changed_files)} file(s).",
            files=changed_files,
        )

    return report
