# Production FAISS Indexing Runbook

## Purpose

Operate the social-media vector index in production: what the artifacts are,
why they are absent from Git and from the image, how to (re)build them in the
right order, how to recover when they are missing, and how to confirm the
running backend actually picked up a new index.

Scope is the **social media backend** (`backend/app/`). The news, summarizer,
S2 grid, socialmon and feedback backends do not use FAISS.

This runbook changes nothing on its own. Every command below is either
read-only or an explicitly labelled write, and none of them contain a
credential.

## The artifacts

Both files live in `backend/data/faiss_index/` and are produced by
`app/ingestion/build_faiss_index.py`:

| File | What it is |
|---|---|
| `content.index` | A FAISS `IndexIDMap2(IndexFlatIP)` over L2-normalized 1024-dim BGE-M3 vectors. Because the vectors are normalized, inner product **is** cosine similarity. |
| `id_map.json` | `{"<faiss int64 id>": {"table": "<platform table>", "pk": "<row pk as text>"}}`. FAISS returns ids only; this maps them back to Postgres rows. |

Search flow: embed query → normalize → `faiss.search` → ids → `id_map.json` →
`SELECT ... WHERE <pk_col> = ANY(...)` against Postgres for the row content.
**Postgres remains the source of truth** for both vectors and content; FAISS is
only the nearest-neighbour accelerator (the pgvector ANN index build crashes
this Postgres host — see `CLAUDE.md` quirk 1).

For scale reference, the copy currently on this host:

```
content.index    837,569,034 bytes (~799 MiB)
id_map.json       14,077,197 bytes (~13 MiB)
                     204,086 vectors across 10 platform tables
```

Budget disk accordingly: a rebuild needs room for the new file **and** the old
one if you stage it (below), so plan for roughly 2× `content.index`.

## Why they are not in Git

`backend/.gitignore`:

```
data/faiss_index/*.index
data/faiss_index/*.json
```

They are **generated runtime artifacts**, not source. A fresh clone therefore
has an empty `backend/data/faiss_index/`, and the first social query on that
clone fails until the index is built. This is deliberate: the index is a
derived, ~800 MiB, database-shaped object whose contents change every time new
social data is ingested. Committing it would put a large binary in every
checkout and would go stale immediately.

Do not "fix" a missing index by committing one.

## Why they are not in the image

`backend/.dockerignore` excludes `data/` from the build context, and
`backend/Dockerfile` says so explicitly:

```
# NOT copied: data/. It is a writable directory ... mounted at runtime via
# docker-compose's `./backend/data:/app/data` volume ...
```

So the built image contains **no** `data/` directory at all. The index reaches
the container purely through the compose bind mount in `docker-compose.yml`:

```yaml
  backend:
    volumes:
      - ./backend/data:/app/data
```

Path equivalence — the same two files, seen from two places:

| Host | Container |
|---|---|
| `backend/data/faiss_index/content.index` | `/app/data/faiss_index/content.index` |
| `backend/data/faiss_index/id_map.json` | `/app/data/faiss_index/id_map.json` |

The paths come from `app/config.py`:

```python
BASE_DIR = Path(__file__).resolve().parent.parent      # backend/ on host, /app in container
index_dir = BASE_DIR / "data" / "faiss_index"
```

`index_dir` is **not** environment-overridable. `PARTITION_MAX_VECTORS` is the
only env knob on `FaissConfig`, and it tunes per-platform sub-indexes, not the
location. If you need the index somewhere else, change the bind-mount source,
not the config.

A consequence worth internalising: **rebuilding the image never changes the
index, and replacing the index never requires an image rebuild.**

## Build order: embed first, then index

The two ingestion scripts are not interchangeable and the order is not
optional.

### Step 1 — `embed_ingest` (WRITES to Postgres)

```bash
cd backend
python -m app.ingestion.embed_ingest
```

Embeds rows whose `embedding` column is `NULL` and whose source text is
non-empty, then writes the vectors back onto the rows. It is **idempotent** —
re-running it after new content lands only touches the new rows — and it calls
the embedding endpoint, so it needs `EMBED_*` config and network access to that
service.

### Step 2 — `build_faiss_index` (READS Postgres, WRITES the two local files)

```bash
cd backend
python -m app.ingestion.build_faiss_index
```

Issues only `SELECT`s against the database; the only things it writes are
`content.index` and `id_map.json`. It reads `WHERE embedding IS NOT NULL`, so
**any row `embed_ingest` has not reached yet is simply absent from the index.**
That is the whole reason for the ordering: build first and you ship an index
that silently omits the newest content.

Expected output shape (per-table counts, then the two artifact lines):

```
facebook_posts: 258 vectors loaded
...
Indexed 204086 vectors -> /app/data/faiss_index/content.index
ID map (204086 entries) -> /app/data/faiss_index/id_map.json
```

Sanity-check that the `Indexed N` figure is in line with the previous build. A
sharp drop means `embed_ingest` under-ran or a table is empty — investigate
before reloading the backend onto it.

### Caution: the rebuild is in place, and there is no staged swap

