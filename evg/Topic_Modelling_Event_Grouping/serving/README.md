# Model serving: run the pipeline on another server

The five neural steps of the daily pipeline run on **this GPU server** behind one HTTP API. Everything else
(`run_daily.py`, the T2 classification heads, normalisation, grouping, stories, severity, dynamics) runs on the
**client server** and calls the API instead of loading the weights.

```
 client server (no GPU)                               model server 10.10.180.68:8400 (GPU)
 run_daily.py  --MODEL_BACKEND=remote-->  /v1/segment            ModernBERT-large unit tagger
   T2 heads (CPU), norm, group,           /v1/embed              BGE-M3
   story, severity, dynamics              /v1/frames             GLiNER-large + DeBERTa linker (+ role verifier if present)
                                          /v1/dynamic-entities   GLiNER-large "M2" (98 types)
                                          /v1/rerank             bge-reranker-v2-m3
                                          /v1/prepare_units      deterministic unit splitter
                                          GET /health
```
Gemma (review band, story names) is a separate service at `10.10.180.241:30004`; the daily runner does not call it.

## 1. Model server (this machine)

```
serving/server.env          MODEL_SERVER_KEY=<secret>, MODEL_SERVER_PORT=8400   (chmod 600, not committed)
serving/run_server.sh       foreground start
serving/model-server.service  systemd user unit (preloads all models, restarts on failure)
```
Install as a service:
```
mkdir -p ~/.config/systemd/user && cp serving/model-server.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now model-server
sudo loginctl enable-linger $USER        # keep it running after logout / start at boot
journalctl --user -u model-server -f     # or: tail -f logs/model_server.log
```
Check: `curl http://10.10.180.68:8400/health` (open, no key) shows loaded models, queue depth and free GPU memory.

* Footprint with everything loaded: about 8.5 GB GPU and 5.5 GB RAM. All GPU work is serialised by one lock (the GPU is shared with other jobs); requests queue.
* A request may carry at most `MODEL_SERVER_MAX_ITEMS` (512) items; the client splits larger calls itself.
* Every endpoint except `/health` needs the header `X-API-Key`. The key travels in clear text over plain HTTP: restrict port 8400 to the client server's IP
  (`sudo ufw allow from <client-ip> to any port 8400`) or put it behind TLS if the link is not a private network.
* Models and thresholds come from this checkout (`store/seg_model`, `store/ext_gliner/final`, `store/ext_link`, `store/ext_thresholds.json`,
  `../Multi_model_Training/runs/t2_m2_s1/best`). To change a model, replace the files and restart the service; clients need no change.
  The role verifier is used only if `store/ext_role/config.json` exists (it does not: v1 + linker is the production setting).

## 2. Client server

Build the bundle here (about 200 MB; code, small data files, `preprocess.py`/`demonyms.py`; **no model weights**):
```
cd /home/sherya/Sharan/Topic_Modelling_Event_Grouping
.venv/bin/python -m serving.make_client_bundle            # -> dist/news_pipeline_client.tar.gz
```
On the client server (Python 3.12 recommended):
```
tar xzf news_pipeline_client.tar.gz && cd news_pipeline_client
python3 -m venv venv && . venv/bin/activate
pip install -r serving/requirements-client.txt
pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu     # CPU wheel is enough (T2 heads only)
cp client.env.example client.env      # set MODEL_SERVER_URL=http://10.10.180.68:8400 and MODEL_SERVER_KEY
PYTHON=$PWD/venv/bin/python ./run_client.sh --input articles.parquet --out runs/2026-12-08
```
Input parquet columns: `article_id, title, text, published_date (ISO, may be null), source`. Stages: `--stages seg,cls,ext,group,story,sev,dyn` (default all);
each writes its parquet into `--out`, so a failed stage can be re-run alone (`--stages group,story,sev,dyn`).
Final outputs: `items_enriched, events, stories, stories_events, severity, metrics_daily, metrics_entity_summary, metrics_outlook, top_movers` (schemas in `store/SCHEMA.md`).

Client settings (`client.env`): `MODEL_SERVER_URL`, `MODEL_SERVER_KEY`, optional `MODEL_SERVER_TIMEOUT` (600 s), `MODEL_SERVER_RETRY_WINDOW` (300 s),
`MODEL_SERVER_PARALLEL` (2 concurrent requests per call). Connection errors, 429 and 5xx are retried with capped back-off for up to the retry window, so a server restart (about 30 s) is survived; 4xx errors stop the run with the server's message. If a stage still fails, the earlier stages' parquet files remain: re-run with `--stages <failed stage>,...`.

