"""Turn an uploaded file into a first-class corpus document.

Every upload does five things, in order: (1) pick a target path that
never collides with an existing document — a re-upload of the same name
lands as its own numbered version (`-v2`, `-v3`, ...) instead of silently
overwriting what's there, (2) index it — TF-IDF vectors and the
structured SQL mirror, both, before anything else touches it — narrated
step by step via qa.reindex_with_trace() so "a new document is indexed
first" is something you can watch, not just a claim, (3) re-run the
auto-linker across the *whole* corpus (a new doc can change who its
neighbors are for existing docs too, not just itself), (4) log the
upload as one activity entry so it shows up in history and can be
reverted like any other change.
"""

from __future__ import annotations

from pathlib import Path

from . import activity, linker, qa, settings
from .store import DATA_DIR, ensure_frontmatter, slugify

ALLOWED_TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}


def _next_available_path(safe_stem: str) -> tuple[Path, int]:
    """`safe_stem.md` if that name is free. Otherwise the next free
    `safe_stem-vN.md`, starting at v2 — the original stays exactly as it
    was, and the new upload gets its own file and its own doc_id.
    """
    target = DATA_DIR / f"{safe_stem}.md"
    if not target.exists():
        return target, 1
    version = 2
    while (DATA_DIR / f"{safe_stem}-v{version}.md").exists():
        version += 1
    return DATA_DIR / f"{safe_stem}-v{version}.md", version


def save_upload(filename: str, content: str, team_hint: str | None = None) -> dict:
    safe_stem = slugify(Path(filename).stem)
    target, version = _next_available_path(safe_stem)
    target.parent.mkdir(parents=True, exist_ok=True)

    full_text = ensure_frontmatter(content, filename, team_hint=team_hint)
    target.write_text(full_text, encoding="utf-8")

    index_trace = qa.reindex_with_trace()

    auto_link_enabled = settings.load()["auto_link_on_upload"]
    if auto_link_enabled:
        link_report = linker.auto_link(log=False)
        link_summary = (
            f" Re-linked {link_report['docs_considered']} docs; "
            f"{len(link_report['changed_files'])} file(s) got updated related: links."
        )
    else:
        link_report = {"links": {}, "changed_files": [], "docs_considered": 0}
        link_summary = " Auto-linking is off (manual-links-only mode) — this document has no related: links until you draw some in the graph view."

    rel_path = str(target.relative_to(DATA_DIR.parent))
    version_note = (
        f" A document named '{safe_stem}' already existed, so this was saved as version {version} instead of replacing it."
        if version > 1 else ""
    )
    entry = activity.log_entry(
        command=f"upload {filename}",
        intent="upload",
        summary=f"Uploaded '{filename}' as {rel_path} (new file)." + version_note + link_summary,
        files=[{"path": rel_path, "before": "", "after": full_text}],
    )
    return {"entry": entry, "link_report": link_report, "path": rel_path, "index_trace": index_trace, "version": version}


def validate_filename(filename: str) -> str | None:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_TEXT_EXTENSIONS:
        return f"unsupported file type '{ext}' — upload .md or .txt (plain text works, frontmatter is optional)"
    return None
