"""One input, several possible outcomes: a free-text command either asks a
question, moves something between two documents ("move X from A to B"),
inserts new text at the top of one ("add 'X' to the top of Y"), or does a
literal find/replace ("replace 'X' with 'Y'"). Three of those are
pattern-matched, not LLM-classified, so they work with zero setup like the
rest of the prototype — but that means they only recognize those specific
phrasings.

The important design point is what happens when a command *looks* like an
edit instruction but doesn't match any of those three shapes: it must NOT
silently fall through to ask() and return an unrelated answer with no
indication anything went wrong. EDIT_SIGNAL_RE catches that case — if it
fires and none of the strict patterns matched, the command either goes to
the LLM-assisted editor (apply_instruction, if ANTHROPIC_API_KEY is set) or
fails loudly with the list of supported syntaxes, rather than guessing.

Every call — success or failure — is logged to the activity trail, because
"log every question asked" means failed ones too.
"""

from __future__ import annotations

import os
import re

from . import activity, qa, sqlstore, versions
from .edit import apply_instruction, apply_replace
from .store import DATA_DIR, numbered_lines, read_frontmatter, write_document

SQL_RE = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)

TRADE_RE = re.compile(
    r"^(?:move|transfer)\s+(?P<item>.+?)\s+from\s+(?P<src>.+?)\s+to\s+(?P<dst>.+?)[\.\?!]*$",
    re.IGNORECASE,
)
REPLACE_RE = re.compile(
    r"^(?:replace|change)\s+['\"]?(?P<find>.+?)['\"]?\s+(?:with|to)\s+['\"]?(?P<replace_>.+?)['\"]?[\.\?!]*$",
    re.IGNORECASE,
)
INSERT_RE = re.compile(
    r"^(?:add|insert|prepend|append)\s+['\"]?(?P<text>.+?)['\"]?\s+(?:to|at|on)\s+(?:the\s+)?(?P<position>top|bottom|end)\s+of\s+(?P<doc>.+?)[\.\?!]*$",
    re.IGNORECASE,
)
BULK_TARGET_RE = re.compile(r"^(?:every|all)\s+(?:file|files|document|documents|doc|docs)$", re.IGNORECASE)
REVERT_ALL_RE = re.compile(r"^(?:revert|undo)\s+(?:all|everything)\b", re.IGNORECASE)
UNDO_RE = re.compile(r"^undo(?:\s+(?:my\s+)?last\s+edit)?[\.\!]*$", re.IGNORECASE)
LIST_DOCS_RE = re.compile(
    r"^(?:list|show)\s+(?:all\s+)?docu?ments?(?:\s+(?:for|of|in)\s+(?P<team>.+?))?[\.\?!]*$",
    re.IGNORECASE,
)
VERSIONS_RE = re.compile(
    r"^(?:show\s+)?(?:version\s+history|versions|edit\s+history|edits?)\s+(?:of|for|on|to)\s+(?P<doc>.+?)[\.\?!]*$",
    re.IGNORECASE,
)
VIEW_RE = re.compile(
    r"^(?:view|show)\s+lines?\s+(?:of|in|for)\s+(?P<doc>.+?)[\.\?!]*$",
    re.IGNORECASE,
)
LINE_EDIT_RE = re.compile(
    r"^(?:replace|edit|change|set)\s+line\s+(?P<line>\d+)\s+(?:in|of|on)\s+(?P<doc>.+?)\s+(?:with|to)\s+['\"]?(?P<text>.+?)['\"]?[\.\?!]*$",
    re.IGNORECASE,
)
LINE_MOVE_RE = re.compile(
    r"^(?:move|transfer|copy)\s+line\s+(?P<src_line>\d+)\s+(?:from|in|on|of)\s+(?P<src_doc>.+?)\s+"
    r"to\s+line\s+(?P<dst_line>\d+)(?:\s+(?:in|on|of))?\s+(?P<dst_doc>.+?)[\.\?!]*$",
    re.IGNORECASE,
)
SCOPED_ASK_RE = re.compile(
    r"^in\s+(?P<doc>.+?)\s*:\s*(?P<question>.+)$",
    re.IGNORECASE | re.DOTALL,
)
EDIT_SIGNAL_RE = re.compile(
    r"^\s*(?:make\s+the\s+edit|make\s+an?\s+edit|edit|update|add|insert|prepend|append|remove|delete|"
    r"revert|undo|move|transfer|copy)\b",
    re.IGNORECASE,
)
BANNER_RULE_RE = re.compile(r"^=+$")
SEPARATOR_ROW_RE = re.compile(r"^:?-+:?$")


