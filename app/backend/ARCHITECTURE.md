# social-media agentic RAG — pipeline reference

Exact description of what runs, in what order, with what parameters. Reflects the
code as of 2026-09-08 (2-agent consolidation: Scout replaces
Researcher+Planner+Retrieval Agent, Analyst replaces Synthesis+Verifier — see §7).

```mermaid
flowchart TD
  Q[User query + last 4 conversation turns] --> S[Scout - one turn]
  S --> B[begin tool call:<br/>resolved_query, route,<br/>route_confidence, date window]
  S --> SC{Scope filter<br/>intercepts each search call}
  SC -->|below floor| DROP[Dropped, logged]
  SC -->|kept| DISP[Concurrent tool dispatch]
  DISP --> EV[Evidence regrouped by subquery_id,<br/>capped per subquery]
  EV --> EXP[Truncated text auto-expanded<br/>from Postgres]
  EXP --> RENDER[Evidence block rendered ONCE,<br/>sequentially numbered]
  B --> VT[Automatic volume_trend<br/>from resolved_query]
  B -->|route=chitchat| CC[Static CONVERSATIONAL_REPLY<br/>no LLM]
  B -->|route=listing<br/>confidence=high| DA[direct_answer<br/>no LLM call]
  B -->|route=listing<br/>confidence=low| AN
  RENDER -->|route=analysis| AN[Analyst - one call]
  AN --> CHK[citation_check: strip any<br/>out-of-range n marker]
  CHK --> SCRUB[Deterministic citation-ID scrub]
  SCRUB --> NQ[notable_quotes enriched<br/>with real evidence text]
  NQ --> A[Final answer + citations<br/>+ notable_quotes + volume_trend]
  DA --> A
  CC --> A
```

## 1. End-to-end sequence

1. **Frontend** sends `{query, session_id, debug}`. History is server-owned
   (`app/session_store.py`, sliding window, last 3 turns), capped again to 4 turns /
   400 chars per message inside Scout regardless of what's stored.
2. **Scout** (1 LLM call, main tier, **1 model-visible tool**) resolves history into a
   self-contained `resolved_query`, decides the route, and — unless chit-chat —
   emits the whole **retrieval plan** as `begin.searches`. The harness maps that plan
   onto search tool calls (`scout.py::_calls_from_plan`) and dispatches them
   concurrently (`agents/tool_dispatch.py`), not one at a time. See §2.1a for why the
   plan lives in the tool ARGUMENTS rather than as separate tool calls.
3. Scout's `begin` tool call carries the pipeline-wide decisions that used to
   need a separate Researcher+Planner round-trip: `resolved_query`, `route`
   (`chitchat`/`listing`/`analysis`), `route_confidence` (`high`/`low`, step 6b),
   and an optional `start_date`/`end_date` window.
   It can't be forced by the LLM API (`tool_choice` is hardcoded `"auto"` in the
   underlying framework) — its presence is validated post-hoc, with one repair retry,
   then a hard failure.
