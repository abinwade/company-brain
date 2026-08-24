from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import activity, auth, edit, feedback, linker, qa, router, tools, uploads


def main(argv=None):
    parser = argparse.ArgumentParser(prog="brain", description="Company Brain (prototype) — upload, ask, edit, revert")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cmd = sub.add_parser("command", help="Unified input — ask a question, or tell it what to change")
    p_cmd.add_argument("text")
    p_cmd.add_argument("--team", default=None)
    p_cmd.add_argument("--json", action="store_true")

    p_ask = sub.add_parser("ask", help="Ask a question")
    p_ask.add_argument("question")
    p_ask.add_argument("--team", default=None)
    p_ask.add_argument("--json", action="store_true")

    p_upload = sub.add_parser("upload", help="Add a file to the knowledge base")
    p_upload.add_argument("path", help="local file to upload (.md or .txt)")
    p_upload.add_argument("--team", default=None, help="override the auto-detected team/entity tag")

    sub.add_parser("relink", help="Recompute related: links across every document")

    p_log = sub.add_parser("log", help="Show the activity log")
    p_log.add_argument("--limit", type=int, default=20)

    p_diff = sub.add_parser("diff", help="Show what an activity entry changed")
    p_diff.add_argument("entry_id", type=int)

    p_revert = sub.add_parser("revert", help="Undo an activity entry")
    p_revert.add_argument("entry_id", type=int)

    p_serve = sub.add_parser("serve", help="Start the web UI + API")
    p_serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    p_serve.add_argument("--host", default=os.environ.get("BRAIN_HOST", "127.0.0.1"),
                          help="bind address — leave as 127.0.0.1 for local-only, use 0.0.0.0 to accept "
                               "connections from other machines (e.g. when deployed)")

    p_tool = sub.add_parser("tool", help="Invoke a registered tool")
    p_tool.add_argument("name")
    p_tool.add_argument("kwargs", nargs="*", help="key=value pairs")

    sub.add_parser("tools", help="List registered tools")

    p_fb = sub.add_parser("feedback", help="Log a correction from the CLI")
    p_fb.add_argument("chunk_id")
    p_fb.add_argument("rating", choices=["up", "down"])
    p_fb.add_argument("--question", default="")
    p_fb.add_argument("--correction", default="")
    p_fb.add_argument("--team", default="unknown")

    p_edit = sub.add_parser("edit", help="Direct edit of the knowledge base, across every matching file")
    p_edit.add_argument("--find", help="literal text to find (works everywhere, no API key needed)")
    p_edit.add_argument("--replace", help="replacement text")
    p_edit.add_argument("--instruction", help="free-text change instruction (needs ANTHROPIC_API_KEY)")
    p_edit.add_argument("--dry-run", action="store_true", help="with --find, just show which files would change")

    p_adduser = sub.add_parser("adduser", help="Create or update an account that can log in with edit access")
    p_adduser.add_argument("username")
    p_adduser.add_argument("password")
    p_adduser.add_argument("--role", default="editor", choices=["editor", "viewer"])

    sub.add_parser("users", help="List accounts (usernames + roles, never passwords)")

    args = parser.parse_args(argv)

    if args.cmd == "command":
        result = router.route(args.text, team=args.team)
        _print_route_result(result, as_json=args.json)
    elif args.cmd == "ask":
        result = qa.ask(args.question, team=args.team)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"\n{result['answer']}\n")
            print(f"[{result['mode']}] sources:")
            for c in result["citations"]:
                tag = " (human correction)" if c["kind"] == "correction" else ""
                rel = f"  related: {', '.join(c['related'])}" if c.get("related") else ""
                print(f"  - {c['title']}{tag}  [{c['source_path']}]{rel}")
    elif args.cmd == "upload":
        path = Path(args.path)
        content = path.read_text(encoding="utf-8")
        result = uploads.save_upload(path.name, content, team_hint=args.team)
        print(f"indexing {path.name}:")
        for step in result.get("index_trace", []):
            print(f"  [x] {step}")
        print(f"\nuploaded -> {result['path']}")
        print(f"activity entry #{result['entry']['id']}")
        print(json.dumps(result["link_report"]["links"], indent=2))
    elif args.cmd == "relink":
        report = linker.auto_link()
        print(f"considered {report['docs_considered']} docs, updated {len(report['changed_files'])} file(s)")
        print(json.dumps(report["links"], indent=2))
    elif args.cmd == "log":
        for e in activity.list_entries(args.limit):
            flag = " [REVERTED]" if e["reverted"] else ""
            print(f"#{e['id']:<4} {e['ts_iso']}  [{e['intent']}]{flag}  {e['command'][:70]}")
            print(f"      {e['summary'][:140]}")
    elif args.cmd == "diff":
        diffs = activity.diff_entry(args.entry_id)
        if not diffs:
            print("no file changes on that entry")
        for path, d in diffs.items():
            print(f"--- {path} ---")
            print(d)
    elif args.cmd == "revert":
        entry = activity.revert_entry(args.entry_id)
        print(f"reverted entry #{args.entry_id} -> logged as new entry #{entry['id']}")
        print(entry["summary"])
    elif args.cmd == "serve":
        from .server import serve
        serve(port=args.port, host=args.host)
    elif args.cmd == "tools":
        for t in tools.list_tools():
            print(f"{t['name']:22s} {t['description']}")
    elif args.cmd == "tool":
        kwargs = dict(kv.split("=", 1) for kv in args.kwargs)
        result = tools.invoke_tool(args.name, **kwargs)
        print(f"\n{result['answer']}\n")
        for c in result["citations"]:
            print(f"  - {c['title']}  [{c['source_path']}]")
    elif args.cmd == "feedback":
        feedback.record(args.question, args.chunk_id, args.rating, args.correction, args.team)
        if args.rating == "down" and args.correction:
            qa.refresh_index()
        print("logged.")
    elif args.cmd == "edit":
        if args.instruction:
            result = edit.apply_instruction(args.instruction)
        elif args.dry_run and args.find:
            result = {"ok": True, "changed_files": edit.find_occurrences(args.find), "dry_run": True}
        elif args.find is not None and args.replace is not None:
            result = edit.apply_replace(args.find, args.replace)
        else:
            print("provide --find/--replace, --find --dry-run, or --instruction")
            return
        if not result.get("ok", True):
            print(f"not applied: {result.get('error')}")
            return
        label = "would touch" if result.get("dry_run") else "updated"
        print(f"{label} {len(result['changed_files'])} file(s):")
        for f in result["changed_files"]:
            extra = f.get("snippet") or f"{f.get('occurrences', '?')} occurrence(s)"
            print(f"  - {f['path']}  ({extra})")
    elif args.cmd == "adduser":
        auth.create_user(args.username, args.password, role=args.role)
        print(f"saved account '{args.username}' with role '{args.role}'.")
    elif args.cmd == "users":
        users = auth.list_users()
        if not users:
            print("no accounts yet — run: brain adduser <username> <password>")
        for name, role in users.items():
            print(f"  {name:20s} {role}")


