# News Media RAG Pipeline — End-to-End Report

Scope: `/api/chat` (news_backend), article-grain (`RAG_INDEX_GRAIN=article`, OpenSearch index `full-articles-v1`, remote cluster `https://10.10.180.241:9200`). Post Track-B (T30-T41) and the citation-linkify + grouped-marker + raw-doc_id-fallback fixes. Live conversation analyzed: session `ygum03wfnuf`, 3 turns, 2026-08-06 19:28-19:43, verified against backend container logs, Postgres (`shaktidb_news`), and Arize Phoenix traces.

---

## 1. Request lifecycle — what runs, in order

```
POST /api/chat
  │
  ├─ 1. Guardrail classify() ─────────── deterministic regex, no LLM, no I/O
  │       "general"/"refusal" → short-circuit, never touches the RAG pipeline
  │       "substantive"       → continue
  │
  ├─ 2. Load session memory ──────────── Postgres: news_turns (last ≤12 turns / ≤48K chars)
  │
  ├─ 3. query_resolution stage ───────── memory_selector.select_from_memory() (local, no LLM)
  │                                      + QueryContextResolver.resolve() → Yukta agent
  │                                        "gdelt-query-context-resolver"   (skipped if no history)
  │
  ├─ 4. india_relevance stage ────────── Yukta agent "gdelt-india-relevance-router"
  │
  ├─ 5. planner stage ─────────────────── Yukta agent "gdelt-query-planner"
  │                                      (+ 1 conditional depth-repair call, same agent)
  │
  ├─ 6. retrieval stage ───────────────── HybridRetrievalPipeline.retrieve()  (no LLM — pure
  │                                        HTTP calls: embedding, OpenSearch, reranker)
  │
  ├─ 7. reasoning stage
  │       7a. SpecialistCoordinator.run() → 4x Yukta agents in parallel:
  │             "gdelt-facts_timeline", "gdelt-actors_causality",
  │             "gdelt-sectoral_impacts", "gdelt-scenarios_policy"
  │       7b. EvidenceReasoner → Yukta agent "gdelt-synthesis" (final answer JSON)
  │
  ├─ 8. _linkify_citations() ──────────── local, deterministic (turns [Cn] → [Cn](url))
  ├─ 9. sanitize_answer() ─────────────── local, deterministic (leak/credential scan)
  └─ 10. Persist turn ─────────────────── Postgres: news_turns + news_turn_outcomes + news_citations
```

Every LLM call in steps 3-7 goes through the same Gemma endpoint (`gemma-4-26b-a4b-it`, currently `http://10.10.180.48:30004`) via a Yukta `Agent`, each built fresh per call (`max_iter=1`, `reset_conversation=True`, `response_format: json_object`, auto-continuation on truncation disabled). None of them use tools — `ToolProcessor()` is wired in but every one of these agents' system prompt is a closed, tools-free JSON contract; retrieval is never called *by* an agent, it's a separate orchestration step the router (`run_rag_timed` in `app_support.py`) calls directly between the planner and reasoning stages.

---

## 2. Stage-by-stage: what each agent does, what it produces

### 2.0 Guardrail `classify()` (`rag_pipeline_updated/guardrails.py`)
Pure regex classification, zero network calls. Three outcomes: `general` (greeting/small-talk/identity — canned reply), `refusal` (prompt injection, weapons/cyber-abuse, self-harm, credential extraction — canned safe refusal), `substantive` (falls through to the real pipeline). Only `substantive` queries reach anything below.

