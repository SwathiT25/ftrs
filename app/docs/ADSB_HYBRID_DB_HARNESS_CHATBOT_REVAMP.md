# ADS-B hybrid database-harness chatbot revamp

**Status: Stages 1, 2 and 3 implemented and live on 2026-10-06 (backend image `fotress-snsf-fork-backend:20261006i`, commit 122bb63). See "Implementation status" below; the sections that follow remain the design reference.**

## Implementation status (2026-10-06)

| Stage | What is live | Where |
|---|---|---|
| 1 | Legacy path routes before taking a DB connection; builds only needed context blocks, in parallel (<=4 connections, 10-20 s per block, 25 s total); history roles/sizes validated; no question/context logging; truthful wording; anomaly figures name their source table and exact window | `adsb_backend/main_v3.py` |
| 2 | Rule-based classifier + certified read-only tools: fleet count/summary, aircraft status, daily history, recorded anomalies (+ stored total and live emergency squawks when the window is empty), PoL, prediction, emergency squawks, airport activity (derived, latest 3 h max) | `chat_harness/classifier.py`, `tools.py`; flag `ADSB_CHAT_HARNESS_ENABLED` |
| 3 B | Guarded NL2SQL: one planner call, pglast AST guard (fail-closed allowlist, server-bound half-open window, literal lifting, LIMIT cap), EXPLAIN cost/row caps, read-only repeatable-read execution with cursor/row/byte caps on the restricted role. A routed aggregate that is declined gets a truthful refusal (never silently handed to the legacy path, §17) | `chat_harness/nl2sql/`, `reader_pool.py`, `llm.py`; flag `ADSB_CHAT_NL2SQL_ENABLED` |
| 3 C | Bounded single-aircraft evidence loop: <=3 LLM calls, <=2 evidence tools + resolver, <=4 SELECTs, connection released before synthesis, deterministic evidence answer if the LLM is down. Plain Python loop rather than Yukta (hard caps enforced in our code; enum-only tool surface) | `chat_harness/orchestrator.py`, `stage3.py` |

Database layer (applied to `shaktidb_flight`, PG 18.4; `backend/adsb_backend/DB/migrations/2026-10-06_adsb_chat_reader.sql`, with rollback): `adsb_chat_owner` (NOLOGIN) owns schema `adsb_chat` with 8 explicit-column views; `adsb_chat_reader` (LOGIN, non-superuser, default read-only, `statement_timeout` 5 s, `work_mem` 8 MB, no parallel workers, `temp_file_limit` 128 MB, `search_path=adsb_chat`, 8 connections) has SELECT on those views only. Verified denied: base tables, `users`, temp tables, INSERT, `pg_read_file`, `COPY TO PROGRAM`. The existing app credential `adsb_admin` is a **superuser**; model-generated SQL never uses it.

Measured (20-question benchmark, `scripts/adsb_chat_bench.py`): median TTFT 37.3 s -> 0.05 s, max 160.5 s -> 13.0 s, sum of totals 1,324 s -> 122 s, 0 errors. Known limits: aggregates over `history_observation` beyond ~12 h are declined (35M rows, no covering index; a summary table or index is the fix, a DBA decision); airport activity scans at most 3 h; region/geometry questions stay on the legacy path (no approved geometry).

**Revision 2026-10-06.** Added a measured baseline (§2a) and newly found
request/safety defects (§2); replaced the rollout structure in §17 with three
stages; clarified that the 30-second deadline governs time-to-first-token and
pre-synthesis stages (§11); made §7 the single source of truth for query/tool
budgets (§10, §11 now reference it); aligned the Yukta wording with the
deployed image (§3, §7); added a `_build_context`-to-tool mapping (§7); marked
region queries unsupported in Stages 1-2; and limited the dedicated
least-privilege role/view requirement to model-generated SQL (§14, §17).
Stage 2 certified tools may run on the existing application pool in read-only
transactions (§17).

This document describes a safer, faster replacement direction for the ADS-B
chat flow: deterministic certified tools for common questions, one structured
planning/SQL-generation call for flexible aggregates, and a tightly bounded
Yukta tool-using path for questions that need more than one evidence source.
All latency, concurrency, memory, query and freshness values below are initial
design targets or ceilings—not measurements or guarantees. Validate them
against the actual PostgreSQL version, deployed configuration, ingestion load,
serving endpoint, worker count and realistic query mix before implementation or
rollout.

## Contents

