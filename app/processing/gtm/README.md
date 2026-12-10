# GDELT → topic classification → metrics → database (one folder)

One self-contained pipeline. It scrapes GDELT, classifies news articles against the v4.1 taxonomy (10 domains / 38 topics / 105 categories / 297 sub-topics) with the frozen A0r model (bge-m3 + five linear heads), maps each article to its GDELT event / mention / GKG records, computes the metrics, and stores everything in Postgres (schema `tmc` of `shaktidb_news`).

Nothing here imports from another project. The only things it shares with the rest of the system are the database, the OpenSearch index `full-articles`, and (until cutover) the state the previous pipeline left in schema `tmc`.

```
GDELT (15-min files)                          OpenSearch full-articles
   │ masterfilelist.txt                           │ stored embeddings + text
   ▼                                              ▼
gtm acquire   ─►  raw.gdelt_events / _mentions / _gkg   ──┐         scripts/run_cycle.py --once  (hourly)
 (every 15 min)    raw.gdelt_processed_files (file log)   │           classify ─► QA gate ─► map ─► re-map ─► metrics
                   raw.gdelt_ingest_log (per-day)         └────────►  tmc.article_label / article_event_map / event_label
                                                                       tmc.m_event_base, m_story_base, m_geo_metrics, m_event_map, ...
gtm supervisor (one scheduler)   gtm watchdog (cron, 5 min)   monitor_pipeline.py (every 5 min)   gtm doctor / status / smoke
```

## Commands

| Command | What it does |
|---|---|
| `./gtm.sh doctor` | preflight: env, database + permissions, OpenSearch, model checksums, GPU, disk, locks, raw feed, master list, mode |
| `./gtm.sh status` | the monitor report plus the supervisor's jobs |
| `./gtm.sh acquire [--refresh] [--dry-run]` | find, download and load the GDELT files the database does not have yet |
| `./gtm.sh cycle` | one classify → QA → map → metrics cycle (the shared cycle lock applies) |
| `./gtm.sh once` | acquire, then cycle |
| `./gtm.sh supervisor start\|stop\|status` | the scheduler: acquire every 15 min (:03 :18 :33 :48), cycle hourly at local minute 5, weekly policy evaluation (Sun 02:30), daily housekeeping (03:15) |
| `./gtm.sh watchdog [--dry-run\|--print-cron]` | restart the supervisor/monitor if they died or hung |
| `./gtm.sh clear-halt` | after fixing the cause of a halt (gated by the recovery checks) |
| `./gtm.sh smoke [--only ...]` | end-to-end smoke tests (read production, write only staging schemas) |
| `./gtm.sh housekeeping [--dry-run]` | log rotation and report/population retention |

`.venv/bin/python scripts/monitor_pipeline.py [--watch 300 --alert-log logs/pipeline_alerts.log]` is the monitor (exit 0 OK, 1 WARN, 2 CRIT).

## Setup

```bash
uv venv .venv --python 3.12 && uv pip install -r requirements-pipeline.txt -p .venv/bin/python
cp .env.example .env && chmod 600 .env        # fill in TMC_PG_DSN, TMC_OS_URL, TMC_OS_USER, TMC_OS_PASSWORD
./gtm.sh doctor
```

The model assets (five seed heads, taxonomy, category prior, the bge-m3 cache) are in `assets/` and verified against `assets/CHECKSUMS.sha256` / `MODEL_CHECKSUMS.sha256`.

## Safety: this folder does not write production until it is switched on

The previous pipeline is the live one until cutover. Anything here that writes to production (`supervisor`, `acquire`, `cycle`, `watchdog`) refuses while `GTM_PRODUCTION=0` (the default), and says so. Rehearsals and tests use staging schemas (`TMC_SCHEMA=tmc_stage_<name>`, `GTM_RAW_SCHEMA=tmc_stage_raw<name>`) and never need the switch. Advisory-lock keys are derived from the schema name, so a staging run can never take or block the live pipeline's locks.

## Where things live

| Path | Contents |
|---|---|
| `gtm/` | the entry point and the new code: `acquire/` (master list, download, ingest), `supervisor`, `watchdog`, `health`, `doctor`, `smoke`, `rehearsal`, `wiring`, `housekeeping`, `guard` |
| `tmc/`, `config/`, `scripts/`, `analysis/` | the classify / QA / map / metrics code ported unchanged from the live pipeline (see `PARITY_MATRIX.md` for the audited differences) |
| `assets/` | model weights, taxonomy, checksums |
| `state/` | supervisor heartbeat, watchdog state, master-list metadata, download manifest |
| `logs/`, `reports/` | per-job logs; per-run QA / mapping / metrics reports; `reports/cycle_status.json`; `reports/build/` = how this folder was built and verified |
| `tests/` | the full test suite (`TMC_STAGING_TESTS=1` also runs the tests that commit to throwaway schemas) |

More: `PIPELINE.md` (design and data flow), `RUNBOOK.md` (operations, cutover, rollback), `PARITY_MATRIX.md` (what was verified against the live pipeline), `PLAN_TRACKER.md` (build progress and open decisions), `HOW_TO_CLASSIFY.md` (offline classification of your own text).
