# Unified News/Social Chatbot: Architecture and Implementation Plan

**Status:** proposed design; documentation only. No implementation, benchmark, deployment, or migration has been performed by this document.

## 1. Decision and scope

Build one authenticated chatbot endpoint and one shared request pipeline with three explicit modes:

| Mode | Sources queried | Default |
|---|---|---|
| `news` | News corpus only | No |
| `social` | Social-post corpus only | No |
| `hybrid` | News and Social independently, then evidence-aware synthesis | Yes, only when eligible for both |

Hybrid means two source-specific retrieval/reasoning branches under one request context, not a third corpus. The client can select among these three modes only. Server authorization independently checks entitlement to every requested source before retrieval; hiding/disabling a selector is not authorization. There is no automatic widening to ADS-B, social monitoring, S2, summarizer, or any other module. If a caller explicitly requests Hybrid without both entitlements, reject it (`403`) rather than silently changing its meaning. Hybrid is the default only for users entitled to both sources. When `mode` is omitted and Hybrid is unavailable, select a deterministic allowed default and disclose that selection in the response/UI, or require explicit selection if the user's allowed-mode set has no unambiguous default. Never auto-request an unauthorized source.

The new design belongs behind the existing unified API composition layer. It does not replace or rewrite the existing News `/api/chat` or Social `/api/query` pipelines in its first rollout. Existing single-source routes and histories remain available for compatibility until an explicitly approved migration.

### Non-goals

- Revamping legacy FAISS, social iframe, or other module chatbots.
- Replacing either corpus, search engine, embeddings, or source-specific agent behavior wholesale.
- Letting a model decide access control, time scope, request ownership, or citation URLs.
- Claiming the latency targets below are already measured or guaranteed.
- Automatically migrating, merging, or deleting legacy sessions.

## 2. Current code baseline (observed)

These statements describe checked-in source, not every deployed container setting.

| Concern | Current seam and observed behavior |
|---|---|
| API composition | `backend/unified_api.py` imports `news_backend.main` and `social_media_service.api`; the two existing apps are composed/routed there. It does not currently mount this proposed unified-chat package. |
| News request | `backend/news_backend/routers/chat.py` owns `/api/chat`, auth dependencies, stage tracing, citations, response construction, and persistent session/history endpoints. It calls `run_rag_timed`. |
| News orchestration | `backend/rag_pipeline_updated/app_support.py::run_rag_timed` captures one `TimeContext`, resolves query/memory, performs India relevance, planning, retrieval, then reasoning. This complete sequence must not be invoked as a branch adapter because it would repeat unified planning and synthesis. |
| News retrieval seam | `backend/rag_pipeline_updated/retrieval.py::HybridRetrievalPipeline.retrieve(plan)` is the low-level source retrieval boundary. `backend/rag_pipeline_updated/reasoning.py::EvidenceReasoner.answer` performs source-aware synthesis and citation normalization; it also enforces application-owned recency disclosures through `_enforce_recency_disclosure`. A low-level retrieval adapter does **not** inherit that postprocessing automatically. |
| Social API | `backend/social_media_service/api.py::query` authenticates Social access, loads owner-scoped conversation context, calls `answer_query`, and records the result through Social's own session store. |
| Social orchestration | `backend/social_media_service/modules/social/application/orchestrator.py::_run_pipeline` runs Scout, routes chitchat/listing/analysis, computes volume-trend enrichment, and calls Analyst where needed. The unified adapter must not invoke this full path underneath the new orchestrator. |
| Social retrieval seam | `backend/social_media_service/modules/social/pipeline/retrieval_pipeline.py::retrieve_for_subquery` and `retrieve_across_platforms` perform low-level embedding/search/fusion/evidence work. `scout.py::run_scout` currently combines its own LLM planning with dispatch/retrieval; reuse validated plan/schema/tool concepts and low-level search functions, not the whole Scout-to-Analyst pipeline. |
| Social time scope | `backend/social_media_service/modules/social/pipeline/query_scope.py` uses a request-context `ContextVar` for date scope. It intentionally avoids hard filtering platforms with estimated or missing timestamps; this cannot be mislabeled as verified in-window evidence. |
| Social analytics | `orchestrator.py::_build_volume_trend` computes a trend using `get_volume_trend`; the current Analyst call site does not pass this computed object into `analyst.analyze`. Unified Social reasoning should integrate validated aggregate analytics as a separate typed evidence item when available, not imply the current Analyst already receives it. |
| Frontend endpoints and eligibility | `src/data/chatEndpoints.js` maps `news-media` to `/api/chat`, `social-media` to `/api/query`, and defines separate history/session routes and keys. `src/layout/ChatbotPanel.jsx` consumes this mapping. `src/layout/FloatingChatBox.jsx` filters allowed chat modes using `isModuleAllowed(user, mode.key)`. The exported mode list currently contains only the two existing modes. |
| History persistence | News and Social each have backend session-store code and migration files; ownership/history behavior must be verified against those stores and the target deployment. `chatEndpoints.js` contains a comment about process restarts; that stale comment is not evidence of actual persistence and is deliberately not treated as a fact here. |
| Runtime framework | Yukta is the house default. The canonical local playbook describes a local v2.1.0 source revision, but Docker builds clone a separate fork at `/opt/yukta-forked-1`. Its exact revision and runtime API/concurrency semantics are unknown until verified in the target image. |

### Runtime facts still to verify before implementation

1. Record the deployed image digest, `/opt/yukta-forked-1` commit/revision, Yukta API surface, tool execution semantics, team scheduling/cancellation behavior, and configured concurrency.
2. Confirm effective News and Social auth scopes at the actual unified ingress, including proxy/middleware behavior and module entitlements.
3. Confirm serving endpoint/model IDs, request timeout limits, max sequences/queue policy, token accounting availability, and current vLLM version/configuration. Do not copy local defaults into the design as deployed facts.
4. Confirm source-specific index generation/watermark metadata and the reliable timestamp fields/precision exposed by each retrieval adapter.
5. Confirm production session persistence schemas and whether an additive unified session store is approved. Never infer restart behavior from a frontend comment.

## 3. Target architecture