def _doc_titles_and_paths() -> tuple[dict[str, str], dict[str, str]]:
    index = qa.get_index()
    titles, paths = {}, {}
    for c in index.chunks:
        if c.kind == "doc" and c.doc_id not in titles:
            titles[c.doc_id] = c.title
            paths[c.doc_id] = c.source_path
    return titles, paths


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _resolve_doc(text: str, titles: dict[str, str]) -> str | None:
    text_norm = text.strip().lower()
    slug_guess = re.sub(r"[^a-z0-9]+", "-", text_norm).strip("-")
    if slug_guess in titles:
        return slug_guess
    for doc_id, title in titles.items():
        if text_norm == title.lower():
            return doc_id
    for doc_id, title in titles.items():
        if text_norm in title.lower() or title.lower() in text_norm:
            return doc_id

    # Word-order- and punctuation-insensitive fallback: "fifa world cup
    # 2026" should still find doc_id "01-2026-fifa-world-cup" even though
    # neither the word order nor the separators match, and even though
    # the doc_id has an extra "01-" prefix nobody typing casually would
    # know about. Every word in the query has to appear somewhere in the
    # doc_id/title; ties go to whichever candidate has the fewest *extra*
    # words beyond what was asked for (the more specific match).
    query_tokens = _tokens(text)
    if query_tokens:
        best_doc_id, best_extra = None, None
        for doc_id, title in titles.items():
            target_tokens = _tokens(doc_id) | _tokens(title)
            if query_tokens <= target_tokens:
                extra = len(target_tokens - query_tokens)
                if best_extra is None or extra < best_extra:
                    best_doc_id, best_extra = doc_id, extra
        if best_doc_id:
            return best_doc_id
    return None


def _find_row(lines: list[str], item: str) -> tuple[int, str] | None:
    """Returns (line index, heading text of the section it was found under)."""
    current_heading = ""
    for i, line in enumerate(lines):
        if line.strip().startswith("## "):
            current_heading = line.strip()[3:].strip()
            continue
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells:
            continue
        if SEPARATOR_ROW_RE.match(cells[0]):
            continue
        if item.lower() in cells[0].lower():
            return i, current_heading
    return None


def _last_table_row(lines: list[str]) -> int | None:
    last_row = None
    for i, line in enumerate(lines):
        if line.strip().startswith("|"):
            last_row = i
    return last_row


def _find_table_insert_point(lines: list[str], heading_hint: str = "") -> int | None:
    """Prefer a table under a heading matching heading_hint (from the source
    document's section) so a moved row lands in the equivalent table on the
    other end, not just wherever the first table happens to be. Falls back
    to the last table anywhere in the document — this only requires *some*
    markdown table to exist, nothing about its heading name or content.
    """
    if heading_hint:
        in_section = False
        matched_last_row = None
        for i, line in enumerate(lines):
            if line.strip().startswith("## "):
                h = line.strip()[3:].strip().lower()
                in_section = heading_hint.lower() in h or h in heading_hint.lower()
                continue
            if in_section and line.strip().startswith("|"):
                matched_last_row = i
        if matched_last_row is not None:
            return matched_last_row
    return _last_table_row(lines)


