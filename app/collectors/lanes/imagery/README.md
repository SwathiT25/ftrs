# Imagery lane

Runs the SICD `ingestion_service` image as built by its own Dockerfile (it already has a supervisor, ledger,
egress allow-list and control API; kit v2 copied its design). v1.0 changes are deployment-only:
- `HTTPS_PROXY=http://egress:3128` (the code's own allow-list stays as a second layer);
- delivery target `INGEST_*_DELIVERY_BASE_URL` points at the landing relay (see below).

## Pin and local sync (2026-12-08)

`upstream/sicd-ingestion` is imported from `https://github.com/SwathiT25/Fotress_SICD` @ `Dev`
(`d5934bc`, 28/11/2026), path `services/ingestion_service`. That `Dev` head has not moved, but GeoInt's
local copy is newer (passing tests, 158). Four source files and their tests were synced from
`/data/keerthana/Kavin/geoint/services/ingestion_service` into the pin:

- `infrastructure/delivery/http.py` - retry a refused delivery for ~1 min (the owner restarts with us);
- `infrastructure/nightlight/{paths,process}.py`, `workers/nightlight.py` - per-night cloud layer and per-pass products;
  a night with a radiance raster but no QA file and no catalogue row is now measured from the raster
  (finite pixels = accepted cells, their mean) instead of being dropped with an error;
- `tests/unit/test_jpss_download.py` - the pinned copy had a scrubbed test token (`REDACTED`) while the assertion
  still expected the fake token, so one test failed at import time. Not a code bug; the scrub artifact.

Suite after the sync: **170 passed** on the host and inside `geoint-ingest:Dev` (docker).
These edits are local only: re-importing from upstream overwrites them. Push them upstream, then re-import
(`tools/import_lane.sh imagery sicd-ingestion <gitdir> <ref> <url> services/ingestion_service`).

## Sentinel-2 satellite basemap: the internet-facing half (2026-12-08)

The satellite basemap (GeoLibre `satellite_tiles`) used to run on one machine that searched STAC,
downloaded and processed. In Fortress only the part that needs the internet lives here; the
processing (composite, tone map, MBTiles) stays on the app side and reads the same cache folder.

New feed **`sentinel`** in the ingestion service (`GET /feeds` lists it, `POST /feeds/sentinel/run` starts it):

- `infrastructure/sentinel/stac_index.py` - the per-country SQLite STAC cache + spatial index, copied
  from `crawler/stac_client.py` (only the STAC URL became a constructor argument);
- `infrastructure/sentinel/helpers.py` - `tile_bounds_3857`, `block_id_of`, `block_is_done`,
  `load_country_config`, copied from `server/pipeline_runner.py` (that module also imports the whole
  processing stack, which must not be in this image);
- `workers/sentinel_basemap.py` - stages `load_config -> crawl -> report`; it searches Planetary
  Computer for every block that has no `block_<z>_<x>_<y>.mbtiles.done_v2` yet, with cancellation and
  progress on the run bar. One failing block is reported (`partial`), it does not lose the others.

It runs **only when triggered** (`INGEST_SENTINEL_RUN_AT=manual` default); set a `times:...` value to
schedule it. Deployment env (in `imagery.env`):

```
INGEST_SENTINEL_CONFIG=/opt/sentinel/config/sentinel_config.json
INGEST_SENTINEL_COUNTRIES_DIR=/opt/sentinel/data/countries     # <slug>_aoi.geojson + <slug>_blocks.json
INGEST_SENTINEL_CACHE_DIR=/mnt/sentinel-nas/stac-cache          # rw, shared with the processor
INGEST_SENTINEL_BLOCKS_DIR=/mnt/sentinel-nas/tiles_blocks_countries   # ro: the done markers
# optional: INGEST_SENTINEL_STAC_URL, INGEST_SENTINEL_RUN_AT, INGEST_SENTINEL_MAX_CLOUD
```

The shared NAS folder is mounted into this container (cache read-write, blocks read-only). With those
variables unset the feed reports `NotConfigured` on `/health` and nothing runs - it never guesses a path.

Feature tests only: `pytest tests/unit/test_sentinel_basemap.py` -> **9 passed** (helpers, config, the
feed's stages with a fake index, and the STAC cache against a fake Planetary Computer; no network).

## Air-gapped delivery to GeoInt

The collector never reaches the app zone. Two supported wirings:

1. **Fortress V2 (air gap, what Chaisvr runs):**
   `SICD -> imagery-relay:8790 (crawler) -> landing_imagery.imagery_in.units (landing DB) -> imagery_forward (app side) -> GeoInt backend /internal/v1/...`
   - collector: `INGEST_DELIVERY_BASE_URL=http://imagery-relay:8790`, `INGEST_DELIVERY_TOKEN=<shared>`
   - relay: landing DB credentials (`collector_imagery` role) + the same `INGEST_DELIVERY_TOKEN`
   - forwarder: landing `PG*`, control DB, `OWNER_TOKEN` (the GeoInt side token)
   - GeoInt: `GEOINT_INGEST_TOKEN` (= `OWNER_TOKEN`), `GEOINT_INGEST_CONTROL_TOKEN`
2. **Same host (no air gap):** `INGEST_DELIVERY_BASE_URL=http://backend:8765` with
   `INGEST_DELIVERY_TOKEN=$GEOINT_INGEST_TOKEN`, i.e. what GeoInt's own compose does.

The unit contract is the same either way: `POST /internal/v1/ingest/<endpoint>` with
`{"units": [{"key": ..., "payload": {...}}]}`, idempotent by endpoint + key; reference documents come from
`GET /internal/v1/...` (`osm/watch-areas`, `nightlight/known-nights`, `imagery/known-mosaics`,
`imagery/known-annotations`).

## What the collector can touch (permissions)

| | Collector side | GeoInt ingest (app) |
|---|---|---|
| NAS pictures / annotations | mounted read-only | mounted read-only |
| Night-light folder | writable (processed nights, qa) | writable in the dev compose; read-only from GeoInt |
| Internet | Fortress egress gateway only (squid allow-list) | its own `ingest-egress` network |
| GeoInt backend | **no** - relay only, no app credential | yes (`ingest-link`, internal) |
| Database | landing DB (its lane role) | none (it never writes GeoInt's DB) |
| Hardening | `read_only`, `cap_drop: ALL`, `no-new-privileges`; relay 128 MB, no caps | `read_only`, `cap_drop: ALL`, `no-new-privileges`, `pids_limit: 256` |

The collector is at least as restricted as GeoInt's own ingest, and it has no route to the app zone.

## Bounded download test (never more than 100 images)

The NASA download is off by default (`INGEST_NIGHTLIGHT_ACQUIRE=off`) and needs Earthdata credentials.
Once the `fetch_known` stage reaches the owner, trigger one night / one satellite / one product:

```json
{"dates": ["2026-12-07"], "limit": 1, "acquire": true, "mode": "download",
 "satellites": ["NOAA21"], "products": ["dnb"], "process": false, "dry_run": true}
```

`POST /feeds/nightlight/run` with that body, then again without `dry_run`. `limit` is capped by the
feed (max 5000 nights, but each night is a handful of granules), so start at 1 night.
