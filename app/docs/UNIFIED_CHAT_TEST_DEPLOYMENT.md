# Isolated unified chatbot test deployment

Frontend: http://10.10.180.48:8401 (use your existing platform login).
Backend: http://10.10.180.48:8400.
On the News/Social pages, open the chatbot and choose News, Social, or Hybrid.
Users with both module permissions default to Hybrid.

Containers are `fortress-unified-test-frontend` and
`fortress-unified-test-backend`. The existing deployment on 8300/8301 and
Portless routing are unchanged.

```bash
docker compose -p fortress-unified-test -f docker-compose.unified-test.yml up -d --build
docker compose -p fortress-unified-test -f docker-compose.unified-test.yml logs -f backend
```

Always pass `-p fortress-unified-test`: the local environment contains a
different `COMPOSE_PROJECT_NAME`, which takes precedence over the file's name.

The test backend layers only Unified Chat and its API integration over the
existing `fotress-snsf-fork-backend:20261006e` image. It does not deploy pending
ADSB code or ADSB migrations. That local base image must remain available for
rebuilds. The frontend is built from the current frontend worktree.

`unified_test_entrypoint.py` skips legacy startup migrations, seeds, and
background scheduler/poller lifespans; it validates existing authentication
tables read-only instead. This is a chat test deployment, not a replacement
full-platform deployment. Do not use it to test background jobs. Existing data
is mounted read-only, with separate writable log/Yukta volumes. Search/model
services and PostgreSQL are shared, so simultaneous load can affect latency.

## Migration applied

With the user's explicit approval, only
`backend/unified_chat/migrations/001_unified_chat.sql` was applied to
`shaktidb_news`. Both tables were absent before applying it. It created
`unified_chat_sessions`, `unified_chat_turns`, their constraints and indexes.
The legacy table-column schema fingerprint was identical before and after.
No existing data was rewritten and no other migrations were applied. DDL used
a 2-second lock timeout and 15-second statement timeout. It is additive, but
any shared-database migration can briefly acquire locks; this is not an
absolute zero-impact guarantee.

Disable/stop only this test pair if needed; leave unified history tables in
place. Do not drop tables or stop the main Compose project as rollback.

## Initial checks

Frontend and backend health: HTTP 200. Existing configured-account login:
HTTP 200. Unauthenticated capabilities: HTTP 401. Authenticated capabilities:
enabled, Hybrid enabled, News/Social/Hybrid modes available. Unified history
listing: HTTP 200. Single application worker, Yukta INFO logging, and a
separate Phoenix project (`fortress-unified-test`) are configured.

A live initial query exposed misplaced planner coverage fields and a
truncated repair. Planner instructions were clarified without changing call,
token, deadline, or authorization limits. Compact reasoning/final JSON examples
were added, and adjacent valid citation markers no longer get mistaken for
reference-style links. Unknown IDs, model URLs, and arbitrary links remain
rejected. The focused LLM/synthesis/service suite passed 25 tests after these
changes; a direct adjacent-citation/link-rejection check also passed.

**Outstanding live issue:** smoke requests retrieve evidence and now produce
source reasoning memos, but the final response still falls back to an honest
partial answer with zero citations. The last smoke was HTTP 200 in 14.8s, with
5 News items and no Social items; earlier smoke retrieved both sources. This
is not a validated consolidated-answer success. The deployment is available
for testing, but final synthesis/citation behavior needs further diagnosis.
Do not promote this test build to replace the current deployment yet.

## Agent-driven intake update (2026-10-06)

Every new authorized turn now passes through `IntakeAgent`
(`backend/unified_chat/intake.py`), one bounded Yukta call after the owner-scoped
claim and memory read. It chooses answer, clarify, refuse, or retrieval.
Greetings, capabilities, stable general explanations, arithmetic and rewriting
need no retrieval. Specific/current/source-grounded facts require research.
Benign military analysis is allowed. Intake interprets dates against the frozen
request instant. Correction (2026-10-06): the News adapter's `_native_query_plan`
still calls the legacy `parse_temporal_intent`, now on the resolved standalone
question (not the raw follow-up). Its result is used only when the intake scope is
unbounded (no start/end, not strict); any bounded scope comes from intake.
Typed timezone-aware, ordered, non-future bounds remain enforced as data
validation, alongside auth/permissions/SQL/citation safety.