def _execute_trade(command: str, item: str, src_text: str, dst_text: str) -> dict:
    titles, paths = _doc_titles_and_paths()
    src_id = _resolve_doc(src_text, titles)
    dst_id = _resolve_doc(dst_text, titles)
    if not src_id or not dst_id:
        missing = src_text if not src_id else dst_text
        return _fail(command, "trade", f"Couldn't match '{missing}' to a known document.")
    if src_id == dst_id:
        return _fail(command, "trade", "Source and destination resolved to the same document.")

    src_abs = DATA_DIR.parent / paths[src_id]
    dst_abs = DATA_DIR.parent / paths[dst_id]
    src_before = src_abs.read_text(encoding="utf-8")
    dst_before = dst_abs.read_text(encoding="utf-8")

    src_lines = src_before.split("\n")
    found = _find_row(src_lines, item)
    if found is None:
        return _fail(command, "trade", f"Couldn't find a row matching '{item}' in {paths[src_id]}.")
    row_idx, src_heading = found
    row_line = src_lines[row_idx]
    src_after = "\n".join(src_lines[:row_idx] + src_lines[row_idx + 1:])

    dst_lines = dst_before.split("\n")
    insert_idx = _find_table_insert_point(dst_lines, heading_hint=src_heading)
    if insert_idx is None:
        return _fail(command, "trade", f"Couldn't find any table to insert into in {paths[dst_id]}.")
    dst_after = "\n".join(dst_lines[: insert_idx + 1] + [row_line] + dst_lines[insert_idx + 1:])

    src_abs.write_text(src_after, encoding="utf-8")
    dst_abs.write_text(dst_after, encoding="utf-8")
    qa.refresh_index()

    player_name = row_line.strip().strip("|").split("|")[0].strip()
    entry = activity.log_entry(
        command=command,
        intent="trade",
        summary=f"Moved '{player_name}' from {titles[src_id]} to {titles[dst_id]}.",
        files=[
            {"path": paths[src_id], "before": src_before, "after": src_after},
            {"path": paths[dst_id], "before": dst_before, "after": dst_after},
        ],
    )
    return {"intent": "trade", "ok": True, "entry": entry}


def _skip_title_block(lines: list[str], i: int) -> int:
    """Given an index just past the frontmatter (and leading blank lines),
    skip past whatever title convention this document uses:
      - a real markdown H1 ("# Title")
      - a banner-style title, three lines: a rule of "=", the title text,
        another rule of "=" (what the FIFA docs use — plain text pasted
        into markdown, not actual markdown headings)
    Returns the index to insert at — general phrasing like "the top of the
    page" should land below whichever of these is present, not above it.
    """
    if i < len(lines) and BANNER_RULE_RE.match(lines[i].strip()):
        j = i + 1
        if j < len(lines):
            j += 1  # the title line itself
        if j < len(lines) and BANNER_RULE_RE.match(lines[j].strip()):
            j += 1  # closing rule
            return j
    if i < len(lines) and lines[i].strip().startswith("# "):
        return i + 1
    return i


def _apply_insert(before: str, text: str, position: str) -> str:
    if position in ("bottom", "end"):
        return before.rstrip("\n") + "\n\n" + text + "\n"

    lines = before.split("\n")
    # Land below the frontmatter block AND below whatever title convention
    # the doc uses — that's "the top of the page" as a reader would see it
    # rendered, not literally line 1.
    i = 0
    if lines and lines[0].strip() == "---":
        i = 1
        while i < len(lines) and lines[i].strip() != "---":
            i += 1
        i += 1  # past the closing ---
    while i < len(lines) and lines[i].strip() == "":
        i += 1
    i = _skip_title_block(lines, i)
    while i < len(lines) and lines[i].strip() == "":
        i += 1
    return "\n".join(lines[:i] + ["", text, ""] + lines[i:])


