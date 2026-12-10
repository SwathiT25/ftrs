# EVG pipeline: complete package and runbook

The incremental event-intelligence layer (EVG) over the three news lanes: GDELT (`raw.scraped_articles`), Trusted (`raw.scraped_articles_trusted`) and SATP (`raw.satp_*`).
It reads those tables and writes **only** to the schema `evg_implementation_testing` in the news database (shaktidb_news).
This zip holds the code, the schema, the docs and this runbook. It does **not** hold the trained models, the data stores, any credentials or the run state (see section 7).

## 1. What is in the package

| Folder / file | What it is |
|---|---|
| `evg_worker/` | The worker: `tick.py` (one slice or the live loop), `stages.py` (per-article and window stages), `window.py`, `continuation.py`, `store_pg.py` (the only writer), `lanes.py`, `db.py`, `migrate.py`, `sql/001..009` (schema), `tools/` (backfill, link_events, rebuild_stories, checks), `tests/`, `run_all.sh`, `run_backfill.sh` |
| `evg_worker/ops/` | `supervisor.sh` (watchdog), `restart_after_stop.sh`, `prune_ticks.sh` (they live in `state/` on the original machine) |
| `evg_worker/gemma.env.template`, `news_pg.env.template` | Credential templates. Fill them in; the real files are never in the zip |
| `Topic_Modelling_Event_Grouping/` | The TME code the stages import (`cls`, `seg`, `ext`, `norm`, `group`, `story`, `severity`, `dynamics`, `teacher`, `run_daily.py`, `config.py`). No `store/` (models, data), no `external/` |
| `Topic_Modelling_Event_Grouping/store/` | Only the small config files: `group_tau.json`, `gaz_armed_actors.json` |
| `Multi_model_Training/` | Only two small config files the classifier reads: `data/m2/labels.json`, `runs/t8_hybrid/eval/thresholds.json` (the model itself is not included) |
| `news_split_pipeline/` | The Gemma prompts, client, schemas and validators the teacher stage uses (code only, no `outputs/`) |
| `LAYA_pack_full/.../taxonomy_v41.json` | The v4.1 taxonomy (same path layout as on the original machine) |
| `reference/s2.py` | The S2 cell helper used by `geo_fallback.py` |
| `dev/dev_server.py` | The dev API stub (read-only FastAPI wrapper around the EVG backend); the backend and UI are in `EVG_integration_bundle.zip` |
| `docs/` | `EVG_Pipeline_Methodology.docx`, `Severity_Metrics_EVG.docx` |
| `requirements_freeze.txt` | `pip freeze` of the venv the pipeline runs in (Python 3.12) |
| `STORE_MANIFEST.md` | Every entry in the original `store/` with its size and whether the code mentions it |
| `relocate.py` | Rewrites the hard-coded absolute paths to the folder you unpack into |

## 2. Requirements
* Linux, Python 3.12, **one NVIDIA GPU** (developed on an RTX 5000 Ada, 32 GB; the stages use it for embeddings, segmentation, extraction, the classifier and the pair scorer). CPU-only is not supported.
* Network access to the news Postgres and to a **Gemma** endpoint (an OpenAI-compatible server; the teacher/review stage makes many calls).
* Disk: about 25 GB for the models, plus a few GB for `evg_worker/state/` while it runs.
* A venv built from `requirements_freeze.txt`, plus `psycopg2-binary` and `pytest` (neither is in the freeze). `torch` has to match your CUDA.

## 3. Set up on a new machine
```bash
unzip EVG_complete_pipeline.zip && cd EVG_complete_pipeline
python3 relocate.py            # dry run: shows the files that carry old absolute paths
python3 relocate.py --apply    # rewrites them to this folder
python3 -m venv Topic_Modelling_Event_Grouping/.venv
Topic_Modelling_Event_Grouping/.venv/bin/pip install -r requirements_freeze.txt psycopg2-binary pytest
cp evg_worker/news_pg.env.template evg_worker/news_pg.env && chmod 600 evg_worker/news_pg.env      # fill in NEWS_PG_*
cp evg_worker/gemma.env.template  evg_worker/gemma.env  && chmod 600 evg_worker/gemma.env         # fill in GEMMA_ENDPOINTS, GEMMA_API_KEYS, GEMMA_MODEL
# copy the models and data (section 7) into the paths listed there
cd evg_worker
../Topic_Modelling_Event_Grouping/.venv/bin/python migrate.py --check     # then without --check to create/upgrade the schema
../Topic_Modelling_Event_Grouping/.venv/bin/python -m pytest tests -q --ignore=tests/test_text_geo.py     # 57 passed on the original machine; no database or GPU needed
```
`relocate.py` maps: `/home/sherya/Sharan/Topic_Modelling_Event_Grouping`, `.../Complete_pipeline_test/evg_worker`, `.../Complete_pipeline_test/dev`, `.../Multi_model_Training`, `/home/sherya/anjali/news_media` (becomes the package root, so `news_split_pipeline/` and `LAYA_pack_full/` sit beside `evg_worker/`) and the old backend `.env` and `s2.py` paths (the DB env file becomes `evg_worker/news_pg.env`).
`db.py` reads the DB settings from `EVG_ENV_FILE` if that variable is set, otherwise from the path that `relocate.py` wrote.