Research: intake → orchestrator → parallel source retrieval → source memos →
final synthesis. Direct answers and clarifications are agent-written, not phrase
whitelists or templates. Missing evidence is explained by the synthesizer;
invalid output fails explicitly instead of returning a canned answer. Coverage
and time diagnostics remain computed from actual execution, not model claims.

Intake reserves 400 output tokens and adds one call. Request ceilings: 6 model
attempts / 3500 reserved output tokens; deadline remains 90 seconds with 25
seconds reserved for finalization. No new retries/unbounded loops. 44 unified
tests pass. Live greeting: HTTP 200 in 2.0s, no research-stage execution. Exact
aircraft/PLAAF intake check: retrieve in 3.04s with correct August 1 IST start.
These are individual smoke measurements, not latency guarantees.

The old zero-citation fallback is removed. Final validation failures now surface
as API errors; full live synthesis quality still needs acceptance testing before
main promotion. No new migration required; current 8300/8301 deployment unchanged.

Subsequent full exact aircraft/PLAAF query check: HTTP 200 in 30.6s, 2 citations,
correct August 1 IST lower bound through request time, partial for source coverage.
This is a cited answer, not the earlier fallback. Broader acceptance remains pending.

## Final-answer gate removed (2026-10-06)

At the user's request, Hybrid and single-source finalizers now call bounded
`complete_text`: normal Markdown, no required model JSON object or citation-ID
list, and no `validate_and_render` gate. Known inline evidence markers are
attached to the source registry on a best-effort basis; unknown markers do not
fail the turn or become registry-backed source links. Model links/claims are
not validated by this finalizer. This is not a factual-verification guarantee.
Browser Markdown safety and server authentication/permissions/DB safety remain.
Planning/intake/tool contracts stay structured; transport errors still surface
as errors. Output-cap truncation returns available text with partial status.

44 unified tests pass. The exact aircraft/PLAAF request succeeded twice in the
same session: HTTP 200, 15.8s and 16.9s, each with one source citation. Rebuilt
only the isolated test backend; current deployment unchanged, no commits.

## 2026-10-06: Hybrid coverage and diagnostic-display investigation

The saved 21:24 IST aircraft request executed both branches: one News query
returned five articles and one Social query returned twelve posts. The final
answer cited only N-001. Branch `complete` is planned-query hit coverage, not
semantic relevance or exhaustive event coverage. A separate read-only rerun
returned Social excerpts about Taiwan, other military activity and unrelated
Pakistan topics; it does not reconstruct the original request's full evidence.

Changes in the isolated test deployment:

- News overrides the inherited five-result per-subquery cap, still bounded to
  twelve admitted articles per source and two hundred raw candidates.
- Planner is prompted to use complementary queries for broad event requests.
  This remains agent-selected; its bounded schema-repair path can still reduce
  a plan to one query per source.
- Branch excerpts get a fair per-item character allocation rather than allowing
  early long articles to exhaust the budget. Removed the three-claim instruction;
  the existing 600-token branch limit still applies.
- Final synthesis must address relevant Social evidence or explain its absence,
  preserve distinct supported events and explain evidence-backed interpretations.
  It is not required to cite irrelevant Social posts.
- Removed generated Coverage/Time scope/Limitations footers, frontend diagnostic
  badges/counts/messages and the generic adapter-declaration warning. Actual
  coverage/time metadata remains in API/history. Recognizable legacy diagnostic
  suffixes are hidden when rendering history; history rows are not rewritten.
- Grouped markers such as [N-001, N-003] attach both known registry citations and
  render as individual links. Unknown IDs remain unlinked; no final rejection gate.

Live test before the final grouped-marker patch: HTTP 200 in 35.5 seconds,
two queries/source, twelve News articles and twelve Social posts. The answer
explicitly said Social did not address the visits and contained no generated
diagnostic suffix. Intake 1.80s, planning 11.86s, branches 12.74s, synthesis 8.76s.
This is one sample, not a latency SLO or proof of complete recall. Model-call,
output-token, evidence and deadline ceilings remain unchanged.