def _print_route_result(result: dict, as_json: bool = False):
    if as_json:
        print(json.dumps(result, indent=2, default=str))
        return
    intent = result["intent"]
    if not result.get("ok"):
        print(f"[{intent}] failed: {result.get('error')}")
        return
    if intent == "ask":
        answer = result["answer"]
        print(f"\n{answer['answer']}\n")
        print(f"[{answer['mode']}] sources:")
        for c in answer["citations"]:
            tag = " (human correction)" if c["kind"] == "correction" else ""
            print(f"  - {c['title']}{tag}  [{c['source_path']}]")
    elif intent == "versions":
        print(f"\n{result['text']}\n")
    elif intent == "sql":
        cols = result["columns"]
        rows = result["rows"]
        if not cols:
            print("(query ran, no columns returned)")
        else:
            widths = [max(len(str(c)), *(len(str(r[i])) for r in rows)) if rows else len(str(c)) for i, c in enumerate(cols)]
            print("  ".join(str(c).ljust(widths[i]) for i, c in enumerate(cols)))
            print("  ".join("-" * w for w in widths))
            for r in rows:
                print("  ".join(str(v).ljust(widths[i]) for i, v in enumerate(r)))
        suffix = " (truncated)" if result.get("truncated") else ""
        print(f"\n{result['row_count']} row(s){suffix}")
    else:
        entry = result["entry"]
        print(f"[{intent}] {entry['summary']}")
        if entry.get("paths") or entry.get("files"):
            print(f"logged as activity entry #{entry['id']} — revert with: brain revert {entry['id']}")


if __name__ == "__main__":
    sys.exit(main())