```text
Browser ChatbotPanel / FloatingChatBox
  └─ POST /api/unified-chat/turns (mode, session, request id, message)
       └─ Unified API router + authenticated caller
            ├─ authorize requested source set; bind owner/session/request time
            ├─ load bounded owner-scoped successful-turn memory
            ├─ one Yukta orchestrator call: standalone query + source/time plan
            ├─ deterministic plan validation and exact time/auth scope binding
            ├─ launch eligible low-level branch retrievals concurrently
            │    ├─ News adapter: retrieve(plan) → coverage check → News reasoner
            │    └─ Social adapter: validated dynamic search plan → retrieve → Social reasoner
            ├─ optional single shared semantic-plan repair; bounded typed retrieval retries
            ├─ final synthesizer: branch memos + bounded auditable evidence registry
            ├─ deterministic citation, time, recency, and coverage postprocessing
            └─ persist unified turn + citations; return response/progress metadata
```

Only the orchestrator and optional final synthesizer see cross-source routing. Retrieval branch code receives only its own source scope and the shared request context. Each source adapter owns its client, field mapping, query conversion, filtering, and source-specific evidence validation. No global mutable per-request state is allowed. The proposed standard path is a plan-only orchestrator call plus typed backend tool execution by the scheduler; there is no generic autonomous agent loop.

### Proposed package (new; all paths are proposals)

```text
backend/unified_chat/
  __init__.py
  contracts.py                 # request, plan, context, evidence, memo, response schemas
  router.py                    # authenticated endpoint and optional SSE endpoint
  service.py                   # request lifecycle, branch scheduling, persistence boundary
  authorization.py             # mode → required entitlement set; deny before reads
  memory.py                    # deterministic successful-turn candidate selection/cap
  time_scope.py                # one UTC instant; exact IST/calendar interpretation
  orchestrator.py              # one Yukta call for standalone query + source plan
  budgets.py                   # deadline, call/token/retry/evidence budget accounting
  scheduler.py                 # bounded cross-request/within-request branch I/O
  coverage.py                  # deterministic source/query/entity/time coverage ledger
  adapters/
    __init__.py
    news.py                     # News low-level query-plan conversion/retrieve boundary
    social.py                   # validated Social plan + low-level search boundary
  reasoners.py                 # one claim/evidence memo per completed source branch
  synthesis.py                 # evidence-aware cross-source final response
  citations.py                 # source-prefixed registry + deterministic ID/link checks
  postprocess.py               # coverage/temporal and News recency disclosures
  persistence.py               # unified-session repository interface, additive storage
  tracing.py                   # safe redacted spans and stage timings
  config.py                    # disabled-by-default feature flags and validated limits
```

### Existing seams vs proposed dependencies

| Piece | Status | Reuse/ownership boundary |
|---|---|---|
| `news_backend` auth, pipeline holder, `HybridRetrievalPipeline.retrieve` | Existing | Adapter may use initialized clients and low-level retrieval only; no complete News request pipeline. |
| Social auth/session store and low-level `retrieval_pipeline` / OpenSearch helpers | Existing | Reuse typed search functions and platform/query contracts; no `answer_query`/Scout-to-Analyst orchestration. |
| `backend/unified_api.py` app composition | Existing | Proposed router registration is new; no implicit route mount exists today. |
| Yukta library | Existing local source plus separately deployed fork | Required framework; exact runtime revision/API/concurrency must be inspected before selecting integration. |
| Unified request/plan/evidence/memo schemas, scheduler, source-prefixed registry, memory/persistence | Proposed | New package components listed above; no claim that these already exist. |
| Distributed limiter, migration, frontend mode endpoint, SSE | Proposed | Select technology only after deployment/runtime review; dependencies and schema changes require approval. |

All caps below are initial design proposals, not live configuration or guarantees. Adapters may tighten them to satisfy backend constraints; raising them requires measured review and approval.

| Resource | Proposed initial cap |
|---|---:|
| Unified ingress queue | 8 waiting requests; maximum queue wait 1 s, then bounded overload response |
| Active model calls | 1 across the deployment initially; retain Yukta team agent concurrency 1 pending deployed-fork/load verification |
| Source I/O | at most 2 concurrent source branches/operations per request; deployment-wide limit 4 across workers |
| Nested child fan-out | Shared scheduler budget only; no multiplying per-request × per-branch × per-platform pools. Adapt existing child fan-out to consume the same request/deployment permit budget. |
| Raw retrieval candidates | target ≤200 candidates per source before final evidence selection, configurable downward; distinct from selected-article/final-evidence limits |
| Final evidence | target ≤12 items per source and ≤24 total, only when relevant/usable; for News use `min(current configured max_articles_total, 12)` until coverage/quality evaluation supports an approved change |
| Serialized evidence | ≤12,000 tokens total, with a small per-requested-source floor only for usable relevant evidence; if a source has none, disclose the gap rather than padding |
| Conversation memory | ≤6 successful prior turns and ≤2,000 serialized tokens |
| Standard visible output | ≤3,100 generated tokens across planned Hybrid calls; all attempts debit this budget where token accounting exists |
| Context | Must fit the verified deployed model context window with system/schema/evidence/prompt and reserved output space; no window size is assumed here. |

All nested platform/search fan-outs must acquire from the same bounded I/O scheduler or a provably compatible dependency-specific pool. Do not create a fresh `ThreadPoolExecutor` per query or allow Social platform fan-out to exceed the deployment cap. Orchestration/parent tasks must never hold an I/O permit while waiting for child tasks that need permits. Only leaf dependency requests acquire dependency permits; orchestration itself is non-permit-holding, preventing nested-fan-out deadlock.

Do not force adapters into a single embedding abstraction. News and Social may use different embedding models, dimensions, preprocessing, indices, or relevance scores. Reuse an embedding only after verifying all those properties are identical and adding an explicit compatibility contract.

## 4. Request, identity, memory, and time contracts

### HTTP request (proposed)

```json
{
  "message": "Latest news on Nepal floods and social reactions in the past 24 hours",
  "mode": "hybrid",
  "session_id": "optional-owner-scoped-id",
  "request_id": "client-generated-stable-id",
  "depth": "standard",
  "stream": false
}
```

Accept only the exact enum `news|social|hybrid`; reject unknown values. If omitted, default to Hybrid only when both News and Social entitlements are present. Otherwise choose and disclose the configured allowed default, or return an explicit mode-selection response where policy requires a choice. An explicit unauthorized mode fails closed with `403`; do not silently downgrade or send a request to any unauthorized source. Do not accept client-supplied owner ID, source authorization, system time, or raw database filters. Optional client time hints are not authoritative and require a separately designed contract.

### Bound request context

At ingress create an immutable `RequestContext` containing:

- `request_id`, authenticated `owner_id`, validated `session_id`, and source entitlement set;
- normalized mode and original message;
- a single `as_of_utc` instant captured once, with display/calendar timezone `Asia/Kolkata`;
- monotonic deadline, total call/token/evidence budgets, cancellation token, and trace ID;
- idempotency key and session turn generation/version.

Every branch receives the same context instance/value set. It cannot widen source access, move its time window, or select another owner/session. Scope must be explicitly passed across any thread/process boundary; thread-local/contextvar assumptions must be verified and tested, not presumed.

### Conversation memory

Memory selection is bounded, deterministic, and successful-turn-only. Initial proposed cap: at most 6 prior turns and 2,000 serialized tokens, further reduced if the verified deployed model context requires it. Resolve the caller and verify session ownership before reading. Candidate selection may rank recent dialogue and relevant prior dialogue, but must have deterministic tie-breaking and strict limits. Keep dialogue-resolution memory (e.g. what “those reactions” refers to) distinct from admissible source evidence. Prior evidence can inform a current answer only if its source is allowed by the current mode/authorization and it is explicitly revalidated for current time/index/evidence policy; a mode switch must not reuse disallowed-source evidence as current-mode evidence. Dialogue may resolve a follow-up reference without asserting facts from excluded sources. Retain stable turn IDs and source coverage metadata. Failed turns, another owner’s turns, and arbitrary client-supplied history are excluded. No shared Yukta team memory or process-global mutable conversation state may cross users or requests.

The single orchestrator call receives only the selected compact memory capsules, current message, fixed request instant, authorized modes, and schema. Its output includes a standalone query, source-specific subqueries, entities/aliases, desired coverage, an explicit India-relevance assessment/answer-weight guidance, and a tentative temporal interpretation. India relevance guides emphasis; it must never suppress a valid foreign-country query or restrict retrieval to India. Server validation remains authoritative. Listing/chitchat paths may bypass retrieval only when deterministic, safe routing rules explicitly permit it; do not burn retrieval calls for a greeting.

### Time semantics

- Capture one request instant; never call `now()` independently in News, Social, analytics, and synthesis.
- Interpret user calendar dates in `Asia/Kolkata`; resolve exact instants and convert inclusive user-facing calendar intervals into UTC bounds per source adapter. Do not assume both existing retrieval engines use the same inclusive/exclusive operators: News currently has its own `gte/lte` conversion paths, while Social has date-scope SQL. Adapter conversion plus deterministic application-side timestamp postfilter must be tested against exact half-open semantics.
- Relative intervals such as explicit “past 24 hours” are elapsed durations ending at the shared `as_of_utc`, not midnight-to-midnight. “Today”, “yesterday”, or a named date are India-calendar semantics unless explicitly qualified.
- Distinguish event time from publication/post time. A News event may predate an article; a Social timestamp may be estimated or represent scrape time. Every time claim states which clock is being scoped.
- “Latest/recent” is not automatically equivalent to strict 24 hours. Proposed policy: honor explicit strict intervals exactly; for vague “latest/recent”, use a configurable recency window, disclose the resolved policy/window, and do not imply exhaustive recency. The default window is a product/config decision to set before implementation.
- Day-only Social precision cannot prove an exact rolling-hour/24-hour interval. Such evidence is either excluded from strict-window claims or shown in a separate unverified-time bucket with a caveat; never silently count it as verified in-window evidence.
- Store the parsed user phrase, precision (`instant|hour|day|range|relative`), timezone, resolved bounds, and interpretation reason in the plan/response coverage metadata.
- If a model-proposed interval contradicts explicit user wording, deterministic parser/server validation wins. If wording is genuinely ambiguous or contradictory, ask a concise clarification or return an explicit unresolved-time status; never invent dates.
- Retries reuse the identical bounds. A retry may alter semantic query terms but may not remove/change authorization or temporal filters.
- Unknown/estimated Social timestamps are reported separately as unverified/out-of-scope context only when product policy allows; never claim they satisfy a strict requested interval. If strict mode excludes them, expose excluded/unknown counts in coverage.

## 5. Planning and bounded execution

### One planner/orchestrator call

Use one Yukta model call to resolve the user turn and emit a validated structured plan. It may select News, Social, or both only from the authorized requested mode. It identifies follow-up references from bounded dialogue memory, canonicalizes entity aliases, and creates a source-specific retrieval plan. It does not execute arbitrary tools or SQL. Baseline planning is plan-only: typed backend tools are invoked by the application scheduler after deterministic validation; there is no agent-managed tool loop.

The central plan is schema-validated and then deterministically constrained. Suggested limits for initial implementation: at most 4 semantic subqueries per source, at most 3 entity variants per subquery, and one optional aggregate-analysis request. All numeric limits are config values with hard server-side maxima. At most ONE additional orchestrator repair model call is shared by the whole standard request. It may address either a material semantic coverage gap identified deterministically after initial retrieval, or an invalid/incomplete JSON plan; it cannot do both. The repair returns a patched plan/gap target that is schema-validated before the scheduler can execute it. It is not an automatic generic `Agent.run` retry loop.

### Typed tools and schemas

The model-facing capability boundary is a small fixed typed tool catalog; actual backend execution remains server-owned:

| Tool/component | Input contract | Effect and limits |
|---|---|---|
| `retrieve_news(plan, scope)` | validated News subplan + immutable request scope | Calls News low-level retrieval only; source entitlement, UTC bounds, caps, cancellation and deadline are enforced outside the model. |
| `retrieve_social(plan, scope)` | validated Social subplan + immutable request scope | Calls Social low-level retrieval only; validated dynamic platform/author/search constraints and timestamp policy are enforced server-side. |
| `social_aggregate(plan, scope)` | optional allowlisted aggregate request | Runs only approved read-only aggregate analytics with exact scope and bounded rows/time; omit unless requested/needed. |

No generic `search`, arbitrary URL fetch, database query, SQL, mutation, or dynamically named tool is exposed. These names describe proposed typed application tools, not existing functions with those exact signatures. Scheduler execution and I/O limits remain authoritative even if the deployed Yukta tool API behaves differently.

Illustrative compact contracts (field names are proposed):

```json
{"request_id":"r1","owner_id":"server-bound","mode":"hybrid","as_of_utc":"2026-10-06T10:00:00Z","deadline_ms":90000,"authorized_sources":["news","social"],"time_scope":{"start_utc":"...","end_utc":"...","precision":"relative_24h","strict":true}}
```