Hard-coded paths (what `relocate.py` rewrites):

| File | Path |
|---|---|
| `Topic_Modelling_Event_Grouping/config.py` | `NM` (news_media root), `MMT` (Multi_model_Training) |
| `Topic_Modelling_Event_Grouping/teacher/_gemma.py` | `PIPE`, `TAXONOMY` |
| `Topic_Modelling_Event_Grouping/tools/guard.sh` | `resmon_status.json` (see section 8) |
| `evg_worker/db.py` | DB env file |
| `evg_worker/{stages,window,group_runner,storylink,storysplit,translate,text_geo,review_band_adaptive}.py` | `TME` |
| `evg_worker/geo_fallback.py` | `external/geonames`, `s2.py` |
| `evg_worker/run_all.sh`, `run_backfill.sh`, `ops/*.sh` | venv python, worker dir |
| `dev/dev_server.py` | backend and dev dir (the backend itself is in `EVG_integration_bundle.zip`) |

## 4. Configuration (environment variables)
| Variable | Meaning | Default |
|---|---|---|
| `NEWS_PG_HOST/PORT/USER/PASSWORD/DBNAME` | news database | none (required) |
| `EVG_ENV_FILE` | file with the keys above | `evg_worker/news_pg.env` after relocation |
| `GEMMA_ENDPOINTS`, `GEMMA_API_KEYS`, `GEMMA_MODEL` | Gemma servers, keys and model name | none (required) |
| `GEMMA_PER_ENDPOINT_CONCURRENCY` | client limit per endpoint | 14 in the template |
| `EVG_TEACHER_CONC` | Gemma calls in flight for the review band (the `--gemma-conc` flag sets it) | 4 |
| `EVG_SKIP_DISK_GUARD` | `1` skips only the local "disk low" wait (RAM and GPU waits stay) | off |
| `EVG_PARALLEL_FE`, `EVG_PARALLEL_MIN_RAM_GB` | run the frame extractor beside other stages when RAM allows | 0 / 7 |
| `EVG_REVIEW_ADAPTIVE`, `EVG_REVIEW_MIN_VOTES`, `EVG_STORY_SPLIT`, `EVG_GEMMA`, `EVG_OVERLAP`, `EVG_DYN_DIR` | stage switches, see the comments at the top of `stages.py`, `window.py` and `review_band_adaptive.py` | see code |

Shared-server etiquette baked into the code: at most 4 CPU threads, a single writer (file lock), the stages wait on `store/resmon_status.json` flags (RAM, GPU, disk). On a machine without that monitor file the wait is a no-op.

## 5. Running it
All commands from `evg_worker/` with the venv python (`PY=../Topic_Modelling_Event_Grouping/.venv/bin/python`). Times are UTC (the clock of `scraped_at`).

**Smoke test, one slice, no Gemma, nothing counted as real data**
```bash
$PY tick.py --from 2026-11-24T17:00 --to 2026-11-24T17:30 --cap 25 --no-gemma
```
**Estimate a backfill (read only)**
```bash
$PY tools/backfill_months.py --from 2026-10-25T19:00 --to now --estimate
```
**Backfill, oldest first, resumable (6-hour slices, one process, storylines once a day)**
```bash
set -a; . ./gemma.env; set +a
$PY -u tools/backfill_months.py --from 2026-10-25T19:00 --to now --cap gdelt=500,trusted=1200 \
    --gemma-conc 13 --stories-daily --pause-after-days 7          # exit code 10 = a week done, run again
```
Add `--rebuild` only for a clean start: it snapshots the live tables to `bak_rebuild_<stamp>_*` and empties them (keeps `translations` and `schema_version`).
**Everything as one detached job (backfill, then live every 30 minutes) and its watchdog**
```bash
setsid nohup ./run_all.sh > state/run_all.out 2>&1 < /dev/null &
setsid nohup ./ops/supervisor.sh > /dev/null 2>&1 < /dev/null &      # optional: restarts run_all.sh if it stops or hangs for 60 min
```
(The ops scripts `cd` into the worker folder themselves (`relocate.py` rewrites that line) and keep their files under `evg_worker/state/`; the supervisor holds a lock, so a second copy exits at once. They use the venv python and `./run_all.sh`.)
**Live only**
```bash
EVG_SKIP_DISK_GUARD=1 $PY -u tick.py --live --lanes gdelt,trusted,satp --cap gdelt=42,trusted=100 --gemma-conc 8 --stories-every-h 6
```
**Stop and resume**
* Stop after the current slice: `touch state/backfill.stop` (backfill), `touch state/pipeline.stop` (the whole job), `touch state/supervisor.off` (watchdog). Delete the file before starting again.
* Resume: start the same command again. It continues after the last finished slice. A killed run leaves a `pipeline_run` row in `running`; mark it failed before restarting (the supervisor does this itself):
  `update evg_implementation_testing.pipeline_run set status='failed', ended_at=now() where status='running';`
