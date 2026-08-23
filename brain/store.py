"""Document/chunk model + markdown ingestion.

A "document" is one markdown file with a YAML-lite frontmatter block.
A "chunk" is one H2 section of a document — the unit we index and cite.
Frontmatter is parsed with a hand-rolled reader (key: value lines) so the
whole prototype stays stdlib-only; swap for pyyaml/a real CMS connector
in production without changing anything downstream of load_corpus().
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?\n)---\s*\n(.*)$", re.DOTALL)
HEADING_RE = re.compile(r"^##\s+(.*)$", re.MULTILINE)


@dataclass
class Chunk:
    id: str
    doc_id: str
    title: str          # document title (H1 / frontmatter title)
    heading: str        # section heading (H2), or "" for the intro
    text: str
    team: str
    doc_type: str
    sensitivity: str
    updated: str
    source_path: str
    trust: float = 1.0          # 1.0 = normal doc, boosted for human corrections
    kind: str = "doc"           # "doc" | "correction"
    metadata: dict = field(default_factory=dict)

    def citation(self) -> str:
        loc = f"{self.title}"
        if self.heading:
            loc += f" › {self.heading}"
        return loc


def _parse_frontmatter(raw: str) -> tuple[dict, str]:
    m = FRONTMATTER_RE.match(raw)
    if not m:
        return {}, raw
    fm_block, body = m.group(1), m.group(2)
    meta = {}
    for line in fm_block.splitlines():
        if not line.strip() or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, body


def _split_sections(body: str) -> list[tuple[str, str]]:
    """Split a doc body into (heading, text) pairs on H2 boundaries."""
    # strip the H1 title line if present
    body = re.sub(r"^#\s+.*\n", "", body.lstrip(), count=1)
    positions = [(m.start(), m.group(1).strip()) for m in HEADING_RE.finditer(body)]
    if not positions:
        return [("", body.strip())]
    sections = []
    intro = body[: positions[0][0]].strip()
    if intro:
        sections.append(("", intro))
    for i, (pos, heading) in enumerate(positions):
        end = positions[i + 1][0] if i + 1 < len(positions) else len(body)
        text = body[pos:end]
        text = re.sub(r"^##\s+.*\n", "", text, count=1).strip()
        if text:
            sections.append((heading, text))
    return sections


def load_document(path: Path) -> list[Chunk]:
    raw = path.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(raw)
    title_match = re.search(r"^#\s+(.*)$", body, re.MULTILINE)
    title = meta.get("title") or (title_match.group(1) if title_match else path.stem)
    doc_id = path.stem
    related = [r.strip() for r in meta.get("related", "").split(",") if r.strip()]
    chunks = []
    for heading, text in _split_sections(body):
        chunks.append(
            Chunk(
                id=f"{doc_id}::{heading or 'intro'}",
                doc_id=doc_id,
                title=title,
                heading=heading,
                text=text,
                team=meta.get("team", "unknown"),
                doc_type=meta.get("doc_type", "doc"),
                sensitivity=meta.get("sensitivity", "internal"),
                updated=meta.get("updated", ""),
                source_path=str(path.relative_to(DATA_DIR.parent)),
                metadata={"related": related, "owner": meta.get("owner", "")},
            )
        )
    return chunks


FRONTMATTER_KEY_ORDER = ["team", "doc_type", "title", "owner", "sensitivity", "updated", "related"]


def read_frontmatter(path: Path) -> tuple[dict, str]:
    """Public wrapper: (metadata dict, body text) for an existing file."""
    return _parse_frontmatter(path.read_text(encoding="utf-8"))


def numbered_lines(raw_text: str) -> list[tuple[int, str]]:
    """1-indexed (line_number, text) pairs for everything after the
    frontmatter block. This is the one numbering both the "view lines of"
    command and the "replace line N" edit command use — what you read is
    exactly what you can reference back, because both go through this.
    """
    _, body = _parse_frontmatter(raw_text)
    lines = body.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    return list(enumerate(lines, start=1))


def write_document(path: Path, meta: dict, body: str) -> None:
    """Serialize (meta, body) back to disk in the same frontmatter shape
    every doc in this corpus uses. Key order is cosmetic but kept stable
    so diffs stay readable.
    """
    lines = ["---"]
    for key in FRONTMATTER_KEY_ORDER:
        if key in meta and meta[key] != "":
            lines.append(f"{key}: {meta[key]}")
    for key, value in meta.items():
        if key not in FRONTMATTER_KEY_ORDER and value != "":
            lines.append(f"{key}: {value}")
    lines.append("---")
    frontmatter = "\n".join(lines)
    body = body if body.startswith("\n") else "\n" + body
    path.write_text(frontmatter + body, encoding="utf-8")


def update_related(path: Path, related_ids: list[str]) -> bool:
    """Rewrite just the `related:` field of one file. Returns True if it changed."""
    meta, body = read_frontmatter(path)
    new_value = ", ".join(related_ids)
    if meta.get("related", "") == new_value:
        return False
    meta["related"] = new_value
    write_document(path, meta, body)
    return True


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "untitled"


def ensure_frontmatter(raw_text: str, filename_hint: str, team_hint: str | None = None) -> str:
    """If raw_text already has a frontmatter block, return it unchanged.
    Otherwise synthesize a minimal one so an uploaded plain-markdown file
    still fits the corpus schema (team, sensitivity, etc. all need to
    exist for retrieval filtering and citations to work).
    """
    meta, _ = _parse_frontmatter(raw_text)
    if meta:
        return raw_text
    title_match = re.search(r"^#\s+(.*)$", raw_text, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else Path(filename_hint).stem.replace("-", " ").title()
    team = team_hint or slugify(Path(filename_hint).stem)
    today = datetime.date.today().isoformat()
    synthetic = (
        "---\n"
        f"team: {team}\n"
        "doc_type: uploaded\n"
        f"title: {title}\n"
        "owner: unknown\n"
        "sensitivity: internal\n"
        f"updated: {today}\n"
        "related: \n"
        "---\n\n"
    )
    return synthetic + raw_text


def load_corpus(data_dir: Path = DATA_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(data_dir.rglob("*.md")):
        chunks.extend(load_document(path))
    return chunks


def correction_chunk(question: str, correction_text: str, team: str, source_chunk_id: str) -> Chunk:
    """Wrap a human correction as a first-class, high-trust chunk.

    This is the HITL flywheel: a verification specialist's correction
    becomes retrievable knowledge in its own right, weighted above the
    original document it's correcting.
    """
    return Chunk(
        id=f"correction::{uuid.uuid4().hex[:8]}",
        doc_id=source_chunk_id,
        title="Human correction",
        heading=question[:80],
        text=correction_text,
        team=team,
        doc_type="correction",
        sensitivity="internal",
        updated="",
        source_path="feedback.jsonl",
        trust=1.6,
        kind="correction",
    )
