# Running the pipeline on hosted models: what changed and what to adopt

Date: 2026-12-08. Project: `/home/sherya/Sharan/Topic_Modelling_Event_Grouping/`.
Companion document with install and operation steps: `serving/README.md`. This file explains **how the pipeline itself changes** when the models are hosted instead of loaded locally, which code was touched, and what a second server has to adopt.

---

## 1. Summary

| | Before (local models) | Now (hosted models) |
|---|---|---|
| Where the 5 neural steps run | In-process, on the machine that runs `run_daily.py` (needs GPU, weights, `transformers`, `gliner`) | On the model server `http://10.10.180.68:8400` (GPU) |
| What the pipeline machine needs | GPU, about 10 GB of weights, full ML stack | Python + CPU libraries, the small data files, network access to the model server |
| How it is selected | always local | `MODEL_BACKEND` env var, default `remote`. Set `MODEL_BACKEND=local` for the old in-process behaviour |
| Stages that call a model | `seg`, `cls`, `ext`, `group` | the same four, through HTTP |
| Stages that never called a model | `story`, `sev`, `dyn` | unchanged (run on the pipeline machine) |

The stage code (`run_daily.py`) is the same for both modes. Only the lowest layer, the function that actually runs a model, is swapped.

---

## 2. Which model call went where

| Stage | Call in the pipeline | Local (before) | Hosted (now) | Endpoint |
|---|---|---|---|---|
| `seg` | unit splitting (`prepare_units`) | `config.PIPE/preprocess.py` | still local; `preprocess.py` is vendored into the client bundle | (`/v1/prepare_units` exists but is not needed) |
| `seg` | unit tagger | `seg.predict.Segmenter` (ModernBERT-large) | `serving.client.RemoteSegmenter` | `/v1/segment` |
| `cls` | item and unit embeddings | `cls.embed.embed` (BGE-M3) | `serving.client.embed` | `/v1/embed` |
| `cls` | domain/topic/category heads, D00 gate, veto | `cls.predict.T2` on CPU/GPU | **unchanged, runs on the pipeline machine** (CPU is enough) | none |
| `ext` | frame extraction + actor-location linker | `ext.predict.FrameExtractor` | `serving.client.RemoteFrameExtractor` | `/v1/frames` |
| `ext` | date, geocode, actor normalisation | `norm.*` | unchanged (local data files) | none |
| `ext` | dynamic entities (M2) | `norm.dynamic.extract` | `serving.client.dynamic_entities` | `/v1/dynamic-entities` |
| `group` | headline+summary embeddings | `group.emb.embed_hs` | `serving.client.embed` (`max_len=192`) | `/v1/embed` |
| `group` | reranker feature | `group.rerank.rerank_pairs` | `serving.client.rerank` (on-disk score cache stays on the pipeline machine) | `/v1/rerank` |
| `group` clustering, `story`, `sev`, `dyn` | algorithms | local | unchanged | none |

Models not served: the DeBERTa role verifier (not part of the production setting: `store/ext_role` does not exist), GLiNER v2/v2b, the fine-tuned reranker `store/grp_pair_ce_v2*`. Gemma (review band, story names) is a separate service at `10.10.180.241:30004` and is not called by the daily runner.

---

## 3. Code changes

Originals of the files below are in `/home/sherya/Sharan/_backup_pre_serving/` (the project is not a git repository). Two exceptions: `dynamics/run_stream.py` was copied after its first edit, and `run_stream_assemble.py` was not copied (its original logic is now verbatim in `assemble_items.py`).

### 3.1 Hooks that switch to the hosted models (behaviour unchanged when `MODEL_BACKEND=local`)
| File | Change |
|---|---|
| `cls/embed.py` | `embed()` returns `serving.client.embed(...)` in remote mode; `transformers` is imported lazily |
| `group/emb.py` | `embed_hs()` fetches missing embeddings from the server in remote mode; cache logic kept |
| `group/rerank.py` | `rerank_pairs()` scores uncached pairs on the server in remote mode; cache logic kept |
| `norm/dynamic.py` | `extract()` calls the server in remote mode; label table and thresholds are read lazily (`_cfg()`) instead of at import |
| `run_daily.py` | `REMOTE` flag; uses `RemoteSegmenter` / `RemoteFrameExtractor`; `wait_gpu()` returns immediately in remote mode (no local GPU use) |