* Progress: `state/backfill_progress.json`, `state/progress.json`, logs `state/backfill_weeks.log`, `state/live.log`, `state/supervisor.log`.

**Tools** (in `tools/`): `link_events.py` (apply event continuation to stored events: `--apply`, `--reuse-snapshot STAMP`), `rebuild_stories.py`, `rescore.py`, `dedupe_existing.py`, `check_persist_continuation.py` (rolled-back integration check), `check_story_persist.py`, `probe_db.py`, `smoke_stages.py`, `reset_evg.py` (destructive: truncates the EVG tables and clears the worker's working state; keeps `schema_version`). Read the docstring at the top of each before use.

## 6. How a slice runs (short)
Lanes read new rows in `[from, to)` by `scraped_at` → per-article stages (`stages.py`: segmentation into news items, entity and frame extraction, classification; translation and location fallbacks run through `translate.py`, `gdelt_geo.py`, `text_geo.py`, `geo_fallback.py`) → window stages (embedding and grouping of items into events, Gemma review of the uncertain band, severity, storylines) → **event continuation** (a new window event is linked to an earlier stored event when centroid cosine ≥ 0.85 and the domain/actor/place gates and the score threshold 0.55 pass; the link is recorded in `event_alias` and `event_id_remap`) → one transaction in `store_pg.py` that writes the data and advances the watermark. Details and the metrics definitions are in `docs/`.

## 7. Models and data that are NOT in the zip (copy them in)
Sizes on the original machine. Without them the stages fail at load time.

| Asset | Original location | Size | Used by |
|---|---|---|---|
| Frame extractor (GLiNER) | `Topic_Modelling_Event_Grouping/store/ext_gliner/final` | 1.8 GB | `stages.py` frame stage |
| Role / link models | `store/ext_role_cand`, `store/ext_link` | 0.7 GB each | `ext/role.py`, linker |
| Segmentation model | `store/seg_model` | 0.8 GB | `seg/common.py` |
| Classifier heads | `store/t2_final_nets.pt`, `store/t2_cat_net.pt` | 21 MB | `cls/predict.py` |
| Classifier backbone (m2) | `Multi_model_Training/runs/t2_m2_s1/best` | 1.8 GB | `norm/dynamic.py` |
| ACLED actor table | `store/acled.parquet` | 0.2 GB | `norm/actors.py` |
| GeoNames | `Topic_Modelling_Event_Grouping/external/geonames` | 0.2 GB | `ext/geo.py`, `geo_fallback.py` |
| bge-m3 embedder | HF cache `models--BAAI--bge-m3` | 4.3 GB | `cls/embed.py` |
| bge-reranker-v2-m3 | HF cache `models--BAAI--bge-reranker-v2-m3` | small | `group/rerank.py` |
| IndicTrans2 (translation) | HF cache `models--ai4bharat--indictrans2-indic-en-1B` | 7.7 GB | `translate.py` |
| deberta-v3-base, ModernBERT-large | HF cache | tiny (config only) | tokenizers/configs |

The HF cache is `~/.cache/huggingface` (the `HF_HOME` in `config.py`); the code sets `HF_HUB_OFFLINE=1` in places, so download the models on the new machine first (or copy the cache). Whether every row is needed for your use depends on the stages you enable; `STORE_MANIFEST.md` lists the whole original `store/` (157 entries, 23 GB, mostly training data and older model versions) and marks the ones the code mentions. A smoke test (section 5) is the reliable check of what is missing.

## 8. Known issues and notes
* **Shared-server monitor.** `store/resmon_status.json` is written by a resource monitor that belongs to the original servers. If it is absent the guards do nothing; do not rely on them to protect a shared machine.
* **Gemma limits.** The original shared Gemma server allowed 40 concurrent requests in total; the pipeline was run with 13 (backfill) and 8 (live). Size `--gemma-conc` to your server.
* **Duplicate `story_id` from the TME story stage** is handled by `dedupe_story_ids` and a guard in `_stories`; do not remove it.
* **psycopg2** is vendored in `evg_worker/vendor_pg` on the original machine (excluded here); install `psycopg2-binary` in the venv instead.
* **Network drops** to the database or Gemma fail a slice; the slice is recorded as failed and the watchdog or a manual restart resumes after the last good one.
* `evg_worker/tools/relocate.py` is an unrelated tool (it applies the location fallbacks to stored events). The package-level `relocate.py` is the path rewriter.
* No credentials are in this zip. The templates carry `<placeholders>` only. If you find a real key in any file, rotate it and report it.
* The backend API (`evg_backend`) and the React page (`/evg`) are **not** here; they are in `EVG_integration_bundle.zip`.