4. Each search call's `semantic_query` is compared to `resolved_query` by cosine
   similarity **before it executes** (not before a separate retrieval round, since
   there isn't one) — anything below `RESEARCHER_SCOPE_MIN_COSINE` (default **0.30**)
   is dropped and logged. If every call drops, or `route != "chitchat"` produced zero
   search calls at all, the harness fails open with a synthetic
   `search_all_platforms(resolved_query)` call rather than running on no evidence.
5. Evidence is **regrouped by `subquery_id`** and capped **per subquery**
   (`MAX_EVIDENCE_PER_SUBQUERY=27`), then any item whose text was truncated at the
   tool layer gets its full text re-fetched from Postgres
   (`retrieval/evidence.py::expand_truncated`) for the small number of items that
   survive to this point.
6. The evidence block is rendered **once**, with a single sequential number across
   the whole block as each line's citation marker — not per-subquery, and not a
   citation list the model writes itself (§6).
6b. **Route escalation.** `begin` also carries `route_confidence`
   (`"high"`/`"low"`). `orchestrator.py::_effective_route()` promotes a
   **low-confidence `listing` to `analysis`** — a bare listing is the one route that
   answers with no reasoning applied at all, so an unsure listing is the expensive
   mistake. The response's `route` field reports the *effective* route; the original
   sits in `run_stats["routing"]` alongside `escalated`.
6c. **The date window reaches the SQL via a ContextVar**, set once in
   `scout.run_scout` and read by `keyword_search.py`, `retrieval/evidence.py` and
   `tools/author_tools.py`. It crosses TWO thread-pool boundaries, each of which must
   propagate it explicitly or it silently reverts to "no filter":
   `tool_dispatch.py::dispatch_tool_calls` (one `contextvars.copy_context()` per
   task, taken in the calling thread) and `pipeline.py`'s per-platform fan-out
   (`snapshot()`/`apply()`). See `query_scope.py`'s docstring — boundary 1 was
   missing for one cycle, which left every date filter inert while `sql_filter`'s own
   tests stayed green because they never crossed a thread.
7. **Automatic volume trend**: independent of the route or of what Scout actually
   searched, `orchestrator.py::_build_volume_trend()` always runs one deterministic
   trend query keyed on `resolved_query` (§5) — `get_volume_trend` is no longer a
   tool any agent can call at all.
8. `route == "chitchat"` → the static `CONVERSATIONAL_REPLY`
   (`direct_answer.py`), no further calls — used regardless of whatever text Scout's
   own turn produced, since one completion reliably emitting both a tool call and
   freestanding prose is model-dependent and unverified.
9. `route == "listing"` **at `route_confidence: "high"`** → `direct_answer.py`
   formats a cited listing with **no LLM call** and the run ends. At
   `"low"` it is escalated to `analysis` (step 6b) and never reaches here. An
   empty result set returns `direct_answer.NO_RESULTS_REPLY`, **not**
   `CONVERSATIONAL_REPLY` — returning the greeting for a genuine "found nothing"
   read as though the question had not been understood.
10. `route == "analysis"` → the **Analyst** (1 call) writes a reasoned,
    evidence-bounded answer, referencing the evidence block's own numbering
    directly. `citation_check.py` strips any `[n]` marker that doesn't resolve to a
    real evidence item (a plain deletion, not a repair call — see §6). A
    deterministic scrub then replaces any raw platform ID/URL still echoed inline
    with the correct marker, and `notable_quotes` is enriched with the real evidence
    text.

LLM calls: **1** for chit-chat, **1** for a confident listing, **2** for an
analytical query (and for a low-confidence listing, which escalates). Add **1** if
Scout's `begin` call is missing and needs its one repair retry; the Analyst's
`run_structured` can add up to **2** more on contract-validation retries, so the
true worst case is **5**. Down from 3/3/5 in the previous 3-agent design.

## 2. Agents — 2, one of them conditional

Both via `agents/llm_client.py`'s main tier — the fast tier that used to serve the
Researcher/Planner has no remaining caller now that Scout absorbs both jobs in one
call and needs the stronger model for history resolution. Both run `max_iter=1`
with `auto_save_chat_history=False`; **that pairing is deliberate** — Yukta's
`Chat`-backed dynamic token budget otherwise overrides the explicit `max_tokens`.

| Agent | File | Tools | max_tokens | temp | Output |
|---|---|---:|---:|---:|---|
| Scout | `agents/scout.py` | **1 visible / 16 registered** | 2500 | 0.2 | `Begin` (tool args, incl. the plan) + harvested evidence + per-subquery notes |
| Analyst (gated) | `agents/analyst.py` | 0 | 4000 | 0.2 | `Analysis` |

**JSON-contract enforcement** for the Analyst is in `agents/json_utils.py`, unchanged
from the previous design: parse raw text (strip fences, fall back to the outermost
`{...}`), validate against the Pydantic schema, retry with a corrective message on
failure, 3 attempts total. Scout's `begin` contract is validated differently, since
its output arrives as tool-call arguments, not JSON text — see §2.1.

### 2.1 Scout — one turn, three jobs

Scout does what the Researcher, Planner, and Retrieval Agent used to do separately:

- **History resolution** (was the Researcher's job, and still the only place
  conversation history is read at all): `resolved_query` must stand completely on
  its own, every pronoun and implicit reference resolved.
- **Routing** (was the Planner's `needs_analysis` boolean, now a 3-way
  `Literal["chitchat", "listing", "analysis"]`): a boolean covered two different
  things — a listing that still needs evidence, and chit-chat — and only worked
  because retrieval always ran regardless. Scout can legitimately issue zero
  searches for "hello", so chit-chat needs its own route.
- **Author-scoped retrieval** (no predecessor - this dimension did not exist):
  three tools in `tools/author_tools.py` filter on the platform's `author_col`
  rather than matching text, because the `search_*` tools scope by platform and
  date only. See §3. Each resolves the account name itself and reports what it
  resolved to, since `max_iter=1` rules out a discover-then-fetch turn.
- **Retrieval** (was the Retrieval Agent's job): Scout calls search tools directly,
  with its own `semantic_query`/`keyword_query`/`subquery_id` per call — there is no
  longer a separate Planner producing plan arguments for a Retrieval Agent to copy
  verbatim.

`begin`'s presence can't be enforced by the API (`tool_choice` is hardcoded
`"auto"` in the underlying framework — verified by reading the vLLM client
directly). Missing → one repair retry with a corrective prompt, reset
conversation; still missing → `ScoutBeginMissingError`, mapped to a `"scout"` stage
failure.

Decomposition guidance carried over from the deleted Researcher's prompt (bilateral
questions get reciprocal angles, causal questions split claims from attribution,
ambiguous acronyms get their own resolving subquery) lives in Scout's system prompt
now, budget-capped at `RESEARCHER_MAX_SUBQUERIES` (3) subqueries and
`MAX_TOOL_CALLS_PER_TURN` (4) total search calls per turn — calls beyond the cap
are dropped deterministically, no retry.

**Scope filtering** moved from a pre-retrieval subquery gate to intercepting each
search tool call before it executes — same drift-guard rationale as the deleted
`researcher.py::enforce_scope` (low floor by design: a good reciprocal-branch
subquery is *supposed* to sit far from the main query in embedding space), just
applied where Scout, not a separate Researcher, is the one deciding what to search
for.

**Concurrent tool dispatch** (`agents/tool_dispatch.py`): the underlying agent
framework dispatches one turn's tool calls in a plain sequential loop —
`enable_parallel_tools` is stored on the config object but never read anywhere in
its `Agent.run()`. `tool_dispatch.py` bypasses that loop entirely: it calls the LLM
client directly to get the raw tool calls, lets the caller (Scout) filter/cap/
scope-check them, then dispatches the survivors through a `ThreadPoolExecutor`
calling the same `execute_tool()` method the framework's own sequential loop would
have called one at a time.

### 2.1a Why the retrieval plan lives inside `begin`

Scout was designed to emit `begin` PLUS one search tool call per angle in a single
turn. Measured against the configured model (`gemma-4-26b-a4b-it`) it emits `begin`
and nothing else in **26 of 26 runs**, so every non-chitchat query fell through the
fail-open in `run_scout` to a single synthetic `search_all_platforms(resolved_query)`.
Silently, and on 100% of traffic, that discarded:

- subquery decomposition and every piece of decomposition guidance in the prompt;
- any `keyword_query` distinct from `semantic_query` (the synthetic call sets both to
  `resolved_query`, so the OR-joined tsquery receives a whole sentence);
- the cosine scope filter (one synthetic call, compared against itself);
- all three author tools, i.e. the entire author dimension;
- the purpose of concurrent dispatch, which only ever had one call to dispatch.

**Prompting does not fix this.** The model only emits multiple tool calls when the
system prompt AND every tool schema are trivially short. Every configuration with any
real component produced exactly one call: real prompt + 16 real tools; real prompt + 2
real tools; short prompt + real tools; a catalog-size sweep at 2/5/8/11/16 tools; and
two rewordings of `search_all_platforms`'s description, including deleting its "do NOT
also call the individual tools" clause outright. Only short-prompt + hand-written
short schemas reached 2 calls.

So the plan moved to where the model reliably answers. `begin` gained a `searches`
array (`schemas.SearchPlan`), verified at **18/18 runs** producing a valid plan, and
`scout.py::_calls_from_plan` maps each entry back onto the tool-call shape the rest of
the pipeline already consumes:

| plan entry carries | dispatched tool |
|---|---|
| `channel` | `get_youtube_comments_for_channel` |
| `author` + `platform` | `get_content_by_author` |
| `platform` only | `search_<platform>` |
| neither | `search_all_platforms` |

Everything downstream — the scope filter, the per-turn cap, `dispatch_tool_calls`,
`_assign_subquery_ids`, `_harvest`, regroup/cap/expand — is unchanged, because it
already spoke this shape. Measured over `eval/eval_set.jsonl` (25 cases): 25 searches
planned, 24 dispatched, 0 missing-`begin`, 24/24 carrying a distinct `keyword_query`,
chitchat planning zero, one fail-open.

Consequences worth knowing:

- **Only `begin` is advertised** (`scout.py::_model_visible_tools`). The other 15 stay
  REGISTERED so `execute_tool()` can resolve the plan's calls by name; they are simply
  no longer described to the model, which drops ~15,300 of 17,283 characters of tool
  schema from every Scout call at zero behavioural cost.
- **`route="chitchat"` now skips retrieval entirely** rather than fanning out and
  having the orchestrator discard the results.
- **The fail-open is counted** in `run_stats` (`planned_searches`,
  `dispatched_searches`, `failed_open`). It firing unnoticed on every query is the
  actual lesson here.
- `list_authors` left the model surface with the other tools, which also removed the
  phantom empty subquery it produced (no `subquery_id`, no `evidence` key).
- An `author` with no `platform` cannot be honoured, so it degrades to a
  cross-platform search AND emits a `author_filter_unavailable` note — an unqualified
  search for an account name returns posts that MENTION it, and silently substituting
  that is the bug the author dimension exists to fix.

### 2.2 Analyst — Synthesis and Verifier merged, via schema not prompt concatenation

The Analyst writes a reasoned answer AND applies the discipline the Verifier used
to apply in a second pass, in one call. Two things make that safe rather than just
cheaper:

- **Evidence-block numbering** (§6): the model references `[n]` directly into the
  evidence block's own sequential numbering. It never writes a `Citation` object
  (`platform`/`pk`/`url`/`author`/`timestamp`) itself, so it structurally can't
  fabricate one — the harness builds every `Citation` from evidence it already has.
  The one failure mode left (an out-of-range `[n]`) is fixed by deletion, not a
  repair call.
- **Platform quirks are unambiguous in the render layer** (§8) instead of prose
  instructions the model might miss.

`evidence_sufficiency` (`"sufficient"`/`"thin"`/`"insufficient"`) gives the Analyst
a path the previous design lacked: previously the Verifier could only soften an
answer, so a thin-evidence query still produced a heavily-softened but
authoritative-sounding reply. `"insufficient"` short-circuits to stating plainly
what's missing rather than synthesizing a conclusion the evidence doesn't support.

**Accepted, deliberate loss**: an independent adversarial re-read of the draft. A
second model instance with no stake in what was written is genuinely better at
catching overconfidence than the same call checking itself. `evidence_sufficiency`
is the harness's main lever against that; there is no measured data (no reachable
live stack at the time of this rewrite) confirming it's an adequate substitute.

