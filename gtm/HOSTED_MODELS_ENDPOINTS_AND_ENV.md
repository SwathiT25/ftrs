# Hosted models: endpoints, env files and supported files (EVG and GTM)

Version 2026-12-10. This document is shipped inside both packages:

* **EVG** package: `evg_hosted_models_package.zip` (event grouping / EVG worker)
* **GTM** package: `GDELT_Topic_Metrics_Pipeline_hosted_models.zip` (GDELT topic metrics)

It contains **no secret values**. Tokens are named, and the file that holds each one is given. The values are in `env/evg.env` (EVG) and `.env` (GTM).

---

## 1. Architecture in one picture

```
 EVG client server                      GTM client server
 (run_evg.sh -> tick.py)                (scripts/*.py, gtm supervisor)
      |   |    |                            |        |        |
      |   |    +-- Gemma (LLM) -------------+ (not used by GTM)
      |   |                                 |        |
      |   +-- PostgreSQL landing_news       |        +-- PostgreSQL shaktidb_news (schema tmc)
      |        192.168.200.15:15432         |        +-- OpenSearch full-articles (stored bge-m3 vectors)
      |                                     |
      +------------- MODEL SERVER  http://10.10.180.68:8400  (chai-tower-02, GPU) -------------+
                     every trained model of both pipelines (section 3)
```

No client server needs a GPU, torch, transformers, sentence-transformers, gliner, safetensors or any model weights.

## 2. Everything a client server must be able to reach

| # | Target | Address | Used by | Purpose | Auth | Status on 2026-12-10 |
|---|---|---|---|---|---|---|
| 1 | **Model server** (all trained models) | `http://10.10.180.68:8400` | EVG + GTM | segmenter, BGE-M3, T2 classifier, frames, M2, reranker, A0r heads | header `X-API-Key` = `MODEL_SERVER_KEY` / `TMC_MODEL_SERVER_KEY` | all 12 calls answered HTTP 200 (section 3.3) |
| 2 | **Gemma #1** (LLM, OpenAI-style `/v1`) | `http://10.10.180.241:30004/v1` | EVG | review band, hybrid frames, translation, story names | key in `GEMMA_API_KEYS` | reachable, health OK |
| 3 | **Gemma #2** | `http://192.168.200.29:11650/v1` | EVG | second Gemma endpoint (load sharing) | same list `GEMMA_API_KEYS` | **NOT reachable** (the worker uses #1 alone) |
| 4 | **Landing DB gateway** (Chaisvr) | `192.168.200.15:15432` (PostgreSQL) | EVG | reads `landing_news.raw.*`, writes schema `evg_implementation_testing` | user `NEWS_PG_USER` + `NEWS_PG_PASSWORD` | TCP reachable; login not tested here |
| 5 | **PostgreSQL for GTM** | your `TMC_PG_DSN` (database `shaktidb_news`, schema `tmc`) | GTM | reads `raw.gdelt_*`, `raw.scraped_articles`; writes only schema `tmc` | DSN | not provided in the package |
| 6 | **OpenSearch** `full-articles` | your `TMC_OS_URL` | GTM | stored bge-m3 vectors (primary embedding source) and article text | `TMC_OS_USER` / `TMC_OS_PASSWORD` | not provided. The OpenSearch on chai-tower-02 listens on `127.0.0.1:19200` only (HTTPS, login required) |
| 7 | (optional) bge-m3 embedding service | `http://192.168.200.22:11450/v1/embeddings` | none of these two | used by other indexing jobs; GTM only as an optional diagnostic (`TMC_EMBED_API_URL`) | none | reachable |

Firewall: the client server's IP must be allowed on `10.10.180.68:8400` (`sudo ufw allow from <client-ip> to any port 8400`). The DB gateway also restricts client addresses and accounts.
The model server speaks **plain HTTP**: use it on the private network only.

---

