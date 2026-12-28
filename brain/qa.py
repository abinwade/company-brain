"""Ask the Brain a question.

Retrieval always runs (TF-IDF over docs + human corrections). Answer
synthesis has two modes:

  - extractive (default, zero dependencies, zero API cost): stitch the
    top retrieved sections together with citations. Always correct in
    the sense that it never says anything not present in a source doc.
  - generative (only if ANTHROPIC_API_KEY is set): ask Claude to write a
    synthesized answer grounded in the retrieved chunks, with inline
    citations. Falls back to extractive on any error (missing key,
    network, rate limit) so the prototype never hard-fails.

This split is a deliberate prototype-vs-production tradeoff: extractive
mode is what makes the demo runnable anywhere with no setup; generative
mode is the shape production would actually take.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .feedback import correction_chunks
from .index import Index, tokenize
from .store import load_corpus

_index: Index | None = None

# Below this cosine-similarity score, a "match" is closer to noise than a
# real answer (weak/unrelated matches we've seen score well under 0.1,
# genuine ones 0.15+) — extractive mode has no LLM to notice the excerpt
# doesn't actually answer the question, so this is the only thing standing
# between "confidently wrong" and "honestly says it doesn't know."
MIN_CONFIDENT_SCORE = 0.08

# The best match must also mention at least this share of what was asked,
# weighted by how rare each word is (see Index.coverage).
MIN_COVERAGE = 0.5


def _rebuild(chunks: list) -> tuple[Index, dict]:
    """The one place 'indexing' actually happens: build the TF-IDF vectors
    AND sync the structured SQL mirror from the same chunk list, so the
    two are never out of sync with each other.
    """
    global _index
    _index = Index(chunks)
    from . import sqlstore
    sql_stats = sqlstore.rebuild(chunks)
    return _index, sql_stats


def get_index(refresh: bool = False) -> Index:
    global _index
    if _index is None or refresh:
        chunks = load_corpus() + correction_chunks()
        _index, _ = _rebuild(chunks)
    return _index


def refresh_index() -> Index:
    return get_index(refresh=True)


def reindex_with_trace() -> list[str]:
    """Same as refresh_index(), but narrates each step — this is what
    upload goes through, so 'a new document is indexed before it's
    searchable' is something you can actually watch happen, not just a
    claim.
    """
    trace = ["Parsing frontmatter and splitting into chunks…"]
    chunks = load_corpus() + correction_chunks()
    doc_count = len({c.doc_id for c in chunks if c.kind == "doc"})
    trace.append(f"Parsed {len(chunks)} chunk(s) across {doc_count} document(s).")

    index, sql_stats = _rebuild(chunks)
    trace.append(f"Built TF-IDF vectors ({len(index._idf)} unique term(s)) — semantic search is live.")
    trace.append(
        f"Synced structured SQL mirror ({sql_stats['documents']} document row(s), "
        f"{sql_stats['chunks']} chunk row(s)) — SQL queries are live."
    )
    trace.append("Indexing complete — the new content is fully searchable and queryable.")
    return trace


def _extractive_answer(question: str, hits: list[tuple], index: Index) -> str:
    if not hits:
        return "I couldn't find anything in the knowledge base for that. Try rephrasing, or this may genuinely not be documented yet."
    lines = []
    corrections = [h for h in hits if h[0].kind == "correction"]
    if corrections:
        lines.append("**Human-verified correction on record:**")
        for chunk, _ in corrections[:2]:
            lines.append(f"- {chunk.text}  _(from a specialist correction, [{chunk.citation()}])_")
        lines.append("")
    docs = [h for h in hits if h[0].kind != "correction"]
    if docs:
        top_chunk, top_score = docs[0]
        coverage = index.coverage(question, top_chunk)
        if (top_score < MIN_CONFIDENT_SCORE or coverage < MIN_COVERAGE) and not corrections:
            preview = top_chunk.text[:200] + ("…" if len(top_chunk.text) > 200 else "")
            lines.append(
                f"Nothing in the knowledge base matches that with real confidence (the best match covers "
                f"{coverage:.0%} of what was asked) — this may genuinely not "
                f"be documented. The closest thing found, in case it's still useful:"
            )
            lines.append(f"> {preview}  _([{top_chunk.citation()}], weak match)_")
        else:
            lines.append(top_chunk.text)
            if len(docs) > 1:
                lines.append("")
                lines.append("Related sections: " + "; ".join(f"[{c.citation()}]" for c, _ in docs[1:]))
    return "\n".join(lines).strip()


def _generative_answer(question: str, hits: list[tuple]) -> str | None:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key or not hits:
        return None
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    model = os.environ.get("BRAIN_MODEL", "claude-haiku-4-5")

    context = "\n\n".join(
        f"[{i+1}] ({chunk.citation()}, team={chunk.team}, kind={chunk.kind})\n{chunk.text}"
        for i, (chunk, _score) in enumerate(hits)
    )
    prompt = (
        "You are the Company Brain, answering an internal staff question "
        "using ONLY the numbered source excerpts below. Cite sources inline like [1]. "
        "If the excerpts don't fully answer the question, say so plainly rather than guessing.\n\n"
        f"Sources:\n{context}\n\nQuestion: {question}\n\nAnswer:"
    )
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 500,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/messages",
        data=body,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return "".join(block.get("text", "") for block in payload.get("content", [])).strip() or None
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError):
        return None


def _doc_titles(index: Index) -> dict[str, str]:
    titles: dict[str, str] = {}
    for c in index.chunks:
        if c.kind == "doc" and c.doc_id not in titles:
            titles[c.doc_id] = c.title
    return titles


def ask(question: str, team: str | None = None, k: int = 5, doc_ids: set[str] | None = None, role: str = "editor") -> dict:
    index = get_index()
    allow_sensitivity = ("public", "internal", "restricted") if role == "editor" else ("public", "internal")
    hits = index.search(question, k=k, team=team, doc_ids=doc_ids, allow_sensitivity=allow_sensitivity)
    titles = _doc_titles(index)

    answer = _generative_answer(question, hits)
    mode = "generative"
    if answer is None:
        answer = _extractive_answer(question, hits, index)
        mode = "extractive"

    q_tokens = set(tokenize(question))

    return {
        "question": question,
        "answer": answer,
        "mode": mode,
        "citations": [
            {
                "chunk_id": chunk.id,
                "title": chunk.citation(),
                "team": chunk.team,
                "kind": chunk.kind,
                "source_path": chunk.source_path,
                "score": round(score, 4),
                "owner": chunk.metadata.get("owner", ""),
                "updated": chunk.updated,
                "related": [titles.get(rid, rid) for rid in chunk.metadata.get("related", [])],
                # Why this matched, in plain terms — the actual query words
                # that also appear in this chunk, longest/most-specific
                # first, independent of the TF-IDF weighting that produced
                # the score above.
                "matched": sorted(
                    q_tokens & set(tokenize(f"{chunk.title} {chunk.heading} {chunk.text}")),
                    key=lambda t: (-len(t), t),
                )[:5],
            }
            for chunk, score in hits
        ],
    }