## 3. Tools — 1 model-visible, 15 harness-dispatched

| Tool | Parameters | Behavior |
|---|---|---|
| `begin` | `resolved_query*`, `route*`, `route_confidence*`, `searches*`, `start_date`, `end_date` | No-op recorder — Scout's own arguments are read directly, not this call's return value. `route_confidence` (`high`/`low`) drives the escalation in §1 step 6b. Note the deliberate asymmetry: it is `required` in the **tool schema** (so the model answers it honestly) but **defaulted** to `"high"` on the `Begin` pydantic model, so an omitted value degrades to no escalation instead of burning a validation retry |
| `search_<table>` (×10: facebook, instagram, pinterest, reddit, snapchat, telegram, linkedin, twitter, youtube_comments, youtube_videos) | `semantic_query*`, `keyword_query`, `top_n` (default 8, cap 10), `subquery_id` | Hybrid search scoped to one table, `top_k_per_source=30` |
| `search_whatsapp_posts` | same | **Short-circuits** — the table holds no rows; never touches Postgres |
| `search_all_platforms` | same, `top_n` default/cap = `MAX_EVIDENCE_PER_SUBQUERY` | **Fans out to all 10 platforms concurrently**, then merges under a per-platform quota — see §4.1. The recommended default; the prompt tells Scout not to call the ten individual tools instead (sequential-within-a-turn dispatch is now concurrent regardless, but fanning out 10 scoped searches is still ~10× the FAISS/Postgres load of one `search_all_platforms` call) |
| `get_content_by_author` | `platform*`, `author*`, `semantic_query`, `keyword_query`, `top_n`, `subquery_id` | Filters on the platform's `author_col` instead of matching text. The `search_*` tools filter by platform and date ONLY, so an account name lands in the embedding/tsquery as *content* — "what has X posted" returned posts merely *mentioning* X. Resolves the name itself (exact substring, then a leading-prefix retry) because Scout runs `max_iter=1`, which makes a discover-then-fetch flow structurally impossible in one turn. Lifts `max_per_author`/`max_per_platform`, since the default 3 would truncate one account's whole feed |
| `get_youtube_comments_for_channel` | `channel*`, `semantic_query`, `keyword_query`, `top_n`, `subquery_id` | Two-hop: `youtube_videos.channel_name` → `video_id`s → `youtube_comments`. Keeps the per-author cap, because here the "authors" are individual commenters. The date scope applies to the **comments**, not the videos. `get_content_by_author(platform='youtube_comments')` is a different question — it filters by the *commenter* |
| `list_authors` | `platform*`, `name_contains`, `limit` | Which accounts a platform actually covers, and a spelling check. Returns `{authors: [{author, count}]}`, no `evidence` key |
| `get_full_content` | — | **No longer model-visible.** Was: untruncated text + metadata for one citation. Now: the harness calls the equivalent SQL directly after final selection (`retrieval/evidence.py::expand_truncated`) for whichever items were actually truncated — deterministic, no LLM discretion needed |
| `get_volume_trend` | — | **No longer model-visible.** `orchestrator.py::_build_volume_trend()` already computes this unconditionally from `resolved_query`; `begin`'s `start_date`/`end_date` give it what it needs. Still analytics metadata, never a scored evidence item, when computed |