def _execute_insert(command: str, text: str, doc_text: str, position: str = "top") -> dict:
    titles, paths = _doc_titles_and_paths()
    where = "the bottom of" if position in ("bottom", "end") else "the top of"

    if BULK_TARGET_RE.match(doc_text.strip()):
        if not titles:
            return _fail(command, "insert", "There are no documents in the knowledge base yet.")
        files = []
        for doc_id in titles:
            abs_path = DATA_DIR.parent / paths[doc_id]
            before = abs_path.read_text(encoding="utf-8")
            after = _apply_insert(before, text, position)
            abs_path.write_text(after, encoding="utf-8")
            files.append({"path": paths[doc_id], "before": before, "after": after})
        qa.refresh_index()
        entry = activity.log_entry(
            command=command,
            intent="insert",
            summary=f"Added a line to {where} all {len(files)} document(s): \"{text[:80]}\"",
            files=files,
        )
        return {"intent": "insert", "ok": True, "entry": entry}

    doc_id = _resolve_doc(doc_text, titles)
    if not doc_id:
        return _fail(command, "insert", f"Couldn't match '{doc_text}' to a known document.")

    abs_path = DATA_DIR.parent / paths[doc_id]
    before = abs_path.read_text(encoding="utf-8")
    after = _apply_insert(before, text, position)
    abs_path.write_text(after, encoding="utf-8")
    qa.refresh_index()

    entry = activity.log_entry(
        command=command,
        intent="insert",
        summary=f"Added a line to {where} {titles[doc_id]}: \"{text[:80]}\"",
        files=[{"path": paths[doc_id], "before": before, "after": after}],
    )
    return {"intent": "insert", "ok": True, "entry": entry}


def _execute_revert_all(command: str) -> dict:
    try:
        entry = activity.revert_all(command=command)
    except ValueError as e:
        return _fail(command, "revert_all", str(e))
    return {"intent": "revert_all", "ok": True, "entry": entry}


def _execute_undo(command: str) -> dict:
    """Bare 'undo' — reverts only the caller's own most recent un-reverted
    edit, not an arbitrary #N and not the whole corpus. The scope is
    'edits by this username' when logged in as someone identifiable,
    falling back to 'the single most recent edit by anyone' otherwise
    (matches how the CLI has no login concept at all).
    """
    username = activity.get_current_username()
    target = activity.most_recent_undoable(username)
    if target is None:
        scope = f" by {username}" if username else ""
        return _fail(command, "undo", f"No undoable edit{scope} found in the activity log.")
    try:
        entry = activity.revert_entry(target["id"])
    except (KeyError, ValueError) as e:
        return _fail(command, "undo", str(e))
    return {"intent": "undo", "ok": True, "entry": entry}


def _execute_list_documents(command: str, team: str | None = None, role: str = "editor") -> dict:
    """'list documents' / 'list documents for <team>' — a friendlier front
    end for the same sqlstore.query() SQL already uses, so it gets the
    same role-based sensitivity filtering and the same result shape the
    UI already knows how to render (columns + rows), for zero new
    frontend code.
    """
    if team:
        result = sqlstore.query(
            "SELECT title, team, doc_type, sensitivity, owner, updated FROM documents WHERE team = ? ORDER BY title",
            params=(team,),
            role=role,
        )
    else:
        result = sqlstore.query(
            "SELECT title, team, doc_type, sensitivity, owner, updated FROM documents ORDER BY title",
            role=role,
        )
    if not result["ok"]:
        return _fail(command, "sql", result["error"])
    entry = activity.log_entry(
        command=command,
        intent="sql",
        summary=f"{result['row_count']} document(s) listed" + (f" for team '{team}'" if team else ""),
    )
    return {
        "intent": "sql", "ok": True, "entry": entry,
        "columns": result["columns"], "rows": result["rows"],
        "row_count": result["row_count"], "truncated": result["truncated"],
    }