Running on the model server itself works the same way: `MODEL_BACKEND=remote MODEL_SERVER_URL=http://127.0.0.1:8400 MODEL_SERVER_KEY=... python run_daily.py ...`.
`remote` is the default. With `MODEL_BACKEND=local` the pipeline loads the models in-process exactly as before (needs the weights and a GPU).

## 3. Verification
* `python -m serving.test_parity [--only seg,embed,frames,dyn,rerank] [-n 12]` (needs `MODEL_SERVER_URL`/`MODEL_SERVER_KEY`; run on the model server) compares every endpoint with the local model.
  Last run: segment 12/12 identical (max |dp| 0), embed cosine > 0.9999, frames 12/12 identical, dynamic entities 12/12 identical, rerank max diff 0.
* End to end (60 articles): local and remote runs give identical items, zones, frames, entities, events and severity; the bundle also ran from a clean venv with no GPU, no weights and no access to the original paths.

## 4. What was changed in the existing code
Original copies of the edited files: `/home/sherya/Sharan/_backup_pre_serving/` (the project is not a git repository; exceptions: `dynamics/run_stream.py` was copied after its first edit and `run_stream_assemble.py` was not copied, its original logic is now in `assemble_items.py`). Full change list: `HOSTED_MODELS_PIPELINE_CHANGES.md`.
* **Remote hooks** (`MODEL_BACKEND=remote`): `cls/embed.py`, `group/emb.py`, `group/rerank.py`, `norm/dynamic.py`, `run_daily.py`. Local behaviour is unchanged (`MODEL_BACKEND=local`); the default is `remote`.
* **`seg/units.py`** (new): `prepare_units` without torch/transformers; `seg/predict.py` re-exports it.
* **`config.py`**: paths can be overridden by env (`NM_DIR, NEWS_PIPE_DIR, MMT_DIR, TAXONOMY_JSON, LEGACY_NPZ, STORE_DIR`); defaults are the old absolute paths.

Bugs fixed on the way (all would have broken or silently degraded a daily run):
1. `group` stage: `run_daily.py` called `group.run_daily.run(out)`, which did not exist (crash). Added.
2. `story`, `sev`, `dyn` stages: no `run_daily` modules existed, so the runner printed "[skip]" and produced nothing. Added `story/run_daily.py`, `severity/run_daily.py` (casualty fix, then severity), `dynamics/run_daily.py`. The runner no longer swallows `ModuleNotFoundError`; a failing stage now fails the run.
3. `stage_ext` wrote an `items_enriched.parquet` that did not match `store/SCHEMA.md` (no `domains` column, date not in `{text, iso_start, ...}` form), and normalised differently from `ext/run_stream.py` (no country hint when geocoding, location mentions not geocoded). It now writes `frames.parquet`/`entities.parquet` like the stream scripts and assembles through `assemble_items.py` (also used by `run_stream_assemble.py`).
4. `dynamics/run_stream.py` was hard-wired to `store/run_stream` and crashed on a run with no stories; it now takes `RUN_DIR` and skips empty entity kinds.
5. `group/run_daily.py` derived the stories file name with `str.replace("events", "stories")` on the whole path (breaks if a directory name contains "events"); now only the file name.
6. `cls/heads.py` defaulted to `cuda` and crashed on a CPU-only machine; now falls back to CPU (`T2_DEVICE` overrides).
7. `norm/dynamic.py` read the M2 label/threshold files at import time, so a client without them could not import it; now lazy.
8. **Bundle completeness (found by the smoke test):** the first bundle lacked `store/teacher_g3_intensity.json`; severity then fell back silently to its topic prior (intensity factor differed on every event, severity S up to 3.7 points, 9 of 95 levels). The bundle now includes it and `make_client_bundle` aborts if a required store file is missing.

## 5. Known limits
* Reviewed-band items (`zone = review`, about 8-9 %) keep the T2 suggestion; the Gemma review (`teacher/review_band.py`) is not part of the daily runner.
* The server runs one GPU job at a time. For several clients at once, run a second server instance on another GPU or raise capacity by moving to larger batches; do not run two server processes on this 32 GB GPU while other jobs hold memory.
* `group/emb.py` and `group/rerank.py` keep their on-disk caches (`store/group_emb_hs.npz`, `store/group_rerank_cache.parquet`) on whichever machine runs the group stage; the bundle starts with no cache.
* Models are not hot-reloaded: restart the service after replacing weights.
