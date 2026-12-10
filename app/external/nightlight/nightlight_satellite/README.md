# NightLight JPSS Live

Nightly-lights monitoring from NOAA-20 / NOAA-21 VIIRS Day/Night Band data: a daily NASA download and processing pipeline, a map UI (intensity, DNB layers, cloud / quality masks, change detection for monitored sites) and the API behind it.

```
 NASA LAADS / CMR ──► download ──► process ──► NAS copy + database ──► maps / change detection ──► UI
        (hourly check, 06:00 IST daily trigger)          outputs/  ◄── served by the API at /outputs
```

## Quick start (Docker)

```bash
cp .env.example .env && chmod 600 .env     # fill in the keys once
make up                                    # = docker compose up -d --build (API, UI, daily scheduler)
make health                                # API + daily pipeline status
```

| What | Where |
|---|---|
| Web UI + API | http://localhost:8099 |
| Logs | `make logs` · scheduler log: `data/auto_pipeline.log` · per-run logs: `data/pipeline_runs/` |

`make help` lists every command. The code is in the image; `data/` and `outputs/` are mounted from the NAS (everything the pipeline saves goes there), and `docs/`, `frontend/`, `.env` from this folder, so nothing is lost when a container is rebuilt.
Without Docker: `tools/run_ui_local.sh` (port 8099, scheduler on), with `PYTHONPATH=service`.

## Project layout

| Folder | Contents |
|---|---|
| `frontend/` | The web UI: HTML / JS / CSS, map engine, assets, browser checks (`e2e/`). Served by the API at `/`. |
| `service/` | The backend. `jpss_live/` (API, scheduler, pipeline logic, Fotress downloader), `viirs_india/` (processing library), `config/config.yaml`, `tests/`. |
| `download/` | The original NASA granule downloader (`download.py`), kept as the pipeline's fallback and for the Data Hub. |
| `tools/` | Processing jobs run by the daily cycle (`process_new_data.py`, map cache, region and change jobs), `change_pixel/`, `economic_boom/`, local start / stop scripts. |
| `data/` | **Lives on the NAS** (`…/Night_Light_data/data`). Pipeline state: scheduler config, database, caches, `logs/`, `manifests/`, `reports/`, `reference/` (EEZ and protected-area datasets). |
| `outputs/` | **Lives on the NAS** (`…/Night_Light_data/outputs`). Results the UI shows: nightly rasters, maps, images, change files. |
| `docs/` | Documentation, see [docs/OPERATIONS.md](docs/OPERATIONS.md). |

## The daily pipeline

1. **Check NASA every hour** for the newest finished night, and catch up any missed night of the last 7.
2. **Download** DNB, geolocation, IMG, MOD and cloud-mask granules (both satellites) to the NAS.
3. **Process as soon as DNB + geolocation + IMG + MOD are in.** It does not wait for cloud masks, so the night is on the UI within the hour.
4. **Copy to the NAS convention folder and register in the database**, then build maps and the change-detection layers.
5. **Update once more** when the cloud masks arrive (about 90% in, near-real-time masks replaced by the standard ones).
6. A cycle that is interrupted (restart, crash) resumes from the stage it was on. The UI's *Pipeline health* panel shows every stage.

## Configuration

* **Secrets and settings:** `.env` (see `.env.example`). It is read on use, so a changed token applies without a rebuild; `make restart` applies the rest.
* **Science / paths:** `service/config/config.yaml`. **Scheduler:** `data/auto_pipeline_config.json` (also toggled from the UI).

## Development

```bash
pip install -r requirements-dev.txt
PYTHONPATH=service python -m pytest service/tests -q
```