def _execute_versions(command: str, doc_text: str) -> dict:
    """Show the edit timeline for one document AND everything its
    related: frontmatter points at — this is the concrete answer to
    'how do I check for edits across interlinked documents': the
    relationship is already recorded on disk (linker.py wrote it), this
    just follows it and filters the version log by each path in turn.
    """
    titles, paths = _doc_titles_and_paths()
    doc_id = _resolve_doc(doc_text, titles)
    if not doc_id:
        return _fail(command, "versions", f"Couldn't match '{doc_text}' to a known document.")

    meta, _ = read_frontmatter(DATA_DIR / f"{doc_id}.md")
    related_ids = [r.strip() for r in meta.get("related", "").split(",") if r.strip()]

    cluster = [(doc_id, titles[doc_id], paths[doc_id], "target")]
    for rid in related_ids:
        if rid in titles:
            cluster.append((rid, titles[rid], paths[rid], "related"))

    sections = []
    for cid, ctitle, cpath, role in cluster:
        vlist = versions.history_for(cpath)
        header = f"{ctitle} ({role}, {cpath})"
        if not vlist:
            sections.append(f"{header}\n  no recorded edits yet.")
            continue
        lines = [header]
        for v in vlist:
            lines.append(f"  #{v['activity_id']} · {v['ts_iso']}")
        sections.append("\n".join(lines))

    text = "\n\n".join(sections)
    entry = activity.log_entry(
        command=command,
        intent="versions",
        summary=f"Version history for {titles[doc_id]} and {len(cluster) - 1} related doc(s).",
    )
    return {"intent": "versions", "ok": True, "entry": entry, "text": text}


def _execute_view(command: str, doc_text: str) -> dict:
    """Show a document's content with line numbers — read-only, open to
    anyone. Uses the exact same numbering as _execute_line_edit, so a
    number you see here is the same number you can reference in an edit.
    """
    titles, paths = _doc_titles_and_paths()
    doc_id = _resolve_doc(doc_text, titles)
    if not doc_id:
        return _fail(command, "view", f"Couldn't match '{doc_text}' to a known document.")

    raw = (DATA_DIR.parent / paths[doc_id]).read_text(encoding="utf-8")
    lines = numbered_lines(raw)

    entry = activity.log_entry(
        command=command,
        intent="view",
        summary=f"Viewed {titles[doc_id]} ({len(lines)} line(s)).",
    )
    return {
        "intent": "view",
        "ok": True,
        "entry": entry,
        "doc_id": doc_id,
        "title": titles[doc_id],
        "lines": [{"n": n, "text": t} for n, t in lines],
    }


def _execute_sql(command: str, role: str = "editor") -> dict:
    """Real SQL, against the structured mirror sqlstore.py keeps in sync
    with the index. Two tables: documents, chunks — schema is in
    sqlstore.schema_summary(). This is deliberately NOT a toy parser; it's
    stdlib sqlite3, so WHERE/JOIN/GROUP BY/aggregates all genuinely work.
    """
    result = sqlstore.query(command, role=role)
    if not result["ok"]:
        return _fail(command, "sql", result["error"])

    entry = activity.log_entry(
        command=command,
        intent="sql",
        summary=f"{result['row_count']} row(s) returned" + (" (truncated)" if result["truncated"] else ""),
    )
    return {
        "intent": "sql",
        "ok": True,
        "entry": entry,
        "columns": result["columns"],
        "rows": result["rows"],
        "row_count": result["row_count"],
        "truncated": result["truncated"],
    }


def _execute_instruction_edit(command: str) -> dict:
    """LLM-assisted fallback for edit-sounding commands that don't match any
    of the strict patterns above — needs ANTHROPIC_API_KEY. This is the real
    fix for genuinely free-form phrasing ('make the edit... and add it to
    the top of the page'), since no regex will reliably parse that.
    """
    _, paths = _doc_titles_and_paths()
    before_map = {}
    for rel in sorted(set(paths.values())):
        abs_path = DATA_DIR.parent / rel
        before_map[rel] = abs_path.read_text(encoding="utf-8")

    result = apply_instruction(command)
    if not result.get("ok"):
        return _fail(command, "instruction", result.get("error", "LLM-assisted edit failed."))

    files = []
    for f in result["changed_files"]:
        if "error" in f:
            continue
        abs_path = DATA_DIR.parent / f["path"]
        files.append({"path": f["path"], "before": before_map.get(f["path"], ""), "after": abs_path.read_text(encoding="utf-8")})

    if not files:
        return _fail(command, "instruction", "The model didn't find anything relevant to change.")

    entry = activity.log_entry(
        command=command,
        intent="instruction",
        summary=f"LLM-assisted edit across {len(files)} file(s) for: {command[:120]}",
        files=files,
    )
    return {"intent": "instruction", "ok": True, "entry": entry}


