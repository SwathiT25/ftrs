"""flight_detection (engine): find aircraft in satellite pictures. Customer-neutral; an area and a date in, detections out.

NOT ADS-B (live position feeds are SNSF's own flight service). Same shape as change_detection: pictures come from the imagery
module, the model runs on the GPU worker, the result is evidence (what was found, with which model, where there was no picture).
The Fortress `flight_detection` add-on decides which places to run it for and what to do with the results.

STATUS: built. `infrastructure/engine.py` runs a YOLO-like model (ONNX, TorchScript or Ultralytics) over a picture of any size (windows, edge rule, NMS, optional up-scaling);
`infrastructure/client.py` is the detector other code uses (it asks the GPU inference service, `POST /detect_paths/aircraft`, the same service change detection uses).
Without a model file the service answers 503 and the detector raises DetectorNotConfigured: it never returns an empty result that would read as "no aircraft".
Pictures: `application.run_flight_detection`; geometry: `domain/geometry.py`; settings: `infrastructure/config.py` (GEOINT_AIRCRAFT_*).
"""
