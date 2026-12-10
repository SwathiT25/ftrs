# Aircraft detection: every place it was added

Paths are relative to the repository root. `SIS` = `services/satellite_imagery_service`. **New** = file created for this feature, **Changed** = existing file edited.

## 1. Detection engine (geoint, customer-neutral)
| What | File | Notes |
|---|---|---|
| Pure geometry: windows, letterbox, YOLO decoding (v5 / v8 / v8t / e2e), NMS, world-file and GeoTIFF georeferencing, pixel to lon/lat | **New** `SIS/geoint/src/geoint/modules/flight_detection/domain/geometry.py` | numpy only |
| Detection / result types: box, ring, in-cloud flag, visibility, picture size, `Found` | **Changed** `.../flight_detection/domain/__init__.py` | old fields kept (contract tests still pass) |
| Orchestration keeps visibility and picture size | **Changed** `.../flight_detection/application/__init__.py` | |
| Settings from the environment (`GEOINT_AIRCRAFT_*`), model file search | **New** `.../flight_detection/infrastructure/config.py` | |
| Model backends: ONNX, TorchScript, Ultralytics (chosen by file type, imported lazily) | **New** `.../flight_detection/infrastructure/backends.py` | |
| Windowed engine over a picture of any size | **New** `.../flight_detection/infrastructure/engine.py` | |
| `InferenceDetector` (asks the GPU service; count, health, upload) | **New** `.../flight_detection/infrastructure/client.py` | |
| Exports | **Changed** `.../flight_detection/infrastructure/__init__.py`, `.../flight_detection/__init__.py` (docstring: status is now "built") | |
| Facade a customer calls through | **New** `.../flight_detection/application/facade.py` and `SIS/geoint/src/geoint/sdk/core/flight_detection.py` | keeps the "customer imports only the SDK" rule |

## 2. GPU inference service (the one change detection already uses)
| What | File |
|---|---|
| `POST /detect_paths/aircraft` (picture on disk), `POST /detect/aircraft` (upload), model loading at startup (never fatal), `/health` reports the `aircraft` model, cloud mask reused for visibility and in-cloud boxes, same bounded GPU slots as change detection | **Changed** `SIS/geoint/src/geoint/modules/change_detection/infrastructure/inference.py` |

## 3. Storage
| What | File |
|---|---|
| Four tables: `monitoring_flight_places`, `_settings`, `_runs`, `_detections` | **Changed** `SIS/geoint/src/geoint/modules/store/infrastructure/ops_schema.py` |
| Removing a place also removes its aircraft rows | **Changed** `SIS/fortress/src/fortress/api/routes.py` (`_remove_location`) |

## 4. Fortress add-on (`SIS/fortress/src/fortress/modules/flight_detection/`, all **New**)
`domain/rules.py` (settings, alert rules) · `infrastructure/store.py` (reads/writes) · `application/service.py` (scan hook, manual count, alerts, e-mail, upload) · `api/routes.py` (`/fortress/flight/*`) · `api/policy.py` (who may call what)
* Registered in **Changed** `SIS/fortress/src/fortress/module.py` (router and route policies).

## 5. Daily scan
| What | File |
|---|---|
| `_count_aircraft` step right after a place's picture is ready (before the baseline step, so it also runs when no baseline exists); progress message "Counting aircraft in …" / "Counted N aircraft" | **Changed** `SIS/fortress/src/fortress/modules/daily_scan/application/pipeline.py` |

## 6. Alerts (bell, list, e-mail)
| What | File |
|---|---|
| `create_notice_alert_record` (generic notice row, now used by OpenStreetMap and aircraft alerts), `AIRCRAFT_SOURCE`, list filter, `kind=aircraft`; places with a real id so people scoped to places see their own | **Changed** `SIS/geoint/src/geoint/modules/alerts/application/service.py`, `.../alerts/api/routes.py` |
| E-mail: the existing `send_notice_email` (same recipients and SMTP as every alert) | used from `.../flight_detection/application/service.py` |
| Bell, alert dialog, All-alerts list/filter | **Changed** `frontend/fortress/src/components/AlertsBell.tsx`, `AlertDetailDialog.tsx`, `AllAlertsDialog.tsx`, `frontend/fortress/src/lib/alerts.ts`, `frontend/fortress/src/types/alerts.ts` |

## 7. Screens (`frontend/fortress/src/flight/`, all **New**)
`flight.ts` (client and plain logic) · `AircraftPage.tsx` (places, switches, bulk, count now) · `PlaceAircraft.tsx` (map with boxes, count over time, confirm/reject) · `PictureCheck.tsx` (upload a picture) · `AircraftSettings.tsx`
* Registered in **Changed** `frontend/fortress/src/index.ts` (admin page "Aircraft" under Places & regions, `Plane` icon).

## 8. Configuration and build (nothing here starts or builds anything by itself)
| What | File |
|---|---|
| `AIRCRAFT_PIP` build argument (default empty = image unchanged): `onnxruntime-gpu` / `ultralytics` | **Changed** `SIS/geoint/Dockerfile`, `docker-compose.yml` |
| Optional extras `aircraft-onnx`, `aircraft-ultralytics` | **Changed** `SIS/geoint/pyproject.toml` |
| `GEOINT_AIRCRAFT_*`, `FORTRESS_FLIGHT_MAX_UPLOAD_MB` documented | **Changed** `.env.example` |
| Model file location: `<GEOINT_WEIGHTS_HOST_PATH>/aircraft/` (the existing read-only weights mount) | no change |

## 9. Tests (all use fakes: no GPU, no real model, no scan, no compose)
**New** `SIS/geoint/tests/unit/test_flight_engine.py`, `SIS/fortress/tests/test_flight.py`, `frontend/fortress/src/flight/flight.test.ts`.
**Changed** `SIS/geoint/tests/unit/test_osm_alerts.py` (aircraft alert rows), `SIS/geoint/tests/integration/test_route_inventory.py` (the 12 new routes, deliberate), `SIS/geoint/tests/unit/test_customer_loader.py` (router list).

## 10. Documentation
**New** `docs/FLIGHT_DETECTION.md`, this file.

## Checked and deliberately NOT changed
| Place | Why |
|---|---|
| Front-end proxy (`frontend/geoint/docker/nginx.conf`) | `/fortress/` is already proxied with a 22 GB body limit and 1 h timeouts; the new routes live under it |
| Access permissions catalogue / role templates | existing permissions are reused: view = `geoint.changes.view`, review = `geoint.changes.review`, upload check = `geoint.changes.compare`, switches/settings = `geoint.scan.configure` (administrators), count now = `geoint.scan.run` (administrators) |
| Border-corridor scans and the operation run-summary e-mail | border blocks are not places here (not listed, never switched on); the summary e-mail covers border operations only |
| Assistant chatbot data catalogue (`assistant/domain/semantic_layer.py`) | it reads a separate `geoint_*` projection of the master database; a view over the aircraft tables needs that projection first, so "how many aircraft at X?" is not available in the chatbot yet |
| Trend analysis, scan-output retention / purge | aircraft results are database rows (no files to expire); the count timeline lives on the Aircraft page |
| OpenStreetMap monitor / ingestion service | unrelated (aircraft come from our own pictures, not from a feed) |