def _execute_replace(command: str, find_text: str, replace_text: str) -> dict:
    _, paths = _doc_titles_and_paths()
    all_paths = sorted(set(paths.values()))
    before_map = {}
    for rel in all_paths:
        abs_path = DATA_DIR.parent / rel
        text = abs_path.read_text(encoding="utf-8")
        if find_text in text:
            before_map[rel] = text

    if not before_map:
        return _fail(command, "replace", f"No document contains '{find_text}'.")

    result = apply_replace(find_text, replace_text)
    files = []
    for f in result["changed_files"]:
        abs_path = DATA_DIR.parent / f["path"]
        files.append({"path": f["path"], "before": before_map[f["path"]], "after": abs_path.read_text(encoding="utf-8")})

    entry = activity.log_entry(
        command=command,
        intent="replace",
        summary=f"Replaced '{find_text}' with '{replace_text}' across {len(files)} file(s).",
        files=files,
    )
    return {"intent": "replace", "ok": True, "entry": entry}


def _execute_line_edit(command: str, line_no: int, doc_text: str, new_text: str) -> dict:
    """Replace exactly one line, by number, in one document — the
    line-addressed counterpart to _execute_replace's text-addressed
    find/replace. Numbers come from the same numbered_lines() a reader
    sees via 'view lines of <doc>', so there's one shared source of truth.
    """
    titles, paths = _doc_titles_and_paths()
    doc_id = _resolve_doc(doc_text, titles)
    if not doc_id:
        return _fail(command, "line_edit", f"Couldn't match '{doc_text}' to a known document.")

    abs_path = DATA_DIR.parent / paths[doc_id]
    before = abs_path.read_text(encoding="utf-8")
    lines = [text for _, text in numbered_lines(before)]

    if not 1 <= line_no <= len(lines):
        return _fail(
            command, "line_edit",
            f"{titles[doc_id]} only has {len(lines)} line(s) — line {line_no} doesn't exist. "
            f"Try \"view lines of {titles[doc_id]}\" to see them numbered first.",
        )

    lines[line_no - 1] = new_text
    meta, _ = read_frontmatter(abs_path)
    write_document(abs_path, meta, "\n".join(lines) + "\n")
    qa.refresh_index()

    entry = activity.log_entry(
        command=command,
        intent="line_edit",
        summary=f"Replaced line {line_no} of {titles[doc_id]}.",
        files=[{"path": paths[doc_id], "before": before, "after": abs_path.read_text(encoding="utf-8")}],
    )
    return {"intent": "line_edit", "ok": True, "entry": entry}


