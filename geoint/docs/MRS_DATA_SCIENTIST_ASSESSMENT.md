# GeoInt · Fortress (Medium Resolution) — Satellite Data Scientist Assessment

> **Perspective:** Satellite Data Scientist evaluating **Medium-Resolution Satellite Imagery (MRS)** capabilities, scientific rigor, operational UX, known bugs/tech debt, and high-impact roadmap items for both **Analysts (Users)** and **Administrators (Admins / MLOps)**.

---

## 1. Executive Summary

GeoInt · Fortress provides a strong, security-hardened operational platform for medium-resolution monitoring:
- **Strengths:** Clean separation of platform (`geoint`) and customer (`fortress`) modules; strict role- and sector-scoped data access; GPU-accelerated change detection (`mccanet`) with cloud masking; human-in-the-loop polygon review & correction capture; isolated `ingest` container; and verified DuckDB backups.
- **Primary Scientific Gaps:** Medium-resolution imagery in GeoInt is **3-band RGB** (Red, Green, Blue — no NIR or SWIR bands, so NIR/SWIR indices such as NDVI, NDWI, or NBR are not applicable). Within that 3-band RGB constraint, the current MRS workflow is still **binary change-mask centric**: analysts lack **RGB-native vegetation/surface indices** (ExG, VARI, GLI, NGRDI), **radiometric/histogram normalization** across dates, quantitative change-driver attribution, co-registration RMSE diagnostics on automated runs, and confidence calibration. Admins lack model performance feedback loops (precision/recall from Corrections), Planet quota/cost telemetry, and automated data-drift/cloud-bias monitoring.

---

## 2. Current Capabilities Assessment

### 2.1 User / Analyst Perspective

| Area | What Works Well Today | Scientific / Operational Limitation |
|---|---|---|
| **Imagery & Timeline** | Mosaic Timeline + Dual View / Swipe + 2D/3D map + DuckDB-WASM SQL & Vector tools. | 3-band RGB imagery only (no NIR/SWIR); lacks RGB-native index overlays (ExG, VARI, GLI, NGRDI) and cross-date histogram matching / percentile stretch presets. |
| **Change Detection** | Automated `before` vs `after` comparison with cloud mask and minimum changed area (`≥ 500 m²`) filtering. | Binary change polygons without per-polygon confidence scores, change-type classification (vegetation vs construction vs water), or uncertainty bounds. |
| **Review & Correction** | Interactive polygon editor (`Kept / Edited / Removed / Added`), brightness/contrast/gamma/sharpen controls, label key, notes, ZIP/GeoJSON/Shapefile export. | No side-by-side multi-date (>2 dates) filmstrip inside the review viewer to distinguish true structural change from phenology/shadow/snow. |
| **Trend Analysis** | Place-wise and live-drawn AOI trend graphs synchronized with timeline dates. | Limited to available summary metrics; no seasonal baseline / anomaly z-score decomposition or cloud-free pixel percentage overlay on the trend chart. |
| **Georeferencing** | Manual GCP placement for unlocated uploads with RMSE gate (`FORTRESS_GEOREF_MAX_RMSE_PX=6`). | Automated daily/manual Planet/mosaic pairs do not surface co-registration residual metrics to the analyst during false-positive triage. |
| **OSM & Flight Fusion** | OSM border monitor (tag/XML diffs) and aircraft detection on airfields/uploads. | No cross-layer fusion (e.g. automatically flagging MRS change polygons that overlap new OSM road/building edits or fall inside airfield aprons). |

### 2.2 Admin / MLOps Perspective

| Area | What Works Well Today | Operational / MLOps Limitation |
|---|---|---|
| **Access & Governance** | Granular RBAC (`User`, `OSM analyst`, `Admin`, `Super admin`, custom profiles), sector grants with expiry, step-up password confirmation for auto-scan, audit trail. | No read-only "Data Scientist / QA Evaluator" built-in role preset for reviewing corrections without full user/scan admin privileges. |
| **Scan Orchestration** | Preflight checks, date-window guard (`FORTRESS_MAX_COMPARE_DAYS`), pause/resume/cancel, concurrency tuning (`FORTRESS_CD_CONCURRENCY`, `FORTRESS_SCAN_WORKERS`). | No Planet API tile/quota consumption dashboard or cost estimator before running large border corridor scans. |
| **Human-in-the-Loop Data** | Corrections page exports `Excel` and `JSON Lines` of kept/edited/removed/added polygons. | Exported corrections are not automatically summarized into **Precision / Recall / IoU / False-Positive Rate per place or season** inside Administration. |
| **Storage & Scaling** | Separate `geoint-backend-mrs` and `geoint-backend-nl` containers, isolated `ingest` container, automated nightly DuckDB backups. | DuckDB single-writer architecture requires careful write-lock discipline when scaling concurrent scan workers and API writes. |

---

## 3. Observed Bugs, Warnings & Technical Debt (Codebase Audit)

The following concrete issues were directly observed in the current repository and test/runtime output:

