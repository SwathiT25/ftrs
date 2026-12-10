# API Reference

Unified backend (`backend/unified_api.py`) composing seven independent FastAPI
apps behind one ASGI entry point. **This file documents three of them**:
authentication/user management, **social** (this repo's own RAG pipeline over
social-media content) and **news** (packaged GDELT News Media Endpoint). The
summarizer (`/api/summarizer`), S2 grid (`/api/s2`), feedback (`/api/feedback`),
Social Monitoring (`/api/socialmon`) and ADS-B (`/api/adsb`) surfaces are
summarised in `CLAUDE.md` → API Reference and fully listed in `GET /docs`.
Routing is by path, deterministic, documented in full in
`backend/unified_api.py`'s module docstring.

**Base URL:** `http://<host>:8300` (direct) or `http://<host>:8301` (via the
frontend's nginx proxy, same paths under `/api/*` and `/health`).

**Interactive docs:** `GET /docs` (Swagger UI) and `GET /redoc` serve a
schema merging both apps' routes; `GET /openapi.json` is the raw merged spec.

**Validation errors:** any endpoint can return FastAPI's standard `422` with
an `HTTPValidationError` body (`{"detail": [{"loc": [...], "msg": str, "type": str}]}`)
for a malformed request — not repeated per-endpoint below.

---

## Contents

- [Authentication](#authentication)
  - [`POST /api/auth/login`](#post-apiauthlogin)
  - [`GET /api/auth/me`](#get-apiauthme)
  - [`POST /api/auth/change-password`](#post-apiauthchange-password)
- [User management (admin only)](#user-management-admin-only)
- [Social](#social)
  - [`GET /health`](#get-health)
  - [`POST /api/query`](#post-apiquery)
  - [`GET /api/social/sessions/{session_id}/history`](#get-apisocialsessionssession_idhistory)
  - [`DELETE /api/social/sessions/{session_id}`](#delete-apisocialsessionssession_id)
- [News](#news)
  - [`POST /api/chat`](#post-apichat)
  - [`GET /api/news/recent`](#get-apinewsrecent)
  - [`POST /api/country/coordinates`](#post-apicountrycoordinates)
  - [`GET /api/sessions/{session_id}/history`](#get-apisessionssession_idhistory)
  - [`GET /api/sessions/{session_id}/turns/{turn_id}/citations`](#get-apisessionssession_idturnsturn_idcitations)
  - [`DELETE /api/sessions/{session_id}`](#delete-apisessionssession_id)
- [Conversation memory model](#conversation-memory-model)

---

## Authentication

Source: `backend/auth/` (shared by both apps) and
`backend/news_backend/routers/auth.py`. Accounts live in the `app_users` table
in `shaktidb_news`; the migration is
`backend/news_backend/migrations/app_users.sql` and is applied idempotently at
startup.

**Every auth/social/news `/api/*` endpoint documented here requires an
`Authorization: Bearer <token>` header except `POST /api/auth/login`,
`POST /api/auth/register`, `GET /api/news/recent` and
`POST /api/country/coordinates`.** `/health`, `/docs`, `/redoc` and
`/openapi.json` are also open. Outside this file's scope, `/api/s2/*` and parts of
the ADS-B API are also unauthenticated (see `CLAUDE.md` → Key Quirks #8).

Two roles exist and no others: `admin` (full access, including user
management) and `user` (everything except user management).

Error envelope on the news app, including every auth failure:

```json
{ "error": "invalid_credentials", "detail": "Invalid username or password." }
```

Slugs you can branch on: `unauthorized` (no token), `invalid_token`,
`token_expired`, `account_disabled`, `invalid_credentials`, `admin_required`
(403), `username_taken` (409), `self_modification` (409), `last_admin` (409),
`user_not_found` (404), `service_unavailable` (503, the user table is
unreachable).

### `POST /api/auth/login`

The only public endpoint.

**Request**

```json
{ "username": "admin", "password": "..." }
```

**Response `200`**

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "bearer",
  "expires_in": 28800,
  "user": {
    "id": 1, "username": "admin", "full_name": "Bootstrap Admin",
    "role": "admin", "is_active": true,
    "created_at": "2026-08-11T06:06:22.068855+00:00",
    "updated_at": "2026-08-11T06:06:22.068855+00:00"
  }
}
```

A wrong password and an unknown username both return the same `401
invalid_credentials`, and both take the same wall-clock time — login is not a
username oracle. A disabled account returns `403 account_disabled`, but only
after its password verifies, so that is not an oracle either.

There is **no logout endpoint**. Tokens are stateless HS256 JWTs with no
server-side denylist: the client discards its token, and a stolen one stays
valid until `exp`. Rotating `AUTH_JWT_SECRET` invalidates all of them at once.

### `GET /api/auth/me`

Returns the calling user (the `user` object shape above). The frontend calls
this on mount to revalidate a stored token — the account may have been
disabled or deleted since it was issued.

### `POST /api/auth/change-password`

Self-service, any role. Re-verifies `current_password` first.

**Request**

```json
{ "current_password": "...", "new_password": "..." }
```

**Response `200`** — `{ "ok": true, "detail": "Password updated." }`

---

## User management (admin only)

Source: `backend/news_backend/routers/users.py`. The `require_admin`
dependency is declared on the router, so every route below is admin-gated.

| Method | Path | Body | Success |
|---|---|---|---|
| `GET` | `/api/users` | — | `200 {count, users[]}` |
| `POST` | `/api/users` | `{username, password, role?, full_name?}` | `201 UserOut` |
| `GET` | `/api/users/{id}` | — | `200 UserOut` |
| `PATCH` | `/api/users/{id}` | `{full_name?, role?, is_active?}` | `200 UserOut` |
| `POST` | `/api/users/{id}/password` | `{new_password}` | `200 {ok, detail}` |
| `DELETE` | `/api/users/{id}` | — | `200 {id, deleted}` |

`role` is `"admin"` or `"user"` — anything else is a `422`. Passwords are
8–128 characters and are stored only as a PBKDF2-HMAC-SHA256 hash; no response
model ever contains a password or hash. Usernames are stored lower-cased, so
`Alice` and `alice` are the same account.

Two guards return `409` and exist to prevent an unrecoverable lockout:

- `self_modification` — an admin may not demote, disable or delete their own
  account.
- `last_admin` — the last active admin may not be demoted, disabled or
  deleted.

Deactivating or demoting a user takes effect on that user's **next request**,
not when their token expires: the token dependency re-reads the account row on
every call rather than trusting the role claim inside the token.

### First admin

Seeded at startup from `AUTH_BOOTSTRAP_ADMIN_USERNAME` /
`AUTH_BOOTSTRAP_ADMIN_PASSWORD`, and only when that username does not already
exist — an existing account is never overwritten by a restart. To recover a
lockout:

```bash
cd backend
python -m auth.seed_admin --reset
```

---

## Social

> **Note (2026-10-03):** this section was written against the legacy `backend/app/` tree. The live social service is `backend/social_media_service/` (`unified_api.py:137-149`, ported 2026-09-28), with owner-scoped sessions; verify request/response details there.

Source: `backend/app/api.py`. Conversation memory is server-owned via
`backend/app/session_store.py` (sliding window, last 3 turns, keyed by
`session_id` — see [below](#conversation-memory-model)).

### `GET /health`

Reports configuration readiness, not just process liveness.

**Response `200`**
```json
{
  "status": "ok",
  "postgres_configured": true,
  "llm_configured": true,
  "fast_model_distinct": true,
  "retrieval_batch_mode": false
}
```

### `POST /api/query`

Runs the 2-agent pipeline (Scout → [route] → direct_answer / Analyst) over the
social-media corpus. Never fabricates: a failure returns `success: false` with
a stage-specific message, not a made-up answer.

**Request body**
| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `query` | string | yes | — | the user's message |
| `session_id` | string \| null | no | `null` | omit to start a new session — server mints a UUID4 and returns it |
| `debug` | boolean | no | `false` | include the full `run_stats` blob (plan, per-stage internals) in the response |

**Response `200`** (`success: true`)
```json
{
  "success": true,
  "session_id": "7fb30e9f-2c9f-4b54-9639-c712172004e8",
  "answer": "...",
  "citations": [ { "...": "platform-specific citation dict" } ],
  "elapsed_seconds": 93.8,
  "route": "analysis",
  "needs_analysis": true,
  "revisions_made": ["..."],
  "unsupported_claims_removed": ["..."],
  "notable_quotes": [ { "...": "curated verbatim evidence" } ],
  "evidence_sufficiency": "sufficient",
  "volume_trend": { "...": "daily post-count trend + growth_rate_pct, or null" },
  "run_stats": null
}
```
`route` is one of `chitchat`, `listing`, `analysis` - `needs_analysis` (True
iff `route == "analysis"`) is kept alongside it for clients built against the
previous 5-stage design's response shape. `evidence_sufficiency` is
`sufficient`/`thin`/`insufficient` on the `analysis` route, `null` otherwise.

**Response `200`** (`success: false` — pipeline errors are 200s with a
user-safe message, not HTTP error codes)
```json
{
  "success": false,
  "session_id": "7fb30e9f-2c9f-4b54-9639-c712172004e8",
  "elapsed_seconds": 0.4,
  "stage": "scout",
  "error": "I couldn't process that question right now - either I couldn't interpret it well enough to search on, or the search backend is temporarily unavailable...",
  "error_id": "a1b2c3d4e5f6"
}
```
`stage` is one of `scout` (covers what used to be four distinct stages -
Scout's single call no longer lets the harness distinguish "the model is
down" from "couldn't build a search plan" from "search backend is
unavailable"), `analysis` (covers what used to be synthesis + verification),
or absent (unhandled exception → generic message). `error_id` correlates to
the real exception in the server log — the client never sees raw internals.

### `GET /api/social/sessions/{session_id}/history`

Read back a session's stored turns (whatever the sliding window currently
retains — up to the last 3 turns / 6 messages).

**Response `200`**
```json
{
  "session_id": "test-1",
  "turn_count": 2,
  "messages": [
    { "role": "user", "content": "..." },
    { "role": "assistant", "content": "..." }
  ]
}
```
`turn_count` is `len(messages) / 2`. An unknown `session_id` returns an
empty history, not a 404.

### `DELETE /api/social/sessions/{session_id}`

Drops a session's memory entirely.

**Response `200`**
```json
{ "session_id": "test-1", "cleared": false }
```
`cleared` is `true` only if the session actually existed.

> Note: `/api/social/sessions/...` is deliberately **not** the same prefix as
> news's `/api/sessions/...` below — same path shape, two independent session
> stores, disambiguated in the unified dispatcher to avoid a collision.

---

## News

Source: `backend/news_backend/`. Conversation memory is server-owned via
`backend/news_backend/services/session_store.py` (bounded by turn count
**and** total characters — see [below](#conversation-memory-model)).

### `POST /api/chat`

Runs the GDELT agentic RAG pipeline (India-relevance routing → planning →
retrieval → specialist reasoning → synthesis).

**Request body**
| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `query` | string | yes | — | 1 to 4000 chars |
| `session_id` | string \| null | no | `null` | pattern `^[A-Za-z0-9_-]{1,128}$`; server mints a UUID4 if omitted |
| `stream` | boolean | no | `false` | reserved — not implemented, only non-streaming responses are produced today |

**Response `200`**
```json
{
  "session_id": "...",
  "turn_id": "T3",
  "query": "resolved, self-contained version of the question",
  "answer": "... (inline [chunk_id] citation markers stripped out)",
  "citations": [ { "id": "C1", "url": "...", "title": "...", "snippet": "..." } ],
  "india_relevance": { "level": 2, "weight_guidance": "30-60%" },
  "retrieval_metrics": { "...": "backend-defined metrics dict" },
  "degradations": ["..."],
  "timestamp": "2026-07-31T09:15:00+00:00"
}
```
`turn_id` is `null` on the rare fail-closed case where the turn wasn't
recorded despite a successful answer — use it with the citations endpoint
below to re-fetch this turn's sources later.

**Errors**
| Status | `detail.error` | Cause |
|---|---|---|
| `500` | `pipeline_initialization_failed` | the RAG pipeline singleton failed to build on first use |
| `502` | `rag_pipeline_failed` | a named pipeline stage failed (`detail.detail` includes the stage name and error) |

### `GET /api/news/recent`

> **Status (2026-10-03): unused and broken.** No client in this repo calls it,
> and every call returns `502 {"error":"news_query_failed","detail":"OpenSearch
> recent-news query failed"}`. It queries index `gdelt-chunks` at
> `http://10.10.180.48:9200`, hardcoded in
> `backend/rag_pipeline_updated/app_support.py:110-111`, not read from `.env`.
> That address is an nginx proxy whose upstream OpenSearch container was removed
> on 2026-08-18. Candidate for removal.

**Query params**
| Param | Type | Default | Constraints |
|---|---|---|---|
| `limit` | int | `20` | `1 <= limit <= 50` |
| `country` | string \| null | `null` | max 100 chars |

**Response `200`**
```json
{
  "count": 3,
  "topics": [
    {
      "id": "...", "headline": "...", "snippet": "...", "url": "...",
      "source": "...", "country": "...", "published_at": "2026-07-30T00:00:00Z",
      "timeline": [ { "date": "2026-07-29", "event": "...", "url": "..." } ]
    }
  ]
}
```

**Errors:** `502 news_query_failed` if the underlying news query fails.

### `POST /api/country/coordinates`

Scans free text for country mentions and geocodes them — used to plot a RAG
answer's referenced countries on a map.

**Request body**
| Field | Type | Required | Notes |
|---|---|---|---|
| `content` | string | yes | min length 1 — typically a RAG-generated answer |

**Response `200`**
```json
{
  "count": 2,
  "countries": [
    { "name": "india", "display_name": "India", "coordinates": { "lat": 20.59, "lng": 78.96 }, "mention_count": 3 }
  ]
}
```

### `GET /api/sessions/{session_id}/history`

**Response `200`**
```json
{
  "session_id": "...",
  "turn_count": 1,
  "turns": [
    {
      "turn_id": "T1",
      "submitted_query": "...",
      "resolved_query": "...",
      "as_of": "", "topic": "", "entities": [], "query_intent": [], "dimensions": [],
      "answer_outline": [], "follow_up_hooks": [],
      "source_refs_conversation_reference_only": [
        { "ordinal": 1, "heading": "...", "sourceurl": "..." }
      ]
    }
  ]
}
```
Unlike social's history endpoint, this returns *structured* turn capsules
(topic, entities, intent, etc.), not raw role/content messages — see
[below](#conversation-memory-model). An unknown `session_id` returns an empty
list, not a 404.

### `GET /api/sessions/{session_id}/turns/{turn_id}/citations`

Re-fetch a previously generated answer's source citations.

**Response `200`**
```json
{
  "session_id": "...", "turn_id": "T1",
  "citations": [ { "id": "C1", "url": "...", "title": "...", "snippet": "..." } ]
}
```

**Errors:** `404 citations_not_found` if no citations were recorded for that
exact `(session_id, turn_id)` pair.

### `DELETE /api/sessions/{session_id}`

**Response `200`**
```json
{ "session_id": "...", "cleared": true }
```

---

## Conversation memory model

Social and news use **two independent, unshared session stores, both persisted
in Postgres** (social: `backend/social_media_service/migrations/`; news:
`news_backend/migrations/news_history.sql`), so sessions survive a restart. *(This
section previously described them as in-memory; corrected 2026-10-03 from the code.)*

| | Social (`social_media_service/modules/social/infrastructure/session_store.py`; legacy `app/session_store.py`) | News (`news_backend/services/session_store.py`) |
|---|---|---|
| Bound | 3 turns, sliding window (FIFO) | 12 turns **and** 48,000 total chars, whichever hits first |
| Per-turn content | whole, untruncated `{role, content}` pair | structured `TurnCapsule` with per-field char caps (submitted/resolved query, answer) |
| Write policy | only on validated pipeline success | only on validated pipeline success (fail-closed) |
| Session id | client-optional, server mints UUID4 | client-optional, server mints UUID4 (pattern-constrained) |
| Endpoints | `/api/social/sessions/{id}/history`, `DELETE /api/social/sessions/{id}`, `DELETE /api/social/sessions/{id}/turns/{turn_id}` | `/api/sessions/{id}/history`, `/api/sessions/{id}/turns/{turn_id}/citations`, `DELETE /api/sessions/{id}`, `DELETE /api/sessions/{id}/turns/{turn_id}` |

Neither store has a TTL — a session lives until explicitly `DELETE`d. All history
and delete endpoints require a token. **Social** scopes them to the session's
`owner_id`, except legacy rows whose owner is NULL (readable by anyone; the first
writer claims them). **News does not check ownership**: any signed-in user who
knows (or inherits from a shared browser's localStorage) a news `session_id` can
read or delete it.

Concurrency: the social store checks ownership before writing. The
news store allocates `sequence` as `MAX+1` without a lock, guarded by
`UNIQUE (session_id, sequence)`, so two concurrent turns for one session can
collide on that constraint. Acceptable for one-request-per-session chat.