def _execute_line_move(
    command: str, src_line: int, src_doc_text: str, dst_line: int, dst_doc_text: str, copy: bool = False
) -> dict:
    """'move line N from <doc A> to line M in <doc B>' — takes whatever's
    on one line of one document and places it on a specific line of
    another. For a real move (not copy), the source line is cleared, not
    deleted-with-renumbering — everything after it keeps its line number,
    same principle as replacing a line rather than inserting/removing one.
    """
    titles, paths = _doc_titles_and_paths()
    src_id = _resolve_doc(src_doc_text, titles)
    if not src_id:
        return _fail(command, "line_move", f"Couldn't match '{src_doc_text}' to a known document.")
    dst_id = _resolve_doc(dst_doc_text, titles)
    if not dst_id:
        return _fail(command, "line_move", f"Couldn't match '{dst_doc_text}' to a known document.")
    if src_id == dst_id:
        return _fail(
            command, "line_move",
            "Source and destination are the same document — use two separate "
            "\"replace line N in <doc> with 'X'\" commands instead.",
        )

    src_path = DATA_DIR.parent / paths[src_id]
    src_before = src_path.read_text(encoding="utf-8")
    src_lines = [t for _, t in numbered_lines(src_before)]
    if not 1 <= src_line <= len(src_lines):
        return _fail(
            command, "line_move",
            f"{titles[src_id]} only has {len(src_lines)} line(s) — line {src_line} doesn't exist.",
        )
    moved_text = src_lines[src_line - 1]

    dst_path = DATA_DIR.parent / paths[dst_id]
    dst_before = dst_path.read_text(encoding="utf-8")
    dst_lines = [t for _, t in numbered_lines(dst_before)]
    if not 1 <= dst_line <= len(dst_lines):
        return _fail(
            command, "line_move",
            f"{titles[dst_id]} only has {len(dst_lines)} line(s) — line {dst_line} doesn't exist.",
        )

    dst_lines[dst_line - 1] = moved_text
    dst_meta, _ = read_frontmatter(dst_path)
    write_document(dst_path, dst_meta, "\n".join(dst_lines) + "\n")
    files = [{"path": paths[dst_id], "before": dst_before, "after": dst_path.read_text(encoding="utf-8")}]

    verb = "Copied"
    if not copy:
        verb = "Moved"
        src_lines[src_line - 1] = ""
        src_meta, _ = read_frontmatter(src_path)
        write_document(src_path, src_meta, "\n".join(src_lines) + "\n")
        files.insert(0, {"path": paths[src_id], "before": src_before, "after": src_path.read_text(encoding="utf-8")})

    qa.refresh_index()

    entry = activity.log_entry(
        command=command,
        intent="line_move",
        summary=f"{verb} line {src_line} of {titles[src_id]} to line {dst_line} of {titles[dst_id]}.",
        files=files,
    )
    return {"intent": "line_move", "ok": True, "entry": entry}


def _execute_ask(command: str, team: str | None = None, role: str = "editor") -> dict:
    result = qa.ask(command, team=team, role=role)
    entry = activity.log_entry(
        command=command,
        intent="ask",
        summary=result["answer"][:160].replace("\n", " "),
        citations=result["citations"],
    )
    return {"intent": "ask", "ok": True, "entry": entry, "answer": result}


def _execute_scoped_ask(command: str, doc_text: str, question: str, team: str | None = None, role: str = "editor") -> dict:
    """'in <doc>: <question>' — the same ask() engine, restricted to one
    document's own chunks instead of the whole corpus. Returns the exact
    same shape as a normal ask, intent 'ask' included, so it renders
    everywhere a normal answer does with no extra UI work — the only
    difference is doc_ids narrows what index.search() is allowed to match,
    and each citation already carries owner/updated for exactly this case.
    """
    titles, _ = _doc_titles_and_paths()
    doc_id = _resolve_doc(doc_text, titles)
    if not doc_id:
        return _fail(command, "ask", f"Couldn't match '{doc_text}' to a known document.")

    result = qa.ask(question, team=team, doc_ids={doc_id}, role=role)
    entry = activity.log_entry(
        command=command,
        intent="ask",
        summary=result["answer"][:160].replace("\n", " "),
        citations=result["citations"],
    )
    return {"intent": "ask", "ok": True, "entry": entry, "answer": result}


def _fail(command: str, intent: str, error: str) -> dict:
    entry = activity.log_entry(command=command, intent=intent, summary=f"FAILED: {error}")
    return {"intent": intent, "ok": False, "error": error, "entry": entry}


WRITE_INTENTS = {"trade", "replace", "insert", "line_edit", "line_move", "revert_all", "revert", "undo", "instruction", "manual_link", "manual_unlink", "clear_links", "upload", "relink"}