Remaining quality issue: nonempty query hits can still count as covered without
establishing relevance, so irrelevant hits do not reliably trigger a semantic
retrieval retry. Agent relevance assessment/replanning and corpus recall checks
remain necessary before claiming comprehensive coverage. Do not present the
display cleanup or wider sample as a complete retrieval-quality fix.

## 2026-10-06: Accuracy/recall revision — 100-second budget

User authorized prioritizing recall and reasoning over the earlier latency
budget. This revision supersedes the prior semantic-retry limitation above.
Deployment remains ONLY the isolated backend on 8400 and frontend on 8401.
The main backend/frontend, unrelated ADSB changes and database schema are untouched.

Current pipeline:

1. Intake agent chooses conversational/research handling and resolves the time
   range. Calendar ranges may admit date-only publications; exact-hour ranges
   still require verified instants. No semantic date/greeting regex routing.
2. Orchestrator plans complementary News/Social queries with a 1600-token cap;
   one malformed initial plan may be repaired within 700 tokens without forcing
   a single query. Source/owner/platform/author constraints remain enforced.
3. News and Social retrieval execute concurrently. News retains up to 20 articles
   per pass with at most 600 raw candidates. Social requests up to 30 hits per
   platform/lane, capped at 1200 raw candidates across all queries, fetches at most
   300 candidate rows, applies native diversity and final platform quotas, and
   retains up to 27 posts per pass. All diversity-selected Social candidates,
   rather than only the first 48, are offered to the reranker. Partial rerank
   results do not mix score scales. Explicit historical windows rank by relevance
   rather than boosting recent posts within the requested interval.
4. Orchestrator assesses actual source-local evidence relevance and uncovered
   requested aspects, using bounded original excerpts from both sources. It may
   replan deficient branches; those retrievals run concurrently. Maximum three
   retrieval attempts per source. Useful earlier evidence survives deduplicated
   merging, capped at 32 items/source. Query IDs and author/platform restrictions
   stay controlled; omitted unchanged query slots are preserved. Identifier
   spelling variations resolve only to existing source-local IDs. Invalid
   handoffs get one bounded 800-token repair, never a fabricated final answer.
5. Both branch reasoners execute after refinement, with 2000 output tokens each;
   final synthesis gets 3000. Publication dates must not be inferred as event or
   sighting dates. Attribution/interpretation/uncertainty remain source-specific.
6. Persist the owner-scoped response and metadata. Internal diagnostics remain
   hidden in the chat UI. Failed or unfinished assessment preserves evidence
   with partial status; it is not silently presented as comprehensive coverage.

Limits: 100s end-to-end deadline, 12 generation attempts, 16000 reserved output
tokens, 25s finalization reserve. Optional quality work also leaves time for
branch reasoning. One active model call and existing bounded I/O/queue limits
remain. Postgres fetches stay read-only with statement/lock timeouts; candidate
and prompt/evidence sizes stay bounded. No dependency swap or new migration.

Date-only admission is consistent across SQL fetching, adapter filtering,
coverage and synthesis. The source's UTC-normalized publication day must fit
fully inside the requested interval. Estimated scrape dates, unknown dates and
partial boundary days cannot establish strict membership. Exact posting times
are never invented. The previously missing LinkedIn Karachi post is retained
for the August-to-October calendar request.

Verification: 48 unified tests pass, including date-only propagation,
irrelevant-nonempty-hit replanning, subset-plan constraint preservation and
one-attempt identifier repair. The first broader Hybrid run returned 20 News/
21 Social records and cited LinkedIn/Reddit in 67.8s. Social-only Y-20/Karachi
returned in 14.6s with LinkedIn, Reddit and X citations. The final refinement
run returned HTTP 200 in 37.1s; Phoenix trace
`09af99afff625375250aa148f1d4eba4` confirms 7 model calls, 4 retrieval attempts
(two per source), two relevance assessments, both branch reasoners and final
synthesis. The final relevance ledger retained 1 News article and 5 Social
posts, all cited in the answer. Partial status reflects the unfilled request
for all other visits, not a transport or assessor-format failure. A final
publication-versus-event-date prompt clarification was deployed afterward.