### 3.2 New files
| File | Purpose |
|---|---|
| `serving/server.py` | FastAPI model server: 5 model endpoints + `/health`, API-key auth, per-request item cap (512), one GPU lock |
| `serving/client.py` | HTTP client and drop-in classes (`RemoteSegmenter`, `RemoteFrameExtractor`, `embed`, `rerank`, `dynamic_entities`); chunking, parallel requests, retries |
| `serving/make_client_bundle.py` | builds `dist/news_pipeline_client.tar.gz` (about 200 MB, no weights) |
| `serving/test_parity.py` | compares every endpoint with the local model |
| `serving/run_server.sh`, `serving/model-server.service`, `serving/server.env` | start script, systemd user unit, secrets (key, port) |
| `serving/requirements-client.txt`, `serving/README.md` | client dependencies, install and operation guide |
| `seg/units.py` | `prepare_units` without torch/transformers (client machines do not need them) |
| `assemble_items.py` | builds `items_enriched.parquet` (shared by `run_daily.py` and `run_stream_assemble.py`) |
| `story/run_daily.py`, `severity/run_daily.py`, `dynamics/run_daily.py` | the missing stage entry points (see 5) |

### 3.3 Other edits
| File | Change |
|---|---|
| `config.py` | paths overridable by env: `NM_DIR`, `NEWS_PIPE_DIR`, `MMT_DIR`, `TAXONOMY_JSON`, `LEGACY_NPZ`, `STORE_DIR` (defaults are the old absolute paths) |
| `seg/predict.py` | `prepare_units` now re-exported from `seg/units.py` |
| `cls/heads.py` | `DEV` falls back to CPU when CUDA is absent (`T2_DEVICE` overrides) |
| `group/run_daily.py` | added `run(out)`; stories file name derived from the file name only |
| `dynamics/run_stream.py` | run directory from `RUN_DIR`; tolerates a run with no stories |
| `run_stream_assemble.py` | now a thin wrapper around `assemble_items.assemble` |

---

## 4. Behaviour differences to be aware of

1. **Numerics.** Hosted and local results agree, but not bit for bit: BGE-M3 embeddings differ by cosine below 0.00005; one dynamic-entity score differed by 0.001 (0.557 vs 0.558) in 142 items. Group embeddings now come from the same BGE-M3 path as the item embeddings (`cls.embed`, fp16, normalised) instead of the separate `group.emb._embed`; measured cosine to the old path: at least 0.99996.
2. **Frame batching.** `stage_ext` now processes items in batches of 32 in **both** modes (as `ext/run_stream.py` always did), instead of one `fx.predict()` call per item. Server-side GLiNER batch size is 8.
3. **No GPU safety checks.** The local `resmon_status.json` flags (`gpu_full`, `ram_low`) are not consulted in remote mode, and the server does not read them either. The server forces `cuda`. GPU sharing is handled only by the server's single lock (requests queue) and by the other jobs' free memory.
4. **Resilience.** Local calls could not fail on the network. Remote calls retry connection errors, HTTP 429 and 5xx with capped back-off (1, 2, 4, 8, then 15 s) for up to `MODEL_SERVER_RETRY_WINDOW` (default 300 s). A server restart (about 30 s) is survived; an outage longer than the window stops the run with `ModelServerError`; HTTP 4xx stops immediately.
5. **Failure handling in the runner.** A stage that raises now stops the run. Before, a missing stage module was printed as `[skip]` and the run continued silently.
6. **Run time.** Network and serialisation add a little; a 400-article run took about 3 to 4 minutes end to end (classification about 15 s, frames and entities about 1.5 min, group, story, severity and dynamics together under 30 s; segmentation time was not timed separately).
7. **Concurrency.** Several clients can use one server; GPU work is serialised, so they queue.

---

## 5. Bugs in the original daily runner that had to be fixed to make a full run possible