All search tools are thin wrappers over one `_search_normalized()` parameterized off
the `PLATFORMS` registry — there is no per-platform field-mapping code. Quirks live as
fields on `PlatformSpec`, deliberately not a parallel `PLATFORM_QUIRKS` dict (two
registries over the same platforms would drift).

## 4. Deterministic retrieval pipeline

**Unchanged by the 2-agent consolidation** — this whole layer sits underneath the
agent stages and none of it moved. Two entry points in `retrieval/pipeline.py`:

- `retrieve_for_subquery()` — one platform (or an explicit list). Steps 1–9 below.
- `retrieve_across_platforms()` — every platform, concurrently. §4.1.

### 4.1 Cross-platform fan-out

Used by `search_all_platforms`, which is the default tool for any subquery not tied to a
specific platform.

1. Embed once (`embed_query` is `lru_cache`d, so the branches share one HTTP call).
2. **Fan out per platform, concurrently**: for each of the 10 tables, scoped
   `vector_search` + `keyword_search` + `fuse_rrf`. The two halves fail
   **independently** per platform — an unreadable FAISS index no longer silently
   discards that platform's keyword results too.
3. Barrier, then **globally re-sort** the concatenated results by `rrf_score` before
   diversity capping — each platform's slice arrives sorted, but the concatenation
   is not, and an unsorted list would fill the candidate pool from whichever platforms
   happened to be concatenated first.
4. Platforms returning nothing **drop out silently** — no "found nothing on
   Pinterest" reaches the evidence block, the prompts, or the answer.
5. **One merged** content fetch + rerank over the union (steps 5–8 of §4.3).
6. Final selection under a **per-platform quota** (§4.2).

*Why not one unscoped search.* `retrieve_for_subquery(platforms=None)` takes a single
**global** top-k from the combined index. `youtube_comments` and `telegram` together
hold the large majority of the ~105k-vector corpus, so that global cut structurally
excluded low-cardinality platforms like snapchat (~10 vectors) and pinterest (~77) — a
broad question came back answered from one or two sources.

*Why one rerank rather than ten.* Scores from separate rerank calls aren't comparable, so
per-platform reranking would make the cross-platform merge meaningless. One call also
costs one round trip to the shared bge-m3 host instead of ten.

*Why the fan-out must be bounded.* `retrieval/db.py`'s pool is
`ThreadedConnectionPool(minconn=2, maxconn=16)` and `getconn()` **raises** when exhausted
rather than waiting. An unbounded fan-out across Scout's (up to 4) concurrent search
calls would put too many branches on a 16-connection pool. A **single module-level
`ThreadPoolExecutor`** (`RETRIEVAL_FANOUT_WORKERS=9`) is therefore the ceiling: branches
from different calls queue against each other rather than multiplying. Tasks never
submit back into it, so there is no deadlock path.

*Why the fan-out can't live at the agent-turn level either.* The underlying agent
framework's own tool-call loop is sequential (`agent.py`'s `execute_tool()` call
sites sit inside a plain `for` loop; the batch method that does have a parallel
path is never invoked). `agents/tool_dispatch.py` exists specifically to bypass that
— see §2.1 — but the retrieval-side fan-out bound above is independent of it and
still needed regardless of how many of Scout's own tool calls run concurrently.

### 4.2 Per-platform quota

`evidence.py::_select_with_platform_quota()` caps how many items one platform contributes
to the final pack. The ceiling is
`max(PER_PLATFORM_QUOTA, ceil(top_n / platforms_with_hits))` (default `PER_PLATFORM_QUOTA=3`),
so it resolves to the quota when many platforms have evidence and scales up when few do
— one platform taking a large share is then proportional to how little breadth existed,
not dominance.

The ceiling is **hard**: there is deliberately no "fill remaining budget from leftovers"
pass. An earlier version had one and it silently defeated the mechanism — the dominant
platform was capped by the quota, then handed the leftover slots by the fill anyway.
Leaving budget unused is correct when the evidence isn't there.

