# Plan: ingestion as its own container (not a part of the satellite service)

Status (2026-11-23): **steps 1 and 2 are built, tested and running on dev (:8196); step 3 (Planet) is designed below and not built.** The in-process scan paths are untouched and still the ones production-style runs use; nothing is switched over yet.

## What "separate" means here

The ingestion service is its own deployable: its own folder, image, compose file, networks, tokens and failure domain. It never imports the satellite service's code and never opens its database. The two sides only meet through (1) a small versioned HTTP contract and (2) the NAS, mounted **read-only** into the ingestion container.

## Where we are now

| Piece | State |
|---|---|
| `services/ingestion_service` | Already its own image and its own folder. OSM monitor (`osm_sync`) is built and was checked live on dev (57 real edits stored). Night-light has no source yet. |
| In the dev compose | `ingest` runs as a container of the same stack, on two private networks. That is convenient for dev, but it is a **sub-part of that compose project**, which is what you want to end. |
| Imagery ingestion | Still **inside the backend**: the NAS scan / catalog sync / annotation import (`fortress/modules/ingestion/application/scanner.py`, 987 lines; `bootstrap.py`; `mosaics/infrastructure/catalog.py`, 776 lines) and the daily Planet pipeline (`daily_scan/application/pipeline.py`, 3073 lines). They write straight into the DuckDB file. |
| The blocker | DuckDB lets **one process** own the file. A second container cannot write to it. This is why the earlier split of web and worker was parked. |

## The design that avoids the blocker

Do **not** let the ingestion container write to the database. Use the pattern the OSM collector already proves:

```
 NAS (read-only) ─►  ingestion container  ──HTTP, idempotent units──►  backend (the ONLY database writer)
 Planet / OSM / NASA ─►  (finds, downloads, measures)                    validates, writes, raises alerts
```

* The ingestion container **finds and prepares** (list new mosaic files, read world files and sizes, download imagery, measure) and hands over small, keyed, repeatable units.
* The backend **decides and stores**. Same unit twice means the same result (the unit key is the idempotency key, as for OSM).
* No PostGIS and no second writer are needed. If you later move to PostGIS, nothing in this contract changes.

## Phases (each ends green, deployable, and reversible)

**Phase 0: make "separate" real for what exists (small).** Own compose file as the primary way to run it (`services/ingestion_service/compose.yml` already exists); the backend reaches it only through `GEOINT_INGEST_CONTROL_URL`, the collector reaches the backend only through `INGEST_DELIVERY_BASE_URL`. Remove `ingest` from the satellite compose and run it as its own project with its own network name and pinned subnet. One shared Docker network with the backend (internal, no internet) is the only link.

**Phase 1: write down the contract.** `/internal/v1/<feed>/events` and `/status`, a unit = `{key, payload}`, versioned, one token per direction (exists for OSM). A contract test that both sides run (the backend with a fake collector, the collector with a fake backend).

**Phase 2: imagery catalog feed (the NAS scan).** Split `scanner.py` along its seam: *discover* (walk the mount, parse file names, read `.pgw`, compute tile boxes and areas: pure file work) moves to the ingestion container as feed `imagery_catalog`; *register* (the insert into the catalog tables) stays in the backend behind `/internal/v1/imagery_catalog/events`. The startup self-heal (`bootstrap.py`) becomes "ask the ingestion container for a full re-scan". Verify by comparing the catalog table after a scan: row for row identical to today's.

**Phase 3: annotations feed.** Same split for `ingest_annotations`.

**Phase 4: Planet daily acquisition.** Split `pipeline.py` at the point where imagery has been downloaded and clipped: *acquire* (Planet API, download, clip, write files and a manifest) in the ingestion container; *analyse* (change detection, runs, alerts) stays in the backend/worker and starts from the manifest. This is the largest and riskiest part; it needs the Planet key moved to the ingestion container only. Do it last, behind a switch, with the old path kept until a full day matches.

**Phase 5: remaining sources.** Night-light (NASA LAADS), the daily OSM update (apply diff, rebuild tiles), and the aircraft-detection source, each as one more feed in the same runner kit.

## Safety rules (apply to every phase)

* Dev stack only until you decide; production is never touched by this work.
* Never run real scans, imports or Planet calls in tests (same rule as before): use fakes; live checks only on dev with tiny areas and quiet mode.
* No database schema change in phases 0-3 (only new feeds). Any schema change gets the same backup + migration discipline as the `monitoring_*` rename.
* Each feed can be **paused** from the backend (control API already has pause/resume/run-now/back-fill), so a bad feed never blocks the rest.
* Rollback per phase: switch the feed off and the backend's old in-process path is still there until the phase after it is accepted.

## Decisions (2026-11-23, from the user)

Scope is **all ingestors**: Planet, OSM, night-light, the NAS imagery catalog, annotations and the aircraft-detection source. Every one must be **triggerable through an API**, and the ingestion container is separate (not a sub of the satellite stack). Still to confirm: NAS mounted read-only, Planet key held only by the ingestion container, same server first (own compose project).

## One trigger API for every ingestor

Every feed is registered the same way (`feeds.py`) and gets the same endpoints on the ingestion container (control token, internal network only):

