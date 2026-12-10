# social-media backend — agentic RAG chatbot

Retrieval-augmented chatbot over `shaktidb_social` (10 tables: Facebook, Instagram,
Pinterest, Reddit, Snapchat, Telegram, LinkedIn, X/Twitter, YouTube comments, YouTube
videos), built with [Yukta](https://github.com/VCoder4646/yukta) for the agent layer.

Query-time flow is **Scout** (history resolution + routing + retrieval, one turn)
→ **[route]**, with the **Analyst** gated behind Scout's `route: "analysis"`
decision. See [ARCHITECTURE.md](ARCHITECTURE.md) for the authoritative description
of every stage and parameter.

## Status

**Working:**
- Content migrated from `fortress_ntxx_db` into `shaktidb_social`'s per-platform tables.
- All 10 tables embedded (BGE-M3, 1024-dim) in-row; idempotent and re-runnable.
- Client-side FAISS `IndexIDMap2(IndexFlatIP)` combined across platforms, with
  **per-platform sub-indexes** for low-cardinality platforms. Built this way because
  `CREATE INDEX ... USING hnsw/ivfflat` on `vector` columns reproducibly crashes this
  Postgres host — see [Known infra issues](#known-infra-issues).
- Postgres full-text search (`tsvector` generated column + GIN index) on all 10 tables,
  queried with **OR-joined `websearch_to_tsquery`** and per-row language config.
- Full deterministic retrieval chain: embed → FAISS + Postgres FTS → RRF → content
  fetch → author **and platform** diversity caps → BGE-M3 rerank → recency blend.
- Both agent stages (Scout, Analyst), with contracts enforced in `agents/json_utils.py`
  (Analyst) and post-hoc validation (Scout's `begin` tool call). Curated
  `notable_quotes` and an always-on `volume_trend`/`growth_rate_pct` are attached to
  every analytical response — see ARCHITECTURE.md §5–6.
- 126 offline tests over the deterministic layers (`pytest tests/`).

**Not built:**
- YouTube transcript embedding (chunk+summarize). `transcript_text` is
  keyword-searchable but not embedded, so semantic search sees only title+description.
- Per-language `text_search` generation — needs a migration; the current fix covers
  the query side only.
- A real normalized cross-platform table (see ARCHITECTURE.md §8).
- Auth and rate limiting on `api.py`. It is dev-only as written.

## Layout

```
app/
  config.py               - all connection/model/tuning config, env-driven, fail-fast
  models/platforms.py     - single source of truth: table -> columns + data quirks
  agents/
    scout.py               - stage 1: history -> resolved_query + route + retrieval, one turn, 13 tools
    tool_dispatch.py       - bypasses the agent framework's sequential tool loop; concurrent dispatch
    direct_answer.py       - route=listing (and the chitchat reply text), no LLM call
    analyst.py             - gated on route=analysis: evidence-bounded answer + citation building
    citation_check.py      - deterministic [n]-marker validation for the Analyst's output
    orchestrator.py        - wires Scout -> route -> direct_answer/Analyst, renders evidence once
    schemas.py             - Pydantic contracts (Begin, Subquery, Analysis, QuoteRef, Citation, FinalAnswer)
    json_utils.py          - JSON extraction + validation + bounded retries
    evidence_format.py     - the exact numbered text the Analyst reasons over
    llm_client.py          - main + fast model tiers (fast tier now unused here)
  tools/
    platform_tools.py     - one generic search, 13 thin wrappers (get_full_content kept, not model-visible)
    analytics_tools.py    - get_volume_trend + compute_growth_rate_pct (metadata, never
                             scored evidence; also powers the automatic volume_trend)
  retrieval/
    tsquery.py            - build_tsquery: the OR-join. Read its docstring first
    pipeline.py           - retrieve_for_subquery + subquery_id regrouping/capping
    vector_search.py      - FAISS load, partitioned platform search
    keyword_search.py     - Postgres ts_rank, per-language config
    fusion.py             - Reciprocal Rank Fusion
    evidence.py           - content fetch, diversity caps, rerank, recency blend
    embedding_client.py   - embed_texts / embed_query / rerank
    db.py                 - read-only pooled Postgres access
  ingestion/
    embed_ingest.py       - embeds un-embedded rows across all 10 tables (WRITES)
    build_faiss_index.py  - rebuilds data/faiss_index/ from current DB embeddings
    migrate_linkedin_gap.py - one-off LinkedIn backfill (WRITES)
tests/                    - offline: no Postgres, no embedding server, no LLM
data/faiss_index/         - content.index + id_map.json (gitignored, rebuildable)
vendor/yukta/             - clone of github.com/VCoder4646/yukta (pip install -e)
```

## Setup

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # Scripts/activate on Windows
pip install -r requirements.txt
pip install --no-deps -e vendor/yukta
cp .env.example .env      # then fill it in
```

`vendor/yukta` is committed as a bare gitlink with no `.gitmodules`, so it does not
populate on clone. Fetch it explicitly:

```bash
git clone https://github.com/VCoder4646/yukta.git vendor/yukta
```

**Python version:** the Dockerfile uses `python:3.10-slim` and `requirements.txt` was
frozen from that environment, so it pins `backports.asyncio.runner`, which has no
distribution for Python ≥3.11 and will abort the whole install. On 3.12, filter it out:

```bash
grep -v '^backports\.asyncio\.runner' requirements.txt | pip install -r /dev/stdin
```

## Configuration

Everything is env-driven via `backend/.env`; see [.env.example](.env.example), which
documents every knob and why it exists.

**There are no production defaults.** `config.py` raises `ConfigError` on a missing
required value rather than falling back — a missing or unloaded `.env` can never
silently connect to production. Validation happens at the point of use, not at import,
so the test suite runs without any `.env`.

The knobs most worth knowing:

| Variable | Default | Why you'd change it |
|---|---|---|
| `FAST_LLM_MODEL` | (falls back to `LLM_MODEL`) | Researcher+Planner only paraphrase and classify. Pointing them at a smaller model is the main latency lever |
| `RETRIEVAL_BATCH_MODE` | `parallel` | `batched` if the inference host has no spare concurrency. Decide with a load test |
| `RESEARCHER_SCOPE_MIN_COSINE` | `0.30` | Raising it suppresses deliberately-distant subqueries (counter-narrative angles), which is usually not what you want |
| `RECENCY_HALF_LIFE_DAYS` | `10.0` | Raise it if older-but-better evidence is being buried; at 10 days a 60-day-old post scores ≈0.015 |
| `MAX_PER_PLATFORM` | `25` | Bounds one platform's share of the candidate pool reaching the reranker. Note it sits *above* the output budget, so it does not by itself produce a cross-platform answer |
| `PER_PLATFORM_QUOTA` | `3` | Caps what one platform contributes to the final evidence. This is what makes a broad answer cross-platform; raise it to trade breadth for depth |
| `RETRIEVAL_FANOUT_WORKERS` | `9` | Ceiling on concurrent per-platform search branches. Must stay below the DB pool's `maxconn` (16), which raises rather than blocks when exhausted |
| `PARTITION_MAX_VECTORS` | `5000` | Threshold for exact per-platform search vs. over-fetch |
| `API_DEBUG` | `false` | `true` returns the full per-stage `run_stats` on every response |

### Durable conversation history

Conversation turns are stored in the two external Postgres databases, not in
process memory or browser transcript caches. Set the existing social
`PG_HOST`, `PG_PORT`, `PG_USER`, `PG_PASSWORD`, and `PG_DBNAME` variables for
`shaktidb_social`; set the separate `NEWS_PG_HOST`, `NEWS_PG_PORT`,
`NEWS_PG_USER`, `NEWS_PG_PASSWORD`, and `NEWS_PG_DBNAME` variables for
`shaktidb_news`. Do not put real credentials in this README or in
`news_env.template`.

Both backends apply their idempotent migration during startup. To apply them
manually before starting the API, run from this `backend/` directory with the
connection variables exported in the shell:

```bash
PGPASSWORD="$PG_PASSWORD" psql \
  -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d "$PG_DBNAME" \
  -f app/migrations/social_history.sql

PGPASSWORD="$NEWS_PG_PASSWORD" psql \
  -h "$NEWS_PG_HOST" -p "$NEWS_PG_PORT" -U "$NEWS_PG_USER" -d "$NEWS_PG_DBNAME" \
  -f news_backend/migrations/news_history.sql
```

The social history API is `GET/DELETE /api/social/sessions/{session_id}`
(with `/history` for reads); the news API is
`GET/DELETE /api/sessions/{session_id}` and
`GET /api/sessions/{session_id}/turns/{turn_id}/citations`.

### ADS-B backend (`adsb_backend/`)

Its own database, `fortress_ntxx_db` — not `shaktidb_news` or `shaktidb_social` —
resolved in the lifespan, never at import, so a missing or unreachable database
degrades only this one child rather than blocking every other backend's startup.
Set either `ADSB_DATABASE_URL` directly, or the split fields below:

| Variable | Notes |
|---|---|
| `ADSB_DATABASE_URL` | Full DSN; takes priority over the split fields if both are set |
| `FORTRESS_PG_HOST` / `FORTRESS_PG_PORT` / `FORTRESS_PG_USER` / `FORTRESS_PG_DBNAME` | Split connection fields, used when `ADSB_DATABASE_URL` is unset |
| `FORTRESS_DB_PASSWORD` | Required for the `fortress_ntxx_db` bridge (`backend/auth/user_store.py`'s `ingest_flight_users()` and the `adsb_alerts` change-request handlers) — unset skips that bridge entirely rather than falling back to a guessed password |

Do not put real credentials in this README or in `news_env.template`. The
separate `DB/shaktidb-docker/` compose stack under `adsb_backend/` is a local
mirror used only by the standalone scripts in `adsb_backend/ingestor/` for
offline migration/testing — a different database from `fortress_ntxx_db`
above, with its own credentials (`SHAKTI_DB_URL` / `SHAKTI_DB_*`, see
`DB/shaktidb-docker/README.md`), never committed to source.

## Running

On the host:

```bash
uvicorn unified_api:app --host 0.0.0.0 --port 8300   # all seven child apps (what the container runs)
python -m pytest tests/ -v      # offline, no reachable dependencies needed
```

`uvicorn app.api:app` starts the **legacy** social tree on its own. Production loads the
social service from `social_media_service/` (`unified_api.py:137-149`, ported 2026-09-28);
`app/` is kept only as a rollback path.

`GET /health` reports configuration readiness (Postgres/LLM configured, whether a
distinct fast model is set, retrieval mode) rather than mere liveness. It does not reflect
the other children: on 2026-10-03 `/health` was "ok" while ADS-B returned 500 on every call
(no `FORTRESS_PG_*`) and `/api/news/recent` returned 502.

### Local dev stack (Docker)

> **Note (2026-10-03):** `docker-compose.dev.yml` is not in the repo — only
> `docker-compose.yml`, `docker-compose.reference.yml` and `docker-compose.test.yml` exist.
> The section below describes the dev stack as it was designed; recreate the file or use
> `docker-compose.test.yml` for in-container tests.

`../docker-compose.dev.yml` runs the backend, a Vite dev server, and Phoenix.
`../docker-compose.yml` remains the production config and is untouched by it — the two
can run side by side.

```bash
cd ..
docker compose -f docker-compose.dev.yml up --build
```

|  | Dev stack | Production |
|---|---|---|
| Backend code | bind-mounted, `uvicorn --reload` | baked into the image |
| Backend port | published on `8300` | also published on `8300` (and reached by nginx as `backend:8300`) |
| `tests/` | mounted, so `pytest` runs in-container | absent from the image |
| Frontend | Vite dev server + HMR on `5173` | static build behind nginx on `8301` |
| Phoenix | included, UI on `6018` | expected on the host |
| `API_DEBUG` | `true` — full `run_stats` per response | `false` |

Two `.env` values are overridden in-container: `PHOENIX_ENDPOINT` becomes
`http://phoenix:6006/v1/traces`, because `localhost:6018` inside the container is the
container itself and tracing would silently no-op; and `LOG_LEVEL` becomes `DEBUG`.

**First run needs the FAISS index**, which is gitignored and does not exist on a fresh
clone. `vector_search._load()` raises on a missing file, so the first query fails
without it:

```bash
docker compose -f docker-compose.dev.yml run --rm backend \
  python -m app.ingestion.build_faiss_index
```

That script only issues `SELECT`s — it writes local index files, not the database.

Useful commands once it's up:

```bash
curl -s localhost:8300/health
docker compose -f docker-compose.dev.yml exec backend python -m pytest tests/ -q
docker compose -f docker-compose.dev.yml logs -f backend
```

**If the backend can't reach Postgres or the model hosts**, check container networking
before suspecting the code. Docker Desktop on Windows NATs container traffic through
WSL2, and split-tunnel VPNs often fail to propagate their routes into it — the host can
reach the endpoints while the container cannot:

```bash
docker compose -f docker-compose.dev.yml exec backend python -c \
"import socket
for h,p in [('10.10.180.241',13366),('192.168.200.22',11450),('192.168.200.23',11650)]:
    try: socket.create_connection((h,p),5); print(h,p,'OK')
    except Exception as e: print(h,p,'FAIL',e)"
```

If that fails while the host succeeds, run the backend on the host instead
(`uvicorn unified_api:app --reload --port 8300`) and keep only Phoenix and the frontend
containerized. Set `VITE_API_TARGET=http://localhost:8300` for the Vite dev server:
`vite.config.js` falls back to `localhost:8302` when it is unset, and on IS4T-X6-G that is
a different project's backend.

## Re-running ingestion after new data lands

**These scripts WRITE to the database** and, unlike the query path, do not go through
the read-only connection pool. Check which `PG_HOST` your `.env` points at first.

```bash
python -m app.ingestion.embed_ingest        # embeds only new/un-embedded rows
python -m app.ingestion.build_faiss_index   # rebuilds the index from current DB state
```

## Known infra issues

**pgvector ANN index crashes the host.**
`CREATE INDEX ... USING hnsw|ivfflat (embedding vector_cosine_ops)` crashes the target
Postgres server reproducibly, regardless of row count or parallel-worker settings.
Every other operation (inserts, updates, regular/GIN indexes) is unaffected. This is
why retrieval uses client-side FAISS. Flagged to the DB host owner; not fixable from a
client connection.

**Committed credential — needs rotation.**
`app/ingestion/migrate_linkedin_gap.py` hardcodes a username and password for
`fortress_ntxx_db`, a *different* system's database. It is in this repo's git history,
so removing the line is not sufficient — the credential must be rotated and moved to
env config.