This is separate from `MAX_PER_PLATFORM` (default 25), which bounds the candidate pool
reaching the reranker (`CANDIDATE_POOL_SIZE=180`). A pool-level cap cannot help when it
exceeds the output budget — which it did before this quota existed.

### 4.3 Single-platform chain

`retrieve_for_subquery()`, once per tool invocation:

**Step 1 — Embed.** `semantic_query` → bge-m3, 1024-dim, `lru_cache(512)` on exact text.

**Step 2 — Vector search.** FAISS `IndexIDMap2(IndexFlatIP)` (cosine via L2-normalized
vectors), one combined index over all 10 tables. For a requested platform set totalling
≤ `PARTITION_MAX_VECTORS` (default 5000), a **dedicated sub-index** is built by
reconstructing those rows and searched exhaustively — exact by construction. Larger sets
over-fetch (`min(max(top_k*8, 200), ntotal)`) then post-filter.
*Why:* snapchat holds ~10 vectors of ~105k and pinterest ~77, so under a
global-top-k-then-filter approach their own search tools returned **nothing** even when
relevant content existed.

**Step 3 — Keyword search.** `ts_rank` over the `text_search` GIN index using
`websearch_to_tsquery`, with the query built by `retrieval/tsquery.py::build_tsquery()`,
which **OR-joins** every term (deduplicated, quoted phrases kept intact, capped at 32
terms). *Why:* `plainto_tsquery` ANDs every term, so a 4–6 term keyword query required
all of them in one short social post — the keyword half returned nothing for most
subqueries and hybrid retrieval silently collapsed to vector-only. **Swapping in
`websearch_to_tsquery` alone does not fix this** — it also ANDs unquoted whitespace.
Precision survives ORing because `ts_rank` still ranks all-terms-present documents
highest; `ts_rank` is normalized **per table** before the global merge, since raw values
aren't comparable across tables with different document-length distributions.
Text-search config is selected per row from the platform's `language` column
(snapchat, telegram, twitter carry one), falling back to `simple` for sentinels
(telegram stores the literal string `"unknown"`) and unstemmable languages (Hindi and
other Indic languages have no bundled Postgres stemmer, so `simple` is correct for them,
not a degraded fallback). The other 7 platforms keep `english` on the query side —
unchanged behavior. **Known limitation:** `text_search` is a generated column with a
fixed config baked in at write time, so this fixes the *query* side only — full
per-language search needs a migration that regenerates the column itself.

**Step 4 — RRF fusion.** `k=60`, `score += 1/(60+rank)` per source list, deduped on
`(table, pk)`, `source_ranks` retained.

**Step 5 — Content fetch.** One `SELECT … WHERE pk = ANY(...)` per table, pulling only
the optional columns that platform actually has.

**Step 6 — Diversity caps.** Walking fused order: ≤ `MAX_PER_AUTHOR` (3) per
`(table, author)` **and** ≤ `MAX_PER_PLATFORM` (25) per table, up to
`CANDIDATE_POOL_SIZE` (180 — sized so the reranker sees ~20 candidates per platform in a
10-way fan-out, not ~11 at the old 100). Empty-text rows dropped. Rows with a blank/NULL
author each get their **own** bucket — every sampled reddit row has a NULL author, and
bucketing them together capped the whole platform at 3.

**Step 7 — Rerank.** bge-m3 `/v1/rerank`, ≤2000 chars per doc. Every candidate is
**seeded** with its normalized RRF score first and rerank results overwrite that seed,
so a candidate missing from the response keeps real relevance instead of falling to
`0.0`. A short response is logged loudly; a dead reranker degrades to RRF ordering.

**Step 8 — Recency blend.** `recency = 0.5 ** (age_days / RECENCY_HALF_LIFE_DAYS)`
(default 10 days), missing timestamp → neutral `0.5` (`RECENCY_NEUTRAL_SCORE`);
`final_score = (1-RECENCY_WEIGHT)*relevance + RECENCY_WEIGHT*recency` (default weight
0.25). Both constants are env-tunable — note a 60-day-old post lands near 0.015 at the
default half-life, aggressive for an archival corpus.

**Step 9 — Cut to `top_n`**, assign `evidence_rank`; cross-platform search additionally
applies the per-platform quota (§4.2) at this step.

**Step 10 — Regroup + cap per subquery** (`retrieval/pipeline.py::regroup_by_subquery` +
`cap_per_subquery`, cap default `MAX_EVIDENCE_PER_SUBQUERY=27` — sized for ~3 per
platform × ~9 platforms; raised from an earlier 15, which couldn't represent that many
platforms at all).

**Step 10b — Expand truncated text.** `retrieval/evidence.py::expand_truncated()`
re-fetches full text from Postgres for any of the (small number of) final items whose
text was cut by the tool layer's `evidence_text_cap` before reaching this far — the
harness-invoked replacement for the old model-callable `get_full_content` tool (§3).

**Step 11 — Render once, numbered** (`agents/evidence_format.py`), text capped at
`EVIDENCE_TEXT_CAP` (300 chars pre-expansion), whole block capped at
`MAX_EVIDENCE_BLOCK_CHARS` (45000 chars, ~11–12k tokens). Each line gets one sequential
number across the whole block as its leading `[n]` — see §6 for why. Analytics render in
their own section, never as evidence lines, so they can't be cited as a source.

**Step 12 — Citation ID scrub.** Bracketed raw ids always replaced; bare ids only when
≥10 chars, so a reddit pk of `97` can't turn "97% of users" into "[1]% of users". Kept
as a backstop even though the Analyst structurally can't fabricate a raw-id citation
under the new numbering scheme (§6).

## 5. Volume trend — automatic, not agent-dependent