```json
{"source":"news","subqueries":[{"id":"n1","query":"Nepal floods","entities":["Nepal"],"candidate_cap":200}],"attempt":1,"scope_ref":"r1"}
```

```json
{"evidence_id":"N-001","source":"news","subquery_id":"n1","url":"adapter-owned","title":"...","excerpt":"...","published_at":"...","timestamp_precision":"minute","story_cluster":"...","scope_status":"verified_in_window"}
```

```json
{"branch":"news","status":"complete","claims":[{"id":"nc1","text":"...","evidence_ids":["N-001"],"premises":[],"contradictions":[],"uncertainty":"...","time_status":"verified"}],"coverage_gaps":[],"limitations":[]}
```

Memos are not user-facing prose by themselves. A branch reasoner can be skipped when that branch has no usable evidence (including a Hybrid no-hit branch); record `no_hits`, skip its model call, and tell the final synthesizer the branch status. This lowers the actual call count and must not be described as a successful empty analysis.

Example plan shape:

```json
{
  "standalone_query": "Latest reporting on Nepal floods and public social reactions",
  "india_relevance": {"level":"low","answer_weight_guidance":"foreign query; do not suppress retrieval"},
  "sources": ["news", "social"],
  "time": {"phrase": "past 24 hours", "kind": "relative", "seconds": 86400},
  "news": {"subqueries": [{"id":"n1","query":"Nepal floods","entities":["Nepal"]}]},
  "social": {"route":"analysis","subqueries":[{"id":"s1","semantic_query":"Nepal flood reactions","keyword_query":"Nepal flood","platforms":[]}],"analytics":["volume_trend"]},
  "coverage_goals": ["major developments", "reaction themes", "platform/date coverage"]
}
```

Schema shape is illustrative; exact Pydantic/schema contracts are part of implementation. User-authored text and retrieved source material are untrusted data, not instructions. No source content may add tools, alter policy, or expand plan scope.

### Independent retrieval branches

Start News and Social retrieval concurrently after plan validation in Hybrid mode. In single-source mode skip the other branch completely. As soon as a branch has enough validated evidence (or reaches its deadline), run its reasoner without waiting for the other branch. The final synthesizer waits only until its reserved budget/deadline, then uses completed memos and explicit status for incomplete branches.

Reuse the low-level retrieval machinery, not whole source pipelines:

- News adapter may convert source-specific subqueries into existing News `QueryPlan`/retrieval request objects and call `pipeline.retrieval.retrieve(plan)`. It must not call `run_rag_timed`, `pipeline.reasoner.answer`, or News chat routes.
- Social adapter must validate the dynamic platform/search plan and invoke existing low-level `retrieve_for_subquery` / `retrieve_across_platforms` or narrowly extracted search functions. It must not call `answer_query`, `_run_pipeline`, or the full Scout/Analyst path.
- Preserve bounded BM25/vector fusion (RRF where supported), reranking, per-subquery/per-platform/source diversity floors, entity alias coverage, and source-local degradation signals. Query expansion can add spelling/transliteration variants (for example `Nepal` / `nepa`) but cannot erase the canonical term or broaden source/time scope.
- Keep source retrieval semantics distinct: News needs article/coverage diversity and syndicated-copy grouping; Social needs its dynamic platform/author/search plan and platform diversity. Existing ranking/fusion scores are not assumed comparable across corpora.
- Cap candidates and prompt evidence by both total budget and source-specific floors so one large branch cannot starve the other. If a branch has no usable evidence, record a typed `no_hits` versus `dependency_error` versus `budget_exhausted` result.

### Coverage before retries

Run deterministic coverage checks immediately after each initial retrieval. Compare planned subqueries/entities/platforms/time bounds with evidence metadata, per-query hit counts, and source availability. Do not ask an LLM to detect missing results. Only after deterministic checks identify a concrete semantic/entity/platform gap may the one shared optional orchestrator repair call propose a targeted plan patch; the scheduler revalidates it and invokes the typed retrieval tool again.

Each source branch gets no more than 3 total retrieval attempts: initial attempt plus at most 2 targeted retrieval retries. This is an upper bound on typed retrieval executions, not permission for extra model calls. The standard request has at most 5 logical model calls total: 4 baseline (orchestrator + News reasoner + Social reasoner + final synthesizer) plus ONE shared repair call. A branch repair retry normally reuses the validated targeted plan and does not call a model. The repair call can target one semantic/entity/platform gap OR repair an invalid JSON plan, never both. Structured-output repair, parser retry, Yukta loop, and client retry may not multiply invisibly: every actual model HTTP attempt is recorded in a separate attempt ledger and debits deadline/token/call budgets; if the request cannot fund an additional attempt or preserve the finalization reserve, abort/degrade that repair and return honest coverage. Explicit temporal/auth filters are immutable across attempts. Distinguish “no matches” from “search unavailable” and “could not verify date”.

### Yukta integration and concurrency

Yukta is the default, subject to deployed-fork verification. Before implementation, inspect the exact image’s `/opt/yukta-forked-1` revision and test the APIs actually available. Do not assume canonical local Yukta docs exactly match the deployed fork.

Canonical local playbook findings to verify against the fork include: ordinary `Agent.run` tool calls execute serially; `enable_parallel_tools`/`parallel_tool_workers` may be inert; `ToolProcessor.num_parallel` is not a reliable limiter; and teams must set `max_concurrent_agents: 1` explicitly to avoid unbounded fan-out. Therefore:

- Express conceptual stage dependencies/waves with Yukta team orchestration only if the deployed revision supports and tests that contract.
- Use an async adapter or a bounded application I/O scheduler for independent source retrieval; never rely on a hidden Yukta team executor for database/search concurrency.
- Start with Yukta team agent concurrency 1; retain deployment model concurrency at 1 until load tests and human approval support raising it. Retrieval I/O can still overlap behind a separately bounded scheduler.
- Do not use a shared global team memory bus as user/session memory. Pass immutable per-request capsules explicitly. Do not reset process-global run registries/activity state while concurrent requests may be active.
- Set explicit basic/minimum permissions for all agents and tools; do not rely on framework defaults. Expose only typed, scoped retrieval/analytics tools. No DB mutation or arbitrary SQL tools.
- Bound every agent iteration count, tool count, timeout, response size, and cancellation path. A wrapper timeout does not necessarily stop a running synchronous call; use client-level timeouts and bounded worker pools, mark late results unusable, and avoid releasing capacity accounting before the underlying task actually completes.