These are individual live samples, not a performance SLO or proof of exhaustive
recall/factual correctness. Agent relevance assessment and prose remain
fallible. No commits or main-deployment promotion; user acceptance is pending.

### Codex — 2026-10-06 22:27:00 IST

User-directed accuracy-first timeout revision supersedes the 100-second limits
above. Unified requests now have a 500-second safety deadline and no reserved
finalization time. Cumulative model-attempt and output-token ceilings are disabled
by default (explicit limits remain supported for callers/tests). Removed the
30-second/15-second preemptive assessment/repair cutoffs and the Social adapter's
55-second whole-search cap. Model HTTP read timeout is now 500 seconds, bounded
by the actual remaining request time. Branch reasoning and final synthesis each
allow up to 8,192 output tokens rather than 2,000/3,000.

This is not infinite execution: the request still stops at 500 seconds. Finite
per-generation/context limits, compact structured planner outputs, three retrieval
attempts per source, concurrency/admission limits and dependency-health timeouts
remain. The browser has no request timer; the existing generic API nginx proxy
already allows one day, so no frontend/proxy code change was needed.

Verification: 49 focused unified tests pass, including a simulated request that
can reserve 21 model calls / 172,032 output tokens and still start work at 499s,
while correctly expiring at 500s. Explicitly bounded callers still pass their
existing tests. Rebuilt only the isolated test backend; restarted its frontend
for nginx DNS resolution. Main deployment and unrelated ADSB code unchanged.

Deployed Hybrid smoke through the isolated frontend: HTTP 200 in 45.72s,
2,443-character answer and five citations, status partial. This verifies a
working request with the new defaults, not exhaustive recall or a real 500s
model run. Both isolated containers are running, backend healthy; nginx config
test succeeds (existing duplicate-MIME warning); main backend health remains 200.

## 2026-10-06: Concurrency, cancellation, memory, progress (G1-G6, M1-M3)

New env vars (read in `UnifiedConfig.from_env`, fail-closed on bad values):

| Variable | Default | Range |
|---|---|---|
| `UNIFIED_CHAT_ACTIVE_MODEL_CALLS` | 3 | 1..8 (process-wide model worker threads; Hybrid branch reasoners now overlap) |
| `UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS` | 8 | 0..64 (model calls waiting beyond the active slots) |

New endpoints (owner-scoped, `require_user`, UUID-validated, process-local registry; single worker):

- `POST /api/unified-chat/turns/{request_id}/cancel` -> `{"cancelled": true, "request_id"}`; 404 if no running turn for the caller.
- `GET /api/unified-chat/turns/{request_id}/progress` -> `{request_id, stage, label, elapsed_ms, updated_at}`; 404 for unknown/other-owner/expired (kept 15 min after finish). Stages: `queued`, `understanding`, `planning`, `searching`, `assessing`, `reasoning`, `writing`, `saving`, `done`, `failed`, `cancelled`.

Behaviour changes:

