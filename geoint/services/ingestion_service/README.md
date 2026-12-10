# ingestion_service

Every scraper/ingestor as its own service (own image, own failure domain). Owns **no business tables**, only a run ledger
(`src/ingestion_service/migrations/001_run_ledger.sql`, shipped inside the package). Layout follows the SNSF revamp services.

- `runner/` the kit: `ledger` (runs, delivered keys, dead letters, controls), `schedule` (every / daily), `retry` (bounded backoff),
  `feed` (staged pipeline; an optional stage may fail and the run ends `partial`), `supervisor` (one process per feed, restart with backoff).
- `workers/osm_sync.py` OSM update **and** monitor in one run. `workers/nightlight.py` NASA LAADS / JPSS.
- `infrastructure/delivery/` hands data to the owning package's internal ingest endpoint (batched, idempotent by unit key).
- `api/` health, run ledger, dead letters, run-now / pause / resume.

**`osm_sync` is built (Overpass monitor, see `docs/OSM_MONITOR.md`).** The control API now needs `INGEST_CONTROL_TOKEN` (Bearer; empty = everything refused except `/health/live`) and has `POST /feeds/{feed}/backfill?days=N&quiet=true`. All internet access goes through `infrastructure/egress.py` (host allow-list).

**Not configured yet (honest stops, never a fake success):** the NASA night-light source (`workers/nightlight.NoSource`) and its owner endpoint. The daily OSM *update* (apply diff, rebuild tiles) is a later part: `OsmSyncFeed(update=...)`. `/health/ready` reports each feed's state.

Run: `python -m ingestion_service.main serve` (control API on :8780 + a supervised process per feed), or
`run-once --feed osm_sync`, `backfill --feed osm_sync --from 2026-11-01 --to 2026-11-05`.
Tests: `PYTHONPATH=src python -m pytest tests` (about 30 tests).