`orchestrator.py::_build_volume_trend()` runs once per query (any route, not just
`analysis`), **independent of what Scout actually searched** — `get_volume_trend` is
no longer a tool any agent can call at all (§3). It is enrichment, not the answer — a
failure here degrades to `volume_trend: null` rather than failing the query.

- **Keyword**: `begin.resolved_query`, falling back to the raw user query if empty.
  Scout's `resolved_query` already IS the single coherent topic phrase the old
  Planner's `central_scenario` used to approximate, so there's no separate fallback
  chain needed anymore.
- **Date window**: `begin.start_date`/`begin.end_date`, when Scout set one.
- **`growth_rate_pct`** (`tools/analytics_tools.py::compute_growth_rate_pct`): percent
  change between the first and second half of the returned day-bucket range. Not a
  general trend statistic — it's a split of whatever window the keyword's matches
  actually span, which is usually where the real activity is concentrated. Returns
  `null` for <2 day-buckets or a zero-count first half (a percentage against zero is
  undefined, not "infinite growth").
- Response shape: `{keyword_query, total_matches, daily_totals, daily_bucket_count,
  growth_rate_pct, by_platform_totals}`, always present in `QueryResponse.volume_trend`
  (`null` for a pure conversational message, or if the trend query itself failed).

## 6. Citation numbering — the evidence block's own, not model-authored

The previous design had Synthesis/Verifier author their own `citations: list[Citation]`
array and reference `[n]` into *that self-written list* — exactly the surface where a
model can transcribe a wrong `pk`/`url`/`author`. The evidence block now carries ONE
sequential number across the whole block as each line's leading `[n]` (moving the
item's own metadata into parens so the two conventions can't be confused). The Analyst
references those numbers directly; the harness builds the final `Citation` objects
itself by looking each referenced number up against evidence it already has
(`analyst.py::_build_citations`) — the model never writes a citation object at all.

- `citation_check.py::find_invalid_markers()` catches the one failure mode left: a
  hallucinated number, or one past where the block got truncated. The fix is a plain
  deletion (`strip_markers()`) — removing a marker only changes which source backs a
  claim, never the claim's own text, so no repair LLM call is needed for this.