| # | Problem | Effect before | Fix |
|---|---|---|---|
| 1 | `group.run_daily` had no `run(out)` | `group` stage crashed with `AttributeError` | added `run(out)` |
| 2 | no `story/`, `severity/`, `dynamics/` `run_daily` modules | stages printed `[skip]`, no stories, severity or metrics were produced | added the three modules; the runner no longer swallows `ModuleNotFoundError` |
| 3 | `stage_ext` output did not match `store/SCHEMA.md` (no `domains` column, date not `{text, iso_start, ...}`) and normalised differently from `ext/run_stream.py` (no country hint for geocoding, location mentions not geocoded) | downstream stages could not consume it | `stage_ext` now writes `frames.parquet`, `entities.parquet` like the stream scripts and assembles via `assemble_items.py` |
| 4 | `dynamics/run_stream.py` hard-wired to `store/run_stream`; crashed on a run without stories | no per-run metrics | `RUN_DIR`; empty entity kinds skipped |
| 5 | stories path built with `str.replace("events","stories")` over the whole path | wrong path if a directory name contains "events" | file name only |
| 6 | `cls/heads.py` defaulted to `cuda` | crash on a CPU-only machine | CPU fallback |
| 7 | `norm/dynamic.py` read M2 files at import | a machine without them could not import the module | lazy |
| 8 | first client bundle lacked `store/teacher_g3_intensity.json` (found by the smoke test) | severity silently fell back to its topic prior: intensity factor differed on every event, S off by up to 3.7 points, 9 of 95 levels | file bundled; the bundle builder aborts if a required store file is missing |
| 9 | first client had a 31 s retry window (found by the restart test) | a server restart mid-run aborted the run | time-window retries (see 4.4) |

---

## 6. What a second (pipeline) server has to adopt

### 6.1 Install
1. Copy `dist/news_pipeline_client.tar.gz` (build with `python -m serving.make_client_bundle`) and unpack it.
2. Python 3.12 venv; `pip install -r serving/requirements-client.txt`; CPU torch: `pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu`.
3. `cp client.env.example client.env`; set `MODEL_SERVER_URL=http://10.10.180.68:8400` and `MODEL_SERVER_KEY` (value in `serving/server.env` on the model server; it is not in the bundle).
4. Run: `PYTHON=$PWD/venv/bin/python ./run_client.sh --input articles.parquet --out runs/<date>`.

Input parquet columns: `article_id, title, text, published_date (ISO, may be null), source`. Stages: `--stages seg,cls,ext,group,story,sev,dyn` (default all); each writes its parquet to `--out`, so a failed stage is re-run alone with `--stages <stage>,...`.

### 6.2 Environment variables (client)
| Variable | Meaning | Default |
|---|---|---|
| `MODEL_BACKEND` | `remote` (default) = use the model server; `local` = in-process models | `remote` |
| `MODEL_SERVER_URL`, `MODEL_SERVER_KEY` | server address and API key | `http://127.0.0.1:8400`, none |
| `MODEL_SERVER_TIMEOUT` | seconds per request | 600 |
| `MODEL_SERVER_RETRY_WINDOW` | seconds to keep retrying one request | 300 |
| `MODEL_SERVER_PARALLEL` | concurrent requests per call | 2 |
| `NEWS_PIPE_DIR`, `TAXONOMY_JSON`, `LEGACY_NPZ` | vendored `preprocess.py`/`demonyms.py`, taxonomy, slim legacy labels | set by `run_client.sh` |
| `T2_DEVICE` | device for the T2 heads | `cpu` in `client.env.example` |

### 6.3 Files the client needs (all inside the bundle)
Code: `config.py, run_daily.py, assemble_items.py, cls/, norm/, group/, story/, severity/, dynamics/, seg/units.py, seg/common.py, serving/client.py`.
Data (about 235 MB unpacked): `store/t2_final_nets.pt, t2_cat_net.pt, legacy_keep.npz, gaz_armed_actors.json, acled.parquet (204 MB), acled_places.parquet, group_tau.json, group_g2_spotcheck.parquet, severity_baseline.json, severity_weights_bt.json, teacher_g3_intensity.json`; `external/geonames/` (4 small files); `data/taxonomy_v41.json`; `data/legacy_meta.npz` (label names only, instead of the 184 MB legacy file); `vendor/pipe/preprocess.py, demonyms.py`.
No model weights, no GPU, no `transformers`, no `gliner`.

