# Wiring: how crawler, preprocessing, backend and frontend connect

The four services never call each other. They meet in **one folder on the NAS**, `<DATA_DIR>/_handoff`
(default `/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/_handoff`), and exchange small JSON files.
The contract is implemented once, in `shared/nightlight_shared/handoff.py`; every service imports it.

```
 server with internet                                                    server without internet
 ┌───────────┐  ready/<night>.json   ┌───────────────┐ processed/<night>.json ┌──────────┐      ┌──────────┐
 │  crawler  │ ────────────────────► │ preprocessing │ ─────────────────────► │ backend  │ ◄─── │ frontend │  browser
 └─────▲─────┘                       └───────▲───────┘                        └────┬─────┘      └──────────┘
       │  control/<ts>-<action>.json         │                                      │ writes control/*.json (UI buttons)
       └─────────────────────────────────────┴──────────────────────────────────────┘ reads state/*.json (UI status)
                          all of it lives on the NAS, in <DATA_DIR>/_handoff
 raw granules:      <DATA_DIR>/raw/<kind>/<SAT>/<night>/*.nc     crawler writes, preprocessing reads
 processed layers:  <project>/outputs/...                         preprocessing writes, backend reads
 database + state:  <project>/data/...                            backend (database), preprocessing (retention ledger)
```

Nothing about the NAS, `data/`, `outputs/` or database paths was changed: they are the paths the application already uses.
The containers mount them at the same absolute path (the original project path, so every stored absolute path stays valid) because `config.yaml` and the stored state hold absolute paths.

## One scheduler, split in two (nothing was re-implemented)

The original system had one object, `AutoPipelineManager` (`jpss_live/auto_pipeline.py`), whose daily cycle ran *download → process → copy to NAS → night store → RGB → maps → change chain → retention → verify*.
That file is carried **unchanged** (byte-identical, checked by a test) by the crawler and by preprocessing. Each service subclasses the manager and replaces only `run_daily_cycle`
by one half of the original function. The halves are not typed again: `scripts/generate_cycles.py` cuts them out of the original text (with assertions on the cut lines), and a test fails if
the generated `cycle.py` files are out of date or contain more than a few documented lines that are not in the original.

| | crawler (`CrawlerManager`) | preprocessing (`PreprocessingManager`) |
|---|---|---|
| inherits unchanged | the 30 s scheduler loop, the 06:00 IST daily hour, `LOOKBACK_DAYS=7`, `_next_due_night` / `_night_due`, hourly retry, startup recovery, manual stops, stage retries (5 / 15 / 30 s), `night_health`, `night_needs_processing` (NRT cloud masks, `CLOUD_UPDATE_DAYS`, `PARTIAL_GIVE_UP_DAYS`), `_mark_attempt` / `_mark_done`, all log and status texts | the same helpers, `_run_subprocess`, `_verify_night`, `_mark_done`, startup recovery and the `RETRY_HOURS` retry of a failed run |
| cycle part | original text from the start to "download done": cloud-only detection, Fotress downloader with fallback to `download/download.py`, `WAITING` / `PARTIAL` / `[CLOUD-UPDATE]` handling, download bookkeeping, the `need_proc` / `skip_heavy` decision | original text from "process" to the final status: `process_new_data.py`, copy to NAS, night store (convention folder), RGB, the ten change-detection steps, retention, `[VERIFY]`, `SUCCESS` / `WARNING` / `ERROR` |
| what the split adds | writes `ready/<night>.json` where the original continues with processing | reads that marker instead of running the download stage; writes `processed/<night>.json` at the end |
| left out of that half | | `maps` and the database registration (`index_outputs`): they need the API module and the database, so the backend runs them (see below) |

Settings the original cycle already reads: the services run with the production values `JPSS_STORE=fotress` (crawler and preprocessing) and `JPSS_PROCESS_AFTER_DOWNLOAD=1` (preprocessing).
Without the latter the original cycle only downloads.

## What is in `_handoff`

| Folder | Written by | Read by | Content |
|---|---|---|---|
| `ready/<night>.json` | crawler | preprocessing | "a download cycle of this night finished": `cycle` (unique id), per-kind counts, `complete`, and the original's own decisions `skip_heavy`, `had_tifs`, `why_proc` |
| `processed/<night>.json` | preprocessing | backend | "the rest of the cycle for that `cycle` finished": `status` (`ok` = SUCCESS, `partial` = WARNING, `error`), the original `last_status` text, `processed` (were the heavy steps run) |
| `control/<ts>-<action>.json` | backend (UI buttons) | crawler, preprocessing | a request: `run` (optional night), `stop` (optional night), `toggle` (enabled true/false). Moved to `control/done/` after the target service(s) took it |
| `state/<service>/auto_pipeline_config.json`, `auto_pipeline.log`, `pipeline_runs/` | each service | backend | the original manager's own state file and log, in the original format (`night_state`, `download_history`, `active_run`, `manual_stops`, `last_status`, ...) |
| `state/<service>.json` | each service | backend (UI) | heartbeat, running / stage, log tail (last 200 lines) |