## 3. Model server endpoints (`http://10.10.180.68:8400`)

### 3.1 Conventions

* Every call except `GET /health` needs the header **`X-API-Key: <key>`**. Missing or wrong key: HTTP 401.
* Bodies are JSON (`Content-Type: application/json`). Vectors travel as **base64** of a C-contiguous numpy array; the response carries `shape` and `dtype`.
* At most **512 items per request** (`MODEL_SERVER_MAX_ITEMS`); more gives HTTP 413. The provided clients split large calls themselves.
* HTTP 422: invalid body. HTTP 500: server error, body `{"detail":"<ExceptionType>: <message>"}`.
* One GPU lock serialises all GPU work (the GPU is shared with other jobs): requests queue, the queue depth is in `/health`.
* The clients retry connection errors, HTTP 429 and 5xx with back-off (1, 2, 4, 8, 15, 15 ... s) for up to **300 s** per request (a server restart takes about 25 s) and fail fast on other 4xx.
* Every endpoint is a pure function of its input, so a retried request is safe.

### 3.2 Endpoint reference

| Endpoint | Method | Model | Used by | Request body | Response |
|---|---|---|---|---|---|
| `/health` | GET | none | both | (none, no key) | `{"status":"ok","loaded":[models],"queue":n,"gpu_free_gb":..,"gpu_total_gb":..,"uptime_s":..,"stats":{..},"errors":n}` |
| `/v1/segment` | POST | ModernBERT-large unit tagger (T1) | EVG | `{"articles":[{"units":[{"text","is_separator","boilerplate_hint","duplicate_hint","headline_list_hint"}]}]}` | `{"results":[{"items":[..],"article_confidence","low_confidence","p_news","p_link"}]}` |
| `/v1/prepare_units` | POST | deterministic splitter (not a neural model) | EVG (optional) | `{"texts":[".."]}` | `{"results":[{"text","units":[..]}]}` |
| `/v1/embed` | POST | **BAAI/bge-m3** (CLS pooling, L2-normalised, fp16) | EVG + GTM | `{"texts":[".."],"max_len":1024,"token_budget":24000}` (EVG uses 192 / 1536; GTM uses **8192**) | `{"shape":[n,1024],"dtype":"float16","data":"<base64>"}` |
| `/v1/classify` | POST | **T2 classifier** (domain/topic/category heads, evidence gate, D00 zone) + BGE-M3 | EVG | `{"items":[{"headline","text","embed_text","units":["unit text",..]}]}` | `{"rows":[{primary_domain, primary_prob, topic_id, topic_conf, category_id, category_conf, subtopic_id, gate_score, zone, veto, secondary}],"shape","dtype","data"}` (`data` = the item embeddings, base64 fp16) |
| `/v1/frames` | POST | GLiNER-large + DeBERTa linker (T3) | EVG | `{"items":[{"text","headline","summary","pub_date"}],"batch_size":8}` | `{"frames":[{..}]}` |
| `/v1/dynamic-entities` | POST | GLiNER-large "M2" (98 entity types) | EVG | `{"texts":[".."],"domains":[["D03"],..],"batch":8}` (same length) | `{"results":[[{"type","text","start","end","score","domain"}]]}` |
| `/v1/rerank` | POST | bge-reranker-v2-m3 | EVG | `{"pairs":[["text a","text b"]],"max_len":256,"batch":8}` | `{"scores":[0.0-1.0,..]}` |
| `/v1/a0/info` | GET | GTM A0r metadata | GTM | (none) | `{"model_version","taxonomy_version","head_checksums":{file:sha256},"encoder":{"model_id","revision","weights":{"file","sha256"}},"max_seq_length":8192,"dim":1024,"tiers":{..}}` |
| `/v1/a0/probabilities` | POST | **A0r: 5 frozen linear heads** (seeds 42-46) | GTM | `{"shape":[n,1024],"dtype":"float32","data":"<base64>"}` (float16-rounded bge-m3 vectors) | `{"tiers":{"domain"\|"topic"\|"category"\|"subtopic":{"shape","dtype":"float32","data":"<base64>"}}}` |
| `/v1/a0/classify` | POST | A0r end to end (BGE-M3 at 8192 tokens + heads + decode) | GTM (convenience) | `{"texts":["title\ncontent",..]}` | `{"rows":[{category_id, topic_id, domain_id, subtopic_id, category_confidence, category_margin, top3, head_*}]}` |