If you change any of these files on the model server side (for example new T2 heads or severity weights), **rebuild and redeploy the bundle**: the heads, the severity files and the gazetteers live on the client, the neural models live on the server.

### 6.4 Network and security
* Open port 8400 only to the client server's IP (`ufw` on the model server is currently inactive).
* The API key travels in clear text over HTTP; use TLS in front of the server if the link is not a private network.
* `/health` is open (no key) and reports loaded models, queue depth and free GPU memory.

### 6.5 Switching back to local
Set `MODEL_BACKEND=local` on a machine that has the weights and the ML stack. Nothing else changes.

---

## 7. If other scripts should use the hosted models too

Scripts that still load models themselves (not part of `run_daily.py`): `ext/run_stream*.py`, `seg/run_stream.py`, `cls/themes.py` (BERTopic on BGE-M3), `teacher/*`, `eval/*`, the training code. They keep working locally. To move one onto the server, route its model call through `serving.client` (`embed`, `rerank`, `dynamic_entities`, `RemoteSegmenter`, `RemoteFrameExtractor`) in the same way as the hooks in section 3.1. A new model needs three things: a lazy loader and an endpoint in `serving/server.py`, a function in `serving/client.py`, and a parity check in `serving/test_parity.py`.

---

## 8. Verification done (2026-12-08)

| Check | Result |
|---|---|
| Endpoint parity vs local (8 to 12 items each) | segment: identical items, max probability difference 0; embed: cosine at least 0.99994; frames: identical actors, locations, dates; dynamic entities: identical entity sets; rerank: max difference 0 |
| Full pipeline, 60 articles, local vs hosted | identical items, zones, frames, entities, severity; only the order of tied actor ids in `events` differed |
| 120 random articles, local vs hosted (client from the unpacked bundle) | identical segmentation, classification, frames, events, severity (S and level), metrics; dynamic entities: 141 of 142 items identical (one score 0.557 vs 0.558); one story's `mean_link` 0.446 vs 0.440 (cause not found; events and story members identical) |
| Clean client (new venv, no GPU, no weights, original paths hidden) | all 7 stages ran on 60, 120 and 400 articles |
| Two clients at once (120 and 60 articles) | both finished, 0 server errors |
| Server restart during the `ext` stage of a 400-article run | first attempt failed (31 s retry window); after the fix the client logged 5 retries, recovered and finished; results identical to an uninterrupted run (258 events, 6 stories) |
| Auth and validation | wrong or missing key: 401; more than 512 items: 413; texts/domains length mismatch: 422 |

### GPU and storage footprint
Weights on disk about 9.6 GB (segmenter 756 MB, BGE-M3 about 2.3 GB, frame GLiNER 1.8 GB, linker 712 MB, M2 GLiNER 1.8 GB, reranker about 2.3 GB). VRAM with everything loaded: 7.7 GB of weights, 8.4 GB seen by `nvidia-smi`; peak during a frames batch about 16.5 GB for the whole server (the frame extractor alone peaks at 10.7 GB: 2.5 GB weights plus about 8 GB working memory, released after each request). Server RAM about 5.6 GB. The working memory depends on batch size and text length, not on how many requests were served.

---

## 9. Open items and recommendations

1. Run about 50 articles from the **actual second server** before the first real run (network, firewall, Python setup have only been tested over loopback).
2. Restrict port 8400 to the client IP; consider TLS.
3. Add server-side caps for the client-controlled `batch_size` and `token_budget` (currently trusted), to protect the shared GPU.
4. Diff all 754 stream articles local vs hosted before relying on the setup for production (largest run so far: 400 articles).
5. Items in the review band (`zone = review`, about 8 to 9 %) keep the T2 suggestion; the Gemma review (`teacher/review_band.py`) is not part of the daily runner.
6. Not covered by tests: outages longer than 300 s, GPU out-of-memory during a request, a restart during the `seg`, `cls` or `group` stages (same retry code), multi-day memory growth.
7. Unused files that could be archived to save disk: `store/ext_gliner/epoch1`, `epoch2`, `hf` (about 1.7 GB), `ext_gliner_v2`, `ext_gliner_v2b`, `ext_role_cand`.
8. The cause of the small `mean_link` difference in one story (0.446 vs 0.440) is unexplained; the group embeddings agree to cosine 0.99996, so they are not the cause.