def classify(command: str) -> str:
    """Which intent `route()` *would* dispatch to, without running it —
    lets the server check 'does this need editor access' before actually
    executing anything with side effects.
    """
    command = command.strip()
    if not command:
        return "ask"
    if SQL_RE.match(command):
        return "sql"
    if REVERT_ALL_RE.match(command):
        return "revert_all"
    if UNDO_RE.match(command):
        return "undo"
    if LIST_DOCS_RE.match(command):
        return "list_documents"
    if VERSIONS_RE.match(command):
        return "versions"
    if VIEW_RE.match(command):
        return "view"
    if LINE_EDIT_RE.match(command):
        return "line_edit"
    if LINE_MOVE_RE.match(command):
        return "line_move"
    if TRADE_RE.match(command):
        return "trade"
    if REPLACE_RE.match(command):
        return "replace"
    if INSERT_RE.match(command):
        return "insert"
    if SCOPED_ASK_RE.match(command):
        return "ask"
    if EDIT_SIGNAL_RE.match(command):
        return "instruction" if os.environ.get("ANTHROPIC_API_KEY") else "unrecognized_edit"
    return "ask"


def route(command: str, team: str | None = None, role: str = "editor") -> dict:
    command = command.strip()
    if not command:
        return {"intent": "ask", "ok": False, "error": "empty command"}

    if SQL_RE.match(command):
        return _execute_sql(command, role=role)

    m = REVERT_ALL_RE.match(command)
    if m:
        return _execute_revert_all(command)

    if UNDO_RE.match(command):
        return _execute_undo(command)

    m = LIST_DOCS_RE.match(command)
    if m:
        return _execute_list_documents(command, team=(m.group("team") or "").strip() or None, role=role)

    m = VERSIONS_RE.match(command)
    if m:
        return _execute_versions(command, m.group("doc").strip())

    m = VIEW_RE.match(command)
    if m:
        return _execute_view(command, m.group("doc").strip())

    m = LINE_EDIT_RE.match(command)
    if m:
        return _execute_line_edit(command, int(m.group("line")), m.group("doc").strip(), m.group("text").strip())

    m = LINE_MOVE_RE.match(command)
    if m:
        return _execute_line_move(
            command, int(m.group("src_line")), m.group("src_doc").strip(),
            int(m.group("dst_line")), m.group("dst_doc").strip(),
            copy=command.strip().lower().startswith("copy"),
        )

    m = TRADE_RE.match(command)
    if m:
        return _execute_trade(command, m.group("item").strip(), m.group("src").strip(), m.group("dst").strip())

    m = REPLACE_RE.match(command)
    if m:
        return _execute_replace(command, m.group("find").strip(), m.group("replace_").strip())

    m = INSERT_RE.match(command)
    if m:
        return _execute_insert(command, m.group("text").strip(), m.group("doc").strip(), position=m.group("position").lower())

    m = SCOPED_ASK_RE.match(command)
    if m:
        return _execute_scoped_ask(command, m.group("doc").strip(), m.group("question").strip(), team=team, role=role)

    if EDIT_SIGNAL_RE.match(command):
        if os.environ.get("ANTHROPIC_API_KEY"):
            return _execute_instruction_edit(command)
        return _fail(
            command,
            "unrecognized_edit",
            "This reads like an edit instruction, but it doesn't match a supported pattern, and no "
            "ANTHROPIC_API_KEY is set for free-form parsing. Supported syntax: "
            "\"move <item> from <doc A> to <doc B>\", \"replace 'X' with 'Y'\", "
            "\"add 'X' to the top/bottom of <doc>\" (or 'every file' / 'all documents'), "
            "\"replace line N in <doc> with 'X'\", \"move line N from <doc A> to line M in <doc B>\", "
            "\"undo\" (your last edit), \"revert all\", \"versions of <doc>\", \"view lines of <doc>\", "
            "\"list documents\" (or 'list documents for <team>'), \"in <doc>: <question>\".",
        )

    return _execute_ask(command, team=team, role=role)