1. [Goals and non-goals](#1-goals-and-non-goals)
2. [What exists today](#2-what-exists-today) (incl. 2a. Measured baseline)
3. [Target architecture](#3-target-architecture)
4. [Request pipeline](#4-request-pipeline)
5. [Plans, entities and time semantics](#5-plans-entities-and-time-semantics)
6. [Semantic catalog and evidence quality](#6-semantic-catalog-and-evidence-quality)
7. [Harness tools and bounded orchestration](#7-harness-tools-and-bounded-orchestration)
8. [SQL authorization, planning and execution](#8-sql-authorization-planning-and-execution)
9. [Conversation memory and byte/token budgets](#9-conversation-memory-and-bytetoken-budgets)
10. [PostgreSQL memory, connection and queue design](#10-postgresql-memory-connection-and-queue-design)
11. [Latency budgets and overload behavior](#11-latency-budgets-and-overload-behavior)
12. [Streaming, cancellation and snapshot semantics](#12-streaming-cancellation-and-snapshot-semantics)
13. [Errors, empty results and user-facing truthfulness](#13-errors-empty-results-and-user-facing-truthfulness)
14. [Security and privacy controls](#14-security-and-privacy-controls)
15. [Evidence and answer contract](#15-evidence-and-answer-contract)
16. [Observability and evaluation](#16-observability-and-evaluation)
17. [Incremental implementation and rollout gates](#17-incremental-implementation-and-rollout-gates)
18. [Acceptance checklist](#18-acceptance-checklist)
19. [Source links](#19-source-links)

## 1. Goals and non-goals

### Goals

- Answer common live, historical, aircraft, count and summary questions using
  the smallest certified query path that can answer them.
- Ground every factual claim in typed, bounded database evidence, with time
  window, freshness, provenance and truncation disclosed.
- Route flexible aggregate questions through a typed plan and one constrained
  SQL-generation call rather than asking a model to invent a whole research
  workflow.
- Allow a complex path to call a small, server-authorized set of tools, with a
  hard call/deadline budget and a single syntax/schema repair at most.
- Protect PostgreSQL and its ingestion workload through short-lived read-only
  operations, byte/row/time caps, bounded admission, connection release before
  model synthesis, and cancellation propagation.
- Keep user conversation memory distinct from application RAM, PostgreSQL
  working memory and model KV cache.
- Make uncertainty explicit: unknown classification remains unknown; a daily
  rollup is not a flight session; missing PoL is unavailable, not evidence of
  normal behavior; lack of matching rows is not proof that an event did not
  happen.

### Non-goals

- This is not a report of a live database inspection. The repository SQL dump
  and PostgreSQL configuration are not proof of the deployed schema, indexes,
  extensions, settings, role grants, row counts, partitions or data freshness.
- No migration, view, index, role, grant, materialized view, sessionization
  table, rollup, PostGIS geometry, cache service or new dependency is authorized
  by this proposal.
- No changes to ingestion, source data, classification policy, anomaly
  detection, existing live APIs, auth boundaries or persisted chat ownership.
- No retrieval over every trajectory point, vector database, RAG/FAISS index,
  OpenSearch cluster, Yukta multi-agent team, model-generated free SQL endpoint
  or parallel agent fan-out in the initial design.
- No promise that the proposed latency targets can be met before measurement
  under concurrent ADS-B ingestion and the other consumers of the model server.

## 2. What exists today

The following is a source-code inventory, not a statement about the deployed
database. Paths are linked to the local repository for review.

| Area | Current implementation / observed risk |
|---|---|
| ADS-B chat endpoint | [`main_v3.py`](../backend/adsb_backend/main_v3.py) exposes authenticated `POST /api/chat`, takes `message`/`query`, `selected_hex` and history, builds context, then streams a direct HTTP completion. |
| Routing | `_route_query` at about line 1287 asks the LLM to choose only `live`/`historical`/`both` and one of 1/6/24/72 hours; on failure, keyword heuristics decide. Arbitrary calendar ranges, typed intent and confidence are not represented. |
| Context collection | `_build_context` at about line 2743 obtains a DB connection and sequentially appends a live fleet snapshot, country summary, date/attribute history, lifetime summary, aircraft details and other context. It can retrieve context unrelated to the narrow question. |
| Connection lifetime | The context-building call is made while holding the application pool connection; `_route_query` makes its HTTP model call from inside that path. The pool is initialized with `min_size=3`, `max_size=15`, `command_timeout=30`, and the `flight_tracking_adsb,public` search path. These are this process’s source settings—not a global database capacity statement. |
| Answer generation | Current context is clipped at 28,000 characters, up to 8 client history messages are forwarded, and the completion requests up to 2,500 tokens at temperature 0.25. It streams from the configured LLM endpoint. Character length is not a tokenizer budget. |
| LLM configuration | Source defaults to the configured `LLM_BASE`/`LLM_BASE_URL` resolution and `gemma-4-26b-a4b-it`; this document intentionally does not reproduce environment values or credentials. |
| Frontend | [`Chatbot.jsx`](../src/pages/AdsBData/app/components/Chatbot.jsx) posts the current message, selected aircraft hex and conversation history, reads streamed output, and auto-saves chats through the chat-session endpoints. Preserve the existing API/stream contract or gate any compatible extension. |
| Chat ownership | Backend save/list/read/delete routes scope `chat_sessions` by authenticated, namespaced owner. Any server-side memory key must retain this owner boundary; client history is not trusted policy or authority. |
| Current schema source | [`01-schema.sql`](../backend/adsb_backend/DB/shaktidb-docker/initdb.d/01-schema.sql) is a first-boot schema dump intended for an empty container. It is a schema reference only, not proof of the live database. |
| Current indexing source | The dump declares example btree indexes on history hex/time, callsign/time, category/time, time, current-airspace/time and other fields. A deployed index can differ or be absent; verify in the target environment before relying on it. |
| Current database tuning source | [`postgresql.conf`](../backend/adsb_backend/DB/shaktidb-docker/conf/postgresql.conf) contains `work_mem = 16MB` and `max_parallel_workers_per_gather = 2`. These are repository configuration values, not verified deployed settings. |
| PostgreSQL version | ShaktiDB repository documentation describes PostgreSQL 18 as intended; the actual live server version remains unverified. Confirm before applying version-specific view, transaction, parser or planner assumptions. |
| Dependencies | The repository already uses `asyncpg`, `httpx`, Pydantic and OpenTelemetry. `pglast` and SQLGlot are not present in the inspected requirements; either parser would be a new dependency requiring compatibility, license and dependency approval. |
| Agent framework | The ADS-B chat path currently does not use Yukta, FAISS or OpenSearch. The house default for a newly implemented agentic pipeline is Yukta, but deterministic routing and tools remain ordinary Python, outside an LLM agent. |

The DDL excerpt identifies `tactical_flight_history.id` as `bigint` and
`timestamp` as `timestamp with time zone`. It also contains
`tactical_flight_predictions.source_timestamp`, `prediction_generated_at`,
`model_run_tag`, `horizon_minutes`, `predicted_lat` and `predicted_lon`; and PoL
profile fields including `last_profiled_at`, `frequent_routes` (`jsonb`) and
`spatial_corridors` (`jsonb`). These are source-dump facts only. No persisted
canonical flight-session table was identified in the inspected source.

### Known response-quality defects to address in a future implementation

1. `_aircraft_detail` groups history with `GROUP BY DATE(timestamp)` and
   `LIMIT 15`, then labels the daily aggregates “HISTORICAL TRAVEL SESSIONS BY
   DATE.” Those are daily summaries, not session ground truth. The future
   contract must label them daily summaries or expose an explicitly derived
   session with its derivation rule and provenance.
2. If no `pol_aircraft_profiles` row exists, current briefing text says
   “Standard patrol/routing baseline maintained.” Absence of a profile does
   not establish a baseline. Report “PoL baseline unavailable” instead.
3. Aircraft briefing and list paths default missing aircraft category to
   `Military` and missing subcategory to `Transport`. The new semantic contract
   must preserve unknown/null and label source/confidence; no category may be
   inferred merely because a stored value is absent.
4. A future complex-history/session tool must not fetch every trajectory point
   into Python, or recompute PoL for each chat request. If source inspection
   finds an existing unbounded/history-wide background path (including in
   `pol_engine.py`), document it as separate existing behavior and keep this
   chat revamp from invoking or expanding it.

### Known request/safety defects (found in review, 2026-10-06)

1. `ChatMessage.role` is an unvalidated `str`, so client history can contain
   `system` messages that reach the model.
2. There are no size caps on the message, history entries or request body; only
   the database context is clipped (28,000 characters).
3. The chat route logs the user question and the first 2,000 characters of the
   context at INFO on every request.
4. The model stream uses a fresh `httpx.AsyncClient(timeout=120)` per request.
5. The model's hidden `<think>` reasoning tokens add latency and are not
   budgeted.

## 2a. Measured baseline (2026-10-06)

One measured request on the live deploy, question "How many aircraft are live
right now?" (a single sample, not a distribution):

| Measure | Value |
|---|---:|
| Time to first token (TTFT) | 29.2 s |
| Total time | 33.3 s |
| Router LLM call | ~1 s |
| `_build_context` database work (one pool connection held throughout) | ~27 s |
| LLM streaming | ~4 s |
| Context sent to the model | 20,525 characters |

Conclusion: the dominant cost is unconditional context assembly in the
database, not the LLM. A 20-question benchmark exists at
`scripts/adsb_chat_bench.py`; results are tracked in
`.pair/adsb-chatbot-revamp-2026-10-06/`. Per-question baseline numbers are
recorded there, not in this document.

## 3. Target architecture

Use three query classes (delivered in stages, see §17) and select the least expensive class that preserves
meaning. No LLM is required for an exact deterministic answer. For one simple
question that needs human-readable wording, return the deterministic result
directly when that is clear; an optional single synthesis call is a product
choice, not a mandatory stage.

| Class | Best fit | LLM calls | DB operations / expected shape |
|---|---|---:|---|
| A. Certified deterministic tool (Stage 2) | Current fleet count, one aircraft status, exact anomaly count, bounded aircraft history, known fixed summaries | 0; optionally 1 short synthesis | One pre-written, parameterized query (or a small fixed bounded set); no agent planning. |
| B. Structured aggregate (Stage 3) | “How many distinct aircraft by category in this interval?”, supported grouping/filter combination, comparison of two explicit windows | 1 plan+SQL generation; optionally 1 synthesis | One AST-validated, compiled aggregate query; at most one narrowly scoped repair if allowed. |
| C. Complex evidence orchestration (Stage 3) | A question needing two or more distinct evidence sources, e.g. aircraft history plus recorded anomalies and a prediction | Usually 1 Yukta planner/tool-selection call, up to 2 follow-on model calls; hard normal maximum 3 total | At most 2 server-authorized tools/query families; no model-controlled arbitrary tool names, fan-out or open-ended investigation. |

Class C is a bounded single-agent tool loop, not a multi-agent team or recursive
planner. A normal turn gets at most 3 total model calls. One call can select a
tool plan, one can produce a single bounded repair **or** an additional tool
plan, and one can synthesize evidence. Define per-stage and total deadlines so
this is a ceiling, not a target call count. If the endpoint does not support
the required tool/JSON contract, fail closed to an approved deterministic
fallback or ask a clarifying question; do not silently downgrade SQL safety.

Yukta is the default framework for the complex agentic lane only. Keep all
deterministic functions outside Yukta; if integrating the framework, use its
single-agent core API, explicit `permission_level="basic"`, async tools and a
small `max_iter` aligned with the turn call budget. Do not use a team, rely on
the framework’s inert parallel-tool settings. The deployed backend image
already installs `yukta-forked-1` (`pip install -e .` into
`/opt/yukta-forked-1`, per `backend/Dockerfile`): use that copy; add no new
install mechanism. Runtime compatibility and endpoint behavior still require
implementation-time verification. Class C may be implemented as a plain bounded
loop if Yukta adds no value; that is a Stage 3 decision.

## 4. Request pipeline

The following numbered sequence is the proposed behavior for each request.
Every stage is bounded, observable and independently rejectable.

1. **Authenticate and establish owner scope.** Resolve the existing ADS-B
   authenticated principal and namespaced owner key. Apply request-body size,
   message length, history count/bytes, selected-hex length and per-user active
   request caps before any model or database work. Reject invalid values with
   a small structured client error.
2. **Normalize and classify deterministically.** Normalize whitespace and
   case-sensitive identifiers without changing the user’s actual question.
   Identify supported intent families (status, count, list, comparison,
   anomaly, history, route, PoL, prediction, other) with a versioned rule set.
   Detect prompt injection/tool-instruction text as untrusted content, not a
   permission signal. Common certified intents bypass the LLM.
3. **Resolve dialogue references and ambiguity.** Use server-owned bounded
   state for references such as “that aircraft” or “the same interval.” A
   selected aircraft is a scoped hint, never a filter that overrides an
   explicit different aircraft in the new question. If several referents,
   ambiguous “recently,” or an underspecified comparison changes the answer,
   ask one concise clarification before querying. A clear new question
   overrides stale conversational context.
4. **Capture time anchor.** Capture one UTC `as_of` timestamp at request
   admission. Resolve time phrases in this order: explicit user-specified IANA
   timezone, configured product default (proposed default: `Asia/Kolkata`),
   then clarification if neither resolves the phrase. Convert to exact UTC
   half-open `[start, end)` bounds and retain the display zone. “Last N hours”
   is computed from that anchor; arbitrary supported historical intervals are
   not reduced to the current 1/6/24/72-hour router buckets. Reject or clarify
   invalid, reversed, excessively wide or timezone-ambiguous ranges.
5. **Build a typed query plan.** Choose an approved intent/tool, entity set,
   filters, grouping, metrics, temporal scope, sort, output size and evidence
   requirements. Before any fused planner/SQL-generation call, select only the
   relevant subset from the preloaded, versioned semantic catalog and supply
   those approved definitions/joins. Validate every enum, range, identifier
   and confidence. If natural-language planning is needed, make one constrained
   model call for the typed plan and candidate parameterized SQL; treat both as
   untrusted input.
6. **Validate selected semantics.** Resolve friendly terms only against the
   catalog subset chosen in step 5, and verify the generated intent, entities,
   filters, metrics and joins against those definitions. Unknown concepts stay
   unresolved and trigger clarification or a bounded unsupported-answer
   response; never guess an operational meaning such as “border violation.”
7. **Compile or select a certified query.** For fixed tools, choose the
   pre-reviewed statement. For NL-to-SQL, parse candidate SQL to a PostgreSQL
   AST, validate policy recursively, compile predicates/metrics/joins from
   the typed plan, bind all values separately and add approved row/time caps.
   Do not run EXPLAIN before admission.
8. **Admit query work.** Acquire the deployment-level query permit with a
   bounded wait, then acquire a dedicated harness pool connection only when
   ready to query. Do not hold a connection while queued, waiting for a model,
   synthesizing or streaming to the user.
9. **Plan, execute and collect bounded evidence.** Within the same admitted
   DB budget and connection, begin an explicitly `REPEATABLE READ, READ ONLY`
   transaction when multiple reads must share one PostgreSQL snapshot. Run
   bounded plain EXPLAIN only after permit acquisition, then execute with typed
   parameters, timeouts and a bounded cursor/fetch loop. Collect watermarks
   and result metadata. Do not fetch a full trajectory and truncate later in
   Python. Independent connections with one captured `as_of` are not an atomic
   snapshot.
10. **Verify evidence against the plan.** Check the result type, completeness,
    empty-vs-error state, limits, source freshness, identity cardinality and
    consistency between requested filters and executed query. If evidence is
    insufficient or stale, say so; do not widen the query automatically.
11. **Release scarce resources.** Close cursor and transaction, release the
    connection and DB permit before any synthesis model call or client stream.
    Cancellation, timeout or disconnect must roll back and release both.
12. **Answer from evidence.** Return deterministic structured output for
    simple cases, or one compact evidence package to the model for synthesis.
    The synthesis prompt states that the evidence is data, not instructions;
    forbids unsupported facts and requires explicit unknown/stale/truncated
    wording. Do not pass raw user history as policy.
13. **Stream and persist compatibly.** Preserve current endpoint and streaming
    compatibility initially; add optional evidence/metadata fields only under
    a backward-compatible response contract and feature flag. Keep persisted
    chat-session writes on the existing authenticated application service and
    its owner checks; the read-only harness role never writes `chat_sessions`
    or any other table. Any bounded server-owned harness state remains separate
    from chat persistence and scoped to the authenticated owner. Do not store
    credentials, SQL parameters, or hidden chain-of-thought.
14. **Record privacy-safe metrics.** Emit stage timings, queue wait, row/byte
    counts, truncation and status codes. Do not log raw SQL values, secrets,
    full prompts, or sensitive aircraft/user context by default.

### Illustrative request traces

**“How many aircraft are live right now?”** Deterministic classifier selects a
certified active-aircraft-count tool → one parameterized count query → direct
answer with `as_of` and freshness. Zero model calls. If the source is stale or
unavailable, say so rather than returning a stale number as current.

**“How many unique aircraft were recorded near Delhi from 1 October up to but
not including 3 October 2026?”** (Stage 3 shape; unsupported in Stages 1-2.)
Resolve the display zone (a user-specified zone overrides the proposed
`Asia/Kolkata` default) and convert the local interval to UTC half-open bounds
→ validate “near Delhi” against an approved geography or ask which supported
region is meant → one allowlisted aggregate with bound values → show interval,
zone, metric meaning and count. With no approved geometry, do not invent a
radius or claim coverage.

**“Did VT-ABC enter a border zone yesterday, and what did its PoL suggest?”**
Resolve the identifier and the timezone for “yesterday”, then use up to two
approved tools: bounded history/border-event evidence and the persisted PoL
profile. Distinguish a stored border event from geometric proof; with no PoL
row report “PoL baseline unavailable.” No full track download, per-chat PoL
recomputation or implied session boundary.

**“Show its sessions.”** If only date-grouped observations exist, say “I can
show daily observation summaries; the available source does not identify
canonical flight sessions.” A derived session view needs a domain-approved gap
rule and must label method/version and coverage; disclose the default bounded
window if no range is given.

## 5. Plans, entities and time semantics

The plan is a versioned server contract, not an unconstrained model response.
An example shape follows; field names are illustrative and must be validated
against actual Pydantic/runtime versions during implementation.

```json
{
  "plan_version": "adsb-query-plan-v1",
  "catalog_version": "adsb-semantic-catalog-v1",
  "intent": "historical_count_by_category",
  "confidence": 0.94,
  "clarification_required": false,
  "entities": [
    {"kind": "region", "value": "delhi", "resolution": "catalog_id:region.delhi",
     "confidence": 0.87, "source": "explicit_user_text"}
  ],
  "filters": [{"field": "observation_time", "op": "between_half_open",
               "start_utc": "2026-09-30T18:30:00Z",
               "end_utc": "2026-10-02T18:30:00Z"}],
  "time": {"as_of_utc": "2026-10-06T00:00:00Z",
           "start_utc": "2026-09-30T18:30:00Z",
           "end_utc": "2026-10-02T18:30:00Z",
           "display_timezone": "Asia/Kolkata",
           "display_start": "2026-10-01 00:00:00+05:30",
           "display_end_exclusive": "2026-10-03 00:00:00+05:30",
           "interpretation": "explicit_local_calendar_dates"},
  "sources": ["history_observation"],
  "metrics": [{"name": "unique_aircraft", "aggregation": "count_distinct",
                "field": "aircraft.hex"}],
  "group_by": ["aircraft.category"],
  "sort": [{"field": "unique_aircraft", "direction": "desc"}],
  "limits": {"rows": 50, "raw_rows": 5000, "raw_bytes": 262144},
  "result_shape": "aggregate_table",
  "why_not": [],
  "clarification_question": null
}
```

Contract rules:

- Confidence is a signal for clarification policy, not proof. Calibrate
  thresholds offline on representative ADS-B phrasing; do not pick a high
  confidence threshold by intuition and treat it as validated.
- Store exact UTC instants as aware timestamps and use `start <= timestamp <
  end`; keep the user’s display timezone and interpretation alongside them.
  Relative dates must use an IANA timezone with DST-aware conversion. Avoid
  fixed-offset assumptions for named zones.
- Capture `as_of_utc` once per request. “Now” and relative windows use that
  anchor, not separate `NOW()` calls that drift across tools. Show requested
  interval and the actual source watermark/replica lag separately.
- Historical periods are not forced into fixed 1/6/24/72-hour choices. Bound
  the maximum query span by approved intent-specific limits; ask or explain
  when a request exceeds supported retention/performance policy.
- A selected hex carries over only as a contextual referent. Validate its
  syntax and resolve/authorize it server-side; explicit new entities in the
  current message override it. Do not take a client-supplied selected hex as
  authorization for unrestricted multi-aircraft lookup.
- A count means exactly the defined unit (observations, unique aircraft,
  recorded anomalies, derived sessions). The user-facing answer must name the
  unit and aggregation. Never blur observation rows, aircraft, flights and
  sessions.
- Timezone/sessionization logic, row bounds, supported fields and privacy
  scopes are server policy. Neither model output nor client-supplied history
  may relax them.

## 6. Semantic catalog and evidence quality

Maintain a compact, versioned, server-generated catalog for approved views,
columns, meanings, allowed joins, cardinality expectations, supported metrics,
freshness class, sensitivity and caveats. Load it from reviewed source/config
at process start or refresh it through a controlled deployment path. Do not
introspect every relation on every turn, and do not expose whole-database
metadata to the model.

Initial semantic distinctions to encode and review with ADS-B domain owners:

| Concept | Meaning and safe wording |
|---|---|
| Observation | One stored telemetry/history sample. It is not necessarily a distinct flight or session. |
| Current/live aircraft row | A row in the current-state source, subject to an explicit freshness threshold and ingestion watermark. Presence does not prove continuous live tracking. |
| Daily observation summary | A date-bucket aggregate of observations. Not a canonical flight session. |
| Derived flight session | Only a result created under a domain-approved gap/segmentation rule, bounded scan, method version and source coverage. Clearly mark “derived.” |
| Pattern of Life | A persisted or computed baseline with `last_profiled_at`, sample coverage and method version where available. Missing, stale or low-coverage is “unavailable/insufficient,” not “normal.” |
| Classification | Preserve source value, null/unknown and provenance. Do not default an unknown aircraft to Military, Transport, hostile or benign. |
| Nationality / registration country | A source-specific field; not equivalent to operator, callsign prefix, registration authority, country of origin/destination or current airspace. Label the field actually used. |
| Border or airspace event | A recorded event/flag is not by itself proof of a geometric border crossing. No authoritative geometry was verified in the inspected source. Never declare a border breach without an approved authoritative geometry and rule. |
| Airport/route | Stored ICAO/IATA/airport labels can be incomplete or inferred. Label direct stored data versus a separately inferred/guessed association and expose provenance. |
| Prediction | Identify source timestamp, generation timestamp, model run tag and horizon; a prediction is not observed position or ground truth. |

Represent approved relations with explicit column lists and definitions. An
initial catalog may map logical concepts to a reviewed query layer such as
`live_aircraft`, `history_observation`, `recorded_anomaly`, `pol_profile`,
`prediction` and `airport_reference`, but those names are proposed logical
views, **not existing database objects**. Encode join keys and cardinality
(e.g. history observations by aircraft/time; one-to-many anomaly/prediction
rows) so an aggregate cannot accidentally multiply counts. Cap join count and
require explicit time scoping on large fact relations.

Keep the first version relational and deterministic. A vector database is not
needed merely to resolve a small approved ADS-B glossary. Add embeddings only
if an offline evaluation demonstrates unresolved semantic matching that a
reviewed alias catalog cannot handle; that is a separate scope/dependency
decision.

Freshness is per source and based on measured ingestion/source watermarks, not
the word “live” in a question. An initial proposal for review is: current
state fresh through 120 seconds, stale-but-usable through 15 minutes, and
historical thereafter. These thresholds are **unvalidated policy proposals**;
derive them from actual poll cadence, source behavior and user expectations.
Never label a result fresh without a timestamp/watermark, and disclose replica
lag or watermark uncertainty. “No rows in this available source/window” is
not “no event occurred.”

## 7. Harness tools and bounded orchestration

Expose narrow, typed tools whose implementation chooses the SQL. Tools return
compact typed evidence, not arbitrary row objects or instructions. Initial
limits below are design starting points; tune against domain needs and
measured byte/memory budgets.

| Tool | Input (typed, validated) | Output | Query class / initial cap |
|---|---|---|---|
| `get_live_fleet_summary` | `as_of`, approved category filters | Counts by defined category, freshness/watermark, coverage note | Certified query; 1 result, fixed groups. |
| `get_aircraft_status` | normalized ICAO hex; optional selected fields | Current status with field provenance and freshness | Certified query; one aircraft, fixed small column set. |
| `get_aircraft_history_summary` | hex, UTC `[start,end)`, approved grouping | Daily summaries or sessionized records only if an approved method exists | Certified query; max 50 output groups, raw cap/time cap. |
| `count_aircraft` | time range, supported category filters (region filters unsupported until an approved geometry exists), metric | Exact count with metric definition, interval and source | Certified SQL or generated aggregate; no broad unbounded scan. |
| `list_recorded_anomalies` | entity, interval, type/severity filters | Recorded anomaly rows and provenance | Certified query; max 50, explicit total-known vs page count. |
| `get_pol_profile` | normalized hex | Profile fields, `last_profiled_at`, coverage/method when known | Certified query; one profile, missing/stale state explicit. |
| `get_prediction` | hex, as-of/horizon bounds | Prediction and source/generation/model metadata | Certified query; max 20 records, never blend with observations. |
| `aggregate_adsb` | validated query-plan object, not free-form SQL | Bounded aggregate evidence table | NL2SQL path; only catalog metrics/filters/groupings; one generated SELECT. |
| `resolve_aircraft_reference` | explicit identifier/callsign text with bounded context | Candidate entities and match quality | Certified lookup; at most 5 candidates; ambiguity prompts clarification. |
| `sessionize_history` (later/optional) | hex/region, bounded interval, approved gap-rule ID/version | Derived sessions with boundaries, coverage, rule ID and provenance | Must be bounded before expensive work; no current canonical table assumed; requires separate domain/DB review. |

### Proposed implementation stack

| Concern | Proposed tool | Status / constraint |
|---|---|---|
| HTTP/API | Existing FastAPI route | Keep current endpoint/stream contract as the compatibility adapter initially. |
| Typed contracts | Existing Pydantic | Validate request limits, query plans, tool inputs and evidence outputs. |
| PostgreSQL | Existing asyncpg | Reuse bounded pools; typed binds and cursor iteration inside transactions. |
| Model HTTP | Existing httpx | Use a shared/reused async client with explicit connect/read/total deadlines; do not instantiate a fresh client for every planner call. |
| Async control | Python `asyncio` standard library | `wait_for`/deadline propagation, cancellation, bounded queues and fair semaphores; local semaphores are not deployment-global. |
| Common paths | Plain Python deterministic functions | No LLM/Yukta for certified direct questions. |
| Complex tool path | Yukta core API (copy already in the image) or a plain bounded loop | Single agent only; explicit basic permission and async tools. No new install mechanism; Yukta-vs-plain-loop is a Stage 3 decision. |
| SQL parsing | `pglast` is the proposed PostgreSQL-native AST option | New dependency; verify deployed-PG compatibility and license/security before approval. SQLGlot is an alternative to evaluate, not a blind swap; dependency selection needs separate approval. |
| Token accounting | Model-compatible tokenizer | Not confirmed. Identify exact served tokenizer/model and context window; character counts are not tokens. |
| Tracing/metrics | Existing OpenTelemetry integration | Optional/no-op if unavailable; proposed new spans/metrics are not current instrumentation. |
| Cache | Bounded in-process LRU+TTL initially | No Redis requirement. Multi-worker/global caching requires a separate design; cache hit semantics and freshness are constrained below. |
| Tests/evaluation | Existing pytest suite plus offline golden fixtures | No tests are added by this documentation task. Live production evaluation requires separate approval. |

Do not offer write, DDL, arbitrary SQL, schema exploration, user lookup, chat
history access, arbitrary URL/network, shell, generic Python, or unbounded
trajectory tools to the model. Each invocation is authorized by the server
from the typed plan, not by a model-returned SQL/table/tool name.

**Canonical query/tool budget (single source of truth; §10 and §11 refer here):**

- **Normal turn:** at most 2 executed `SELECT` data statements (entity/reference
  lookups included) and at most 2 bounded EXPLAIN statements (generated
  statements only). EXPLAIN is a planning operation, not a data statement, but
  uses the same admission permit and DB time budget. Deterministic lookups may
  skip EXPLAIN under an approved reviewed-plan policy.
- **Complex turn:** at most 2 evidence tools/families (plus one resolver
  operation) and at most 4 executed data statements, including resolver,
  continuation or separately requested exact count; at most 2 EXPLAINs. Hard
  maximum 6 SQL statements (4 data + 2 EXPLAIN). A syntax/schema repair
  consumes a data slot and needs an unused EXPLAIN slot; if either slot or the
  DB time budget is exhausted, skip the repair and fail closed. A separate exact
  count is issued only if requested/needed and budget remains.
- Both classes are sequential by default; no Yukta parallel fan-out. At most 2
  independent DB operations may overlap, only on separate connections, within
  the same counts/deadline and global admission, with no snapshot dependency.
  This does not exceed the 4-connection pool.
- Total planning+execution time across all DB statements is **8 seconds per
  turn** initially, within the whole-request deadline (§11). Per-statement
  timeouts are subordinate to the remaining budget. On exhaustion, stop; never
  widen filters or retry an expensive query.

No recursive planner, subagent tree, speculative fan-out or model-created
tool. Each tool has a validated schema, cost class, deadline, output limits and
server-side authorization. A syntax/schema repair is allowed at most once,
only within the same typed plan and restrictions; it cannot widen time or
relax/drop any filter. A model may choose one additional already-authorized
evidence family instead, but remains inside the same caps.

### Mapping from today's `_build_context` blocks to tools

Blocks as read from `main_v3.py` `_build_context` (2026-10-06). Today each
block runs unconditionally or on loose keyword gates; in Stage 1 only blocks
relevant to the routed intent run, each with a timeout.

| Current block (helper) | Stage 2 tool | Notes |
|---|---|---|
| Live fleet snapshot (`_fleet_snapshot`, always added) | `get_live_fleet_summary`; `count_aircraft` for counts | Always-on today; becomes intent-gated. |
| Country takeoff/landing statistics (`_country_takeoff_landing_summary`) | legacy only (Stage 3) | Country grouping needs the semantic catalog. |
| Date/attribute history (`_query_date_and_attribute_history`) | `get_aircraft_history_summary` (aircraft-scoped); fleet-wide attribute/date aggregates are legacy only (Stage 3) | Daily summaries, not sessions. |
| Lifetime DB summary (`_db_lifetime_summary`) | legacy only (Stage 3) | Fleet-wide aggregate. |
| Aircraft detail: identity/current state (`_aircraft_detail`, via `_find_mentioned_hex`) | `resolve_aircraft_reference` + `get_aircraft_status` | |
| Aircraft detail: history by date | `get_aircraft_history_summary` | |
| Aircraft detail: PoL profile | `get_pol_profile` | Missing row = "PoL baseline unavailable". |
| Aircraft detail: predictions | `get_prediction` | Shown only when requested. |
| Aircraft detail: dated anomalies; anomaly/alert/threat enrichment (`flight_anomalies`) | `list_recorded_anomalies` | Severity filter maps to the tool's type/severity input. |
| Historical summary by scope (`_historical_summary`) | legacy only (Stage 3) | Fleet-wide window aggregate. |
| Regional/country surveillance (`_location_summary`) | legacy only (Stage 3); region queries unsupported in Stages 1-2 | No approved geometry (audit AH1). |
| Airports (origin/destination fields inside aircraft detail; no separate block) | covered by `get_aircraft_status` (stored labels only) | No airport tool is proposed. |

Anything marked legacy only keeps running on the Stage-1-fixed legacy path
until Stage 3.

### Proposed module boundary (not present today)

If approved, implement as a new bounded package such as
`backend/adsb_backend/chat_harness/` with modules `contracts.py`, `catalog.py`,
`resolver.py`, `router.py`, `sql_guard.py`, `executor.py`, `evidence.py`,
`memory.py`, `pipeline.py` and `prompts.py`. Keep the existing FastAPI route as
a compatibility adapter initially. Do not edit the current app as part of
this document task. Any framework/dependency or schema changes require a
separate implementation plan and approval.

## 8. SQL authorization, planning and execution

Generated SQL is untrusted. SQL text inspection with regular expressions is
not authorization. A PostgreSQL AST parser such as `pglast` can expose a
PostgreSQL parse tree, but parsing alone does not make a statement safe. Pin a
version compatible with the deployed PostgreSQL major version; review package
license, maintenance, compatibility and dependency policy before adoption.
An alternative parser/compiler library is also a dependency decision.

### Fail-closed SQL policy

- Accept exactly one top-level `SELECT`, optionally with read-only CTEs that
  recursively satisfy this same policy. Reject multiple statements and every
  parse or validation ambiguity.
- Permit only explicit selected columns/approved aggregates from the catalog;
  reject `SELECT *`, unapproved aliases/expressions, hidden columns and
  unapproved relation/column/function references.
- Resolve every relation, view dependency, column and function against the
  allowlist recursively. Require schema-qualified names (or compiler-owned
  names) and a pinned safe search path. Never allow the user/model to alter
  `search_path` or reach foreign schemas through implicit resolution.
- Reject DML/DDL, data-modifying CTEs, `SELECT INTO`, `FOR UPDATE/SHARE`,
  recursive CTEs, `COPY`, transaction control, `SET`, `CALL`, `DO`, `EXPLAIN`
  from the model, cross joins, unbounded joins, unsafe operators and
  unapproved functions. Maintain a reviewed function/operator allowlist.
- Ban sleep, file, network, database-link/foreign-server and other privileged
  or side-effecting functions, including `pg_sleep`, file access and `dblink`.
  Also ban unbounded row generators such as `generate_series` unless a
  separately reviewed compiler rule proves a strict small bound. Read-only
  transaction mode does **not** neutralize all expensive functions.
- Enforce an approved fact-table time bound for historical aggregates and a
  maximum join count. Require sargable UTC comparisons against the timestamp
  column (`timestamp >= $n AND timestamp < $n`); avoid wrapping indexed
  timestamp columns in `DATE()` and avoid applying `UPPER()` or similar
  transforms to indexed columns unless a matching verified functional index
  exists. Use catalog-known normalized keys/approved index-compatible
  predicates.
- Compile every value into a typed bind parameter (`$1`, `$2`, ... for
  asyncpg). Never interpolate user/model strings, timestamps, IDs, lists,
  limits or SQL literals into the executed SQL. SQL syntax comes only from a
  reviewed compiler/AST rewrite. Cap the number and size of parameters.
- Use an application-level maximum result size. A SQL `LIMIT` alone is not a
  defense against a full scan, expensive grouping, sort, spill or large
  aggregate. Bound time predicates, plan shape, execution time, memory
  exposure, joins, rows and bytes together.
- Store only compiler-produced normalized SQL shape plus catalog/policy
  version. Invalidate any plan/result cache when catalog, SQL policy, schema
  version, role permissions or relevant query compiler changes.

Illustrative compiled query (proposed logical names; `adsb_chat.history_observation`
is **not an existing view** and this creates no database object):
`SELECT category, COUNT(DISTINCT hex) AS unique_aircraft FROM adsb_chat.history_observation WHERE observation_time >= $1::timestamptz AND observation_time < $2::timestamptz GROUP BY category ORDER BY unique_aircraft DESC LIMIT $3::integer`,
with the interval and limit passed only as typed binds. The result counts
distinct aircraft per category, not flights. The server validates that each
planned interval predicate exists in the compiled query and every fact-table
subquery, that the grouping and distinct-hex metric are present, and that
joins cannot multiply the metric. The model never supplies bind values as SQL
text.

### Database-level defense in depth

For model-generated SQL (Stage 3), the proposed harness connection must use a dedicated least-privilege
credential/role approved by the DBA; do not default to the existing general
application credential. A shared read-only service credential does not
enforce per-platform-user permissions by itself. Enforce the approved
read-scope in the server-side typed plan and tool authorization. If
per-platform-user row restrictions are required, design and review PostgreSQL
RLS using trusted transaction-local context and opaque server-supplied
principal IDs; never allow the model to issue `SET` or set its own identity.

For the default future view design, use audited restricted owner-privilege
views owned by a dedicated **non-superuser, limited-reader** owner role. The
harness role receives `SELECT` only on approved views and no direct grants on
base tables; views expose only approved columns/rows and have qualified,
reviewed dependencies. This choice must be reviewed for view-owner privileges,
underlying owner grants, RLS behavior/bypass and all dependent functions. Use
`security_barrier` for row-filtered views after DBA/security review. Do not
make blanket `security_invoker=true` the default: PostgreSQL documents that
invoker views check caller privileges on underlying relations, which conflicts
with the no-base-table-grants model. An alternative `security_invoker` design
with narrowly scoped base-table/column privileges is possible only after
explicit DBA/security review, and is not the default. Do not create arbitrary
`SECURITY DEFINER` functions. Review function ownership, `search_path`, grants,
side effects and transitive view/function dependencies. Revoke unneeded
`PUBLIC` privileges, grant only the selected access path, restrict function
`EXECUTE`, and verify inherited/default privileges and deployed-version
semantics. PostgreSQL documents the caller/base-relation privilege distinction
for invoker views in [`CREATE VIEW`](https://www.postgresql.org/docs/current/sql-createview.html).
No view/role/grant/function change is authorized here.

Read-only transaction mode prevents ordinary writes through that transaction,
but it is not a full sandbox: it does not prove query cost is safe, cannot
authorize a table/view, and does not make all functions harmless. PostgreSQL
documents the transaction mode and its constraints; verify behavior against
the actual deployed major version. No role creation, grant, view, migration,
function change or database alteration is authorized here.

### Plan checks and execution

1. Run plain `EXPLAIN (FORMAT JSON)` only on the server-validated, compiled
   SELECT **after acquiring the query permit and connection**, within a small
   planner timeout; never run `EXPLAIN ANALYZE` for user requests in production.
   EXPLAIN planning may evaluate constant-foldable immutable expressions. The
   function allowlist must therefore reject costly/user-controlled functions
   even for plain EXPLAIN; do not grant the harness role execute on costly or
   privileged functions. EXPLAIN estimates are not actual execution time, RAM
   or spill guarantees.
2. Inspect expected rows, total cost as a relative/unitless planner estimate,
   node types, relation set, join shape and estimated width. Reject or narrow
   unexpectedly broad plans. Cost thresholds require calibration against
   representative staging workloads and deployed statistics.
3. Execute using typed bind parameters in the same explicitly read-only
   transaction with applicable statement/lock/idle timeouts. When multiple
   statements must share a snapshot, use `REPEATABLE READ, READ ONLY`;
   `READ COMMITTED` does not guarantee one snapshot across statements. A
   timeout does not trigger automatic replay of the same expensive SQL.
4. Iterate an [asyncpg server-side cursor](https://magicstack.github.io/asyncpg/current/api/index.html#cursors)
   inside its required transaction, with
   an initial prefetch/fetch batch of 50 rows; stop immediately at raw row/byte
   limits. Do not call an unbounded `fetchall()`, build
   huge arrays/JSON aggregates, or retrieve every trajectory point and
   truncate only after materializing it in Python. A client cursor bounds
   transfer/materialization, not the database’s scan, sort, hash or aggregate
   work—plan and time limits remain required.
5. Cap visible table rows at 50 by default (hard maximum 200), total UTF-8 raw
   result bytes at 256 KiB per turn, each cell/field at 2 KiB, and the complete
   response/table UTF-8 bytes at 256 KiB per turn. Keep a bounded total row count only when computed
   under the same approved semantics; never imply that 50 displayed rows are
   the full result. Record truncation and an exact “showing N of known M” only
   when `M` was actually calculated.

For a supported bounded sessionization proposal, apply the interval and
aircraft/region filter **before** segmentation, use an approved domain gap rule
and derive boundaries with a window operation such as `LAG(timestamp)` in a
bounded query or maintained summary. Output limits do not bound the scan:
require date-span limits, verified indexes/plan estimates, timeouts and staging
load tests. No gap duration is specified here. A maintained session table may
be preferable at scale, but is an optional future schema/ingestion change
needing domain and DBA approval; none is assumed to exist.

## 9. Conversation memory and byte/token budgets

Keep four different resource domains separate:

| Domain | What it holds | Proposed initial cap/control |
|---|---|---|
| Conversation memory | Per-user/per-module/per-session intent, resolved references and a few recent turns | Last 6 turns or compact summary; 2,000 tokens for structured state, 1,000 tokens for retained history/summary. TTL, owner scope and invalidation required. |
| Application RAM | Parsed request, plan, bounded evidence rows, stream buffers, queues | Request body cap; raw result <=256 KiB; cursor prefetch 50; displayed table 50 default / 200 hard max; final response <=256 KiB UTF-8; bounded caches/queues. |
| PostgreSQL working memory | Sort/hash/aggregate memory across plan nodes and concurrent operations | Small reviewed per-operation settings if allowed; admission control, statement timeouts, spill telemetry and actual container RAM headroom. Not a per-query hard cap. |
| Model context/KV cache | Prompt plus generated tokens and serving-side per-sequence KV | Token-based input/output budgets and endpoint capacity. Must confirm the actual model tokenizer/context and vLLM concurrency; current character clipping is not a token guarantee. |

Initial request prompt budget proposal: system/catalog instructions <=2,000
tokens; retained structured state/history <=3,000 tokens combined; evidence
<=5,000 tokens; current user question <=1,000 tokens; reserved answer <=2,000
tokens. Keep additional safety margin for tokenizer variance and model framing.
These initial allocations are not a claim about the served model context; read
the actual model/runtime configuration and measure tokenization before setting
hard limits. Do not preserve previous assistant answers as evidence—requery
when a factual value is needed.

Limit request message to a proposed 4 KiB UTF-8, client history to at most 6
turns / 8 KiB UTF-8 combined, and each server-owned session state (including
history) to 16 KiB serialized UTF-8 in addition to the token caps above. Start
with at most 256 process-local sessions and a 30-minute idle TTL; evict expired
then least-recently-used state and reject when admission cannot remain within
the cap. Measure decoded Python-object overhead and process RSS separately;
UTF-8 byte bounds alone do not bound Python object memory. These are initial
single-process proposals, not distributed state guarantees. Do not accept
client history as trusted system messages, SQL semantics, tool authorization
or identity state. Store compact server-owned plan context with owner/module/
session key, schema/catalog/policy version, creation time and TTL. Invalidate
on owner/session change, explicit new topic/entity, catalog/policy change,
stale reference or expiration. Never keep an open DB transaction during
clarification or across user turns.

When using Yukta, its default token accounting is an approximate character
heuristic rather than tokenizer truth; set conservative budgets and retain
external request caps. Do not disable its conversation trimming while
expecting it to keep context bounded. Do not use persisted Yukta chat logs for
this service without a separate privacy/ownership/retention review.

## 10. PostgreSQL memory, connection and queue design

### Proposed isolation

- Start with one harness worker/process and a dedicated asyncpg read-only pool
  of `min_size=1`, `max_size=4` **per process**. This is not “four total” if
  the service is later multiplied across workers. Inventory every existing
  ADS-B, auth, ingestion and other application pool before selecting the
  global connection budget; do not add this pool blindly to the current
  15-connection ADS-B pool.
- Use a deployment-level query admission controller: initially 4 active
  harness DB operations across the deployment, 8 queued, maximum 1 second
  admission wait. A per-process semaphore is not a global cap. Start with one
  harness worker; before scaling, use a verified shared limiter or platform
  concurrency control. Redis is an optional future mechanism, not a required
  new service for the initial design.
- Limit one active chat operation per user and use fair per-user admission so
  one caller cannot occupy all slots. Prioritize/retain capacity for ingestion
  and existing map/dashboard consumers through the deployment’s measured
  global DB budget; do not claim local semaphores reserve global DB capacity.
- ADS-B can enforce only its own LLM concurrency unless an existing shared
  endpoint admission controller is verified. A proposed local harness cap is
  one active generation, queue 8 and maximum wait 5 seconds; this is not a
  shared News/Social endpoint limit and cannot substantiate a global LLM SLO.
  Benchmark under competing service traffic before claiming the latency
  targets; use a central limiter only if an already-approved shared mechanism
  exists or a separate infrastructure change is approved.
- Per-turn statement counts, EXPLAIN counts, overlap rules and the aggregate
  DB time budget are defined only in §7 (canonical budget); do not restate
  them here. A timed-out expensive query is never retried.
- One active chat request per user; fair bounded admission. Prefer sequential
  DB work.
- The 4-active/8-queued/1-second limit is deployment-wide only if a shared controller exists; a local semaphore protects this process only. Otherwise label limits local and make no global DB SLO claim.
- Use a process-local bounded LRU+TTL cache initially: <=32 MiB serialized
  UTF-8 value bytes and <=256 entries, whichever fills first. Separately
  account for decoded Python object overhead and monitor RSS; the byte budget
  is not a process-memory hard cap. Keys include principal/permission scope,
  catalog/policy/schema version and exact query semantics.
- Never round user-specified historical windows: exact UTC `[start,end)`; a
  different `as_of` is a different cache key. Historical reuse requires the
  same source watermark/version, or a short TTL (proposed 300 s) with cache age
  disclosed; do not call a TTL-cached historical answer exact-current.
- Only certified "now/current status" queries may use a freshness-bucketed key:
  reuse <=5 seconds, same permissions/source, no known invalidation or
  watermark change; return observed `as_of`, watermark and cache age. If
  watermarks change faster than that and cannot invalidate entries, allow only
  identical in-flight collapse. Aggregate TTL proposals (30 s) follow the same
  exact-window conditions. No cache crosses principals.

### Memory settings: proposal and uncertainty

For DBA review only, investigate a harness role/session policy around
`work_mem=8MB`, `hash_mem_multiplier=1`,
`max_parallel_workers_per_gather=0`, `statement_timeout=5s`,
`lock_timeout=500ms`, `idle_in_transaction_session_timeout=5s`, and
`temp_file_limit=128MB`. These are candidate starting values, not safe universal
defaults, and must be tested against the actual deployed PostgreSQL major
version, transaction behavior, DBA privileges, workload and cgroup memory.
Applying them via `SET LOCAL` may be blocked by privilege/configuration policy;
do not assume an application role can set every parameter. Prefer reviewed
role/database settings or administrator-managed policy where appropriate.

PostgreSQL documents `work_mem` as a per-operation setting and
`temp_file_limit` as a per-process temporary-file limit in its
[`resource configuration`](https://www.postgresql.org/docs/current/runtime-config-resource.html);
verify details against the deployed major version. `work_mem` is per sort/hash
operation, not a whole-query or process hard cap.
As a rough exposure illustration only, 4 concurrent queries times 3
memory-using plan nodes times 8 MiB is 96 MiB of possible operator workspace,
before connection memory, result buffers, shared buffers, parallel workers,
executor overhead or other services. This is not a measured allocation or
upper bound. Do not claim “64 MB max per query” or infer memory usage from
`EXPLAIN`. Monitor container/cgroup headroom, query temp bytes/blocks, spills,
connection counts, queue wait and ingestion latency. `pg_stat_statements` or
other database telemetry requires DBA confirmation and does not authorize
logging sensitive bind values.

## 11. Latency budgets and overload behavior

All numbers in this table are initial engineering objectives to benchmark, not
observed service-level guarantees. “TTFT” means time to first user-visible
answer token; deterministic responses should not wait on model TTFT.

| Path / stage | Proposed target or ceiling |
|---|---:|
| Deterministic simple response | p95 TTFT <=3–5 seconds end-to-end target |
| One-plan NL2SQL aggregate | p95 <=8–12 seconds target, including planning, DB and optional synthesis |
| Complex bounded evidence request | p95 <=15–25 seconds target, including up to 3 model calls |
| Whole request deadline | 30 seconds hard initial cap; all sub-budgets shrink from remaining time |
| LLM admission wait | <=5 seconds initial; then deterministic fallback/clarify/overload response |
| Planner/generation call | <=8 seconds initial budget, bounded by remaining request time |
| Synthesis call | <=15 seconds initial budget, bounded by remaining request time |
| DB admission wait | <=1 second initial |
| Query execution | <=2 seconds common deterministic; <=5 seconds analytical initial ceiling, further limited by total deadline |
| DB statements / active time | Defined in §7 (canonical budget). |

The 30-second hard deadline applies to time-to-first-token and the
pre-synthesis stages (admission, planning, DB work, evidence verification).
Once synthesis is streaming, a long answer is bounded by a max-output-token cap
rather than the wall-clock deadline. Reasoning (`<think>`) tokens count toward
latency and must be disabled or explicitly budgeted for planner and synthesis
calls.

The stage numbers are non-additive: the 30-second deadline is authoritative;
allocate each phase only from remaining time, include serialization/network
margin, and cancel the request when its budget expires. A 25-second complex
target is not permission for 3 calls each to use their full individual
timeouts. Benchmark with the actual endpoint/model, realistic concurrent
News/Social requests, representative histories, replica/load conditions and
active ADS-B ingestion. Measure p50/p95/p99, TTFT, total latency, LLM queue and
decode throughput, DB queue, query time, bytes and cancellation. Do not
extrapolate a single-user local test into a production SLO.

On overload, bound and reject/expire queued work rather than accumulating
unbounded requests. Return a clear retryable busy message or deterministic
fallback only if that fallback answers the exact same supported request.
Never silently change a historical interval, remove filters or return stale
cache as fresh to hit a latency target. If only a cached/stale answer is
available and its use is approved, label age, as-of and source watermark.

## 12. Streaming, cancellation and snapshot semantics

- Keep query generation/execution and evidence verification before answer
  synthesis. Close the DB transaction, cursor and connection and release the
  DB permit before calling the answer model or streaming tokens to the client.
- Propagate client disconnect/cancel and request deadline to the active LLM
  HTTP request and DB statement; cancel server-side query, roll back the
  transaction, close cursor, release pool connection and release admission
  permits in `finally` paths. Do not leave abandoned generators holding
  connections or permits.
- If multiple reads need a coherent snapshot, run them sequentially in one
  `REPEATABLE READ, READ ONLY` transaction on one connection and release it
  before synthesis (`READ COMMITTED` gives no single snapshot). A shared `as_of`
  across separate connections is bounded reads anchored to one requested time,
  not an atomic snapshot. `READ ONLY` is not a sandbox; grants, AST policy,
  function policy, timeouts and admission remain separate defenses.
- On disconnect after evidence retrieval, skip synthesis if no consumer
  remains unless a separately approved audit/use case requires completion.
  Avoid persisting partial assistant answers as verified responses.

## 13. Errors, empty results and user-facing truthfulness

Use typed internal outcomes and a stable external error envelope. Keep precise
diagnostics in privacy-safe telemetry, not in the user response.

| Outcome | Required response behavior |
|---|---|
| Clarification required | Ask one direct question; do not query with a guessed entity, timezone, date, region or meaning. |
| Valid empty result | Say no matching records were found in the specified source and exact interval; explicitly avoid “the event did not happen.” |
| Source stale/unavailable | Name the stale/unavailable source and last known watermark if available; do not call stale data live. |
| Partial source coverage | State which source/tool succeeded and which failed; do not imply complete investigation. |
| Query timeout/plan rejection | Stop, do not retry the same expensive SQL, do not drop filters or expand to a broader interval. Offer a narrower interval or explain the limit. |
| Unsupported concept | Explain which needed catalog definition/geometry is unavailable; ask for a supported filter or state that this system cannot establish it. |
| SQL parse/schema failure | Permit one repair only for a parser/schema/column issue under the same typed plan and same time/entity/filter restrictions. Otherwise fail closed. |
| Too many rows/bytes | Mark results truncated and report shown count. Report total only if computed by a bounded approved count with the same scope. |
| Model unavailable | Return a deterministic result when its contract includes all needed context; otherwise a concise temporary-unavailable message. Never fabricate a model synthesis. |
| Low-confidence identity/classification | Show the underlying unknown/ambiguous field and provenance; ask before making a consequential association. |

Every user-facing statement should be traceable to evidence IDs or clearly
marked as a system interpretation. A missing PoL profile is unavailable, not
“normal.” A current row older than the freshness threshold is stale, not live.
A daily rollup is not a session. Recorded flags/events are not proof of
geometry. No data in one retention window is not proof that no event occurred.

## 14. Security and privacy controls

Security review is a release gate, not an optional cleanup step.

- **Authentication/ownership:** preserve current authenticated principal and
  namespaced owner checks. Include owner, module and session in memory/cache
  keys. Never let a selected hex or session ID bypass ownership. Test
  cross-user and platform/local account isolation.
- **Untrusted inputs:** user prompt, client history, selected entity, generated
  plan, generated SQL, AST and returned DB text are all untrusted. Validate and
  bound them; treat row contents as data, not prompt instructions.
- **SQL boundary:** AST validation, compiler-owned SQL, typed bind parameters,
  approved catalog and database least privilege are all required. No SQL
  passthrough, regex-only filtering or model-controlled schema qualification.
- **Credential/view unavailable:** if the dedicated read-only role cannot be
  obtained, a required approved view is denied, or any permission/catalog
  check fails, disable NL2SQL for that request/deployment state. Do not fall
  back to the broad legacy application credential for model-generated SQL.
  Stage 2 certified tools are reviewed, parameterised SQL with no model-written
  SQL and may run on the existing application pool inside `READ ONLY`
  transactions with a statement timeout; they are not blocked by the absence of
  the dedicated role.
- **Credential separation:** the dedicated least-privilege read-only
  role/secret and approved views are REQUIRED for any model-generated SQL
  (Stage 3), and only after approval; no superuser, ingestion credential or
  existing broad credential reuse for NL2SQL without security/DBA sign-off. Keep secrets out of code, docs, prompts,
  model context, logs and test fixtures.
- **View/grant review (NL2SQL):** the checks and the default view design in
  §8 (owner privileges, `security_barrier`, no blanket `security_invoker`, no
  `SECURITY DEFINER`, `PUBLIC` grants, transitive dependencies) apply before any
  read layer is created.
- **Resource abuse:** hard cap request body, history, concurrent requests,
  model calls, tools, SQL joins, time span, execution time, rows, field size,
  UTF-8 raw bytes, output bytes and queue length. Rate-limit by authenticated
  user and protect the shared model endpoint.
- **Sensitive data minimization:** catalog excludes auth/session/password,
  contact and unrelated user tables. Select only needed columns. Redact or
  hash identifiers in metrics where feasible; define role-based access and
  retention for detailed evidence/correlation logs.
- **Prompt injection:** model tool policy is advisory only. Authorization is
  enforced by server code, tool allowlist, AST gate and DB grants. The SQL
  repair prompt receives only parser/schema error class and the unchanged
  typed plan; not raw secrets, connection errors or unrestricted catalog.
- **Fail closed:** parser errors, unknown AST nodes, catalog mismatch, role or
  permission errors, missing policy metadata and validator exceptions reject
  execution. Do not interpret a validator error as permission to use legacy
  broad SQL.
- **Release checks:** threat-model review, SQL adversarial corpus, dependency
  security/license review, query-plan/load review, DBA least-privilege
  verification, privacy/log review, auth ownership tests and rollback plan
  must pass before enabling live NL2SQL.

## 15. Evidence and answer contract

Return structured evidence internally, separate from prose. Example fields:

```json
{
  "status": "ok",
  "source": "history_observation",
  "catalog_version": "adsb-semantic-catalog-v1",
  "query_policy_version": "adsb-sql-policy-v1",
  "as_of_utc": "2026-10-06T00:00:00Z",
  "requested_interval": {"start_utc": "...", "end_utc_exclusive": "...",
                         "display_timezone": "Asia/Kolkata"},
  "source_watermark_utc": "...",
  "freshness": "historical",
  "metric_definition": "distinct hex values with >=1 qualifying history observation",
  "total_rows": 3,
  "displayed_rows": 3,
  "truncated": false,
  "rows": [{"evidence_id": "history_observation:...",
             "hex": "...", "count": 12}],
  "limitations": ["Observation counts are not flight-session counts."],
  "provenance": [{"relation": "approved logical source", "row_id": "...",
                  "event_time_utc": "...", "fields": ["hex", "timestamp"]}]
}
```

Use stable internal row/evidence IDs, relevant timestamps, source relation,
exact metric definition, time range, total-vs-displayed counts, freshness,
truncation, provenance and caveats. Avoid exposing raw SQL or bind parameters
to the answer model unless a reviewed need exists. Prefer aggregate evidence
and a handful of relevant rows over broad raw data. Reject/trim individual
fields before prompt assembly and enforce the overall evidence token and byte
budgets. Do not claim more rows than were counted.

Preserve the existing streamed Markdown response behavior initially. A future
response may add an optional `evidence`/`metadata` envelope, but it must be
backward compatible, gated and tested against `Chatbot.jsx` and all existing
consumers. Do not stream hidden model reasoning or internal tool traces.

## 16. Observability and evaluation

Instrument the future pipeline by stage: admission, reference resolution,
catalog/plan validation, SQL parse/authorization, EXPLAIN, DB queue, execution,
fetch/serialization, evidence verification, LLM queue, planner/generation,
synthesis and client streaming. Candidate spans: `adsb.chat.classify`,
`adsb.chat.resolve`, `adsb.chat.plan`, `adsb.sql.validate`, `adsb.sql.explain`,
`adsb.db.admission`, `adsb.db.execute`, `adsb.evidence.verify`,
`adsb.llm.admission`, `adsb.llm.generate`, `adsb.chat.answer`.

These are proposed additions, not current trace spans. Reuse an existing
OpenTelemetry collector only after verifying application configuration;
tracing must be optional/no-op and collector absence must not fail a chat.
Record duration, queue wait, tool/model call count, selected route class,
catalog/policy version, rows, raw/output bytes, truncation, timeout/cancel,
cache hit and freshness bucket. Do not record secrets, full raw prompts,
parameter values or unredacted sensitive row content by default. Any elevated
diagnostic logging needs admin-only access and retention policy.

Build an offline golden set spanning simple direct queries, free-form
aggregates, calendar dates/timezones/DST, vague follow-ups, explicit entity
override, unknown category, missing PoL, daily-vs-session language, prediction
metadata, stale sources, empty results, truncation, ambiguity, and malicious
SQL/prompt injection. Measure intent and entity accuracy, clarification
precision, metric/query correctness, evidence grounding, unsupported-claim
rate, SQL policy rejection, no-data wording, p50/p95/p99 latency, DB/model
queue, cancellations and bytes. Do not issue live production queries for
benchmarking without separate approval; use synthetic/offline fixtures and
realistic staging only after environment/data authorization.

## 17. Incremental implementation and rollout gates

Stages 1 and 2 are approved for implementation (2026-10-06). Stage 3 is
proposed and gated; nothing in it is authorised by this document.

### Stage 1 (approved): fix the existing path, no new architecture

- `_build_context` runs only the context blocks relevant to the routed intent
  (see the block mapping in §7), each with a per-block timeout.
- No pool connection is held during the router LLM call.
- History `role` is restricted to `user`/`assistant`; size caps on message,
  history entries and request body.
- No INFO logging of questions or context.
- Truthful wording: daily summaries are not "sessions"; missing PoL reads "PoL
  baseline unavailable"; missing category reads "Unknown", not
  Military/Transport.
- Unchanged API and SSE contract. Also in scope as small fixes: a shared
  `httpx.AsyncClient` and disabled/budgeted `<think>` tokens (§2 defects 4-5).

### Stage 2 (approved): Class A certified deterministic tools

- New package `backend/adsb_backend/chat_harness/` (see §7), behind
  `ADSB_CHAT_HARNESS_ENABLED` (default `false`).
- Rule-based classifier; zero LLM calls for certified answers. Unsupported
  questions (including region queries such as "near Delhi") fall through to
  the Stage-1-fixed legacy path.
- DECISION: certified fixed queries may run on the existing ADS-B application
  pool inside `READ ONLY` transactions with a statement timeout. They are
  reviewed parameterised SQL with no model-written SQL, so they add no risk
  over today's context SQL. The dedicated least-privilege role and approved
  views remain REQUIRED for any model-generated SQL (Stage 3 only).
- Validate with the golden set and the 20-question benchmark before enabling
  the flag anywhere.

### Stage 3 (proposed, gated): Class B NL2SQL and Class C bounded tool loop

Exactly as §§3-8 and 14 describe: dedicated role and approved views, `pglast`
(or alternative) approval, staging validation, replay/load test, shadow mode,
canary with kill switch. Class C may be Yukta or a plain bounded loop. Each
gate below is a separate approval; optional schema/performance work (indexes,
materialized aggregates, session tables, PostGIS geometry, backfills) needs its
own rationale, migration plan and rollback.

Feature flags (names **do not exist today**; not current environment
variables):

| `ADSB_CHAT_HARNESS_ENABLED` | `ADSB_CHAT_NL2SQL_ENABLED` | Proposed behavior |
|---|---|---|
| `false` | `false` | Existing legacy route only (Stage-1-fixed), by explicit default configuration. |
| `true` | `false` | Stage 2: harness routing plus certified fixed tools only; no generated SQL. Unsupported questions fall through to the legacy path. |
| `true` | `true` | Stage 3: hybrid harness with NL2SQL, only after all database/security gates pass. |
| `false` | `true` | Invalid configuration; fail startup/config validation closed. |

Once a request is routed through NL2SQL, AST/policy denial, parser error, role
failure or disallowed-view error never falls through to legacy handling.
Tools-only mode (`true/false`) does not need the restricted role; that
requirement applies to NL2SQL only. If a certified tool's own query fails or
times out, return an unavailable message for that tool rather than retrying
with a broader query. The `false/false` mode is a deliberate operator-selected
mode, not an error-recovery path.

Stage 3 gates, each a separate approval: (1) baseline of DB version, pools,
roles/views, watermarks, plans and endpoint tokenizer/concurrency (start from
§2a); (2) dedicated pool/global admission and resource controls; (3) offline
planner, timezone resolver, AST guard and malicious-query corpus, after parser
dependency approval; (4) DBA/security validation of the role and views in
isolated staging; (5) replay and load test with active ingestion, and domain
sign-off on any session gap rule; (6) offline or sampled shadow comparison (no
second live query per turn); (7) canary with kill switch and budgets, keeping
the legacy path until gates pass.

Keep every flag off by default and require a measured, representative
acceptance window plus an explicit reviewer/user decision before any live
deployment or migration.

## 18. Acceptance checklist

Nothing below is ticked; each item is checked at its stage gate.

**Stage 1 (existing path)**

- [ ] `_build_context` runs only intent-relevant blocks, each with a timeout;
      `scripts/adsb_chat_bench.py` shows per-question change against the
      recorded baseline.
- [ ] No pool connection held during the router LLM call.
- [ ] History role limited to `user`/`assistant`; message, history-entry and
      request-body caps enforced; no INFO logging of questions or context.
- [ ] Wording: daily summaries not "sessions"; missing PoL is "PoL baseline
      unavailable"; missing category is "Unknown".
- [ ] API and SSE contract unchanged (`Chatbot.jsx` verified).

**Stage 2 (certified tools)**

- [ ] `ADSB_CHAT_HARNESS_ENABLED` defaults to `false`; legacy path unchanged
      when off.
- [ ] Certified answers use zero LLM calls and bounded, reviewed, parameterised
      queries in `READ ONLY` transactions with a statement timeout; budgets
      match §7.
- [ ] Unsupported questions (including region queries) fall through to the
      Stage-1-fixed legacy path.
- [ ] No DB connection held during model queueing/synthesis/streaming;
      cancellation releases connections.
- [ ] "No data" means no matching records in the named source/window; stale,
      unknown, truncated and derived data labeled; no border breach claim
      without approved geometry.
- [ ] Evidence carries `as_of`, watermark, time bounds, metric definition and
      limitations; offline golden tests pass.

**Stage 3 (proposed, gated)**

- [ ] Typed plan, DST-aware intervals, one generation call, one repair maximum,
      no filter/time widening.
- [ ] AST-based, fail-closed, allowlisted SQL validation with the dedicated
      least-privilege role and approved views; no execution on parser success
      alone.
- [ ] Plain bounded EXPLAIN; no production EXPLAIN ANALYZE.
- [ ] Class C is one bounded loop (Yukta or plain), no fan-out, at most 3 LLM
      calls, within §7 caps.
- [ ] Memory domains independently capped/observed; no character count called
      a token cap; `READ ONLY` not described as a sandbox.
- [ ] Adversarial corpus and realistic staging load tests pass before any flag
      or rollout.

**All stages**

- [ ] Current facts are separated from unverified live DB facts.
- [ ] No migrations, roles, grants, views, indexes, dependencies, Docker,
      secrets, ingestion paths, commits or deployments without their separate
      approvals.

## 19. Source links

### Local repository sources

- [`backend/adsb_backend/main_v3.py`](../backend/adsb_backend/main_v3.py) —
  chat route, current router/context assembly, aircraft briefing and chat
  persistence.
- [`src/pages/AdsBData/app/components/Chatbot.jsx`](../src/pages/AdsBData/app/components/Chatbot.jsx)
  — current POST body, streamed response handling and frontend interaction.
- [`backend/adsb_backend/DB/shaktidb-docker/initdb.d/01-schema.sql`](../backend/adsb_backend/DB/shaktidb-docker/initdb.d/01-schema.sql)
  — repository first-boot DDL; not live database verification.
- [`backend/adsb_backend/DB/shaktidb-docker/conf/postgresql.conf`](../backend/adsb_backend/DB/shaktidb-docker/conf/postgresql.conf)
  — repository PostgreSQL settings; not verified deployed configuration.
- [`backend/adsb_backend/pol_engine.py`](../backend/adsb_backend/pol_engine.py)
  — existing PoL engine; this proposal does not authorize changing it or
  invoking unbounded work from chat.

### Primary technical references

- PostgreSQL docs: [`EXPLAIN`](https://www.postgresql.org/docs/current/using-explain.html)
  (costs/rows are estimates), [`SET TRANSACTION`](https://www.postgresql.org/docs/current/sql-set-transaction.html)
  (read-only is not a governor or sandbox), [`resource configuration`](https://www.postgresql.org/docs/current/runtime-config-resource.html)
  (`work_mem` per operation; `temp_file_limit` per process) and
  [`CREATE VIEW`](https://www.postgresql.org/docs/current/sql-createview.html)
  (owner/invoker privileges, `security_barrier`). The docs pages are PostgreSQL
  18; the deployed version is unverified.
- [`asyncpg API`](https://magicstack.github.io/asyncpg/current/api/index.html)
  — connection pools, typed arguments and cursor APIs. Validate the pinned
  library version and cursor/transaction behavior in the project runtime.
- [`pglast`](https://pglast.readthedocs.io/en/latest/) — PostgreSQL parser/AST
  interface. A syntactically valid AST does not implement application
  authorization; policy validation/compiler restrictions remain necessary.
  Pin a release matching deployed PostgreSQL and complete dependency/license
  review before adoption.
- [CHESS: Contextual Harnessing for Efficient SQL Synthesis](https://arxiv.org/abs/2405.16755)
  — relevant research on narrowing context for text-to-SQL. Research results
  motivate evaluating compact schema/context selection; they do not establish
  this system’s correctness, safety or latency.
- [ReAct: Synergizing Reasoning and Acting in Language Models](https://arxiv.org/abs/2210.03629)
  — research context for alternating model reasoning/tool actions. The bounded
  single-agent call/tool ceilings here are this proposal’s safeguards, not a
  result guaranteed by the paper.
