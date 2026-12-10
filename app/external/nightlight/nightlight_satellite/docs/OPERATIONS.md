# Operations runbook

## Run

| Task | Command |
|---|---|
| Start everything | `make up` |
| Stop (data is kept) | `make down` |
| Restart the API (apply `.env` changes) | `make restart` |
| Follow the log | `make logs` |
| Health and daily pipeline status | `make health` |
| Shell in the container | `make shell` |

Containers start on boot (`restart: unless-stopped`). Ports: **8099** UI + API. The API reaches the map TileServer on the host at `host.docker.internal:8091` (`JPSS_TILE_SERVER`).

## Is the daily pipeline healthy?

1. UI → **Pipeline health**: every stage should be PASS (or WAIT while a night is still arriving).
2. `curl localhost:8099/api/v1/auto-pipeline/status` → `enabled: true`, `last_status: SUCCESS`, and `next_run_at` / `retry_at_ist` in the future.
3. `data/auto_pipeline.log` shows `Daily pipeline cycle for <night> COMPLETED successfully` about every hour while a night is still incomplete, then once a day.

A night that looks "stuck" is normally NASA publishing late: cloud masks come first as near-real-time files, the standard ones follow within about a day, and the night is re-processed when they land. Nothing needs doing.

## Common problems

| Symptom | Cause / fix |
|---|---|
| A request returns 500 with `PermissionError` under `outputs/` | A file there is owned by root (another container wrote it). `sudo chown -R "$USER": outputs data`; run any container that mounts `outputs/` as `user: "1002:1003"`. |
| No new night after 06:00 IST | NASA has not published it yet (check `data/auto_pipeline.log`), or the scheduler is off (UI toggle / `JPSS_NO_SCHEDULER`). |
| `docker compose up` cannot bind a port | An old non-Docker server still runs: `tools/run_ui_local.sh stop`, `systemctl --user disable --now jpss-ui`. |
| Vessel search says the token is not set | Add `GFW_API_TOKEN=` to `.env` (no restart needed). |
| NAS not reachable | Check `ls /mnt/satellite_nets_2`; restart the containers after the mount is back. |

## Where the data is stored

`data/` and `outputs/` are on the NAS (`/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/{data,outputs}`) and are mounted into the container; the four folders `outputs/nightly`, `composites`, `pngs_raw`, `pngs_raw_full` are mounted from `…/Night_Light_data/raw/`. If the NAS is not mounted the container refuses to start (it never falls back to the server's disk). The paths can be changed in `.env` (`NL_DATA_DIR`, `NL_OUTPUTS_DIR`).

## Backups before risky changes

`data/` (scheduler state, database) and `.env` are the irreplaceable parts; `outputs/` can be rebuilt by the pipeline. Copy them before upgrades.

## Rollback to the non-Docker setup

```bash
make down
systemctl --user enable --now jpss-ui          # API + scheduler on 8099
```
