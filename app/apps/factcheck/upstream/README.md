# fnpEngine: the Evidence Desk backend of the Fake News & Propaganda module

The API that the Fortress frontend calls as `/api/factcheck/*`: it finds fact-checks and trusted-news coverage for a claim (keyword search +
bge-m3 meaning search + a re-ranker), judges the close ones with Gemma, splits chatbot answers into claims for the "Apply fact-check" card,
and stores reviewers' labels. There is no frontend here.

| Folder | What it is |
|---|---|
| `backend/` | The engine API (Node 22, port 8767). SQLite catalog of the source databases, matching, claim splitting, chat-check, review labels. |
| `semantic/` | The vector-search service (Python, port 8768): vector store and nearest-neighbour search. It runs no model; it calls the ones below. |
| `models-service/` | The re-ranker (`bge-reranker-v2-m3`, runs on T2, port 8772) and the propaganda span encoder (`prop_span_v1`, runs on tower-05, port 8771): one small HTTP service, one compose file for each host. Only needed to rebuild or move them. |

Dockerfiles: `Dockerfile.app` (API), `Dockerfile.semantic` (vector service). `docker-compose.local.yml` starts both on a developer machine.

## What it talks to

- Shared bge-m3 for embeddings (`EDUI_EMBED_URL`, `http://192.168.200.22:11450/v1`) and shared Gemma (`EDUI_BRIEF_URL`, `http://10.10.180.241:30004/v1`).
- Re-ranker on T2 (`EDUI_RERANK_URL`, `http://192.168.200.23:8772`) and propaganda encoder on tower-05 (`EDUI_PROP_URL`, `http://10.10.180.241:8771`).
  Both are already running; their code is in `models-service/`. If the re-ranker is unreachable, checks still work at "standard" precision;
  if the encoder is unreachable, the Review page loses its propaganda suggestions.
- The Postgres source databases (fact-checks, trusted news, social feed) through `FNP_*` variables, and the Fortress backend for sign-in
  (`EDUI_FORTRESS_URL`, every token is checked with `/api/auth/me`).

## Configuration: one file, `backend.env`

Everything the engine needs (sign-in, shared model addresses, database access, optional Gemma key) goes in a single file:

```bash
cp backend.env.example backend.env     # then fill in the database lines; backend.env is git-ignored and never goes into an image
```

`backend/` reads `backend.env` from the repository root (or the file named by `EDUI_ENV_FILE`), and `docker-compose.local.yml` hands the same
file to both containers. A real environment variable always wins over the file. Older installs that keep settings, database credentials and
the Gemma key in three separate files keep working: those files are still read as fallbacks.

## First start: the vector store is empty

The SQLite catalogs fill from Postgres within minutes, but every fact-check (about 93,000) and every news article (about 350,000) has to be
embedded once by the shared bge-m3, which takes hours. It runs by itself in the background, 64 documents at a time; until a document has a
vector it is found by keywords only. Starting from a copy of a running instance's `data/` folder (`evidence.sqlite`, `vec/`) skips the wait.

## Rules that matter

- **One writer of labels.** Reviewers' labels are written to `human_labels` in the fact-check database, keyed by the local label id. Two
  instances with separate data folders would collide. A test or throwaway instance must set `EDUI_SYNC=0` and `EDUI_LABELS_PG=0`.
  When moving from another instance, copy its `data/` folder first so label ids continue.
- **No front end here.** The pages are in the Fortress frontend (`src/pages/FakeNewsPropaganda`) and call this API as `/api/factcheck/*`.
- **Embeddings are cut to 128 tokens.** The stored vectors were made by a local bge-m3 that cuts at 128 tokens; the shared one is called with
  `truncate_prompt_tokens=128` so new vectors stay compatible (checked: cosine 0.9999 against the local model). Do not remove that.
- **Text is repaired on the way in.** News stored with broken accents (UTF-8 read as Latin-1) is repaired when it is read; unrepairable
  pages are treated as junk. The cause is in the scraper that fills `raw.scraped_articles_trusted` and is not fixed.

## Settings

Everything is a variable in `backend.env` (or a real environment variable). The ones you will touch:

| Variable | Service | Meaning |
|---|---|---|
| `EDUI_AUTH=fortress`, `EDUI_FORTRESS_URL` | evidence-desk | Sign in with Fortress accounts; every request is checked with `/api/auth/me`. |
| `EDUI_AUTH_MODULE=propaganda-detection` | evidence-desk | Make the service itself refuse accounts without the module. |
| `EDUI_SEMANTIC_URL` | evidence-desk | The vector service. |
| `EDUI_BRIEF_URL`, `EDUI_BRIEF_MODEL` | evidence-desk | Shared Gemma. |
| `FNP_FCDB_*`, `FNP_RT_*` | evidence-desk | Database access (host, port, name, user, password of the fact-check and news databases). |
| `EDUI_SYNC=0`, `EDUI_LABELS_PG=0` | evidence-desk | Read nothing from Postgres / write no labels (test instances). |
| `EDUI_EMBED_URL` | semantic | Shared bge-m3, OpenAI-style `/v1` base. |
| `EDUI_RERANK_URL`, `EDUI_PROP_URL` | semantic | The re-ranker on T2 (`:8772`) / the propaganda encoder on tower-05 (`:8771`). Both are already running; their code is in `models-service/`. |
| `EDUI_REMOTE_FALLBACK` | semantic | `0` here (no local model). With `1` and a local model, a failing remote falls back to it. |
| `EDUI_RERANK_PRE_URL` (+ `_KEEP`, `EDUI_RERANK_KEEP_FIRST`) | semantic | Optional first pass: a fast shared re-ranker keeps its best 16 plus the first 8 candidates before the real re-ranker runs. Off by default. Judged by hand on 40 claims it kept 51 of 52 true matches and cut the candidates sent by about 60%, but the shared model cannot read across scripts (it found 52% of cross-script matches against 84%), which is why the first 8 are always kept. |

`GET http://evidence-desk-semantic:8768/status` shows the vector counts and, under `remote`, how many calls each remote has had and how
many failed.

## Tests

```bash
docker build -f Dockerfile.app -t fnp-engine .
docker run --rm -w /app/backend -e EDUI_SEMANTIC_URL=http://127.0.0.1:9 -e EDUI_SYNC=0 -e EDUI_DATA_DIR=/tmp/ed fnp-engine sh -c 'node --test test/*.test.js'
```

76 tests, all passing on Node 22. (Node 22 no longer accepts a directory for `--test`, so the files are listed with a glob.)

