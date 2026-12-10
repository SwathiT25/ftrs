# Aircraft detection (flight detection)

Aircraft are counted in the satellite pictures of the places you switch on. "Flight" here means **aircraft in a picture**, not ADS-B position feeds.
The model is any YOLO-like box detector (ONNX, TorchScript or an Ultralytics `.pt`). Which places this touches, file by file: `docs/FLIGHT_DETECTION_TOUCHPOINTS.md`.

## What a person does
**Places & regions → Aircraft.**
* **Places**: an administrator switches places on (one by one or selected in bulk). Each daily scan then counts the newest picture of every switched-on place, compares the count with the last
  *clear* count, and raises an in-app alert and one e-mail (the normal alert recipients) when it rises. *Count now* / *Count again* run a count at once.
* **Open a place**: the count over time, the boxes of one count on a satellite map (red = aircraft, amber = under cloud, green = confirmed), and confirm / reject for each box. A rejected box leaves the count.
* **Count a picture**: upload a PNG/JPEG/GeoTIFF (and optionally its world file); boxes are drawn over your picture. Nothing is saved.
* **Settings**: smallest confidence kept, alert rules, what counts as a clear picture.
Alerts show in the bell and in *All alerts → Aircraft counts*, and link to the place.

## Putting your model in
1. Copy the file to `<GEOINT_WEIGHTS_HOST_PATH>/aircraft/` as `model.onnx`, `model.torchscript` or `best.pt` (searched in that order), or set `GEOINT_AIRCRAFT_MODEL` to a path.
2. Give the image the runtime for the file type, as a build argument (empty = nothing extra): `AIRCRAFT_PIP=onnxruntime-gpu` for `.onnx`; `AIRCRAFT_PIP=ultralytics` for a YOLO `.pt`
   (**AGPL-3.0**: check the licence before shipping it to a customer; exporting the model to ONNX or TorchScript avoids it); nothing for TorchScript.
3. Set what the model needs in `.env` (all optional): `GEOINT_AIRCRAFT_LABELS` (class names in the model's order), `GEOINT_AIRCRAFT_IMGSZ` (the size it was trained at), `GEOINT_AIRCRAFT_LAYOUT`
   (`auto` knows YOLOv5/v8/v11-style outputs; a model exported with its own NMS needs `e2e`), `GEOINT_AIRCRAFT_UPSCALE`, `GEOINT_AIRCRAFT_CONF`, `GEOINT_AIRCRAFT_OVERLAP`.
4. Restart the backend. The Aircraft page's top line says whether the model is loaded and, if not, why. Without a model every request is a clear "no model", never a count of zero.

## How it works
```
daily scan (Fortress)  --picture ready-->  flight_detection.service.count_for_scan_item  -->  POST /detect_paths/aircraft  (GPU inference service, same one as change detection)
Count now / Count a picture ------------->  service.start_manual / analyse_upload      -->  POST /detect_paths/aircraft  or  /detect/aircraft (upload)
```
* **Engine** (`geoint/modules/flight_detection`): cuts a picture of any size into overlapping windows, runs the model on each (optionally after up-scaling), drops boxes cut by an inner window edge,
  removes duplicates with one global NMS, maps boxes to lon/lat from the GeoTIFF header or world file, and (when the cloud model is loaded) marks boxes under cloud and reports how much ground was visible.
* **Never an empty "no aircraft" by accident**: no model → HTTP 503 → run status `no_model`; an unreadable picture → `failed`; "none found" is stored together with `visible_percent`.
* **Scan hook**: `daily_scan/application/pipeline.py::_count_aircraft`, right after the picture of a place is ready. It needs no earlier picture, costs nothing for a place that is off, honours pause/cancel,
  and can never fail the change scan (an exception is logged and stored on the aircraft run).
* **Idempotent**: one count per place and picture date (a retried scan item does not count twice); *Count again* replaces it.
* **Alert rules** (settings): the count rose by at least N since the previous clear count (default 1), and/or at least M aircraft are present (default off). The first count of a place is a baseline, never an alert.
  Only pictures from the last 3 days alert (a late scan or a re-count is history). One alert and one e-mail per run, keyed `aircraft:<run>`.
* **Polygon places**: boxes whose centre lies outside the drawn shape are dropped. Boxes without a position (a picture with no georeference) are kept.

## The resolution caveat
The daily scan pictures are zoom-15 Planet tiles, about 4.8 m per pixel at the equator (about 4.1 m at 30°N). A large aircraft (30–70 m) is 8–17 pixels wide; a fighter (about 12 m) is 3. A model trained
on 0.3–1 m imagery will not reach its published accuracy on these pictures. Measure on your own pictures first (the *Count a picture* tab is for that), then tune `GEOINT_AIRCRAFT_UPSCALE`
(2.0 often helps small aircraft), the confidence floor, or fine-tune on our pictures: every confirm / reject on the Aircraft page is a labelled example.
The page warns when an uploaded picture is coarser than 2 m per pixel.

## Data
Tables in the shared operations store (`ops_schema.py`): `monitoring_flight_places` (the switch), `monitoring_flight_settings`, `monitoring_flight_runs` (one per place and picture: status, model and version,
count, visible %, picture size, gaps), `monitoring_flight_detections` (one per box: confidence, lon/lat, pixel box, ring, in-cloud flag, review mark). Detections are database rows only (no files), so
the scan-output retention does not touch them.

## Tests
`geoint/tests/unit/test_flight_engine.py` (windows, decoding, NMS, edge rule, a real TorchScript model through the whole engine, client, inference endpoint), `fortress/tests/test_flight.py` (rules, store,
service, alerts and e-mail, scan step guard, routes, policy coverage), `geoint/tests/unit/test_osm_alerts.py` (aircraft alert rows and the list filter), `frontend/fortress/src/flight/flight.test.ts`.
No scan, no GPU, no real model, no compose stack are used by any test. **Not yet done:** a run against your real model file and real pictures.
