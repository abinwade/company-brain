# Company Brain — a first prototype

A working prototype + design doc for a single place where Needletail's
GTM, Product, Engineering, G&A, and human-in-the-loop (HITL) operations
knowledge lives, can be queried to get work done, and can be built on by
anyone on the team.

Grounded in what Needletail actually is — an AI-powered, human-verified
dental insurance eligibility verification platform for DSOs, where a
multi-agent system calls payers/parses portals and a human specialist
reviews anything under a confidence threshold before it's written back
to a practice's PMS — because a knowledge system designed in the
abstract is worth less than one designed against the actual shape of
the business. The sample knowledge base (`data/`) and the retrieval
demo below are written in that voice; swap in real docs and this holds.

## TL;DR

- **Concept**: three layers — *Ingest* (pull knowledge from wherever it
  lives, normalize it, tag it), *Retrieve* (hybrid search over that
  knowledge, permission-aware), *Act* (a Q&A interface plus a tiny SDK
  so anyone can build a tool on top) — closed by a **feedback loop**
  where human corrections become first-class, high-trust knowledge, not
  just a fix to one answer.
- **Why the feedback loop is the headline feature, not a nice-to-have**:
  Needletail's actual product already runs on "AI proposes, human
  verifies, correction improves the system." The Company Brain should
  be the same loop applied to company knowledge — a verification
  specialist's correction about a payer quirk shouldn't just fix today's
  ticket, it should out-rank the stale doc for every future question,
  the same way it already updates the payer-quirk table in production.
  That's the one piece of this prototype I'd defend as *the* idea, not
  just a feature.
- **What's actually running**: ingestion, chunking, retrieval (TF-IDF +
  cosine, zero external dependencies), a Q&A engine with source
  citations, a working feedback→reindex flywheel, a 3-function tool SDK,
  and a chat UI + JSON API + CLI. All in stdlib Python, no API keys or
  infra required to run it. See [Running it](#running-it).
- **What's stubbed and why**: real connectors (Slack/Notion/Gong/PMS
  logs), real embeddings/vector DB, real auth/permissions, and an LLM
  synthesis step (wired but optional — falls back to extractive
  answers if no `ANTHROPIC_API_KEY` is set). These are exactly the
  pieces that are infrastructure-shaped, not idea-shaped — swapping
  them in doesn't change the architecture below, which is the point of
  building it this way.

## The three layers

```
 SOURCES                    INGEST                 STORE                  ACT
 ───────                 ───────────           ─────────────         ─────────────
 Notion / Confluence  ┐                                          ┌─▶ Chat UI (web)
 Slack channels       │   normalize            chunks +          │
 Gong call transcripts├─▶ + chunk         ─▶   metadata      ─▶──┼─▶ Slack bot / CLI
 PMS write-back logs  │   + tag (team,         (vector index         (same query API)
 GitHub / runbooks    │   sensitivity,          + entity graph)  │
 HR / Legal docs       ┘   freshness)                            └─▶ Tool SDK
                                  ▲                                   (@tool decorator —
                                  │                                   anyone builds a
                                  │      FEEDBACK LOOP                 5-line internal
                                  └──────────────────────────────      tool on top)
                            HITL correction ("Correct + explain")
                            becomes a high-trust chunk, ranked
                            above the doc it corrected
```

**Ingest.** Every source gets normalized into `(text, metadata)` chunks —
metadata carries `team`, `doc_type`, `sensitivity`, `updated`, and
`source_path`, because "who can see this" and "how stale is this" are
first-class facts about a piece of knowledge, not afterthoughts.
Chunking is at the section (H2) level: fine enough to cite precisely,
coarse enough to stay coherent as a standalone answer. In this prototype
`brain/store.py` parses local Markdown with a frontmatter block; in
production this is a set of connectors (Notion API, Slack export, a
webhook off PMS write-back events, git-synced runbooks) all normalizing
into the same shape.

