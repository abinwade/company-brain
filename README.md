# Company Brain

A shared research assistant for a company's own documents — ask it anything in plain English, or run a real SQL query against the same corpus. Reading is open to everyone; every change is logged, reversible, and requires an editor login. Built entirely on the Python standard library — no external dependencies, no paid services required to run it.

## See it live

**[Try the app](https://company-brain-oj3y.onrender.com/)** (no login needed to ask questions)

It runs on a free server that sleeps when nobody is using it, so the first load can take up to a minute. The demo documents cover World Cup history and a sample warehouse, so try:

- `Who won the Golden Boot in 2014?`
- `Who scored the fastest goal in World Cup history?`
- `Which shipments need a signature on delivery?`
- `What is the refund policy?` (not in the documents, so it should say it has no confident answer)
- `SELECT title, updated FROM documents`

Questions appear in the app's public activity list, so please don't enter anything private.

**Read about it**

- [Project overview](https://ajinkyabinwade-companybrain.netlify.app/): what's built, access control, version history, tools and roadmap
- [How it's built](https://ajinkyabinwade-companybrain.netlify.app/architecture): the architecture, explained with diagrams

The source for both pages is in [`site/`](site/).

## Run it

Requires Python 3.10+. No `pip install` needed.

```bash
git clone https://github.com/abinwade/company-brain.git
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

## Deployment

Steps for hosting the write-up or the app are in [DEPLOY.md](DEPLOY.md).

## Notes

Built and extended by Ajinkya Binwade through iterative testing and feedback. The demo corpus (FIFA World Cup history, 1990–2026) is placeholder content chosen for variety, not the point — the retrieval, access control, versioning, and tool layer are all content-agnostic and would work unchanged on a real company's documents.