`build_faiss_index` writes straight to the two live paths: `faiss.write_index()`
to `content.index`, then `json.dump()` to `id_map.json`. There is no
temp-file-and-rename, and there is no way to redirect the output — `OUT_DIR` is
`FAISS.index_dir`, which `app/config.py` fixes at `BASE_DIR/data/faiss_index`,
with no CLI flag and no environment override. **Build-elsewhere-then-swap is not
a procedure this script supports.** Treat every rebuild as an in-place
overwrite of the live index.

Two consequences follow, and they are only about *readers*:

- `content.index` is replaced over the length of the write (~800 MiB), so a
  process that reads it mid-write gets a truncated file.
- The two files are written at different moments, so there is a further window
  in which a reader sees the **new** `content.index` alongside the **old**
  `id_map.json` — faiss ids that resolve to the wrong rows.

Who actually reads from disk is the useful part. `_load()` in
`app/retrieval/vector_search.py` is lazy and caches forever — it returns
immediately once `_index` is set and never re-stats the files. A backend that
has already served one search therefore keeps answering from memory for the
whole build and never touches the file. Only two things read the artifacts:

1. a process that has **not** loaded yet — i.e. one that starts or restarts
   during the build, and
2. a `POST /admin/reload-index` issued during the build.

So the quiet window is a concrete rule, not a vague one:

> **While `build_faiss_index` is running, do not restart the backend and do not
> call `/admin/reload-index`.** Pick a window where no deploy, container
> restart, or scheduled reload is due. A backend already up and warm serves the
> previous index safely throughout.

Take a rollback copy first — this is a backup, not a staging area; the build
still overwrites the live files:

```bash
# On the host. Rebuild in place, with a rollback copy. (WRITES local files only)
cd backend
cp -a data/faiss_index data/faiss_index.prev   # rollback copy of the CURRENT index
python -m app.ingestion.build_faiss_index      # overwrites data/faiss_index/ in place
```

Then reload and verify (next section). If the new index is wrong — `Indexed N`
far below the previous build, or `total_vectors` off after the reload — roll
back by restoring the copy and reloading again:

```bash
cd backend
rm -rf data/faiss_index
mv data/faiss_index.prev data/faiss_index
# then POST /admin/reload-index, as in the next section
```

Restoring the files alone changes nothing in a running backend; the reload is
what makes it take effect. Keep `data/faiss_index.prev` only until the new
index is verified — it is another ~812 MiB.

## Production: recovering a missing index

Symptom: social queries return answers with no social evidence, or fail at
retrieval, while `GET /health` still looks fine. `/health` reports
configuration readiness (Postgres/LLM configured), **not** whether the index
file exists, so a healthy health check does not mean a usable index. Because
the tool layer converts the load error into a failed tool result (see Phoenix
signals below), a missing index can present as a quiet quality problem rather
than a loud outage.

First, confirm what the container actually sees:

```bash
docker compose exec backend ls -la /app/data/faiss_index/
```

An empty directory, a missing `content.index`, or a `content.index` far smaller
than the figure above is the diagnosis.

Recover by building into the bind mount. Either side of the mount works because
it is the same directory:

```bash
# Option A — build inside the container (uses the container's .env and network)
docker compose exec backend python -m app.ingestion.embed_ingest
docker compose exec backend python -m app.ingestion.build_faiss_index

# Option B — build on the host, into the same mounted directory
cd backend
python -m app.ingestion.embed_ingest
python -m app.ingestion.build_faiss_index
```

Then make the running process pick it up (next section). If the index was
missing because the bind mount itself is wrong, no rebuild will help — check
that `docker-compose.yml` still carries `./backend/data:/app/data` and that the
host directory exists, before building anything.

## Restart and index-cache behaviour

This is the step most often missed. `app/retrieval/vector_search.py` holds the
index in **module-level process state**:

```python
_index, _id_map, _ids_by_table = ...   # populated once by _load()
_partitions = {}                        # cached per-platform sub-indexes
```

`_load()` is lazy — it reads the files on the **first** search and then returns
immediately on every later call. It never re-stats the files. So:

> **A rebuilt index on disk has no effect on a running backend until the
> in-process cache is dropped.** New files, old answers.

Two ways to drop it.

### 1. Reload endpoint (no downtime)

```bash
docker compose exec backend \
  python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://localhost:8300/admin/reload-index', method='POST'), timeout=120).read().decode())"
```

`POST /admin/reload-index` clears `_index`, `_id_map`, `_ids_by_table` **and**
the `_partitions` sub-index cache, then reloads from disk, and returns:

```json
{"success": true, "vector_counts": {"twitter_posts": 63967, "...": 0}, "total_vectors": 204086, "error": null}
```

Compare `total_vectors` against the `Indexed N` line from the build. If they
disagree, the process reloaded something other than what you just built.

On failure it returns `{"success": false, ..., "error": "Index reload failed"}`
with no stack trace — check the container logs for the detail.

The endpoint lives on the social app (`app/api.py`), and port 8300 in
production is the `unified_api` dispatcher rather than that app directly. It
still resolves: `_pick_child()` routes any path it does not recognise to the
social app as its deterministic default, and `/admin/reload-index` matches no
other child's prefix.

