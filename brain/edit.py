"""Multi-file edits against the knowledge base itself.

Everything else in this prototype (feedback.py) treats a correction as
an *addition* — a new, high-trust chunk layered on top of the original
docs. This module is the other half: sometimes a fact genuinely changed
(the board raised the transfer cap; a policy number moved) and the
right move isn't to layer a patch on top forever, it's to update the
source of truth directly — everywhere it appears.

Because docs are deliberately cross-linked (`related:` in frontmatter,
and the same fact often literally repeated in 2-3 files — see
transfer-budget.md / fair-play-compliance.md), a real change usually
touches more than one file. `apply_replace` finds every file containing
the target text and rewrites all of them in a single call, then
reindexes — this is the mechanism behind "ask the bot to make a change
and it updates every file that says the old thing."

Same tradeoff as the rest of the prototype: literal find/replace needs
no LLM and is always safe to demo. `apply_instruction` is the LLM-
assisted version — given a free-text instruction, it asks Claude which
of the *retrieved* files are actually relevant and what the new text
should be, then writes only those files. It requires ANTHROPIC_API_KEY
and returns a clear "not configured" result otherwise, rather than
guessing.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .store import DATA_DIR, load_corpus


def find_occurrences(needle: str) -> list[dict]:
    """Every file that contains `needle`, with a snippet of surrounding context."""
    hits = []
    for path in sorted(DATA_DIR.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        if needle in text:
            idx = text.find(needle)
            start = max(0, idx - 60)
            end = min(len(text), idx + len(needle) + 60)
            snippet = text[start:end].replace("\n", " ")
            hits.append({
                "path": str(path.relative_to(DATA_DIR.parent)),
                "count": text.count(needle),
                "snippet": f"…{snippet}…",
            })
    return hits


def apply_replace(find_text: str, replace_text: str) -> dict:
    """Literal find/replace across every file that contains find_text.

    Returns a report of exactly what changed, file by file, so the
    change is auditable rather than a silent bulk edit.
    """
    if not find_text.strip():
        return {"ok": False, "error": "find_text cannot be empty", "changed_files": []}

    changed = []
    for path in sorted(DATA_DIR.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        count = text.count(find_text)
        if count == 0:
            continue
        new_text = text.replace(find_text, replace_text)
        path.write_text(new_text, encoding="utf-8")
        changed.append({
            "path": str(path.relative_to(DATA_DIR.parent)),
            "occurrences": count,
        })

    from . import qa
    qa.refresh_index()

    return {
        "ok": True,
        "find": find_text,
        "replace": replace_text,
        "changed_files": changed,
        "files_touched": len(changed),
    }


def apply_instruction(instruction: str, k: int = 8) -> dict:
    """LLM-assisted multi-file edit: retrieve relevant docs, ask Claude to
    propose new text per file, write only the files it says changed.

    Falls back to a clear 'not configured' result (never a silent
    no-op) if no ANTHROPIC_API_KEY is set, so the caller can offer
    apply_replace as the always-available alternative.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return {
            "ok": False,
            "error": "ANTHROPIC_API_KEY not set — instruction-based editing needs an LLM to "
                     "decide what to change per file. Use apply_replace(find, replace) instead, "
                     "which works with no API key.",
            "changed_files": [],
        }

    from . import qa
    hits = qa.get_index().search(instruction, k=k)
    doc_ids_seen = set()
    files = []
    for chunk, _score in hits:
        if chunk.kind != "doc" or chunk.doc_id in doc_ids_seen:
            continue
        doc_ids_seen.add(chunk.doc_id)
        path = DATA_DIR.parent / chunk.source_path
        if path.exists():
            files.append(path)

    base_url = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    model = os.environ.get("BRAIN_MODEL", "claude-3-5-haiku-latest")
    changed = []
    for path in files:
        original = path.read_text(encoding="utf-8")
        prompt = (
            "You are editing one internal knowledge-base markdown file in response to a "
            "requested change. Apply the change ONLY if it is genuinely relevant to this "
            "file's content. Preserve the frontmatter block and formatting style exactly. "
            "If nothing in this file needs to change, reply with exactly UNCHANGED and "
            "nothing else. Otherwise reply with the COMPLETE new file content and nothing else "
            "(no commentary, no code fences).\n\n"
            f"Requested change: {instruction}\n\n"
            f"Current file content:\n{original}"
        )
        body = json.dumps({
            "model": model,
            "max_tokens": 2000,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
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
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            new_text = "".join(b.get("text", "") for b in payload.get("content", [])).strip()
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
            changed.append({"path": str(path.relative_to(DATA_DIR.parent)), "error": str(e)})
            continue

        if new_text and new_text != "UNCHANGED" and new_text != original.strip():
            path.write_text(new_text, encoding="utf-8")
            changed.append({"path": str(path.relative_to(DATA_DIR.parent)), "occurrences": "llm-edit"})

    qa.refresh_index()
    return {"ok": True, "instruction": instruction, "changed_files": changed, "files_touched": len(changed)}