Every file is written atomically (temp file + rename). A request for target `all` is only archived once both services have taken it.

## The life of one night

1. **Crawler.** The inherited scheduler finds the oldest due night of the last 7 (yesterday only after 06:00 IST), runs the original download stage and decides, exactly like the original,
   whether the night needs processing. `WAITING` (nothing on NASA yet) and `PARTIAL` (fewer than 60 DNB granules, younger than 3 days) end the cycle without a marker and retry in an hour.
   Otherwise it writes `ready/<night>.json`. A late cloud-mask update runs the same way (`--products cld`) and produces a new marker with a new `cycle`.
2. **Preprocessing.** Takes the oldest night whose latest `cycle` has no matching `processed` marker, runs the original stages, writes `processed/<night>.json`.
   A failed run is kept as `active_run` and resumed after `RETRY_HOURS` (the original rule); after a restart an interrupted run resumes at its stage (`[RECOVERY]`).
3. **Backend** (`backend/backend_service/main.py`, bridge thread, every 30 s):
   - merges the two services' config files into `data/auto_pipeline_config.json` and appends their logs to `data/auto_pipeline.log`: the files the Data Hub, the pipeline-health page and the
     cloud-status endpoints already read (`night_state` with `n_*`, `complete`, `cloud_full`, `processed_at`, `processed_n_cld`, `download_history`, `last_status`, ...);
   - for each newly processed night (`ok` / `partial`): `fotress_store.index.index_outputs` (the original's "night_store" database step), `tools/precompute_map_cache.py` (the original's "maps"
     step, only if the heavy steps ran) and the original's last check: does `/api/v1/intensity/dates` list the night.
4. **Frontend** is unchanged: nginx serves the UI and forwards every other request to `backend:8099`.

## The UI buttons and status (no application file was edited)

`backend_service/main.py` imports the unchanged `jpss_live.api:app` and, at start-up, replaces four methods of the application's `auto_pipeline_manager` object:

| Endpoint | Before | Now |
|---|---|---|
| `GET /api/v1/auto-pipeline/status` | read its own state | the original status computed from the merged config file and mirrored log, plus `running` / `current_stage` from the live services and a `services` block (alive, heartbeat age) |
| `POST /api/v1/auto-pipeline/run-now` | started the download + processing in-process | posts `run` to the crawler; preprocessing follows when the crawler publishes the night |
| `POST /api/v1/auto-pipeline/toggle` | set `enabled` | posts `toggle` to both services and still records `enabled` |
| `POST /api/v1/auto-pipeline/stop` | killed the running job | posts `stop` to both services and still records the manual stop |

`JPSS_NO_SCHEDULER=1` is forced in the backend, so its own daily scheduler never starts. A service whose heartbeat is older than 120 s is shown as "not responding" in the log view.
The on / off switch is stored in each service's own state file after the first start; the `*_ENABLED` environment variable only sets the value for the very first start.

## The only file that is not a byte-for-byte copy

`preprocessing/service/jpss_live/api.py` holds one function, `_extract_clusters_from_tif`, copied verbatim from the backend's `api.py`.
`viirs_india/process_full_asia.py` imports it from there, and the preprocessing service must not carry the whole web API for one function.
`tests/test_service_isolation.py` fails if the copy ever differs from the backend's function, and if any other copied file differs from its backend original.

## Failure behaviour

| Situation | Result |
|---|---|
| NASA is down | the crawler logs the error, retries hourly; nothing is published; the UI shows `ERROR` / `WAITING` |
| Fewer than 60 DNB granules | `PARTIAL` (the original text), retried hourly, processed with what exists after 3 days |
| Preprocessing crashes in a step | the step is retried 3 times (5 / 15 / 30 s); then the run is kept as `active_run` with status `ERROR` and resumed after one hour; no `processed` marker until it succeeds |
| A service restarts | the original `active_run` bookkeeping is kept in `state/<service>/`; an interrupted run resumes at the stage it stopped |
| A service stops sending heartbeats | the UI shows it as not responding; the other services keep working |
| Backend database is busy | the night stays un-registered and is tried again at the next poll |
| The NAS is not mounted | the compose files use `create_host_path: false`: the containers refuse to start instead of writing to local disk |