**Retrieve.** `brain/index.py` is a from-scratch TF-IDF + cosine
similarity index — no numpy, no vector DB. This was a deliberate
same-day tradeoff, not an endorsement of TF-IDF for production (see
[Tradeoffs](#key-tradeoffs-and-why)). The interface —
`Index.search(query, k, team, sensitivity) -> [(chunk, score)]` — is
exactly what pgvector/Pinecone/a hybrid BM25+embeddings setup would
expose, so the swap is additive, not a rewrite. Retrieval is already
permission-aware in shape (filters on `team` and `sensitivity`) even
though the prototype doesn't have real auth behind it yet.

**Act.** `brain/qa.py` retrieves, then answers two ways: *extractive*
(stitch the top chunk(s) together with citations — always grounded,
zero cost, zero setup) or *generative*, only if `ANTHROPIC_API_KEY` is
set (ask Claude to synthesize a cited answer from the same retrieved
chunks, nothing else — same guardrail the eligibility-verification
product itself uses: an agent proposes, but it's not trusted blind).
`brain/tools.py` is the part that answers "lets any team member quickly
build small tools" directly: a `@tool` decorator registers a plain
function against the shared registry, and the CLI/HTTP API/(eventually)
a Slack bot all read from that one registry. Three example tools ship
(`payer_playbook`, `onboarding_checklist`, `pricing_lookup`) — each is
under 6 lines because that's the actual test of whether this is a real
platform: can a non-ML person on the Ops team write the fourth one
without asking Engineering.

## The feedback loop, concretely

A verification specialist correcting a payer quirk today only fixes
today's case. The loop this prototype implements: hit 👎 on a citation
in the chat UI, write what was actually wrong (not just "wrong" —
the SOP for this already exists internally, see
`data/hitl_ops/payer-call-sop.md`'s "Correction protocol"), and that
correction is immediately:

1. persisted (`brain/feedback.py` → `var/feedback.jsonl`, so it survives
   restarts),
2. wrapped as a first-class `Chunk` with `kind="correction"` and a trust
   multiplier of 1.6 (`brain/store.py::correction_chunk`), and
3. folded back into the live index (`qa.refresh_index()`), so the very
   next query on that topic surfaces the human-verified answer above
   the original doc.

Try it: `python3 -m brain ask "What special handling does Aetna need?"`
after running the example correction in [Running it](#running-it) — the
correction outranks every doc chunk because trust is a first-class
scoring factor, not just recency.

This is a prototype-scale version of what should, in production, be a
weekly-reviewed promotion step (per `data/hitl_ops/qa-escalation-guide.md`)
where durable corrections get promoted into the canonical doc, not just
left as an ever-growing pile of patches. I didn't build that promotion
workflow — see [Roadmap](#roadmap).

## Key tradeoffs and why

- **TF-IDF, not embeddings.** No numpy/sklearn/vector DB dependency
  means the prototype runs anywhere with plain `python3`, no `pip
  install`, no API key, no network. The cost: TF-IDF misses semantic
  matches with no shared vocabulary ("ortho lifetime max" vs "maximum
  benefit for orthodontics" mostly still works because of shared terms;
  true paraphrase wouldn't). Production wants hybrid search — BM25 or
  TF-IDF as a fast/free first pass, sentence-transformer or Voyage/
  OpenAI embeddings for semantic recall, reranked together. The
  `Index` interface here is shaped so that swap doesn't ripple upward.
- **Extractive-by-default answers.** An answer built only from retrieved
  text can't hallucinate a payer rule that isn't documented — which
  matters a lot more here than in a generic company wiki, since a wrong
  answer about e.g. discount authority or PHI handling has real
  consequences. Generative mode is additive and always falls back
  silently on any failure (missing key, timeout, rate limit) rather than
  erroring the whole request.
- **Section-level chunking over fixed-size windows.** Fixed 500-token
  windows are simpler but cut mid-thought and cite badly ("see chunk 14
  of doc.md" means nothing to a human). Section-level chunks are
  self-contained and citable by heading, at the cost of variable chunk
  size (a 3-line section and a 40-line section both become one chunk).
- **Trust as a first-class score multiplier, not a separate system.**
  Corrections could have lived in a totally separate "corrections
  database" queried after the main search. I made them literal indexed
  chunks with `trust=1.6` instead, so they compete directly in the same
  ranking as everything else and the mental model stays: one index, one
  ranking, trust is just another signal (alongside relevance and,
  eventually, recency/authority) — same as reconciliation-agent
  confidence scoring already treats trust as a weight, not a gate.
- **No real auth.** `sensitivity` and `team` filters exist and are
  enforced in `Index.search`, but there's no identity behind a request
  in this prototype — anyone hitting `/api/ask` can pass any `team`
  filter. This is the single biggest gap before this touches anything
  with real PHI-adjacent or restricted content (see
  `data/ga/hipaa-compliance-policy.md` — this exact system, if it ever
  indexed real case data, would itself become subject to that policy).
  Fixing it is an integration problem (SSO/Okta groups → filter), not a
  design problem, which is why I scoped it out of a same-day build
  rather than half-building it.

## What I'd prioritize next, in order

1. **Real connectors + a scheduled re-ingest**, starting with whatever
   two or three sources actually hold the most-asked-about knowledge
   today (my guess, unverified: Notion/Confluence for docs, Slack for
   the tribal knowledge that never made it into a doc, and the
   payer-quirk table itself, since it's already structured and already
   the thing HITL Ops and Engineering both need live). Freshness
   (`updated` metadata) should gate trust the same way corrections do —
   a 9-month-old pricing doc shouldn't outrank a 2-week-old one at equal
   relevance.
2. **Real auth**, because everything else compounds on top of it safely
   only once it exists — permission-aware retrieval today filters by a
   client-supplied `team` string, which is fine for a prototype and not
   fine for anything with restricted docs in it.
3. **Hybrid retrieval** (BM25 + embeddings + rerank) once the corpus is
   large enough that TF-IDF's recall gap actually shows up in practice —
   I'd rather validate that gap is real against real usage than
   pre-optimize it.
4. **The correction-promotion workflow** described in
   `qa-escalation-guide.md`: a weekly review surface where durable
   corrections get merged into the source doc (with the original
   author/owner in the loop) instead of accumulating indefinitely as
   patches. This is what keeps the "human corrections improve the
   system" story true at year two, not just week one.
5. **A Slack bot** on the same `/api/ask` and tool registry — the chat
   UI proves the concept, but the actual usage pattern for this kind of
   tool is almost always "ask it in the channel you're already in."

## Running it

No dependencies, no API key required.

```bash
cd company-brain

# ask from the terminal
python3 -m brain ask "What do I do if a Cigna case has a blank waiting period?"

# scope to a team
python3 -m brain ask "What's the escalation path for a PMS bug?" --team engineering

# see the tool SDK
python3 -m brain tools
python3 -m brain tool payer_playbook payer=MetLife

# start the chat UI + JSON API
python3 -m brain serve --port 8765
# open http://127.0.0.1:8765
```

Try the feedback flywheel end to end:

```bash
# a specialist corrects a stale/missing answer, with an explanation (not just "wrong")
python3 -m brain feedback "payer-call-sop::Payer-specific quirks worth knowing (living list — add to it)" down \
  --question "What do I do about Aetna eligibility checks?" \
  --correction "Aetna requires a secondary confirmation call for any group under 50 employees, even at 99% confidence — their portal data is unreliable for small groups specifically." \
  --team hitl_ops

# ask again — the correction now outranks the original doc
python3 -m brain ask "What special handling does Aetna need?"
```

(The same flow works from the chat UI: 👎 on any citation prompts for a
correction and reindexes live.)

Optional — real LLM-synthesized answers instead of extractive ones:

```bash
export ANTHROPIC_API_KEY=sk-...
python3 -m brain ask "..."   # now synthesizes via Claude, still cited, falls back silently on error
```

## Repo layout

```
company-brain/
  data/                   sample knowledge base (9 docs, 5 teams)
    gtm/  product/  engineering/  ga/  hitl_ops/
  brain/
    store.py              markdown → Chunk model (frontmatter + section chunking)
    index.py              stdlib TF-IDF + cosine retrieval
    qa.py                 ask() — retrieval + extractive/generative answer + citations
    feedback.py           HITL correction capture + persistence
    tools.py              @tool SDK + 3 example tools
    server.py             chat UI + JSON API (stdlib http.server, zero deps)
    cli.py / __main__.py  `python3 -m brain ...`
  var/feedback.jsonl      persisted corrections (created on first feedback)
```