Two properties of this endpoint to keep in mind:

- It is **internal-only by routing, not by authentication.** The deployed nginx
  and proxy configs deliberately do not route `/admin` through the public
  gateway, and the endpoint itself has no auth dependency (`CLAUDE.md` quirk 8).
  Reach it from inside the container or the host network, as above — never
  expose it publicly.
- It is state-mutating for the process. Two concurrent reloads are pointless;
  run one and wait.

### 2. Restart the container

```bash
docker compose restart backend
```

Process state is discarded, so the next search lazily loads whatever is on disk
at that moment. Slower than the endpoint (a fresh `_load()` of an ~800 MiB
index is not instant, and it happens on the first user's query rather than at
startup) but it needs no endpoint access.

Note the same lazy load also means a backend that starts with **no** index on
disk starts up perfectly happily and only fails when the first social query
arrives.

## Verification

### Backend log

On the first load after a reload or restart, `vector_search._load()` logs at
INFO:

```bash
docker compose logs --tail=200 backend | grep -i "FAISS loaded"
```

```
FAISS loaded: 204086 vectors across 10 tables (facebook_posts=258, instagram_posts=3810, ...)
```

That line is the authoritative confirmation that **this process** is serving
**this** index. A successful reload additionally logs:

```
FAISS index reloaded: 204086 vectors across 10 tables
```

### End-to-end query

```bash
curl -s -X POST http://localhost:8300/api/query \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"query": "recent posts about the border talks"}' | head -c 400
```

Take `$TOKEN` from your own `POST /api/auth/login` response; do not paste a
token into this document or into a ticket.

### Phoenix signals

Phoenix runs as a compose service and is where a retrieval failure is easiest
to see:

| Setting | Value |
|---|---|
| UI / OTLP HTTP | container `6006`, published on host **`6018`** |
| OTLP gRPC | `4317` |
| Backend export endpoint | `http://phoenix:6006/v1/traces` |
| Project | `fortress-media-rag` |
| Service name | `fortress-media-backend` |

Open `http://<host>:6018/`, select the `fortress-media-rag` project, and look at
the most recent traces.

- Every social request opens one root **`answer_query`** span (span kind
  `CHAIN`) carrying `input.value`, `output.value` and
  `yukta.pipeline.success`.
- **Healthy index:** `yukta.pipeline.success = true`, with the Scout tool spans
  nested underneath returning evidence.
- **Missing or truncated index:** look at the **retrieval tool spans**, not the
  root span. The FAISS load error is raised inside `_load()`, but Yukta's
  `Agent.execute_tool()` catches any exception a tool raises and returns
  `{"success": false, "error": ..., "tool": ...}` instead of propagating it. So
  the failure shows up as failing search-tool results and an answer built on no
  evidence — the root `answer_query` span may still report
  `yukta.pipeline.success = true`. **Do not treat a green root span as proof
  the index loaded.** The backend log line below is the signal that is not
  ambiguous; `docker compose logs backend | grep -i "Tool execution failed"`
  corroborates it from the Yukta side.
- **Stale index:** nothing in Phoenix will tell you. A stale index traces as a
  perfectly successful run that simply never cites the newest content — which
  is exactly why the `FAISS loaded: N vectors` count is the check that matters
  after a rebuild.

If no traces appear at all, that is a tracing problem, not an index problem:
check that the `phoenix` service is up and that `PHOENIX_ENABLED` / `RAG_TRACE`
are still `"true"` in the backend service environment.

## Workflow after new social data is ingested

The standing sequence whenever the collection pipeline lands new rows in
`shaktidb_social`. Step 2 overwrites the live index in place, so run it in a
window where nothing restarts the backend and nothing else calls the reload
endpoint — see "the rebuild is in place" above, including the rollback copy:

```bash
# 1. Embed the new rows (WRITES the embedding column; idempotent)
docker compose exec backend python -m app.ingestion.embed_ingest

# 2. Rebuild both artifacts (SELECT-only against the DB; WRITES the two files)
docker compose exec backend python -m app.ingestion.build_faiss_index

# 3. Point the running process at the new index (no downtime)
docker compose exec backend \
  python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://localhost:8300/admin/reload-index', method='POST'), timeout=120).read().decode())"

# 4. Confirm the process is serving it
docker compose logs --tail=50 backend | grep -i "FAISS"
```

Checklist for step 4: the `total_vectors` from step 3, the `Indexed N` line from
step 2 and the `FAISS loaded: N` line all agree, and `N` has grown by roughly
the number of newly ingested rows.

There is no incremental update path. `build_faiss_index` always rebuilds the
whole index from every non-null `embedding` column, so the cost of step 2 grows
with the corpus, not with the size of the increment. Skipping step 1 produces a
complete-looking index that is missing precisely the new content; skipping step
3 leaves the old index serving from memory with no error anywhere.

## What this runbook does not authorize

- No code, `Dockerfile`, `docker-compose.yml`, or `.env` change.
- No schema change, migration, or write to any database beyond what
  `embed_ingest` does by design.
- No commit, push, tag, or deployment.
- No credential in any command, log, report, or ticket produced from this
  document.