- G2 Cancellation: `RequestBudget.cancel()` makes every later model/retrieval reservation raise. `POST /turns` runs the turn as a task and polls `is_disconnected()` about every 1 s; a disconnect or the cancel endpoint cancels the task, the claim is stored `cancelled` and the session claim is released at once (`_finish` clears `active_*`), so the next message is admitted without a 409. Worker threads already inside an HTTP call finish and are discarded.
- G3 Memory: turns from any mode the user is currently entitled to are admitted; capsule sources must be a subset of those modes' sources.
- G4 Clarifications: stored with DB status `complete` and `response_json.status = "clarification_required"` (no migration; CHECK unchanged). They appear in memory (with the assistant's question, at most 500 chars, as `assistant_clarification`) and in history; replay returns them.
- G5: the planner's `standalone_query` is carried in `RequestContext.standalone_query` and used by single-source synthesis, the News native plan, no-evidence text and reasoners; `user_request`/`submitted_query` stay the raw text.
- G6: intake clamps `end_utc` to `as_of`; `start_utc >= as_of` or start >= clamped end is still rejected.
- M1: `response.quality` = known/unknown citation-marker counts and sentence grounding ratio; also span attributes and an INFO log (counts only). Never blocks or edits the answer.
- M2: answers with citations store up to 8 `dialogue_topics` (<=120 chars: planned entities + cited News titles); memory and planner/intake prompts expose them as reference only.

### Claude — 2026-10-06 23:10 IST: disconnect fix verified live

The ingress-clock `@app.middleware("http")` in `router.py` (Starlette BaseHTTPMiddleware) hid client disconnects from
`Request.is_disconnected()`, so the new disconnect poll never fired in the deployed stack (offline tests use a fake
request). Replaced with a pure ASGI middleware writing the same `request.state` keys. Live on 8400: a turn
abandoned by its client after 4 s is stored `cancelled` (`turn_cancelled`) at 4 s, and the next turn in the same
session is admitted (HTTP 200) instead of 409. Answers drop pseudo-citations such as `[News Limitations]`; citations
carry `platform`, so Social sources render as "<Platform> post".

## Trace content policy update (2026-10-06)

Supersedes the metadata-only / no-PII trace statements in this document. At Keshav's request
("phoenix traces are not good at all, getting no info from here"), Unified Chat now emits
OpenInference traces that match the Social pipeline, **including content**: user questions,
prompts, model outputs, answers and evidence excerpts. This is on by design.

- Root span `unified_chat.request` (CHAIN): `input.value` = question, `output.value` = answer,
  `session.id`, `user.id`, JSON `metadata` (mode, status, request/turn ids, citation count, quality,
  timings, mode selection, resolved question). Stage spans are AGENT (intake, planning, relevance
  assessment, reasoning, synthesis) or RETRIEVER (`retrieval.news` / `retrieval.social`, with
  `retrieval.documents.*`); LLM calls emit the same `VLLMClient.generate` LLM span as Social
  (`llm.input_messages`, token counts, `yukta.llm.*`). Exceptions are recorded with ERROR status.
- Still one HTTP attempt and no auto-continuation per model call (the Yukta wrapper is bypassed and
  its span recreated by `unified_chat/tracing.py`).
- `UNIFIED_CHAT_TRACE_CONTENT=false` restores the earlier metadata-only behavior (allowlisted scalar
  attributes only, no content, no `session.id`/`user.id`, no exception text). Default is `true`.
- `UNIFIED_CHAT_TRACE_MAX_CHARS` (default 32000) bounds each string attribute; longer values are cut
  with a `...[truncated N chars]` marker. Evidence excerpts in documents are capped at 2,000 chars.
- Trace content now includes user data: restrict Phoenix project access accordingly.
- The Yukta DEBUG logging note above still applies: keep the Yukta logger at INFO or higher, since the
  raw method can log full request payloads independently of tracing.

## 2026-10-07 — ambiguous terms, tolerant retrieval assessment (code only, not yet deployed)

Trace d73f0841 ("yeasterday's dipke statement on modi") showed two faults. (1) `_validate_assessment` raised when the model omitted a source with no hits (every Hybrid turn with one empty source), skipping relevance refinement; it now normalises instead: an omitted empty source becomes an empty `SourceAssessment`, an omitted source with evidence keeps its evidence and is marked `unassessed` (service adds the "Requested coverage remains unassessed" limitation), and an unauthorized extra key is dropped with an INFO log. Unknown ids and retry-scope violations still trigger the one repair. (2) The planner rewrote the name "Dipke" to "deepfake". The planner prompt now keeps the user's literal term in one subquery and searches the alternative reading in another; `UnifiedPlan.reading_note` (optional, <=200 chars) records any assumption, and the service prefixes the answer with `_Read as: <note>_` and stores it in `resolved_question`. Synthesis prompts gained an ambiguity rule, and intake clarifies when the core subject is unintelligible. Tests: `backend/tests/test_unified_chat_ambiguity.py`.
