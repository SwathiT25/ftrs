# Unified Chat persistence and rollout

Operational update: the user subsequently approved an isolated test deployment
and migration application. See [UNIFIED_CHAT_TEST_DEPLOYMENT.md](UNIFIED_CHAT_TEST_DEPLOYMENT.md)
for its URLs, isolation, and checks. The files-only statements below describe
the original implementation approval boundary, not the current test DB state.

## Approved schema scope

`backend/unified_chat/migrations/001_unified_chat.sql` is an approved, additive
manual migration for the existing `NEWS_PG_*` database. It creates only
`unified_chat_sessions` and `unified_chat_turns`; it does not alter legacy News
or Social tables, copy history, or change permissions. **This repository task
does not apply the migration.** There is no startup migration and no request
path that executes DDL.

The tables use `(session_id, owner_id)` as a composite foreign key boundary,
and `(owner_id, request_id)` as the idempotency key. `payload_hash` rejects
request-ID reuse with a different payload. A pending turn carries a random
claim token, increasing claim version, and lease. Lease reclamation rotates the
token/version while holding the session row lock; completion compares both, so
a late worker cannot overwrite the reclaimed request. A session permits only
one live claim at a time. Persisted unsuccessful turns are retained for
idempotency/audit but are excluded from history and conversation memory.

## Manual deployment procedure

1. Get database-operator approval, back up the target, and confirm it is the
   existing News `NEWS_PG_*` database with `app_users` (not
   `fortress_ntxx_db`).
2. Have the approved operator manually run
   `backend/unified_chat/migrations/001_unified_chat.sql`; the application never
   applies DDL. Verify both tables, constraints, and indexes.
3. Complete adapter/model, authorization, trace-privacy, and offline-test
   sign-off. Run exactly one application worker: multiworker configuration is
   rejected unless a deployment-wide shared limiter is separately implemented.
4. Only after steps 1–3, and with separate release authorization, configure
   `UNIFIED_CHAT_ENABLED=true`. Set
   `UNIFIED_CHAT_HYBRID_ENABLED=true` only if Hybrid is also approved. Rebuild
   and restart the application as a separately authorized deployment action;
   no migration, environment change, rebuild, or restart is performed here.
5. `UNIFIED_CHAT_SHADOW_ENABLED` is currently unused; shadow execution is not
   implemented. Leave it unset/false. Verify `/api/unified-chat/capabilities`
   after the authorized rollout.

Rollback/disable is `UNIFIED_CHAT_ENABLED=false` and routing users to existing
News/Social endpoints. Do not drop these tables as part of rollback; retained
unified history is not legacy history and must not be deleted implicitly.

Streaming (`stream=true`) and non-standard/deep request depth are unsupported.

## API/service boundary

The child API owns `/api/unified-chat` and has independent `/capabilities`,
`/turns`, `/sessions`, `/sessions/{session_id}/history`,
`/sessions/{session_id}`, and `/sessions/{session_id}/turns/{turn_id}` routes.
Every route requires `require_user` and live
News/Social permission checks. Hybrid must be explicitly enabled and the user
must currently have both entitlements. Persistence readiness is checked only
after the feature flag is enabled; the capability probe is read-only and
bounded. No production in-memory fallback exists.

Session listing only includes sessions with at least one complete/partial turn
in a currently entitled mode. History similarly excludes revoked modes and
turns with citations outside current source permissions. Clarification turns
are persisted as failed idempotency outcomes, but intentionally do not appear
in history or memory; only complete/partial turns are dialogue-memory inputs.
Social author filtering is exact and available only on existing platform
columns that expose an author field; author-alias resolution and exhaustive
all-author pagination are not supported.

## Observability and analytics limits

Turn requests have a `unified_chat.request` parent span around live
authorization and service execution; child spans include authorization,
readiness, claim, memory, retrieval/reasoning, synthesis, and persistence.
Unified Chat's manually created spans use scalar, allowlisted attributes and
contain no prompt, query, owner, or evidence text. Request spans record selected
mode/status plus model attempt count, retrieval-attempt count, and admission
queue wait when available.

The Unified-only Yukta client requires `generate` to expose a `__wrapped__`
chain, unwraps it with `inspect.unwrap`, and invokes the raw method; it fails
closed if that supported shape is missing. Request accounting remains at the
supported client's HTTP `Session.post` boundary. Unified Chat spans also set
`record_exception=False` and `set_status_on_exception=False`, while retaining
only manually allowlisted metadata attributes. Offline spy-wrapper/fail-closed
and span-context tests verify the bypass and exception behavior. No global
Phoenix/Yukta export settings or legacy Yukta spans/retention were changed.

Separately, the raw Yukta method can log full request payloads at DEBUG level.
Before enabling Unified Chat, require the Yukta logger to be configured at
INFO or higher. This is an operational release prerequisite, distinct from the
Phoenix span-content gate above. This task makes no global logging or
environment changes.

Aggregate/Social analytics are not implemented by this rollout. The service
must not infer corpus-wide totals, engagement rates, or prevalence from retrieved
samples or branch coverage. Optional corpus-wide counts remain unavailable until
an authoritative aggregate source and separately reviewed API are implemented.

The service-facing repository contract is `UnifiedChatRepository` in
`backend/unified_chat/persistence.py`: `is_available`, `claim_turn`,
`get_memory`, `complete_turn`, `fail_turn`, `list_sessions`, `get_history`, and
`delete_session`, `delete_turn`. A request claim is committed before orchestration; repository
connections are released before any model or retrieval work begins.

## Addendum 2026-10-06: statuses, endpoints, config

- No schema change. The `status` CHECK stays `pending|complete|partial|failed|cancelled`.
  A clarification turn is stored `complete` with `response_json.status = "clarification_required"`
  (public response status unchanged); a client-cancelled or disconnected turn is stored `cancelled`
  and releases the session's `active_request_id`/`active_claim_token`/`active_lease_until` immediately.
- `get_memory` now also selects `response_json->'dialogue_topics'` and, for clarification rows,
  `left(answer_markdown, 500)`; it still filters `status IN ('complete','partial')` and the caller's entitled modes.
  Memory and history accept turns of every currently entitled mode.
- New env: `UNIFIED_CHAT_ACTIVE_MODEL_CALLS` (1..8, default 3), `UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS` (0..64, default 8).
- New routes: `POST /api/unified-chat/turns/{request_id}/cancel`, `GET /api/unified-chat/turns/{request_id}/progress`
  (process-local, owner-scoped, 15 min TTL after finish; requires the single-worker deployment already enforced).
- New response field `quality` (non-blocking grounding counts) and stored `dialogue_topics`.
- Intake clamps a model `end_utc` after the request instant to that instant. Details: `docs/UNIFIED_CHAT_TEST_DEPLOYMENT.md`.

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