| Call | Does |
|---|---|
| `GET /feeds` | each feed: kind, description, schedule, next run, configured or the plain reason it is not, paused, last run, last success |
| `POST /feeds/{feed}/run` | start now; body = options the feed declares (place ids, date range, `quiet`, `dry_run`); returns a **run id** (202) |
| `POST /feeds/{feed}/backfill` | read N days back (quiet by default) |
| `GET /runs/{id}` | state (queued, running, partial, ok, failed), stage by stage, rows in / out, error |
| `POST /runs/{id}/cancel` | stop a running run between stages |
| `POST /feeds/{feed}/pause` / `resume` | stop / allow the schedule |
| `GET /dead-letters`, `POST /dead-letters/{id}/retry` | units the backend refused, and re-send |

The backend gets a thin admin proxy of the same calls (`/ingestion/...`, administrators only, audited) so the app, a script or SNSF can trigger anything with one login; the control token never leaves the servers. The Scan history page shows the runs of every feed side by side.

Rules for every feed: runs one at a time per feed (a second trigger while running returns the running id), a hard time limit, idempotent units (safe to re-send), `dry_run` that reads and reports without delivering, and a quiet mode that stores history without alerts or e-mail.

## The feeds, and what each needs

| Feed | Moves from | Needs |
|---|---|---|
| `osm_sync` | already here | built; the daily OSM *update* (diff + tiles) is a second stage |
| `imagery_catalog` | backend NAS scan (`scanner.ingest_mosaics`, `catalog.sync_live_filesystem`) | NAS read-only mount |
| `annotations` | backend (`scanner.ingest_annotations`) | NAS read-only mount |
| `planet_daily` | backend `daily_scan/pipeline.py` (acquire half) | Planet key, NAS **write** only for the downloaded files (a separate folder), see phase 4 |
| `nightlight` | new | NASA LAADS token and the product names (I have neither) |
| `aircraft_detection` | new | the model and where its inputs come from (not decided); this is detection on imagery, so it belongs to the analysis side, with the ingestion container only delivering the imagery |

## Build order

1. Phase 0-1: own compose project, the contract, the unified trigger API above on the two existing feeds (osm_sync, nightlight), the admin proxy and the page. Nothing moves yet, so nothing can break.
2. Phase 2-3: `imagery_catalog` and `annotations` (read-only, easy to prove: the catalog table must match row for row after a scan).
3. Phase 4: `planet_daily` (largest; last of the moves; old path stays until a full day matches).
4. Phase 5: `nightlight` source, OSM update stage, then `aircraft_detection` once the model is decided.

## What this plan does not change

Route paths, the frontends, the database schema, the access rules, and everything on production.


## Built so far (all on dev, production untouched)

| Piece | What it does | Proof |
|---|---|---|
| Trigger API on the container | `GET /feeds`, `POST /feeds/{feed}/run` (validated options, run id, one at a time), back-fill, pause/resume, `GET /requests/{id}`, `GET /runs/{id}`, cancel (between steps and inside long steps), per-feed time limit, dry run, dead-letter retry | 49 container tests |
| Administrator pass-through | `/fortress/feeds/...` in the backend (administrators only, token stays on the server, feed names checked, every trigger logged with who) | 5 proxy tests + route-policy test |
| `osm_sync` | OSM monitor (was already built) | live check on the real Overpass (57 edits) |
| `imagery_catalog` | container reads the NAS read-only, asks the backend which pictures it has, delivers only new ones per place; backend registers them with the same function the in-process scan uses | parity test: identical rows in every column; real NAS dry run: 0 new in 165 s |
| `annotations` | container opens zips/folders only for pairs whose pictures exist and that have no shapes yet, turns polygons into shapes with the scan's maths, delivers one unit per pair; backend registers | parity test (pairs and shapes identical); real NAS dry run: 87 places in 25 s, 0 new |
| `nightlight` | refuses a trigger with the plain reason (no NASA source yet) | test |

How to trigger from a script (administrator session): `POST /fortress/feeds/imagery_catalog/run {"options": {"dry_run": true, "places": ["Place name"]}}`, then poll `GET /fortress/feeds/requests/{request_id}`. `imagery_catalog` and `annotations` run only when triggered; `osm_sync` also runs daily.

## Step 3: Planet (designed, not built, and why)

The cut is clean. In `daily_scan/application/pipeline.py`, `_acquire_requested_imagery` calls `download_scene(...)` (geoint `planet_adapter`, 1,076 lines, depends only on requests, PIL, shapely) and then records the result in `monitoring_imagery_runs` / `monitoring_imagery_tiles` and registers the live mosaic. Proposed split:

* **Container, feed `planet_acquire`:** runs `download_scene` (the same file, copied into the image at build time from the satellite service, so it can never drift) for the places and date it is asked for. It holds the Planet key (removed from the backend) and has write access only to the download folder. It first reads the place context (centre, radius, polygon, tile override, download folder) from `GET /internal/v1/planet/targets` on the backend, and delivers the result (scene ids, per-tile results, manifest path) to `POST /internal/v1/ingest/planet`.
* **Backend:** registers the delivered picture with the same code as today (`complete_imagery` + `register_live_mosaic`, moved into one function used by both paths), then continues exactly as now (change detection, alerts).
* **Hand-over in the daily scan:** a switch `FORTRESS_PLANET_VIA=local|service` (default `local`). With `service`, `_acquire_requested_imagery` asks the container and waits on the run id, passing pause/cancel through the cancel call. The old path stays until one full day gives identical pictures and tile rows.
* **Why it is not built yet:** it spends the paid Planet quota and runs the daily scan, and the rule is that no scan runs while testing. I can prove it with a fake Planet server (the adapter already has fake-transport tests) and a parity check, but the last proof needs **one live tile on dev**. That needs your explicit go, with the place and date you want used.