- Numbers actually used get **renumbered** to a contiguous 1-based sequence in the
  final answer (`analyst.py::_build_citations`'s `remap`) — the evidence block's
  numbering can be sparse (e.g. citing `[3]` and `[15]` out of 40 rendered items), but
  the client-facing `citations` array and its `[n]` markers must be contiguous from 1.
- `notable_quotes` are addressed by `(platform, pk)` directly (`schemas.py::QuoteRef`),
  not by index into a citations list — the model picks WHICH item stands out; it does
  not write the quote text itself. `analyst.py::_enrich_notable_quotes` looks the
  `(platform, pk)` up against the real evidence and attaches the actual text, dropping
  the quote entirely on a lookup miss rather than falling through to a paraphrase.
- The `route == "listing"` (`direct_answer.py`) path builds its own citations directly
  from evidence with no LLM involved at all, numbered the same way (contiguous from 1
  in appearance order) for response-shape consistency.

## 6a. Retrieval notes — why a bucket is empty

A tool's own `stats` payload used to be discarded: `scout.py::_harvest` read only
`payload["evidence"]`. That collapsed three different empty results into one answer
reading "no evidence was retrieved", which asserts the third:

1. the account NAME never resolved (a typo, or simply not in the corpus),
2. the account resolved but has nothing indexed (an empty feed),
3. the corpus genuinely holds nothing on the topic.

`author_tools.py::_not_found` distinguishes them and `_harvest` now keeps that as
`stats["subquery_notes"]`, keyed by subquery_id, which the orchestrator hands to
whichever route runs:

- **analysis** — `evidence_format.describe_retrieval_note()` renders it as a
  parenthesised line with **no `[n]` marker**, so it sits on the metadata side of the
  §6 convention and is structurally uncitable. It is deliberately factual only; what
  to *do* about it lives in the Analyst's system prompt, not restated inside the
  evidence block where it would read as data.
- **listing** — `direct_answer._note_sentence()` renders the same note dict in plain
  prose, since that route has no model between the note and the reader.

`_assign_subquery_ids()` is the single source of truth these are keyed on. That
mapping was previously derived in three places that disagreed: `_build_subqueries`
synthesized `sq_N` for a call the model gave no `subquery_id`, while `known_ids`
accepted only model-supplied ids — so a synthesized id existed on the `Subquery` but
was rejected during harvest, and that call's evidence was attributed to `None` and
rendered under no section at all. A synthesized id also never shadows a
model-supplied one, which would silently merge two subqueries into one bucket.

## 7. What changed in the 2-agent consolidation

The previous design ran 3 always-run stages (Researcher, Planner, Retrieval Agent)
plus 2 gated ones (Synthesis, Verifier) — 5 LLM calls for an analytical query, 3 for
everything else. This rewrite:

- **Researcher + Planner + Retrieval Agent → Scout** (§2.1): history resolution,
  routing, and tool calls collapse into one turn. The Planner's output used to be
  tool arguments (`semantic_query`/`keyword_query`/`subquery_id`) the Retrieval Agent
  just copied verbatim — a round-trip spent producing arguments for another
  round-trip. Scout emits the tool calls directly instead.
- **Synthesis + Verifier → Analyst** (§2.2): one call writes a reasoned answer with
  the numbering scheme in §6 removing the citation-fabrication surface the Verifier
  used to exist partly to catch, and `evidence_sufficiency` giving the pipeline a way
  to say the evidence doesn't answer the question, which the old design lacked.
- **`needs_analysis: bool` → `route: Literal["chitchat", "listing", "analysis"]`**:
  the boolean conflated two different things (a listing that still needs evidence,
  and chit-chat) and only worked because retrieval always ran regardless of which one
  it was. `needs_analysis` is kept in the API response (derived from `route`) for
  client compatibility.
- **`get_full_content`/`get_volume_trend` dropped from the model-visible tool list**
  (§3): both became harness-invoked, deterministic steps instead — `expand_truncated`
  (§4.3 step 10b) and the always-on trend computation (§5).
- **Concurrent tool dispatch within one turn** (`agents/tool_dispatch.py`, §2.1): a
  hard prerequisite for the merge — without it, Scout's one turn calling several
  search tools would be a serial regression versus the old design's per-subquery
  parallel Retrieval Agent calls.
- **Deleted outright, no dual-mode flag kept**: `researcher.py`, `planner.py`,
  `retrieval_agent.py`, `synthesis.py`, `verifier.py`, and their schemas
  (`ResearcherContract`, `PlannerContract`, `SubqueryToolPlan`, `SynthesisAnswer`,
  `VerifiedAnswer`).
- **Accepted as a known, unmeasured tradeoff**: no live Postgres/vLLM/Phoenix host
  was reachable while building this, so the quality-preservation claims above are
  reasoned, not measured. `eval/run_baseline.py` (unchanged in purpose, retargeted to
  `scout.run_scout`/`analyst.analyze`) exists to close that gap once someone with
  stack access runs it.

## 8. Data-quality flags carried into the evidence block

Metadata coverage is uneven, and the difference between "not measured" and "zero"
changes the answer. Verified against real rows and surfaced explicitly in
`evidence_format.py::_metadata_suffix()` (more of this now lives in the render layer
itself, rather than as prose instructions to the Analyst — see §2.2):

**Four of these claims were re-measured against live data and were WRONG.** The
registry is hand-written prose about a database that keeps changing, so the corrected
values below carry their measurement; see §8a for the ones that changed.

| Flag | Platforms | Meaning |
|---|---|---|
| `engagement=not-tracked-on-this-platform` | reddit (no columns at all) | Absence of measurement — **not** zero reach. No longer snapchat: it has four populated metrics |
| `ts=SCRAPE-TIME-NOT-POST-TIME` | *(none currently)* | For a platform whose stored timestamp measures collection, not posting. No longer reddit — see §8a |
| `ts-precision=date-only` | linkedin, snapchat | Midnight-normalized dates; the `ts=` value itself is rendered date-only (`_display_timestamp` strips the fake time-of-day), not just flagged |
| `thin-corpus-platform` | pinterest (~77 vectors), snapchat (~10) | A quiet result reflects a small corpus, not a quiet topic |
| `url=parent-video-not-comment-permalink` | youtube_comment | The citation URL opens the video the comment is on, not the comment itself |
| `transcript-keyword-searchable-not-embedded` | youtube_video | A transcript hit matched on keywords, not semantic similarity |
| language omitted rather than shown | telegram (`"unknown"` sentinel) | A sentinel value is dropped rather than rendered as `lang=unknown` |

## 8a. Corrected registry claims, and the evidence projection

Measured against live `shaktidb_social`; each replaced a comment asserting the
opposite. All are `models/platforms.py` values — no schema change.

| Claim | Was | Measured | Effect while wrong |
|---|---|---|---|
| reddit `timestamp_is_estimated` | `True` ("`posted_at` matches `scraped_at` to the microsecond") | `posted_at` populated on 30,748/31,531 rows; **0** match `scraped_at` | Exempted the largest text corpus from date filtering entirely, and told the Analyst never to make a temporal claim about it |
| snapchat `has_engagement_signal` | `False` ("every sampled row NULL") | comments 10,862 · likes 7,115 · views 4,295 · shares 4,124 of 11,071 | Rendered `not-tracked-on-this-platform`, which the prompt reads as absence of measurement and refuses to compare |
| snapchat `timestamp_precision` | `exact` | 10,869 of 10,869 populated timestamps are exactly midnight | Rendered a fabricated time-of-day |
| pinterest date filtering | filtered normally | `posted_at` populated on **0 of 593** rows | `posted_at >= X` is never true of NULL, so any date-scoped query silently removed the whole platform |

`timestamp_missing` is a **separate flag** from `timestamp_is_estimated`. Both suppress
date filtering, but only `estimated` also means the value must not be presented as a
real posting time; conflating them would either mislabel a NULL timestamp as
misleading or leave a platform silently dropped from every date-scoped query.

**The evidence projection showed one column of the text retrieval matched on.**
`PlatformSpec.embedded_text_col` was the sole source of the evidence `text`, but
`ingestion/embed_ingest.py` embeds a CONCATENATION and each `text_search` tsvector
covers the same or more. Measured: reddit showed **65 of 3,241** matched characters on
average (26,577 of 31,531 rows), youtube_videos 77 of 1,672, snapchat 367 of 466,
linkedin 1,093 of 1,205. So retrieval matched a post's body and the Analyst was handed
its title — which also capped `notable_quotes` at quoting titles and meant
`EVIDENCE_TEXT_CAP` was never reached, so `expand_truncated` never fired.
`PlatformSpec.display_text_expr` / `text_expr()` now carries the same expression
`embed_ingest.py` uses, and `embed_ingest.py::TABLES` remains the source of truth for
what was actually embedded.

## 9. Conversation history

Server-owned, **Postgres-backed** session store (`app/session_store.py` over
`app/migrations/social_history.sql`: `social_sessions`, `social_turns`,
`social_turn_outcomes`, `social_citations`, `social_notable_quotes`) — history
survives a restart, and concurrent requests for one session are serialised by a
row-level `SELECT FOR UPDATE` rather than racing. Every request is persisted
including failures; only turns with an assistant message AND `success = true` are
returned as model context, so a failed turn is auditable without poisoning the next
turn's history. The agent layer itself is still stateless: it receives history as an
argument and holds nothing between requests.

Bounded by a sliding window of the last 3 successful turns (`SessionStore(max_turns=3)`),
then capped again to 4 turns / 400 chars per message inside Scout regardless of what's
stored. **Only Scout reads it**, to resolve follow-up references into a
self-contained `resolved_query` — so every later stage runs on text that already
stands alone. No evidence is reused across turns.

## 10. Observability

`answer_query()` returns `run_stats` with two keys. `run_stats["routing"]` carries
`route`, `route_confidence`, `effective_route`, `escalated` and `resolved_query` — the
original route survives there even when the response's own `route` field reports the
escalated one (§1 step 6b). `run_stats["scout"]` carries Scout's tools called, tool
errors, an explicit `failed` flag, `subquery_notes` (§3a), scope-filter scores (kept AND dropped cosines, not
just drops — the same distribution the old Researcher's stats exposed), cap effects,
and evidence-before-cap counts. `api.py` always returns `route`, `needs_analysis`,
`revisions_made`, `unsupported_claims_removed`, `notable_quotes`,
`evidence_sufficiency`, and `volume_trend`; the full `run_stats` blob comes back only
when `debug=true` on the request or `API_DEBUG=true`.

Client-facing errors are generic messages plus an `error_id` correlating to a server
log line — raw exception text is never returned. Failure stages are now just
`"scout"` (covers what used to be four distinct stages — Scout's single call no
longer lets the harness distinguish "the model is down" from "couldn't build a search
plan" from "search backend is unavailable") and `"analysis"` (covers what used to be
synthesis + verification).

## 11. Data integrity — primary keys and dedup

**Unchanged by the 2-agent consolidation** — this section is about the database
schema, not the agent layer.

Every table has a real `PRIMARY KEY`: a surrogate `id` (facebook_posts, instagram_posts,
pinterest_posts, reddit_posts, snapchat_posts, telegram_posts, linkedin_posts,
twitter_posts) or the platform's own globally-unique native ID
(youtube_comments.comment_id, youtube_videos.video_id). `PlatformSpec.pk_col` always
points at this.

**`url`/`post_url` is deliberately never the identity column** on facebook_posts,
linkedin_posts, reddit_posts, instagram_posts, telegram_posts — even though
facebook_posts and linkedin_posts originally shipped with `url`/`post_url` as their
literal `PRIMARY KEY`. Migrated 2026-07-29: added a surrogate `id`, dropped the old PK,
added `uq_facebook_url_keywords UNIQUE(url, keywords)` /
`uq_linkedin_posturl_keyword UNIQUE(post_url, keyword)` instead. The reason: the same
post can legitimately reappear under a different `keyword` search value, and both rows
matter for retrieval — a bare `UNIQUE(url)` would silently drop the second one.

**youtube_videos is the one deliberate exception** — `video_id` stays the sole PK, not
paired with `keyword`, because `youtube_comments.video_id` has a `FOREIGN KEY` requiring
`video_id` to be uniquely constrained on its own. A video is also one real-world entity
regardless of which keyword search found it, unlike a scraped post that can be
independently re-observed — confirmed empirically before deciding: 0 videos currently
have more than one distinct `keyword` value.

**twitter_posts** (2026-07-29): onboarded as the 10th platform. It shipped already
well-designed — `id` PK + a standalone `UNIQUE(tweet_id)` — and was confirmed
empirically clean before embedding (18,959 total rows = 18,959 distinct `tweet_id`s,
zero duplicates). Added `embedding` + generated `text_search` + GIN index, registered
in `platforms.py`, embedded all rows with real text. `search_twitter_posts` required no
new tool code — `build_platform_tools()` derives one search tool per registry entry
automatically.

Found and fixed (2026-07-29): `reddit_posts`, `instagram_posts`, and `telegram_posts`
had no uniqueness constraint beyond the meaningless surrogate `id`, so repeated scraper
runs had inserted the same content over and over — up to 86% of rows in some tables
were exact duplicates. Removed 85,972 verbatim-duplicate rows (matched on every content
column except `id`/`scraped_at`/`embedding`/`text_search`), then a further 167
near-duplicates sharing the same natural key with slightly different snapshot
completeness (kept whichever copy had the more complete data). Added composite
`UNIQUE` constraints to prevent recurrence: `reddit_posts(url, keyword)`,
`instagram_posts(post_url, keyword)`, `telegram_posts(channel_id, message_id)` — the
`keyword` pairing is intentional, not an oversight, per the reasoning above. FAISS
index rebuilt afterward to drop stale vectors pointing at deleted rows.

## 12. Not implemented

- YouTube transcript embedding (chunk+summarize). `transcript_text` is
  keyword-searchable via `text_search` but not embedded, so semantic search matches
  only title+description.
- Per-language `text_search` generation (§4.3 step 3) — needs a migration; the current
  fix covers the query side only.
- A real normalized cross-platform table. `metadata_index.jsonl` shows an attractive
  shape but is a 45-row sample export, not infrastructure; `_search_normalized()` keeps
  the same call signature so one can be swapped in later with no tool-surface change.
- Live measurement of this rewrite's quality-preservation claims (§7) — no reachable
  Postgres/vLLM/Phoenix host at the time it was built. `eval/run_baseline.py` exists
  to close this once someone with stack access runs it.
- Response streaming and prompt caching (both scoped as Phase 1 items in the
  consolidation brief, not started): the underlying LLM client has no working SSE
  path and no cache-control support respectively — see the plan history for detail.