### 2.1 Query resolution — `QueryContextResolver` (`query_resolver.py`)
- **Input:** the raw submitted query + a *selected* subset of prior turns (see memory selection below).
- **What it does:** decides if this is a follow-up, and if so rewrites it into a fully standalone query referencing the resolved entities/topic from earlier turns. Runs a real Yukta agent call (`gdelt-query-context-resolver`) only when there is at least one prior turn capsule to reference — **skipped entirely on turn 1 of a session** (that's why turn 1's `query_resolution` stage takes ~5-9ms: it's just `QueryResolution.passthrough(query)`, no LLM call at all).
- **Memory selection** (`memory_selector.py`, runs first, no LLM): embeds the query + candidate capsules with the same BGE-M3 embedder used for retrieval, ranks candidates by cosine similarity (falling back to Jaccard token overlap if embedding fails), and packs as many as fit under `MAX_MEMORY_TOTAL_CHARS` (48,000) / `MAX_MEMORY_MAX_TURNS` (12). This is why turns 2-3 cost ~1.4-1.8s here: one embedding HTTP call + one resolver LLM call, not just the LLM.
- **Output:** `QueryResolution(standalone_query, is_follow_up, referenced_turn_ids, explanation)` — strictly validated: `referenced_turn_ids` must be real `T<n>` ids from the supplied capsules, non-follow-ups must reference none.

### 2.2 India relevance — `IndiaRelevanceRouter` (`india_router.py`)
- **Input:** the *standalone* (resolved) query.
- **Agent:** `gdelt-india-relevance-router`, temperature forced to 0.
- **What it produces:** `IndiaRelevanceAssessment` — a level 0-5, confidence, explanation, treatment, `primary_subject`, `india_dimensions`, `must_cover`, `avoid`. This assessment is **trusted, invocation-owned context**: the planner is later handed this verbatim and forbidden from re-scoring India relevance itself (`bind_query_plan_india_assessment` overwrites whatever the planner echoes back).
- Level maps to a weight-of-answer guidance band (`INDIA_WEIGHT_GUIDANCE`, e.g. level 3 → 20-40%), and — critically — to a **minimum plan depth** the planner must hit (see next section).

### 2.3 Query planning — `QueryPlanner` (`planner.py`)
- **Agent:** `gdelt-query-planner`, prompt assembled from `query_planner_v2.md` (shared body) + a grain-specific fields partial (`query_planner_v2_fields_article.md` at article grain — lists the legal `metadata_filters` fields for this grain, e.g. `gdelt.actor1_name`, `gkg.themes`, `mentions.avg_tone`, etc., so the model never proposes a filter field OpenSearch doesn't have).
- **Depth floor** (`_minimum_plan_depth`): India level 5 → ≥12 subqueries / ≥6 branches; level 4 → ≥10/≥5; a broad query-type tag (`bilateral`, `causal`, `predictive`, `scenario`, `policy`, `risk`, `latest-developments`, `comparative`) → ≥10/≥4 regardless of India level; a focused type (`explanatory`, `verification`) → ≥6/≥3; otherwise ≥3/≥2. If the first plan comes back shallow, **exactly one** corrective repair call is issued (same agent, fresh call) with the shortfall spelled out explicitly — never more than one retry, and the repair cannot violate any safety cap (max 12 branches / 20 subqueries total, no duplicate branch names or duplicate normalized semantic/keyword queries).
- **What it produces (`QueryPlan`):** `analysis_branches` (each a named branch with 1+ `Subquery`), each subquery carrying its own `semantic_query` (for vector search, currently unused live — see §3), `keyword_query` (for BM25), `metadata_filters`, `priority`, `dependencies`, `expected_evidence`; plus a `central_scenario`, `scenario_matrix`, `lens_allocation` (India + other geopolitical lenses with percentage weight ranges), `critical_facts_to_establish`, `competing_interpretations_to_test`, `future_indicators`, and `suggested_retrieval_order` (a topological order respecting subquery dependencies).
- **Failure mode:** any planner exception (bad JSON, truncation, transport error) never fails the turn — it falls back to `_deterministic_fallback_plan`, a single-subquery, LLM-free plan whose semantic/keyword query is the raw submitted text verbatim, disclosed via `planner_degradations`.

### 2.4 Retrieval — `HybridRetrievalPipeline.retrieve()` (`retrieval.py` / `retrieval_clients.py`)
No LLM calls at all in this stage — pure HTTP orchestration. Runs once per turn, over **every subquery from the plan in parallel-batched fashion** (not per-subquery sequential calls — see the `_msearch` batching below). Sub-steps, in order, each independently timed in `RetrievalMetrics` (see §3 for exact field names):

1. **`sanitize_metadata_filters`** — drops any filter field not on this grain's whitelist (`index_profile.ARTICLE_GRAIN_PROFILE.filter_field_whitelist`, 30 fields spanning keyword/integer/float/date/geo), logging a degradation per dropped field rather than silently failing the whole subquery.
2. **Embedding** (`embedding_s`) — one HTTP call to BGE-M3 (`http://192.168.200.22:11450/v1/embeddings`) per subquery's `semantic_query`, batched into `embedding_requests` calls. **Currently unused downstream**: `RAG_VECTOR_SEARCH_ENABLED=false` in this deployment (the 5.68M-vector `full-articles-v1` k-NN graph exceeds this host's native OpenSearch cache), so every embedded vector is computed and then discarded before the search stage (`requests = [replace(request, vector=None) for request in requests]`). Retrieval today is **BM25 + metadata filtering only, no semantic/vector search**.
3. **Metadata prefilter** (`prefilter_s`, T5) — when a subquery has filters, a cheap metadata-only OpenSearch query resolves matching document ids first (`RAG_PREFILTER_MAX_ARTICLE_IDS=10000` cap), which then gets embedded as an OpenSearch `terms` filter clause in the real search — this is a scoping step, not a retrieval step; it narrows the candidate pool before BM25 runs, it does not itself surface evidence.
4. **The real search** (`opensearch_s`) — for every subquery, up to 3 subsearches are packed into **one shared `_msearch` HTTP call** across ALL subqueries: BM25 against `full-articles-v1` (`size=30`, i.e. `bm25_k`), vector search (skipped live, see above), and — because `full-articles-v1`'s trusted docs live in the *same* index filtered by `source_table=scraped_articles_trusted` (`trusted_channel_shape=same_index_filtered`) — one more BM25 subsearch scoped to that filter (`trusted_max_hits=15`). So for N subqueries, the real call count is **1 HTTP request total** (the batched `_msearch`), containing up to `2N` internal subsearches (BM25 + trusted; vector is currently zero). `_source` projection requests 26 fields per hit (title, content, url, author, language, country, category, tags, gdelt.*, gkg.*, mentions.* — everything except the 1024-dim `embedding` vector itself, deliberately excluded to avoid multi-MB response bodies).
5. **Fusion** (`fusion_prep_s`) — **Historical pre-T50 trace (2026-08-06):** Reciprocal Rank Fusion (`fuse_rankings`, `rrf_k=60`) merged the BM25 + vector rankings by `doc_id`; the historical trace described a trusted-channel score multiplier. **[CORRECTED, Claude, 2026-08-09 (T50):** the multiplier and its helper were removed. The live `_merge_trusted_ranking` only marks `from_trusted_channel` without altering `rrf_score` (overlapping hits keep their normal-channel score unchanged; trusted-only hits get a `0.0` placeholder). Trusted-source value is expressed exactly once as the coverage-aware selector's additive `trusted_weight` utility term.]
6. **Reranking** (`rerank_s`) — the diversified pool (≤20/subquery) is sent to the BGE reranker (`http://192.168.200.22:11451/v1/rerank`, Jina-style request) — one call per subquery, up to `reranker_workers=4` concurrent. Document text sent to the reranker is capped at `rerank_max_chars=1800` (a live-verified fix this session: the reranker enforces its own 512-token window, unrelated to BGE-M3's 8192-token embedding window the original 4000-char cap assumed — that mismatch was silently degrading every subquery's rerank to fail-open, i.e., unreranked passthrough). Output: top `per_subquery_k=5` per subquery survive into the final candidate set.
7. **Historical global seed merge (`_merge_global_seeds`, pre-T50):** The old path merged all surviving candidates into `max_articles_total=20` seeds while enforcing the global ≤3-per-domain rule. This description is retained only as historical trace context; `retrieval._merge_global_seeds` is no longer live. **Live global selection (T50):** `coverage.CoverageAwareSelector.select_global_evidence` runs three passes (source doc §8.1-8.3) under the unchanged `max_articles_total=20` / ≤3-per-domain limits: (1) mandatory coverage selects the best available candidate for every analysis branch, bypassing the domain cap if needed so a shared-domain branch is not starved; (2) corroboration adds a second, different-domain candidate for CRITICAL branches where available; (3) marginal utility fills remaining slots using additive relevance, trusted-membership, new-branch coverage, and corroboration terms plus a duplication penalty. Trusted membership is additive utility metadata only, never a relevance multiplier.
8. **Adjacent-chunk expansion** — **disabled at article grain** (`adjacent_expansion_enabled=False`; this only ever mattered at the old chunk-grain index, where each "document" was a slice of an article and neighbors needed pulling in for context). At article grain each seed IS the full article already, so this step is a no-op (`_primary_only_chunks`, zero extra OpenSearch calls, `mget_requests=0`).
- **Output (`EvidencePack`):** `seeds` (the ranked, deduped `RetrievalCandidate`s that survived to the global cap — ≤20), `chunks` (the `EvidenceChunk`s actually rendered to the LLM, one per seed at article grain since there's no chunk expansion), `subquery_results` (per-subquery bm25/vector/fused/selected counts), `degradations` (every soft failure along the way — dropped filter fields, prefilter/trusted/adjacent/rerank fail-opens, `vector_search:skipped:disabled`, planner fallback if any), and `metrics` (the full `RetrievalMetrics`, §3).

### 2.5 Specialist reasoning — `SpecialistCoordinator` (`specialist_reasoning.py`)
- Evidence is first organized into up to **4 fixed analytical packets** by `EvidenceOrganizer`, one per specialist lens, using a deterministic keyword classifier (`_subquery_lenses`) against each subquery's branch/question/purpose/expected-evidence text — **not an LLM call**, plain regex/keyword matching:
  - `facts_timeline` — latest/timeline/history/development/what-happened/current/event/fact/date
  - `actors_causality` — actor/china/myanmar/india/interest/objective/cause/mechanism/reciprocal/relationship/diplomacy
  - `sectoral_impacts` — impact/security/border/geography/economic/trade/energy/infrastructure/connectivity/migration/military/politics
  - `scenarios_policy` — scenario/future/forecast/risk/indicator/policy/option/response/short-term/long-term
  - A subquery matching none of these falls to a deterministic fallback lens (`fallback_index % 4`) rather than being silently dropped.
- Each packet is capped at `packet_max_chunks=14` / `packet_max_chars=30,000` and explicitly labeled `UNTRUSTED analytical assistance` to the model it's fed to.
- **4 Yukta agents run concurrently** in a `ThreadPoolExecutor` (`specialist_workers=4`, fixed by this session's OTel context-propagation fix so their spans nest under the reasoning stage's trace instead of orphaning): `gdelt-facts_timeline`, `gdelt-actors_causality`, `gdelt-sectoral_impacts`, `gdelt-scenarios_policy` — but **only for the lenses that actually have a non-empty packet** (a query with no subquery classified into `scenarios_policy`, say, never spawns that agent).
- Each specialist returns a `SpecialistMemo` (analysis text + `covered_subqueries` + `evidence_doc_ids` it drew on + `uncertainties` + `cross_branch_implications`), strictly validated: no URLs/markdown links, every cited `doc_id` must be inside that packet's own trusted set, every declared subquery must belong to that packet. A specialist that errors or fails validation degrades gracefully (`specialist:<name>:<ExceptionType>` in `degradations`) — it never fails the whole turn.

### 2.6 Final synthesis — `EvidenceReasoner` (`reasoning.py`)
- **Agent:** `gdelt-synthesis`, prompt `synthesis_v1.md`.
- **Input:** the full rendered evidence payload (all seeds' text, capped at `max_evidence_chunks=60` / `max_chars_per_chunk=5000` / `max_evidence_chars=120,000` total) **plus** the (explicitly untrusted) specialist memos as `specialist_analytical_assistance`.
- **Contract:** one JSON object — `answer_markdown` (prose with inline `[C1]`-style markers), `citations` (array of `{marker, doc_ids}`, continuous C1.., every `doc_ids` group from exactly one source URL), `limitations`, `covered_subqueries`, `unsupported_subqueries`.
- **Parsing (`_best_effort_synthesis_draft`):** never throws. As of this session's fixes, it now performs two mechanical repairs before validating markers against the answer text: (a) expands an exact grouped marker like `[C7, C9]` into `[C7][C9]`, and (b) recovers a raw `doc_id` the model wrote directly in brackets (bypassing the marker contract entirely, e.g. `[scraped_articles-11282007]`) into its own new citation *if and only if* that doc_id is present in the rendered evidence and its source URL is render-safe — otherwise that bracket is deleted outright rather than left as broken/unlinked text. Every other malformed marker (undeclared, non-continuous, cross-URL grouping, unknown doc_id) is simply never linkified — the answer degrades gracefully to fewer citations, never a fabricated one.
- **Output (`CitedAnswer`):** `text` (rendered answer + a "Sources" footer built from validated citations only), `draft` (the structured `AnswerDraft`), `evidence_doc_ids`, `specialist_memos`, `specialist_degradations`.

### 2.7 Post-processing (`news_backend/routers/chat.py`)
- `_linkify_citations` turns `draft.citations` + the now-clean `[Cn]` markers into `[Cn](sourceurl)` markdown links plus the structured `CitationOut` list (id/url/title/snippet≤240 chars) the frontend renders as the bottom "SOURCES" buttons.
- `sanitize_answer` scans for system-prompt/credential leakage; if triggered, the answer is replaced with a safe refusal and citations are wiped.
- The turn is persisted atomically to Postgres (§4).

---

## 3. What's actually measurable per turn, and what isn't (today)

Backend container logs (`backend.chat` logger) record exactly 5 coarse stage boundaries per turn — `query_resolution`, `india_relevance`, `planner`, `retrieval`, `reasoning` — each as a cumulative `elapsed_ms` from request start, `start`/`done` pairs. **This is the only per-turn timing that survives after the fact** — retrieval's own internal sub-step breakdown (`RetrievalMetrics`: `embedding_s`, `prefilter_s`, `opensearch_s`, `trusted_s`, `fusion_prep_s`, `rerank_s`, `adjacency_s`, plus request counters) is computed live and returned in that one HTTP response's `retrieval_metrics` field, but **is never persisted** — not to Postgres, not to a log line, not to a trace span (retrieval.py has zero OpenTelemetry instrumentation; only Yukta *agent* calls get spans, via `trace_yukta`/`yukta_tracer`, and retrieval is plain Python/HTTP, not an agent). So for a conversation that already happened, the retrieval sub-step breakdown is gone unless the client that received the response saved it. **This is a real, worth-fixing observability gap** — see §6.

Similarly, retrieval's document counts per stage (BM25 hits, vector hits, fused count, selected count — all present live in `evidence.subquery_results` / `retrieval_overview()`) are not persisted per turn either.

What Phoenix *does* capture: every Yukta agent call (`trace_yukta` decorator wraps `Agent.invoke`) as a CHAIN span named `agent:<name>`, nested under the request span **only when the calling thread's OTel context was correctly propagated** — which, before this session's fix, silently broke for the 4 parallel specialist-reasoning agents (they ran in a bare `ThreadPoolExecutor` with no context propagation, so each one's span orphaned into its own disconnected root trace instead of nesting under the turn). That fix (`specialist_reasoning.py`, `otel_context.attach`/`detach` around each worker) was deployed to this container; whether it's visibly working in Phoenix for this specific conversation is reported in §5.2.

---

## 4. Storage: OpenSearch + Postgres

### 4.1 OpenSearch — `full-articles-v1` (article grain)

- **Cluster:** `full-article-search`, single data node (`full-article-node1`), status **yellow** (13 active primary shards cluster-wide, 4 unassigned — those 4 belong to other indices on the shared cluster, not this one; `full-articles-v1` itself is fully green/STARTED).
- **This index:** 1 primary shard, **no replica** (single point of failure), 146.4 GB on disk, **5,681,307 documents** total:
  - `scraped_articles`: 5,679,102 docs (the general corpus)
  - `scraped_articles_trusted`: 2,205 docs (the trusted/curated subset — same index, distinguished only by `source_table`, per T14/T36's "same_index_filtered" trusted-channel design)
- **Document shape** (one doc = one full article, `dynamic: false` mapping):
  - keyword fields: `article_id`, `source_table`, `source_domain`, `url`, `author`, `language`, `country`, `category`, `tags`, `content_hash`, `embedding_model`, `ingest_version`, `schema_version`
  - analyzed text (BM25-searchable): `title`, `content`, `summary`
  - date: `published_at` (always null by design — never populated), `ingested_at`, `updated_at`
  - vector: `embedding`, `knn_vector` dim 1024, `mode: on_disk`, `compression_level: 16x`, cosine similarity — present and queryable, just not exercised live (`RAG_VECTOR_SEARCH_ENABLED=false`)
  - nested objects: `gdelt.*` (actor/event/geo fields from GDELT), `gkg.*` (GKG themes/persons/organizations/locations/tone), `mentions.*` (count/avg_confidence/avg_tone)
- `article_id` is mapping-type `keyword` but stored as a genuine JSON int in every real `_source` (a documented trap — OpenSearch mapping type ≠ `_source` JSON type; the pipeline's `IndexGrainProfile.article_id_type="int"` reflects the corrected, live-verified value).
- Document identity (`_id`) = `f"{source_table}-{article_id}"`, e.g. `scraped_articles-11282007` or `scraped_articles_trusted-343` — this is also the pipeline's citation key (`doc_id`).

### 4.2 Postgres — `shaktidb_news` (session store, `news_backend/services/session_store.py`)

Four tables, one turn = one atomic multi-table write:

| Table | Purpose | Key columns |
|---|---|---|
| `news_sessions` | session registry | session_id |
| `news_turns` | one row per turn — the durable conversation-memory capsule | `turn_id`, `session_id`, `sequence`, `submitted_query`, `resolved_query`, `topic`, `entities[]`, `query_intent[]`, `dimensions[]`, `answer_outline[]`, `follow_up_hooks[]`, `answer_markdown`, `ok`, `failed_stage`, `elapsed_ms` |
| `news_turn_outcomes` | raw success/failure record | `success`, `answer`, `error`, `failed_stage`, `elapsed_ms` |
| `news_citations` | one row per rendered citation | `turn_id`, `citation_id` (e.g. "C1"), `url`, `title`, `snippet` |

This is what makes conversation memory survive a container restart (the social-media backend's store is Postgres-backed too — `app/session_store.py`) — `news_turns` is exactly the capsule data `derive_capsule`/`memory_selector` read back in on the next turn.

---

## 5. The live 3-turn conversation (session `ygum03wfnuf`, 2026-08-06 19:28-19:43)

All three turns are India/Kashmir-topic follow-ups on PoJK (Pakistan-occupied Jammu & Kashmir) protests — this is the same conversation shown in your screenshot (T3's answer, with the un-linkified `[C7, C9]`-style grouped markers — confirmed below to be from *before* this session's citation fixes were deployed).

### 5.1 Per-turn facts (verified against Postgres `news_turns` / `news_citations`)

| | T1 | T2 | T3 |
|---|---|---|---|
| Submitted query | "what is the timeline of the recent pojk protests?" | "why the protests intensified in recently?" | "takeways for india and kashmir on these protests" |
| Resolved (standalone) query | *(same — turn 1, no history)* | "what are the reasons for the recent intensification of protests in PoJK?" | "what are the key takeaways and implications for India and Kashmir regarding the recent protests in PoJK?" |
| Topic | Civil unrest/protests in PoJK, socio-economic + political | Intensification of civil/political unrest in PoJK | Civil unrest/protests in PoJK |
| Branches (dimensions) | 6: Chronology & Factual Baseline; State/Local Actor Responses; India's Perspective & Sovereignty; Geopolitical & Regional Impact; Socio-Economic Deep Dive; Future Scenarios & Indicators | 3: Factual Baseline & Chronology; Causal Drivers (Socio-Economic & Political); Security & Geopolitical Implications (India Lens) | 6: Factual Baseline & Chronology; Security & Border Implications; Political & Domestic Implications for India; Kashmir Dispute & Regional Status; Geopolitical & Regional Stability; Future Scenarios & Indicators |
| Entities tracked | 7 (protesters, GoP, GoI, local PoJK leadership, Pakistan Army, regional parties, international observers) | 7 (similar + int'l human rights orgs) | 7 (adds China/UN as regional stakeholders, J&K Kashmiri leadership) |
| Answer length | 8,501 chars | 3,940 chars | 4,871 chars |
| Citations rendered | **35** | **13** | **3** |
| ok | True | True | True |

Citation counts (35/13/3) reflect the **pre-fix** synthesis parser — this conversation ran before today's grouped-marker and raw-doc_id fixes were deployed. T3 in particular is the exact screenshot: the model wrote valid `[Cn]` markers but grouped several per bracket (`[C7, C9]`, `[C10, C11]` etc.), which the old parser's exact-substring check (`"[C7]" in answer`) couldn't match, so all but 3 coincidentally-standalone markers were silently dropped from both the Sources footer and the API's `citations` array. Re-run today, these would very likely land close to their true declared count (verified separately: the Myanmar test query went from 0 to 19 citations after the fix, live).

### 5.2 Stage-level latency (from `backend.chat` container logs, cumulative-elapsed differenced per stage)

| Stage | T1 | T2 | T3 |
|---|---|---|---|
| query_resolution | 0.4 ms *(no history — passthrough, no LLM call)* | 1,440.2 ms | 1,813.9 ms |
| india_relevance | 3,614.9 ms | 2,618.4 ms | 3,650.0 ms |
| planner | 91,098.4 ms | 93,799.1 ms | 91,158.3 ms |
| retrieval | 3,146.0 ms | 1,208.6 ms | 2,302.0 ms |
| reasoning | 166,769.7 ms | 30,857.8 ms | 40,389.6 ms |
| **total** | **264,636.3 ms (4m 25s)** | **129,933.1 ms (2m 10s)** | **139,321.3 ms (2m 19s)** |

Immediate read: **the planner stage dominates every turn** (91-94s, 66-72% of total on T2/T3, 34% on T1 only because T1's reasoning stage was unusually long) — driven by India levels 4-5 topics (Kashmir/India-Pakistan) forcing a deep plan (≥10-12 subqueries / ≥5-6 branches per `_minimum_plan_depth`), which on a 6-branch, ~15-20-subquery plan means a large single JSON generation call, occasionally followed by the one allowed depth-repair call if the first pass came back shallow. **Retrieval is comparatively cheap** (1.2-3.1s) — expected, since it's pure BM25 + one batched `_msearch` + reranking, no LLM. **Reasoning is the second-biggest cost and the most variable** (31s-167s) — it's gated on however many specialist agents actually get non-empty packets (T1's 6 branches vs T2's 3 plausibly explains T1's much larger reasoning-stage cost) plus the final synthesis call.

### 5.3 Phoenix span-level breakdown (per-agent, per-turn)

Pulled from Phoenix's GraphQL API (`localhost:6018/graphql`, project `fortress-media-rag`). Two structural findings first, both important for reading the tables below correctly:

- **This conversation ran on the pre-fix container.** It happened 2026-08-06 19:28-19:43; both the OTel context-propagation fix (specialist spans) and the citation-parsing fixes (§5.1) were built and deployed the next day. So everything below reflects **pre-fix** behavior on both counts — it is not evidence the fixes don't work, it's evidence of what "before" looked like. The Myanmar re-test after deployment (19 citations, 0 raw-doc_id brackets) already confirms the citation fix live; the OTel nesting fix has not yet been re-checked against a post-deploy conversation in Phoenix.
- **Every pipeline stage is its own separate ROOT trace, with no nesting to a shared parent trace per turn.** Confirmed via `parentId: null` at the top of every stage in all 3 turns — the 4 parallel specialists, the query-planner (and its retry), the india-router, the resolver, and synthesis are each an independent trace, tied together only by being temporally adjacent, not by shared OTel context. Phoenix's own "session" grouping is a fresh random UUID per stage/call — it does **not** correspond to the app's `session_id` (`ygum03wfnuf`) or to one conversation turn; matching below was done by timestamp + literal query-text match in each stage's `input.value`.
- **Retrieval has zero spans of any kind** in any of the 3 turns — confirms §3's code-reading finding independently: every span across all 3 turns is `chain` or `llm`, never `retriever`/`reranker`/`embedding`/`tool`.
- **A duplicate same-name child span** appears under every single stage's root (e.g. `agent:gdelt-query-planner` (chain) → child `agent:gdelt-query-planner` (chain, ~10-15ms shorter) → `VLLMClient.generate` (llm)) — looks like double instrumentation (two nested spans from the same call), a separate, minor issue from the cross-stage orphaning above. Not investigated further; flagging only.

**Turn 1** — "what is the timeline of the recent pojk protests?" (8 root traces, 19:28:29.275 → 19:32:53.883, 264,608 ms observed)

| Stage | Start (UTC) | Duration | Notes |
|---|---|---|---|
| `agent:gdelt-india-relevance-router` | 19:28:29.275 | 3,601 ms | |
| `agent:gdelt-query-planner` (initial) | 19:28:32.891 | 33,948 ms | |
| `agent:gdelt-query-planner` (**depth-repair retry**) | 19:29:06.856 | 57,115 ms | prompt literally tagged "PLANNER DEPTH REPAIR" — confirms the initial plan came back shallow for this India-level query and the one-shot repair fired |
| `agent:gdelt-scenarios_policy` | 19:30:07.183 | 18,669 ms | parallel w/ the 3 below |
| `agent:gdelt-sectoral_impacts` | 19:30:07.158 | 20,571 ms | parallel |
| `agent:gdelt-actors_causality` | 19:30:07.165 | 21,266 ms | parallel |
| `agent:gdelt-facts_timeline` | 19:30:07.142 | 21,476 ms | parallel |
| `agent:gdelt-synthesis` | 19:30:28.632 | **145,252 ms** | by far the largest single span in this turn — drives most of the 264.6s total |

No `agent:gdelt-query-context-resolver` this turn (turn 1 of the session, no prior history — matches §2.1's passthrough behavior exactly). ~3.1-3.2s gap between the depth-repair retry ending (19:30:03.971) and the specialists starting (~19:30:07.14) with no span present — likely retrieval + dispatch overhead (consistent with retrieval having no span instrumentation, §3).

**Turn 2** — "why the protests intensified in recently?" (8 root traces, 19:37:03.075 → 19:39:12.925, 129,850 ms observed) — **only 3/4 specialists dispatched** (`scenarios_policy` absent — the organizer's keyword classifier found no subquery for that lens this turn, not a missing-span bug)

| Stage | Start (UTC) | Duration |
|---|---|---|
| `agent:gdelt-query-context-resolver` | 19:37:03.075 | 1,368 ms |
| `agent:gdelt-india-relevance-router` | 19:37:04.458 | 2,605 ms |
| `agent:gdelt-query-planner` (initial) | 19:37:07.077 | 36,913 ms |
| `agent:gdelt-query-planner` (depth-repair retry) | 19:37:44.008 | 56,851 ms |
| `agent:gdelt-sectoral_impacts` | 19:38:42.118 | 16,052 ms |
| `agent:gdelt-facts_timeline` | 19:38:42.092 | 16,968 ms |
| `agent:gdelt-actors_causality` | 19:38:42.105 | 17,046 ms |
| `agent:gdelt-synthesis` | 19:38:59.163 | 13,763 ms |

The resolver's input shows the raw text `"why the protests intensified in recently?"` and rewrote it (fed downstream) as `"what are the reasons for the recent intensification of protests in PoJK?"` — direct confirmation the resolver is doing real coreference/entity resolution against prior-turn memory, not a no-op.

**Turn 3** — "takeways for india and kashmir on these protests" (9 root traces, 19:41:29.012 → 19:43:48.254, 139,241 ms observed) — all 4 specialists present

| Stage | Start (UTC) | Duration |
|---|---|---|
| `agent:gdelt-query-context-resolver` | 19:41:29.012 | 1,743 ms |
| `agent:gdelt-india-relevance-router` | 19:41:30.769 | 3,634 ms |
| `agent:gdelt-query-planner` (initial) | 19:41:34.420 | 34,369 ms |
| `agent:gdelt-query-planner` (depth-repair retry) | 19:42:08.809 | 56,752 ms |
| `agent:gdelt-scenarios_policy` | 19:43:07.915 | 19,772 ms |
| `agent:gdelt-facts_timeline` | 19:43:07.888 | 20,304 ms |
| `agent:gdelt-actors_causality` | 19:43:07.899 | 20,870 ms |
| `agent:gdelt-sectoral_impacts` | 19:43:07.925 | 21,830 ms |
| `agent:gdelt-synthesis` | 19:43:29.773 | 18,481 ms |

Resolver rewrote `"takeways for india and kashmir on these protests"` → `"what are the key takeaways and implications for India and Kashmir regarding the recent protests in PoJK?"`.

**Cross-turn pattern, now precisely explained:** the planner stage's 91-94s (§5.2) is **two full LLM calls back-to-back, every single turn** — an initial plan (33-37s) that comes back shallow against this India-level's depth floor, followed by exactly one depth-repair call (57s, notably *longer* than the initial call each time — consistent with the repair prompt including the full previous plan as reference data, a much larger input). This is not a fluke of this one conversation; all 3 turns hit the depth-repair path. The synthesis stage is the single most expensive span in turn 1 (145s) but comparatively modest in turns 2-3 (14-18s) — plausibly because turn 1's evidence set / specialist-memo volume was larger (6 branches vs. 3 and 6, and turn 1 had no prior-turn context to help scope things down).

---

## 6. Notable gaps / follow-ups (not fixed here, flagging for visibility)

1. **Retrieval sub-step timings and document counts are not persisted anywhere**, and **retrieval has zero span instrumentation** — confirmed twice, independently, from code (§3) and live Phoenix data (§5.3, zero `retriever`/`reranker`/`embedding` spans in any of 24-27 spans per turn). Only the 5 coarse stage boundaries survive in logs; `RetrievalMetrics`/`subquery_results` are computed live and returned in the HTTP response only. A conversation from an hour ago cannot be broken down below "retrieval took 2.3s" without either the original client-side response or a live re-run.
2. **Every pipeline stage is its own orphaned root trace in Phoenix — nothing nests under one parent trace per turn**, for all 3 turns analyzed (§5.3). This predates today's specialist-reasoning OTel fix (this conversation ran on the pre-fix container), so it isn't evidence the fix failed — but it also hasn't yet been re-confirmed fixed against a live post-deploy conversation. Worth a follow-up: run one more turn and re-check Phoenix specifically for whether the 4 specialist spans now nest under the reasoning-stage trace.
3. **A duplicate same-name child span** appears under every stage's root span in every turn (root `agent:gdelt-X` (chain) → identically-named child (chain) → `VLLMClient.generate` (llm)) — looks like double instrumentation, independent of the cross-stage nesting gap above. Not investigated.
4. **The planner stage hits its one-shot depth-repair retry on every single turn observed** (all 3) — the initial plan is consistently shallow against this India-relevance-level's depth floor, then a second, *longer* LLM call (57s vs. 33-37s) repairs it. Since this is 100% consistent rather than occasional, it may be worth tuning the planner's prompt/depth guidance to hit the floor on the first call instead of routinely paying for two.
5. **`full-articles-v1` has no replica shard** — single point of failure on a single-node cluster; a node loss/corruption loses the index outright, not just availability.
6. **Vector/semantic search is fully disabled live** (`RAG_VECTOR_SEARCH_ENABLED=false`) — retrieval today is BM25 + metadata filtering only. The embedding call still runs every turn (cost, no benefit) since nothing gates it off when vector search is disabled.
7. **The synthesis model's marker-format compliance remains imperfect** even after this session's fixes — the fixes make grouped-marker and raw-doc_id citations *recoverable*, but a marker that's fully undeclared (never appears in `citations` at all, in any form) still silently degrades to zero citation for that claim. This is a model behavior, not a parsing bug; the parser's "never fabricate" contract is deliberate.