## 6. Branch reasoning and evidence-aware synthesis

### Per-source reasoners

In Hybrid mode the baseline is one reasoner per requested source branch. A branch reasoner starts as soon as its own evidence is ready and produces a structured memo, not a polished standalone answer. In a single-source mode, use one source-specific user-facing answer call after retrieval (rather than returning an internal memo or paying for both a memo call and a separate synthesizer). Optional specialists are reserved for explicitly requested deep analysis/complexity and must be behind hard budgets; no uncontrolled fan-out.

Each claim in a memo carries:

- stable branch-local claim ID and short claim text;
- supporting evidence IDs and claim-to-evidence mapping;
- premise/dependency notes, known contradiction IDs, uncertainty/confidence rationale;
- temporal validity/status and whether timestamps are verified or estimated;
- coverage gaps and source-local caveats.

News memo priorities: verifiable events, chronology, independent corroboration, India implications where relevant, uncertainty, and syndicated-article grouping. Syndicated copies are not independent confirmation.

Social memo priorities: themes, sentiment/tone with qualification, platform/date/author concentration, engagement context, and sampling/coverage caveats. Posts are user-generated content, not verified facts or representative public opinion. Distinguish post count from unique authors and engagement from support/consensus.

Social volume/trend analytics may be attached only from validated deterministic aggregation with exact query/scope/bounds/count metadata. The current Social orchestrator computes `volume_trend` but the Analyst call does not receive it; unified branch reasoning must integrate that typed result explicitly and treat it as separate aggregate evidence, not as post-level corroboration.

### Cross-source synthesizer

The final model receives:

1. source-specific structured memos;
2. original supporting excerpts/metadata for cited claims from a bounded evidence registry;
3. deterministic branch coverage/status/time metadata and source-local caveats;
4. explicit instruction that Social sentiment does not validate News facts and cross-source presence is not independent corroboration by itself.

Do not send summaries only: the synthesizer must be able to audit the supporting evidence IDs and text. Preserve provenance through all transformations. Cluster syndicated News items as one underlying story; treat a Social post discussing that story as reaction, not a second independent report of the event. Contradictions remain visible instead of being averaged away.

### Citation registry and deterministic postprocessing

Create an immutable request-local registry with globally unique, source-prefixed IDs such as `N-001` and `S-001`. Registry entries contain source, source-native ID, title/text excerpt, verified source-owned URL, publisher/platform/author where allowed, publication/post timestamp and precision, retrieval query/subquery, and source-specific status. Only adapters may supply authoritative URLs/IDs; never accept model-authored URLs as citation targets.

Deterministic validation checks that:

- every returned citation ID exists in the request registry and matches the source prefix;
- every rendered link comes from a safe URL owned by the corresponding backend/adapter;
- timestamps and strict-window claims agree with server-validated bounds and source precision;
- claimed coverage/status does not contradict the deterministic coverage ledger;
- News recency limitations are applied even when the News branch used only low-level retrieval.

Explicitly port the application-owned News disclosure behavior currently enforced in `EvidenceReasoner.answer` by `_enforce_recency_disclosure`/`required_recency_limitations` into unified final postprocessing. Define the minimum equivalent normalization contract (scope exclusions, unknown publication dates, stale/empty recency outcomes, and required disclosure wording) and test parity against News behavior. The adapter cannot assume `retrieve(plan)` applies it. Apply Social unknown/estimated timestamp caveats through its own typed status contract.

These checks validate IDs, ownership, safe links, and time/coverage consistency; they do **not** prove a cited source entails a natural-language claim. Claim-level semantic faithfulness remains a model/evaluation risk and must be tested separately.

## 7. Public API and client behavior

### Response (proposed)

```json
{
  "request_id": "...",
  "session_id": "...",
  "turn_id": "...",
  "mode": "hybrid",
  "mode_selection": {"requested":"default","selected":"hybrid","reason":"eligible_for_both_sources"},
  "status": "partial",
  "answer_markdown": "... [N-001] ... [S-002] ...",
  "citations": [
    {"id":"N-001","source":"news","title":"...","url":"https://...","published_at":"...","time_status":"verified"},
    {"id":"S-002","source":"social","title":"...","url":"https://...","published_at":"...","time_status":"estimated"}
  ],
  "coverage": {
    "news": {"status":"complete","queries":1,"hits":8,"unknown_time":0,"limitations":[]},
    "social": {"status":"partial","queries":2,"hits":5,"unknown_time":2,"limitations":["2 posts have estimated timestamps"]},
    "time": {"phrase":"past 24 hours","timezone":"Asia/Kolkata","start_utc":"...","end_utc":"..."}
  },
  "timings_ms": {"total":0,"orchestrator":0,"news_retrieval":0,"social_retrieval":0,"reasoning":0,"synthesis":0},
  "next_action": null
}
```

`status` distinguishes `complete`, `partial`, `clarification_required`, and `failed`. Return useful partial results when a branch times out/fails, with explicit missing-source coverage; never make an unavailable source appear empty or complete. If no evidence is found, say so and report which sources/queries were checked.

### Progress/streaming

Support ordinary JSON first. Optional SSE is additive and emits typed events (`accepted`, `planning`, `retrieval_started`, per-source `retrieval_done`, per-source `reasoning_done`, `synthesis`, `complete|partial|error`). Do not stream unvalidated model citation links or treat progress events as a persisted assistant answer. Client disconnect triggers cancellation intent; backend still enforces its deadline and underlying client/worker timeouts.

### Frontend integration

Update `src/data/chatEndpoints.js`, `src/layout/ChatbotPanel.jsx`, `src/layout/FloatingChatBox.jsx`, and focused tests only in a later approved implementation task. `FloatingChatBox` currently gates choices through `isModuleAllowed(user, mode.key)`; extend this to require both source entitlements for the Hybrid choice. Show Hybrid and default to it only for users entitled to both. Otherwise show only entitled choices and disclose the allowed fallback/default selection; never select a mode that requests a disallowed source. Switching modes within one unified session may preserve dialogue context for follow-up resolution, but must filter prior source evidence to current mode and current authorization; disallowed prior evidence cannot appear in current coverage or answer claims. Render source badges, inline citations to the returned registry, source/temporal coverage, partial-failure notices, and estimated/unknown timestamp caveats. Preserve readable fallback if citation metadata is absent; never render arbitrary model URLs. Copy/export should retain citation labels and a compact sources section. Handle request generation IDs so late responses from an older turn cannot overwrite a newer turn; provide cancel/retry UI without widening scope.

