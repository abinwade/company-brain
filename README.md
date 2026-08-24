# Company Brain

A shared research assistant for a company's own documents — ask it anything in plain English, or run a real SQL query against the same corpus. Reading is open to everyone; every change is logged, reversible, and requires an editor login. Built entirely on the Python standard library — no external dependencies, no paid services required to run it.

**Two short visual write-ups, no setup required:**
- [Project overview](https://claude.ai/code/artifact/c0343f28-05d9-490f-869b-1279d7945690) — what's built, access control, version history, tools, roadmap
- [How it's built](https://claude.ai/code/artifact/88c0caf0-9675-4463-86a0-0ebb0dabd247) — the architecture, explained with diagrams

The same two pages also live in [`site/`](site/) as plain static HTML (`site/index.html`, `site/architecture.html`) — deployable to Netlify with zero build config (see below), and printable to PDF directly from a browser's Print dialog.

## Run it

Requires Python 3.10+. No `pip install` needed.

```bash
git clone <this-repo-url>
cd ipl-brain
python3 -m brain serve
```

Open `http://127.0.0.1:8765`. On first run, a one-time editor account is generated automatically and printed to the terminal (also saved to `var/INITIAL_EDITOR_CREDENTIALS.txt`, which is gitignored) — use it to log in and try uploading, editing, or building a tool. Everything else — asking questions, running SQL, browsing history — works immediately with no login.

## What's in the box

- **Ask-anything search** over every document, backed by a hand-rolled TF-IDF index — no vector database.
- **Real SQL** against a live SQLite mirror of the corpus (`SELECT title, team FROM documents ...`), enforced read-only at the database level, not just by convention.
- **Line-level editing** — `view lines of <doc>`, `replace line N in <doc> with 'X'`, `move line N from <doc A> to line M in <doc B>`.
- **Full version history** — every edit is logged with a full before/after copy; revert is a normal, logged write, not a special case.
- **Access control** — reading needs no account; uploading, editing, and building tools require an authenticated editor session (PBKDF2-hashed passwords, HttpOnly session cookies).
- **An extensible tool SDK** — a tool is a four-line Python function; saving it auto-registers it in the chat UI, the CLI, and the API.
- **A visual document graph** — drag-to-link documents by hand, or let auto-linking suggest connections by content similarity.
- **Upload versioning** — re-uploading a same-named file never overwrites; it lands as `-v2`, `-v3`, etc.

## Command line

Everything the web UI does is also a CLI subcommand:

```bash
python3 -m brain ask "what is the refund policy?"
python3 -m brain command "SELECT title, team FROM documents"
python3 -m brain adduser <username> <password> --role editor
python3 -m brain log --limit 20
```

Run `python3 -m brain --help` for the full list.

## Project layout

```
brain/          all application code (router, auth, index, tools, server, cli)
data/           the document corpus (markdown, frontmatter-tagged)
site/           the two write-ups above, as standalone static HTML
var/            runtime state — generated on first run, gitignored
```

## Deploy the write-up to Netlify

`site/` is a plain static site — no build step, no dependencies.

1. [netlify.com](https://www.netlify.com) → **Add new site → Import an existing project → Deploy with GitHub**.
2. Pick this repo.
3. Build command: leave blank. Publish directory: `site`.
4. Deploy — Netlify gives you a `*.netlify.app` URL immediately, and redeploys automatically on every push to `main`.

## Deploy the live app (so it's reachable from any device, not just your machine)

The app itself needs a real Python process running somewhere, not just static files — this repo includes a `render.yaml` for [Render](https://render.com)'s free tier:

1. [render.com](https://render.com) → **New → Blueprint** → connect this repo. Render reads `render.yaml` automatically and sets everything up (start command, port).
2. Deploy — you get a public `https://company-brain-xxxx.onrender.com` URL, live in a couple of minutes.

Two honest caveats about the free tier:
- **It sleeps.** No traffic for ~15 min → it spins down; the next visit takes a few seconds to wake back up. Fine for someone reviewing a demo, not fine for anything latency-sensitive.
- **The disk isn't persistent.** Every restart re-reads `data/` from the repo (so browsing/asking always works), but a fresh *editor* login gets generated each time — check that deploy's **Logs** tab in Render for the current username/password rather than reusing an old one. Reading needs no login at all, so this only matters if you want to demo uploading or editing live.

Locally, `python3 -m brain serve` still defaults to `127.0.0.1` (your machine only) unless you pass `--host 0.0.0.0` yourself — nothing about local use changed.

## Notes

This started as a take-home assignment and grew into a fuller prototype through iterative feedback. The demo corpus (FIFA World Cup history, 1990–2026) is placeholder content chosen for variety, not the point — the retrieval, access control, versioning, and tool layer are all content-agnostic and would work unchanged on a real company's documents.
