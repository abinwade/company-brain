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
cd company-brain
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

## Architecture

### Built today

```
 SOURCES             INGEST               STORE                  ACT
 ───────             ──────               ─────                  ───
 Manual upload  ─▶   split into     ─▶    keyword index    ─▶    Chat UI (web)
 (.md, .txt)         sections,            (TF-IDF)               Command line
                     tag each one         + SQL copy             HTTP API
                     (team,               + document links       Tool SDK
                     sensitivity,               ▲
                     date)                      │
                                         human corrections
                                         (ranked with a 1.6x boost)
```

### Target architecture (not built yet)

```
 SOURCES                  INGEST               STORE                  ACT
 ───────                  ──────               ─────                  ───
 Notion / Confluence ┐                                           ┌─▶  Chat UI, CLI, API
 Slack channels      │    scheduled sync,      vector index      │
 Call transcripts    ├─▶  split, tag,     ─▶   + entity graph  ──┼─▶  Slack bot
 GitHub / runbooks   │    keep source          + SQL copy        │
 HR / legal docs     ┘    permissions               ▲            └─▶  Tool SDK
                                                    │
                                             human corrections
```

| | Built today | Target |
|---|---|---|
| Sources | Manual upload of text and Markdown files | Connectors for Confluence, Notion, Slack and others |
| Updates | Re-indexed when a file is uploaded or edited | Scheduled sync of changed and deleted pages |
| Search | Keyword-based (TF-IDF) | Embeddings plus keywords |
| Links | Between documents | Between people, teams and topics |
| Channels | Web, command line, API | Slack bot added |

## Evaluation

Company Brain is tested on whether it gives the right answer, and on whether it admits when the documents don't contain one.

Results on 30 questions written before the latest retrieval fix (22 answerable, 8 not covered by the documents):

| | Before | After |
|---|---|---|
| Correct responses | 11 (37%) | **23 (77%)** |
| Confident wrong answers | 19 | **2** |
| Correctly said it had no answer | 0 of 8 | **7 of 8** |
| Right document in the top 5 results | 21 of 22 | **22 of 22** |

**What changed**
- **Coverage check:** the best match must mention at least half of what was asked, weighted by how rare each word is. Otherwise the app says it has no confident answer.
- **Question words:** "who", "what", "how" and similar words no longer affect the search.
- **Years:** a question about one year now favours the document about that year.

**Known limits**
- It is cautious: it refused 5 questions it could have answered.
- It can confuse near-identical documents, such as the two warehouse files.
- This is a small test on the demo documents, using the default extractive mode. The generative mode has not been evaluated yet.

Run it yourself from the project root:

```bash
python3 evals/company_brain_holdout.py   # the 30 questions above
python3 evals/company_brain_eval.py      # the first set, used while making the fix
```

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
evals/          question sets and results for measuring answer accuracy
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