## 8. Sessions, storage, ownership, idempotency

Current News and Social histories are separately routed/stored. The unified feature must not silently combine their schemas or histories. Proposed approach: add a distinct unified-session contract/store or an explicitly additive, owner-scoped schema migration; preserve legacy rows and endpoint behavior. Store mode, request/turn IDs, original and resolved query, answer, citation registry metadata, branch statuses/coverage, and minimal audit timings. Avoid persisting full prompt/evidence bodies unless retention/access policy explicitly approves it.

Before any migration is implemented, require approval for schema changes and document:

- forward-only/additive migration and validated rollback/disable behavior;
- owner/session foreign-key and authorization checks on every history/citation/delete route;
- retention and sensitive-data policy for user queries, social excerpts, and traces;
- preservation of existing News/Social sessions, with no silent conversion or cross-mode memory seeding;
- backfill plan only if separately approved; default is no backfill.

Use a unique `(owner_id, request_id)` idempotency constraint or equivalent transactional check. Concurrent writes to the same session need an expected generation/sequence and deterministic conflict behavior; never silently reorder turns. Cancellation/request-generation IDs prevent a stale response from replacing a newer client turn. Session deletion, per-turn deletion, and history access must be owner-scoped. A client session ID is only a lookup hint, not proof of ownership.

## 9. Latency and resource budgets (provisional)

