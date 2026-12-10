# SNSF Revamp: Progress, Current State & Next Steps

**Location:** `<repo>` (Branch `snsf-revamp` / `snsf-fortress-copy`, dev copy with no git remotes)  
**Architecture Reference:** [RESTRUCTURE_PLAN.md](file:///data/keerthana/Kavin/geoint_snsf/docs/RESTRUCTURE_PLAN.md)  
**Last Updated:** 2026-11-24  

---

## 1. Safety Rules & Operational Posture

- **Dev Environment Only:** Work takes place strictly in this copy (`/data/keerthana/Kavin/geoint_snsf`). The production stack (`geoint-fortress-*`, port `:8096`) remains untouched and isolated.
- **No Git Remotes:** The repository copy has no upstream remotes to eliminate any accidental push risks.
- **Dev Stack Active on Port :8196:** Running project `geoint_test` at `http://<server>:8196`. Verified healthy with preflight 0 failures, SNSF sign-in 0 failures, `/sidecar/health` OK, and customer cockpit UI 200 OK.
- **Rollback Points:** Pinned tags `pre-fortress-move` and `pre-snsf-revamp` (commit `a14267d`), with tarball snapshots preserved in `../geoint_snsf_backups/`.

---

## 2. Completed Milestones (Steps 1–5 Verified)

| Step | Milestone | Implementation Summary | Verification Status |
|---|---|---|---|
| **Step 1** | **Package & Service Separation** | Re-laid out into `services/satellite_imagery_service/{geoint, fortress}`. Renamed packages `satellite_imagery_service` -> `geoint`, `fortress_sicd` -> `fortress`. Preserved customer id `fortress_sicd`. | Route inventory test 100% identical; API parity preserved. |
| **Step 2** | **Ingestion Service Isolation** | Created independent `services/ingestion_service` with run ledger, scheduling, retries, idempotent delivery, dead-letter store, and pipeline stubs (`osm_sync`, `nightlight`). | 13/13 unit tests passed. |
| **Step 3** | **Dual-Role Process Model** | Introduced `GEOINT_ROLE=all|web|worker` support so API serving (`web`) and heavy background execution (`worker`) can be split cleanly into separate containers. | 7/7 process model tests passed. |
| **Step 4** | **SNSF Clean Module Layering** | Re-layered modules into `api/`, `application/`, `domain/`, `infrastructure/`. Added engine contracts for `flight_detection`, `nightlight`, and `osm`. | 5/5 contract tests passed. |
| **Step 5** | **Dev Stack Live Deployment** | Dev stack rebuilt from local tree and deployed to port `:8196`. Verified all browser flows: sign-in, places list, mosaic timeline, trend analysis (3 observations for Changji Air Base), real alert lists (755 unread), and border scans. | 0 failures; 0 5xx responses. |

### Verification Test Matrix (Current Baseline):
- **GeoInt backend suite:** 560 passed, 21 skipped, 0 failed.
- **Fortress backend suite:** 376 passed, 0 failed.
- **Ingestion service suite:** 13 passed, 0 failed.
- **Frontend test suite:** 273 passed, 0 failed; `tsc -b` clean.
- **Total:** 1,222 automated tests passing cleanly.

---

## 3. Updated Target Architecture: Shared Foundation & Domain Modules

The approved architectural evolution ([RESTRUCTURE_PLAN.md](file:///data/keerthana/Kavin/geoint_snsf/docs/RESTRUCTURE_PLAN.md)) refines the module organization into a cohesive, domain-driven structure:

1. **`imagery/` as the Shared GIS Foundation:**  
   Consolidates all reusable, domain-agnostic geospatial computation into a single foundation module:
   - `gis/`: Spatial math, bounding boxes, distance/area calculators.
   - `geoprocessing/`: Complex algorithms, WhiteboxTools / Sedona operators.
   - `raster_processing/`: Band math, color correction, nodata handling, filtering.
   - `vector_processing/`: Geometry validation, buffering, polygon simplification.
   - `clipping/`: Masking and clipping rasters and vectors to AOI boundaries.
   - `reprojection/`: On-the-fly and batch coordinate transformations.
   - `stitching/`: Seamless image alignment, feathering, blending.
   - `mosaics/`: Mosaic tile synthesis, catalog resolution, pyramid generation.
   - `tiling/`: XYZ / TMS / PMTiles tile cutting.
   - `geometry/`, `spatial_indexing/`, `coordinate_systems/`, `validation/`, `cloud_store/`, `bundles/`.

2. **Domain Modules Beside `imagery/`:**
   - **`medium_resolution/`**: Owns optical satellite analysis (Sentinel-2, PlanetScope), encapsulating `change_detection/` (MCCA-Net, BiT, etc.), `flight_detection/` (airfield aircraft detection), plus domain `scans/`, `store/`, `trend_analysis/`, `alerts/`, and `reports/`.
   - **`nightlight/`**: Owns VIIRS / Black Marble analysis, encapsulating `raster_analysis/`, `intensity_analysis/`, `anomaly_detection/`, `scans/`, `store/`, `trend_analysis/`, `alerts/`, and `reports/`.
   - **`osm/`**: Owns OpenStreetMap vector tracking, encapsulating `sync/`, `diff_processing/`, `change_detection/`, `spatial_analysis/`, `scans/`, `store/`, `trend_analysis/`, `alerts/`, and `reports/`.
   - **`assistant/`**: Owns geospatial conversational intelligence, encapsulating `chat_store/`, `llm/`, `embeddings/`, `tools/`, `conversations/`, and the `satellite_query` capability.

3. **Mirrored Fortress Customer Layer:**
   Fortress modules mirror the domain structure for customer places, monitoring rules, review cockpits, and reports (`fortress/modules/{imagery, medium_resolution, nightlight, osm}`) alongside customer operations (`daily_scan`, `places`, `uploads`, `retention`, `maintenance`, `border_blocks`, `policy`, `assistant_tools`).

---

## 4. Current State vs. Target State Mapping

| Target Module | Current Files in Codebase | Transition Action Required |
|---|---|---|
| **`geoint/modules/imagery`** | • `geoint/modules/imagery/*` (`aoi_shapes`, `bundle`, `clip`, `cloud_store`, `planet_adapter`, `roots`)<br/>• `geoint/modules/geoprocessing/*` (`vector_ops`, `conversion`, `raster`, `vector`, `postgis`, `whitebox`, `runtime`, `sedona_ops`)<br/>• `geoint/modules/imagery/mosaics/*` (`schemas`, `service`, `routes`)<br/>• `geoint/modules/photogrammetry/*` (`client`, `routes`) | Consolidate `geoprocessing`, `mosaics`, and `photogrammetry` under `imagery/`. Structure into explicit sub-packages: `gis`, `raster_processing`, `vector_processing`, `clipping`, `reprojection`, `stitching`, `mosaics`, `tiling`, `spatial_indexing`. |
| **`geoint/modules/medium_resolution`** | • `geoint/modules/change_detection/*` (`models/`, `client`, `inference`, `cloud_detection`, `geo_alignment`, `outputs`, `postprocessing`)<br/>• `geoint/modules/flight_detection/*` (`engine`, `backends`, `client`, `config`, `geometry`, `facade`)<br/>• Portions of `geoint/modules/alerts/*`<br/>• Portions of `geoint/modules/trend_analysis/*`<br/>• Portions of `geoint/modules/store/*` | Create parent domain module `medium_resolution/`. Move `change_detection` and `flight_detection` as dedicated sub-engines. Integrate optical change scans, domain store, trends, and alerts. |
| **`geoint/modules/nightlight`** | • `geoint/modules/nightlight/*` (initial contracts and layer stubs) | Expand into full domain pipeline: `scans/`, `store/`, `raster_analysis/`, `intensity_analysis/`, `anomaly_detection/`, `trend_analysis/`, `alerts/`, `reports/`. Connect to VIIRS ingestion feed. |
| **`geoint/modules/osm`** | • `geoint/modules/osm/*` (tileserver proxy, initial domain stubs) | Expand into complete vector change pipeline: `scans/`, `store/`, `sync/`, `diff_processing/`, `change_detection/`, `spatial_analysis/`, `trend_analysis/`, `alerts/`, `reports/`. |
| **`geoint/modules/assistant`** | • `geoint/modules/assistant/*` (`chat_store`, `llm`, `agent`, `pipeline`, `tools`, `coords`, `routes`) | Reorganize into `chat_store/`, `llm/`, `embeddings/`, `tools/`, and `conversations/`. Provide the `satellite_query` capability endpoint. |
| **`fortress/modules/*`** | • `fortress/modules/{daily_scan, change_detection, flight_detection, osm, nightlight, places, uploads, retention, border_blocks, maintenance, mosaics, feeds, alerts, ingestion}` | Realign customer monitoring into `fortress/modules/{imagery, medium_resolution, nightlight, osm}` mirroring GeoInt, while maintaining the customer operations modules. |
| **`ingestion_service`** | • `ingestion_service/src/ingestion_service/*` (`runner/`, `workers/`, `platform/`, `api/`) | Implement typed delivery clients (`infrastructure/delivery/`) that POST directly to GeoInt's `/internal/v1/ingest/*` endpoints. |

---

## 5. Phased Transition Plan & Checklist

> [!IMPORTANT]
> To guarantee zero downtime and prevent test breakage, restructuring will proceed incrementally. Each step must pass the full 1,222-test regression gate before proceeding to the next.

- [ ] **Phase 1: Consolidate Shared Imagery Foundation (`geoint/modules/imagery`)**
  - [ ] Create sub-packages under `imagery/`: `gis/`, `raster_processing/`, `vector_processing/`, `clipping/`, `reprojection/`, `stitching/`, `mosaics/`, `tiling/`, `spatial_indexing/`.
  - [ ] Relocate GIS algorithms from `geoprocessing/` and `mosaics/` into their respective `imagery/` sub-packages.
  - [ ] Provide backward-compatible import shims in `geoint.modules.imagery.api.routes` and `geoint.modules.imagery.mosaics`.
  - [ ] Verify test suite passes (`pytest tests/`).

- [ ] **Phase 2: Establish Medium Resolution Domain Module (`geoint/modules/medium_resolution`)**
  - [ ] Create `geoint/modules/medium_resolution/` with `api/`, `application/`, `domain/`, `infrastructure/`.
  - [ ] Move `change_detection` and `flight_detection` as sub-engines under `medium_resolution/`.
  - [ ] Consolidate optical scan workflows, observations store, trends, and alert generation.
  - [ ] Provide backward-compatible shims for existing callers.
  - [ ] Verify change detection and flight detection tests pass.

- [ ] **Phase 3: Deepen Nightlight & OSM Domain Workflows**
  - [ ] Implement VIIRS calibration, radiance delta, and blackout detection in `nightlight/`.
  - [ ] Implement OSC diff parsing, feature delta extraction, and proximity analysis in `osm/`.
  - [ ] Verify standalone domain unit tests pass.

- [ ] **Phase 4: Mirror Fortress Domain Add-ons**
  - [ ] Group Fortress change review and flight monitoring under `fortress/modules/medium_resolution/`.
  - [ ] Group Fortress place radiance statistics under `fortress/modules/nightlight/`.
  - [ ] Group Fortress watched place OSM events under `fortress/modules/osm/`.
  - [ ] Align customer mosaic and clipping logic under `fortress/modules/imagery/`.
  - [ ] Verify all 376 Fortress tests pass and `test_import_boundaries.py` is clean.

- [ ] **Phase 5: Ingestion Service Delivery & GeoInt Ingest Endpoints**
  - [ ] Implement `/internal/v1/ingest/{source}` endpoints on `satellite_imagery_service` (web).
  - [ ] Implement typed delivery clients in `ingestion_service/infrastructure/delivery/`.
  - [ ] Verify end-to-end delivery from ingest runner to GeoInt domain stores.

- [ ] **Phase 6: Multi-Container Deployment & Database Migration**
  - [ ] Transition development database from DuckDB to PostGIS schema-per-module layout.
  - [ ] Deploy separate `web`, `worker`, and `ingest` containers.
  - [ ] Run 200-user concurrency benchmark to verify zero deadlock.

---

## 6. How to Verify & Test the System

### Run Backend Unit & Integration Tests:
```sh
S=/data/keerthana/Kavin/geoint_snsf/services/satellite_imagery_service

# Run GeoInt tests (unit, integration, access, contract)
docker run --rm --tmpfs /tmp:exec -v $S:/svc:ro -e HOME=/tmp -e GEOINT_ACCESS_MODE=off \
  -e GEOINT_MASTER_DB_PATH=/tmp/m.duckdb -e GEOINT_MOSAIC_DB_PATH=/tmp/m.duckdb \
  -e FORTRESS_PUBLIC_BASE_URL=http://x -e GEOINT_CUSTOMER_DATA_DIR=/tmp/cust \
  -e PYTHONPATH=/svc/geoint/src:/svc/fortress/src --entrypoint sh geoint-backend-test:local -c \
  'pip uninstall -y fortress-sicd; cp -r /svc/fortress /tmp/f && pip install --no-deps --no-build-isolation -q /tmp/f;
   cd /svc/geoint && python -B -m pytest tests/unit tests/integration tests/access tests/contract -q -p no:cacheprovider'

# Run Fortress tests
docker run --rm --tmpfs /tmp:exec -v $S:/svc:ro -e HOME=/tmp -e GEOINT_ACCESS_MODE=off \
  -e GEOINT_MASTER_DB_PATH=/tmp/m.duckdb -e GEOINT_MOSAIC_DB_PATH=/tmp/m.duckdb \
  -e FORTRESS_PUBLIC_BASE_URL=http://x -e GEOINT_CUSTOMER_DATA_DIR=/tmp/cust \
  -e PYTHONPATH=/svc/geoint/src:/svc/fortress/src --entrypoint sh geoint-backend-test:local -c \
  'pip uninstall -y fortress-sicd; cp -r /svc/fortress /tmp/f && pip install --no-deps --no-build-isolation -q /tmp/f;
   cd /svc/fortress && python -B -m pytest tests -q -p no:cacheprovider'

# Run Ingestion Service tests
docker run --rm --tmpfs /tmp:exec -v $S/../ingestion_service:/svc:ro -e HOME=/tmp \
  -e PYTHONPATH=/svc/src --entrypoint sh geoint-backend-test:local -c \
  'cd /svc && python -B -m pytest tests -q -p no:cacheprovider'
```

### Dev Stack Inspection & Guard:
```sh
cd /data/keerthana/Kavin/geoint_snsf
tools/dev.sh status          # View dev (:8196) vs prod (:8096) status
tools/dev.sh guard           # Verify safety guard prevents touching production
tools/dev.sh logs backend    # View live backend logs
```


## 2026-11-24: medium_resolution grouping + night light

* **Backup first:** git tag `pre-msr-nightlight-revamp-20261124-1701` (working tree incl. the uncommitted OSM work) and `geoint_snsf_backups/pre-msr-nightlight-revamp_source_20261124-1701.tgz`.
* **Medium-resolution move (done, verified):** geoint `modules/mosaics` -> `modules/imagery/mosaics`; `modules/{change_detection,flight_detection}` -> `modules/medium_resolution/`; fortress `modules/{change_detection,flight_detection}` -> `modules/medium_resolution/`. Fortress `modules/mosaics` stays (customer catalog). Before/after: geoint 581 passed (21 skipped), fortress 486, ingestion 97; route table identical (only endpoint dotted names changed). The mover is a one-off script (git mv + AST-aware relative-import rewrite); the old dotted paths no longer exist.
* **Night light (built, not deployed):** see `NIGHTLIGHT.md`. After: geoint 595, fortress 499, ingestion 104, frontend 327.