1. **Invalid Escape Sequence (`SyntaxWarning`) in NAS Scanner**
   - **Location:** [scanner.py](file:///data/keerthana/Kavin/geoint_snsf/services/satellite_imagery_service/fortress/src/fortress/modules/imagery/ingestion/application/scanner.py#L119)
   - **Symptom:** `SyntaxWarning: invalid escape sequence '\{'` during `compileall` / import.
   - **Fix:** Use a raw docstring (`r"""..."""`) or escape the brace cleanly.

2. **Deprecated `shapely.ops.transform()`, `Affine *`, and `datetime.utcnow()` Calls**
   - **Locations:**
     - [overlap.py](file:///data/keerthana/Kavin/geoint_snsf/services/satellite_imagery_service/fortress/src/fortress/modules/imagery/places/domain/overlap.py#L69) (`shapely.ops.transform` deprecation warning)
     - [imagery_upload.py](file:///data/keerthana/Kavin/geoint_snsf/services/satellite_imagery_service/fortress/src/fortress/modules/imagery/uploads/application/imagery_upload.py#L358) (`Affine * tuple` `PendingDeprecationWarning`, should use `@`)
     - `test_analysis_unlocated.py` (`datetime.utcnow()` deprecation warning; should use `datetime.now(timezone.utc)`)
   - **Impact:** Thousands of deprecation warnings in test logs (`14,800+` across Fortress tests) and future breakage on Shapely / Affine / Python upgrades.

3. **Smoke Suite Skips Authenticated Flows by Default**
   - **Location:** `tools/smoke.py` (observed via `tools/geoint.sh smoke`)
   - **Symptom:** `[skip] sign-in checks: set SMOKE_USER / SMOKE_PASSWORD` — unauthenticated smoke checks pass (`6 passed`), leaving authenticated MRS endpoints (`/fortress/scan/status`, `/fortress/locations`, `/mosaics/*`) untested in standard post-deploy smoke runs unless credentials are manually injected.

4. **Test Runner (`tools/run-tests.sh fortress`) Memory/Output Buffering**
   - **Symptom:** Running the full 532-test Fortress suite via `tools/run-tests.sh fortress` (which reinstalls `fortress-sicd` inside `docker run` and buffers output through `tail -25`) was observed exiting with code `137` in constrained runs, whereas invoking `pytest` directly in `geoint-backend-test:test` completes cleanly (`532 passed in 690.40s`).

---

## 4. Recommended Feature Roadmap (What Makes MRS Best-in-Class)

### 4.1 High-Impact Features for Analysts (Users)
1. **3-Band RGB Visual Indices & Radiometric Normalization**
   - Since MRS imagery has **3 bands (R, G, B)**, add one-click RGB-native indices — **ExG (`2G - R - B`)**, **VARI (`(G - R) / (G + R - B)`)**, **GLI (`(2G - R - B) / (2G + R + B)`)**, and **NGRDI (`(G - R) / (G + R)`)** — plus **cross-date histogram matching / CLAHE normalization** in Layer Properties & Compare Viewer to separate real ground disturbance from illumination/haze shifts.
2. **Multi-Date Filmstrip in Review Viewer (T-2, T-1, T, T+1)**
   - Allow analysts to scrub 3–5 surrounding acquisitions inside the Review modal to immediately rule out transient clouds, agricultural tilling, or shadow artifacts.
3. **Per-Polygon Confidence & Change-Driver Tags**
   - Surface model probability (`0.0–1.0`) and heuristic land-cover transition tags (e.g., *Bare Soil → Built-up*, *Vegetation → Cleared*, *Water Boundary Shift*) on every detected feature.
4. **MRS ↔ OSM Cross-Verification Badge**
   - Automatically tag detected MRS change polygons that intersect recent OSM changesets in the same AOI (*"Explained by OSM edit"* vs *"Unmapped change"*).
5. **Cloud-Free Coverage & Sun-Geometry Metadata**
   - Display cloud %, valid-pixel %, solar azimuth/elevation, and off-nadir angle on timeline dates so analysts understand shadow shifts before raising alerts.

### 4.2 High-Impact Features for Admins & MLOps
1. **Model Performance Dashboard (from Corrections)**
   - Automatically compute **Precision, False-Positive Rate, Kept/Edited/Removed/Added ratios, and per-region error rates** from the `Corrections` table to guide threshold tuning (`change_threshold`, `min_changed_area_sq_m`).
2. **Threshold Sandbox / Dry-Run Preview**
   - Let Admins test a new `change_threshold` or `min_changed_area_sq_m` on historical runs in read-only mode and preview how alert volume would change before saving live settings.
3. **Sensor & Quota Telemetry**
   - Track Planet API tile requests, download latency, failure rates, and estimated monthly quota usage per border corridor and place group.
4. **Automated Co-Registration & Data Quality Alerts**
   - Compute sub-pixel shift / SSIM quality checks between `before` and `after` mosaics and flag misaligned pairs before running GPU change detection (preventing whole-border false-positive storms).
5. **Zero-Warning CI Gate**
   - Clean up `SyntaxWarning` and Shapely/Affine/UTC deprecation warnings and enforce `-W error::SyntaxWarning` in `tools/run-tests.sh`.