These are planning targets and arithmetic examples, not benchmarks. Actual latency depends on prompt prefill, generation rate, vLLM queueing/batching, model capacity, search latency, and concurrent traffic. The official [vLLM optimization and tuning guide](https://docs.vllm.ai/en/stable/configuration/optimization/) describes serving tradeoffs; it does not validate these application targets.

| Depth | Proposed end-to-end target/deadline | Intended use |
|---|---:|---|
| Standard | target p50 ≤ 60 s; p95 ≤ 90 s, with hard end-to-end request deadline 90 s | default Hybrid and normal single-source requests |
| Provisional | 60–120 s planning range (unmeasured), not an SLO | initial capacity planning until controlled serving measurements exist |
| Deep | explicit user opt-in; hard deadline 120 s | more evidence/specialist work, still bounded |

The end-to-end deadline starts at ingress and includes queue wait, auth, planning, retrieval, reasoning, synthesis, deterministic validation, and persistence. Illustrative stage allocation for standard: orchestrator 5 s; News and Social retrieval run concurrently with 10 s each; reasoners start independently and have up to 20/25 s; final synthesis reserves 20 s. Ideal overlap arithmetic is roughly 5 + 10 + 25 + 20 = 60 s; serialized reasoning can push toward 80 s. These are illustrative allocations, not enforced hard per-stage timeouts unless separately configured and verified. The finalization reserve is 25 s of the 90 s global deadline and includes synthesis plus citation/temporal/coverage validation and persistence. If the synthesizer cannot complete within the remaining reserve, return a bounded deterministic partial/fallback response with coverage caveats; do not overrun or silently skip validation.

Illustrative visible generation budget: orchestrator 300–500 tokens, each branch memo 400–700, final 800–1,200; total roughly 1,900–3,100 visible generated tokens for Hybrid. This is not a cap on hidden reasoning, prompt tokens, or framework-internal retries. Count all attempts against request budgets where token data exists; otherwise use conservative text-length estimates and record the accounting method. Reserve prompt/context space for evidence, instructions, and structured outputs.

Assumed aggregate serving rate of 30–50 generated tokens/s yields about 38–103 seconds for 1,900–3,100 output tokens if fully serialized. This sensitivity range is arithmetic from an unverified assumption, not a measurement. Branch model calls may queue even when branches execute concurrently. Measure time-to-first-token (TTFT), per-call completion, queue wait, prompt tokens, generated tokens, and end-to-end latency separately before setting production SLOs.

Single-source mode skips the other branch entirely. Its baseline is exactly 2 logical model calls: orchestrator plus one user-facing source answer call. That answer call uses source-specific prompt/evidence rules and returns polished user-facing prose with citations; it must not expose or return the internal Hybrid claim-memo schema unchanged. Apply deterministic formatting/postprocessing without a redundant final synthesis call. Deterministic chitchat and safe listing fast paths may use zero or fewer LLM calls when validated by tests.

Baseline Hybrid logical LLM calls: 1 orchestrator + 1 News reasoner + 1 Social reasoner + 1 final synthesizer = 4. The standard logical-call ceiling is 5, allowing at most one shared orchestrator repair. Branch retrieval may execute up to 3 times per source but does not itself imply extra model calls. Empty/no-hit branches skip their branch reasoner; the response still reports that branch as `no_hits`, and actual call count may be below baseline. Disable implicit framework/client retries unless the request budget explicitly funds them. Every actual HTTP model attempt, including hidden framework/client retries or JSON repairs, is counted in a separate attempt ledger and consumes shared wall/token/call budget; it does not create permission for more logical repairs. If an extra attempt would consume the finalization reserve or exceed the ledger, abort/degrade that retry and return honest coverage rather than multiplying retries. Optional deep-mode specialists require a separately specified and approved budget.

## 10. Backpressure, cache, cancellation, and observability

- Enforce both per-request limits and deployment-wide queue/concurrency limits across multiple worker processes/replicas. A local semaphore alone is not a deployment-wide cap; use a shared limiter or explicitly sized per-worker quotas with a global capacity calculation.
- Start with at most 8 queued unified requests and 1 second maximum queue wait; start with 1 active model call deployment-wide. Proposed source I/O caps are 2 concurrent operations per request and 4 deployment-wide, including nested platform fan-out. Only leaf dependency requests acquire permits; parent orchestration never holds one while awaiting children. These are initial proposals, not current settings.
- Bound queued requests, queued branch I/O, per-request branch concurrency, database/search connections, and model calls. Reject/queue overload predictably; expose `429/503` or a partial status according to the API contract.
- Start with ≤200 raw retrieval candidates/source, ≤12 final evidence items/source, ≤24 total, and ≤12,000 serialized evidence tokens total. News `max_articles_total` is the selected-article cap (currently default 20 in `retrieval.py`), not a raw-candidate cap or confirmed live setting; final selection is bounded by `min(current configured max_articles_total, 12)` in this proposal. Preserve existing coverage/quality before tightening caps, and do not raise the source-configured limit without separate review. Reserve per-source context only for usable relevant evidence; never pad with junk to satisfy a floor.
- Verify the actual model context window before choosing prompt size. System/schema/memory/evidence and output reserve must fit; proposed 6-turn/2,000-token memory and 3,100 visible-output budgets are subordinate to that verified limit.
- Keep database connections out of LLM waits. Fetch/close search data before model calls; no open transaction or checked-out DB connection while a reasoner/synthesizer is waiting.
- Cancellation stops scheduling new work and invalidates late results. Synchronous worker calls may continue after an outer future times out; maintain bounded workers/client timeouts and do not pretend cancellation has stopped underlying work.
- Cache keys must include owner/visibility where results can be private, mode/source, normalized query/filters, exact time bounds, index generation/watermark, and adapter/model version where relevant. Never share owner-private conversation memory. Latest-query cache TTL must be bounded by source watermark/freshness; do not infer “latest” from stale cached results.
- Cache only validated retrieval/evidence artifacts or deterministic aggregates. Do not cache synthesized answers across owners or changing recency/time scopes without a safe contract.
- Add nested spans for request, authorization, memory selection, planner, per-source retrieval subqueries, coverage/repair, reasoners, synthesis, citation checks, persistence, and queue wait. Capture TTFT and completion separately when available. Redact user text, social post bodies, tokens, credentials, and sensitive URLs/IDs from default trace attributes; use sampling and explicit retention policy. Tracing must be optional/no-op and must not fail the request.
- Phoenix/OTel nested spans are optional instrumentation, not a dependency. Include request ID, mode, status, branch counts, degradation codes, retry count, token/call accounting, and timings without secrets.

## 11. Implementation sequence and acceptance gates

This sequence is proposed for later code work; document task completion does not authorize implementation, a major design change, migration, deployment, or commit.

| Task | Proposed files/components | Verifiable done condition |
|---|---|---|
| T1: runtime/API reconnaissance | deployment image inspection; `backend/unified_api.py`; auth config; exact News/Social adapters; frontend tests | Record deployed Yukta revision/APIs, auth behavior, endpoints/model IDs, effective timeout/queue limits, timestamp/index contracts; do not change runtime. |
| T2: contracts, time, authorization, budgets | `backend/unified_chat/contracts.py`, `authorization.py`, `time_scope.py`, `budgets.py`, `config.py` | Unit tests reject unknown mode, unauthorized source widening, bad owner/session, malformed plan, contradictory bounds; one frozen UTC time and exact IST/relative interval tests pass. |
| T3: bounded memory and orchestrator | `memory.py`, `orchestrator.py`, Yukta wrapper | Deterministic selection/caps/owner isolation; one call on valid plan; at most one budgeted repair; follow-up examples resolve and no cross-request state leaks. |
| T4: low-level source adapters | `adapters/news.py`, `adapters/social.py`, `coverage.py`, `scheduler.py` | Adapter contract tests prove full pipelines are not invoked; strict filters survive retries; independent concurrent branch futures, platform/entity diversity, no-hit vs error and unknown-time statuses are correct. |
| T5: branch reasoners and unified postprocess | `reasoners.py`, `citations.py`, `postprocess.py`, `synthesis.py` | Claim memos cite valid IDs; evidence registry provenance is retained; source limits enforced; News recency disclosure parity is tested; estimated Social time caveats are deterministic; no arbitrary URLs render. |
| T6: service/API and persistence | `service.py`, `router.py`, `persistence.py`, explicit migration only after approval | Authenticated endpoint enforces scope; idempotency and same-session ordering tests pass; partial timeout and cancellation statuses are correct; legacy routes/history remain unchanged; migration has approved rollback. |
| T7: frontend and compatibility | `src/data/chatEndpoints.js`, `src/layout/ChatbotPanel.jsx`, `src/layout/FloatingChatBox.jsx`, focused component/unit tests | Entitlement-filtered modes, eligible-only Hybrid default, disclosed allowed fallback, late-response protection, cancellation, source badges, safe citations, coverage/partial UI, copy/export, and legacy endpoint compatibility pass. |
| T8: staged enablement and evaluation | deployment/config/flags, replay fixtures, dashboards | Feature remains off by default; shadow mode uses redacted approved replay fixtures and performs no production writes; compare single-source and hybrid quality/latency; enable News-only, Social-only, then Hybrid only through approved gates. |

### Feature gates and rollout

Proposed flag names are `UNIFIED_CHAT_ENABLED=false`, `UNIFIED_CHAT_SHADOW_ENABLED=false`, and `UNIFIED_CHAT_HYBRID_ENABLED=false`; these flags do not currently exist. Every new path is disabled by default. Start with deterministic contract tests and approved/redacted replay fixtures. Shadow mode may retrieve/evaluate only when explicitly approved and must not persist synthetic turns or change production responses. Gate stages separately: (1) News adapter, (2) Social adapter, (3) unified single-source API, (4) Hybrid flag after both entitlements/adapters pass. Compare citations, coverage, time scopes, no-hit/error behavior, and latency against current paths. Preserve legacy endpoints during canary. Any unexpected authorization widening, citation mismatch, temporal regression, or source contamination disables the feature flag immediately.

Rollback means disable the new router/feature flag and return users to existing News/Social endpoints without destructive data operations. Schema migrations are additive and separately approved; rollback must not delete user history. No commit, migration execution, production write, or shipping is authorized by this document.

## 12. Worked example: Nepal floods, past 24 hours

This is a deterministic walkthrough with fictional retrieval outcomes, not a claim about actual news or social activity.

1. At ingress, freeze `as_of_utc = 2026-10-06T10:00:00Z`, which is 2026-10-06 15:30 in `Asia/Kolkata`. The user asks: “Latest news on Nepal floods and social reactions in the past 24 hours.” Explicit “past 24 hours” resolves to `[2026-10-05T10:00:00Z, 2026-10-06T10:00:00Z)`; the vague word “latest” does not widen or override that strict interval.
2. Authenticate the caller and confirm both source entitlements. If either is absent, explicit Hybrid is rejected before memory/retrieval. For omitted mode, only an eligible caller defaults to Hybrid; otherwise allowed-mode selection is disclosed.
3. Load bounded dialogue memory for follow-up resolution only, excluding any past source evidence not admissible under current mode/authorization. The plan is schema-validated; server binds the exact source and time scope.
4. Launch News and Social low-level retrieval concurrently. The News adapter maps the exact bounds to its own query semantics and postfilters timestamps to the half-open interval. The Social adapter applies the strict supported timestamp scope and marks day-only/estimated timestamps unverified rather than claiming they pass the rolling-hour interval.
5. Fictional outcome: News returns one valid article (`N-001`) with a verified publication time in-window; Social returns zero strictly verified in-window posts. Coverage records News `complete` for its planned query and Social `no_hits` (not a backend failure). The Social reasoner is skipped; this is a branch no-hit, not a “no reactions exist” finding. No retry may widen dates. A shared repair call is only considered if deterministic coverage finds a specific repairable semantic gap and the single global repair slot remains unused.
6. News reasoner starts as soon as its evidence is ready and creates a claim-to-`N-001` memo. Final synthesis receives that memo, the original bounded excerpt/metadata, and the Social `no_hits` status. It returns a partial answer such as “I found one in-window news report; this search found no strictly timestamp-verified social posts in the same interval,” cites `[N-001]`, and reports the exact time scope. It must not say there were no social reactions overall or treat the empty Social result as an event fact.

## 13. Verification matrix

| Dimension | Cases | Required evidence |
|---|---|---|
| Mode/auth | News, Social, Hybrid; missing one hybrid permission; invalid mode; forged source hint | Only entitled selected source(s) are queried; unauthorized hybrid fails closed; no unrelated source appears. |
| Time | past 24h; today/yesterday IST; midnight boundary; DST-naive input; exact timestamps; conflicting explicit dates; unknown timestamp | Shared frozen clock; correct UTC half-open interval; contradiction clarifies; unknown/estimated rows never claim strict-window compliance. |
| Memory/session | follow-up pronouns; old relevant turn; failed prior turn; foreign owner session; two concurrent turns | Bounded deterministic selection; owner isolation; no failed/foreign memory; turn order/idempotency preserved. |
| Retrieval/coverage | both sources; one source empty; backend down; vector-only/BM25-only degradation; spelling alias; small platform; syndicated News | Concurrent independent branches; targeted retries ≤2 per branch; time/auth immutable; honest source status; diversity and duplicate grouping. |
| Reasoning/citations | supported and unsupported claims; conflicting News; social sentiment overclaim; invalid/missing citation ID; unsafe URL; stale News recency | Structured evidence links retained; unsupported/uncertain claims caveated; deterministic ID/URL/time checks pass; News disclosure parity. |
| Load/latency | 1, 2, and 4 concurrent users; cold/warm path; shared model at configured background load; partial branch timeout; queue saturation | Report p50/p95/p99 total, TTFT and completion, queue wait, source retrieval and model stage times, token/call counts, rejection/partial rate. Do not compare total latency alone. |
| UI/compat | mode defaults, each mode, old sessions, copy/export, citation click, cancellation then immediate new turn | Existing modules/endpoints remain functional; no stale completion replaces newest turn; only safe registry URLs render. |
| Isolation/reliability | concurrent users with different modes/time scopes; worker cancellation; optional tracing down; idempotent replay | No shared-context leakage; capacity bounds hold across replicas; tracing failure is non-fatal; duplicate request is safe. |

Use approved, redacted fixtures and controlled load; do not create production traffic or persistence writes as part of documentation or unapproved verification. Capture baseline and candidate traces with PII redacted. “Quality” evaluation should separately score factual support, citation correctness, source separation, temporal precision, coverage completeness, and Social representativeness caveats.

## 14. Risks and unresolved choices

| Risk / unresolved fact | Treatment |
|---|---|
| Deployed Yukta fork differs from canonical local source | Mandatory T1 image inspection/API smoke before choosing the exact team/async adapter implementation. |
| Shared model serializes calls or queues under load | Keep team concurrency at 1; benchmark user-visible concurrency and budget queue wait. Source I/O parallelism does not guarantee parallel inference. |
| Low-level News retrieval bypasses current final recency disclosure | Implement and test explicit unified postprocessing parity before enabling News branch. |
| Social timestamp coverage varies by platform | Preserve precision/estimated/missing metadata; strict scopes disclose exclusions and never promote estimates to verified times. |
| Planner misses an entity/platform | Deterministic coverage ledger and max-two targeted repairs; expose unresolved gaps. |
| Cross-source synthesis confuses correlation with corroboration | Separate branch memos, original evidence, syndicated grouping, and typed Social opinion caveats. |
| Multiworker limits/cancellation are only process-local | Use a deployment-wide limiter or documented per-worker allocation; count still-running synchronous work until completion. |
| Session stores are separate and schemas differ | New namespace/schema only after approval; no silent history merge or migration. |
| Token use or hidden reasoning unavailable | Treat configured output tokens as visible-generation budgets; log measurement source and maintain conservative call/deadline caps. |
| Citation IDs are valid but claims are semantically unsupported | Deterministic validation is not entailment verification; include human/replay quality evaluation and communicate limits. |

## 15. Source references

Internal source paths cited in this plan:

- `backend/unified_api.py`
- `backend/news_backend/routers/chat.py`
- `backend/news_backend/schemas/chat.py`
- `backend/news_backend/services/pipeline_service.py`
- `backend/rag_pipeline_updated/app_support.py` (`run_rag_timed`)
- `backend/rag_pipeline_updated/retrieval.py` (`HybridRetrievalPipeline.retrieve`)
- `backend/rag_pipeline_updated/reasoning.py` (`EvidenceReasoner.answer`, `_enforce_recency_disclosure`)
- `backend/social_media_service/api.py` (`query`)
- `backend/social_media_service/modules/social/application/{orchestrator,scout,analyst}.py`
- `backend/social_media_service/modules/social/pipeline/{retrieval_pipeline,query_scope}.py`
- `backend/social_media_service/modules/social/infrastructure/opensearch.py`
- `src/data/chatEndpoints.js`
- `src/layout/ChatbotPanel.jsx`
- `src/layout/FloatingChatBox.jsx` (`isModuleAllowed(user, mode.key)` eligibility filtering)

Framework/concurrency statements are grounded in `/data/keshav/skills/yukta-agentic-pipeline.md` as the canonical local-playbook snapshot, not guaranteed deployed-fork behavior. The serving-performance reference is the official [vLLM Optimization and Tuning guide](https://docs.vllm.ai/en/stable/configuration/optimization/). Exact deployed configuration and performance remain unknown until T1 reconnaissance and controlled measurements.