Model files and where they live on the model server: `store/seg_model`, `store/ext_gliner/final`, `store/ext_link`, `store/ext_thresholds.json`, `store/t2_final_nets.pt`, `store/t2_cat_net.pt`,
`../Multi_model_Training/runs/t2_m2_s1/best`, Hugging Face cache (`BAAI/bge-m3` revision `5617a9f6...`, `BAAI/bge-reranker-v2-m3`, DeBERTa, ModernBERT), `serving/gtm_assets/` (A0r heads, checked against the GTM project's own `CHECKSUMS.sha256` at load).

### 3.3 Verified live on 2026-12-10 (real calls, real key)

| Call | HTTP | | Call | HTTP |
|---|---|---|---|---|
| `GET /health` (no key) | 200 | | `POST /v1/dynamic-entities` | 200 |
| `POST /v1/rerank` (no key) | **401** (expected) | | `POST /v1/rerank` | 200 |
| `POST /v1/segment` | 200 | | `GET /v1/a0/info` | 200 |
| `POST /v1/prepare_units` | 200 | | `POST /v1/a0/probabilities` | 200 |
| `POST /v1/embed` | 200 | | `POST /v1/a0/classify` | 200 |
| `POST /v1/classify` | 200 | | `POST /v1/frames` | 200 |

### 3.4 Smoke test (any server; set `KEY` from your env file, never paste it into chat or tickets)

```bash
U=http://10.10.180.68:8400; KEY=...        # KEY = MODEL_SERVER_KEY (EVG: env/evg.env, GTM: TMC_MODEL_SERVER_KEY in .env)
H=(-H "X-API-Key: $KEY" -H "Content-Type: application/json")
curl -s $U/health
curl -s "${H[@]}" $U/v1/rerank -d '{"pairs":[["Floods hit Assam","Heavy rain flooded Assam villages"]]}'
curl -s "${H[@]}" $U/v1/embed  -d '{"texts":["Floods in Assam"],"max_len":8192}' | head -c 200; echo
curl -s "${H[@]}" $U/v1/dynamic-entities -d '{"texts":["12 people were killed and 40 injured."],"domains":[["D03"]]}'
curl -s "${H[@]}" $U/v1/a0/classify -d '{"texts":["Floods\nHeavy monsoon rain flooded villages across Assam."]}'
curl -s "${H[@]}" $U/v1/a0/info | head -c 300; echo
```

---

## 4. Gemma (EVG only; not on the model server)

| Setting | Value / meaning |
|---|---|
| `GEMMA_ENDPOINTS` | comma list: `http://10.10.180.241:30004/v1,http://192.168.200.29:11650/v1` (OpenAI-compatible; health = `GET <endpoint>/models`) |
| `GEMMA_API_KEYS` | comma list, one key per endpoint (**secret**, in `env/evg.env`) |
| `GEMMA_MODEL` | `gemma-4-26b-a4b-it` |
| `GEMMA_PER_ENDPOINT_CONCURRENCY` | 14 (the tick caps its own use with `--gemma-conc 8`) |
| `GEMMA_TIMEOUT_S` (optional) | 120 |
| Used for | review band (uncertain D00 items), hybrid frames, translation, story names |

Code: `Topic_Modelling_Event_Grouping/teacher/_gemma.py` + `vendor/pipe/{config,gemma_client,prompts,schemas,validators,preprocess,demonyms}.py` (all shipped; paths come from `NEWS_PIPE_DIR` and `TAXONOMY_JSON`).
**Known behaviour:** the review band runs only when `store/resmon_status.json` exists with `"gemma_up": true`. That file is written by a coordinator process that is not part of this package, so without it
the worker logs `review band skipped (no resmon status)` and leaves those items `review_unresolved`. This is also what the production worker does today.

---

## 5. Env files

### 5.1 EVG: `env/evg.env` (loaded by `run_evg.sh`)

| Key | Meaning | Secret | Value in the zip |
|---|---|---|---|
| `NEWS_PG_HOST` | landing DB gateway host | no | `192.168.200.15` |
| `NEWS_PG_PORT` | gateway port | no | `15432` |
| `NEWS_PG_DBNAME` | database | no | `landing_news` |
| `NEWS_PG_USER` | DB role (reads `raw.*`, owns schema `evg_implementation_testing`) | no | `proc_evg` |
| `NEWS_PG_PASSWORD` | DB password | **yes** | set |
| `GEMMA_ENDPOINTS` | Gemma URLs (section 4) | no | 2 endpoints |
| `GEMMA_API_KEYS` | Gemma keys | **yes** | set |
| `GEMMA_MODEL` | model name | no | `gemma-4-26b-a4b-it` |
| `GEMMA_PER_ENDPOINT_CONCURRENCY` | parallel calls per Gemma endpoint | no | `14` |
| `EVG_PARALLEL_FE` | parallel frame-extraction workers (0 = off) | no | `0` |
| `EVG_PARALLEL_MIN_RAM_GB` | minimum free RAM for parallel mode | no | `7` |
| `MODEL_BACKEND` | `remote` = every model on the model server (`local` is not supported in this package) | no | `remote` |
| `MODEL_SERVER_URL` | model server base URL | no | `http://10.10.180.68:8400` |
| `MODEL_SERVER_KEY` | `X-API-Key` for the model server | **yes** | set |

Set by `run_evg.sh` (you do not edit these): `MODEL_BACKEND=remote`, `T2_DEVICE=cpu`, `EVG_SKIP_DISK_GUARD=1`, `EVG_TME_DIR`, `NM_DIR`, `MMT_DIR` (point to unused folders so nothing resolves to old absolute paths),
`NEWS_PIPE_DIR=<pkg>/Topic_Modelling_Event_Grouping/vendor/pipe`, `TAXONOMY_JSON=<pkg>/.../data/taxonomy_v41.json`, `LEGACY_NPZ=<pkg>/.../data/legacy_meta.npz`.

Optional tuning (add to `env/evg.env`): `MODEL_SERVER_TIMEOUT` (600 s per request), `MODEL_SERVER_RETRY_WINDOW` (300 s), `MODEL_SERVER_PARALLEL` (2 concurrent requests per call),
`TEACHER_CONC` (4), `EVG_REVIEW_MIN_VOTES` (2), `GEMMA_TIMEOUT_S` (120).

### 5.2 GTM: `.env` (project root; process environment wins over the file)

| Key | Meaning | Secret | Value in the zip |
|---|---|---|---|
| `TMC_MODEL_BACKEND` | `remote` = encoder + heads on the model server; `local` restores in-process models (needs weights + torch) | no | `remote` |
| `TMC_MODEL_SERVER_URL` | model server base URL | no | `http://10.10.180.68:8400` |
| `TMC_MODEL_SERVER_KEY` | `X-API-Key` | **yes** | set |
| `TMC_MODEL_TIMEOUT_S` | per-request timeout (optional) | no | 600 |
| `TMC_MODEL_RETRY_WINDOW_S` | retry window per request (optional) | no | 300 |
| `TMC_PG_DSN` | `postgresql://USER:PASSWORD@HOST:PORT/shaktidb_news` | **yes** | **placeholder: fill in** |
| `TMC_SCHEMA` | schema the pipeline writes (only this schema) | no | `tmc` |
| `TMC_OS_URL` | OpenSearch URL | no | **placeholder: fill in** |
| `TMC_OS_INDEX` | index | no | `full-articles` |
| `TMC_OS_USER` / `TMC_OS_PASSWORD` | OpenSearch login | **yes** | **fill in** |
| `TMC_OS_VERIFY_TLS` | verify OpenSearch certificate | no | `false` |
| `TMC_OS_TIMEOUT_S` | OpenSearch timeout | no | `120` |
| `TMC_EMBED_API_URL` / `TMC_EMBED_API_MODEL` | optional OpenAI-style bge-m3 service (diagnostic only) | no | empty / `bge-m3` |
| `TMC_STATEMENT_TIMEOUT_MS` | PostgreSQL statement timeout (0 = none) | no | `0` |
| `TMC_LOG_LEVEL` | log level | no | `INFO` |
| `GTM_PRODUCTION` | `0` refuses writes to production tables; set `1` only after cutover | no | `0` |

Optional `GTM_*` settings (lookback hours, retention, alert command, `GTM_DISABLE_JOBS`) are documented in `.env.example`.

---

## 6. Supported files

### 6.1 EVG package (`evg_hosted_models_package/`)

| Path | Purpose |
|---|---|
| `README.md` | set-up and run |
| `HOSTED_MODELS_ENDPOINTS_AND_ENV.md` | this document |
| `run_evg.sh` | loads `env/evg.env`, exports the path variables (5.1), starts `evg_worker/tick.py` (live tick by default) |
| `requirements.txt` | CPU-only Python packages: numpy, pandas, pyarrow, scipy, scikit-learn, requests, httpx, pydantic, psycopg2-binary, faiss-cpu, lightgbm, leidenalg, python-igraph, ruptures, dateparser, rapidfuzz, datasketch, joblib, tqdm |
| `env/evg.env` | settings and tokens (section 5.1), **secret, chmod 600** |
| `evg_worker/` | EVG tick, stages, DB code (`tick.py`, `stages.py`, `store_pg.py`, `translate.py`, `group_runner.py`, ...); `state/` is created empty |
| `Topic_Modelling_Event_Grouping/` | pipeline code: `cls/ norm/ group/ story/ severity/ dynamics/ seg/ serving/` (`serving/client.py` = the model-server client), `run_daily.py`, `config.py` |
| `Topic_Modelling_Event_Grouping/teacher/` | Gemma helper scripts (`_gemma.py`, `review_band.py`, `g1_d00.py`, ...) |
| `Topic_Modelling_Event_Grouping/vendor/pipe/` | news_split_pipeline modules the Gemma code needs (`config, gemma_client, prompts, schemas, validators, preprocess, demonyms`, `guideline.md`, `entity_types.json`) |
| `Topic_Modelling_Event_Grouping/data/` | `taxonomy_v41.json`, `legacy_meta.npz` (label names only) |
| `Topic_Modelling_Event_Grouping/store/` | small data files: `acled.parquet`, `acled_places.parquet`, `gaz_armed_actors.json`, `group_tau.json`, `group_g2_spotcheck.parquet`, `severity_baseline.json`, `severity_weights_bt.json`, `teacher_g3_intensity.json` (about 206 MB) |
| `Topic_Modelling_Event_Grouping/external/geonames/` | `cities15000.txt`, `countryInfo.txt`, `admin1CodesASCII.txt`, `geo_admin1_prior.parquet` |
| `reference/s2.py` | S2 grid helper |

Not shipped (and not needed): any model weights, the T2 nets, `store/ext_gliner`, `store/ext_link`, `store/seg_model`.

### 6.2 GTM package (`GDELT_Topic_Metrics_Pipeline/`)

| Path | Purpose |
|---|---|
| `.env` | settings and tokens (section 5.2), **secret** |
| `.env.example` | template with every setting and comments |
| `README_HOSTED_MODELS.md` | short guide; `HOSTED_MODELS_ENDPOINTS_AND_ENV.md` = this document |
| `requirements-hosted.txt` | install list without torch / transformers / sentence-transformers / safetensors |
| `tmc/remote.py` | **new**: model-server client (`embed`, `a0_probabilities`, `info`) |
| `tmc/classify/embed.py`, `a0_model.py`, `input_identity.py`, `tmc/assets.py`, `tmc/resolve.py`, `gtm/doctor.py`, `scripts/classify_*.py` | patched to call the model server when `TMC_MODEL_BACKEND=remote` |
| `assets/taxonomy_v41.json`, `category_prior.json`, `FROZEN_CONFIG.json`, `CHECKSUMS.sha256` | taxonomy and manifest the client still needs (the manifest is compared with the digests the server reports) |
| `scripts/`, `gtm/`, `tmc/`, `config/` | the pipeline itself (acquire, classify, map, metrics, supervisor) |
| `data/`, `source_reff/` | GDELT sample files and master list shipped with the original package |
| `tests/`, `analysis/`, `metrics_report/`, `*.md` | tests, analysis, reports, runbooks (tests that load the encoder or heads need `TMC_MODEL_BACKEND=local`) |

Removed from the original package: `assets/hf_cache` (bge-m3, 2.2 GB) and `assets/heads` (the five A0r head files).

---

## 7. Run

**EVG**
```bash
python3.12 -m venv venv && . venv/bin/activate && pip install -r requirements.txt
chmod 600 env/evg.env
curl http://10.10.180.68:8400/health
PYTHON=$PWD/venv/bin/python ./run_evg.sh --from 2026-12-10T09:00 --to 2026-12-10T09:30 --cap 25 --no-gemma   # one slice (writes schema evg_implementation_testing)
PYTHON=$PWD/venv/bin/python ./run_evg.sh                                                                     # live tick
```
Only ONE EVG tick may write the database: stop the `evg-live` worker on chai-tower-02 first.

**GTM**
```bash
python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements-hosted.txt
# edit .env: TMC_PG_DSN, TMC_OS_URL, TMC_OS_USER, TMC_OS_PASSWORD
python scripts/classify_text.py --selftest          # 3 demo articles through the hosted models
python scripts/classify_text.py --title "Headline" --content "Article body ..."
```

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `HTTP 401 bad or missing X-API-Key` | wrong key. Copy it again from `env/evg.env` / `.env` |
| connection refused / timeout on `:8400` | firewall does not allow this server's IP, or the model server restarts (about 25 s; the client retries for 300 s) |
| `HTTP 413 too many items` | more than 512 items in one request; use the provided clients, which chunk |
| `HTTP 500 ... CUDA out of memory` | the shared GPU is full; retry later (the client already retries 5xx) |
| EVG: `source clock not readable ... port 15432 failed` | DB gateway unreachable from this server or the address is not in `DBGATE_ALLOW` |
| EVG: `review band skipped (no resmon status)` | expected without the coordinator's `store/resmon_status.json` (section 4) |
| EVG: `no live Gemma endpoint` | both Gemma endpoints down; Gemma steps are skipped for that slice |
| GTM: `the model server serves a different head file` | the head files on the server changed; the client refuses to run (integrity check) |
| GTM: `TMC_MODEL_SERVER_URL is not set` | `.env` is missing or not in the project root |

## 9. Security

* The packages contain secrets (`env/evg.env`: DB password, Gemma keys, model-server key; `.env`: model-server key). Do not commit, email or paste them.
* The model server is HTTP on a private network; the key is sent in clear text. Restrict port 8400 to the client servers' IPs.
* Rotate `MODEL_SERVER_KEY` by editing `serving/server.env` on chai-tower-02, restarting `model-server.service`, and updating every client env file.
