"""Aircraft detection engine: windows, YOLO decoding, NMS, edge rule, georeferencing, backends, the detector client and the inference endpoint. No GPU, no real model."""
from __future__ import annotations

from datetime import date

import cv2
import httpx
import numpy as np
import pytest
from PIL import Image

from geoint.modules.medium_resolution.flight_detection.application import run_flight_detection
from geoint.modules.medium_resolution.flight_detection.domain import Detection, DetectorNotConfigured, Found, Picture
from geoint.modules.medium_resolution.flight_detection.postprocessing import rot_nms as g
from geoint.modules.medium_resolution.flight_detection.models import yolo_obb as backends; from geoint.modules.medium_resolution.flight_detection.infrastructure import client; from geoint.modules.medium_resolution.flight_detection.infrastructure import config
from geoint.modules.medium_resolution.flight_detection.engine.detector import AircraftEngine


# ---------------------------------------------------------------------------------------------- windows + letterbox
def test_windows_cover_every_pixel_end_flush_and_small_pictures_are_one_window():
    for w, h in ((1500, 1000), (640, 640), (700, 300), (100, 100)):
        ws = g.tile_windows(w, h, 640, 0.25)
        cover = np.zeros((h, w), bool)
        for x0, y0, x1, y1 in ws:
            cover[y0:y1, x0:x1] = True
        assert cover.all() and all(x1 <= w and y1 <= h for _, _, x1, y1 in ws)
    assert g.tile_windows(100, 100, 640, 0.25) == [(0, 0, 100, 100)]
    assert g.window_starts(1500, 640, 480)[-1] == 860


def test_letterbox_roundtrip_returns_boxes_to_window_pixels():
    img = np.zeros((300, 600, 3), np.uint8)
    x, scale, px, py = g.letterbox(img, 640)
    assert x.shape == (3, 640, 640) and x.dtype == np.float32 and 0 <= x.min() and x.max() <= 1
    box = np.array([[100.0, 200.0, 140.0, 240.0, 0.9, 0.0]], np.float32)       # a box in the letterboxed square
    back = g.unletterbox(box, scale, px, py)
    assert back[0, 0] == pytest.approx((100 - px) / scale) and back[0, 3] == pytest.approx((240 - py) / scale)


# ---------------------------------------------------------------------------------------------- decoding + NMS
def _v8(rows, nc=1):
    """rows: (cx, cy, w, h, *class_scores) -> channels-first (1, 4+nc, N)."""
    return np.array(rows, np.float32).T[None]


def test_decode_layouts_agree_and_nms_merges_duplicates_but_not_classes():
    rows = [(100, 100, 40, 30, 0.9), (102, 101, 40, 30, 0.8), (300, 300, 20, 20, 0.6), (50, 50, 10, 10, 0.1)]
    ref = g.decode_yolo(_v8(rows), 1, 0.25, 0.5)
    assert ref.shape == (2, 6) and ref[0, 4] == pytest.approx(0.9) and tuple(ref[0, :4]) == (80.0, 85.0, 120.0, 115.0)
    assert np.allclose(g.decode_yolo(np.array(rows, np.float32)[None], 1, 0.25, 0.5), ref)                                 # (N, 5) = v8t, auto
    v5 = np.array([(cx, cy, w, h, 1.0, s) for cx, cy, w, h, s in rows], np.float32)[None]
    assert np.allclose(g.decode_yolo(v5, 1, 0.25, 0.5, "v5"), ref)
    e2e = np.array([[80, 85, 120, 115, 0.9, 0], [10, 10, 20, 20, 0.1, 0]], np.float32)[None]
    assert g.decode_yolo(e2e, 1, 0.25, 0.5, "e2e").shape == (1, 6)
    two = _v8([(100, 100, 40, 30, 0.9, 0.0), (100, 100, 40, 30, 0.0, 0.8)], nc=2)
    assert g.decode_yolo(two, 2, 0.25, 0.5).shape == (2, 6)                                                                  # same place, two classes: both kept
    with pytest.raises(ValueError):
        g.decode_yolo(np.zeros((1, 7, 9), np.float32), 1, 0.25, 0.5)


# ---------------------------------------------------------------------------------------------- engine with a fake backend
class BrightSquares:
    """A stand-in model: every bright (255) blob is an aircraft, with a box tight around it."""
    name = "fake"

    def __init__(self):
        self.calls = 0
        self.tiles_seen = 0

    def predict(self, tiles, conf, iou):
        self.calls += 1
        out = []
        for t in tiles:
            self.tiles_seen += 1
            mask = (t[:, :, 0] == 255).astype(np.uint8)
            n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
            out.append(np.array([[x, y, x + w, y + h, 0.9, 0] for x, y, w, h, a in stats[1:] if a > 0], np.float32).reshape(-1, 6))
        return out


def _picture(w=1500, h=1000, planes=()):
    img = np.full((h, w, 3), 40, np.uint8)
    for x, y, s in planes:
        img[y:y + s, x:x + s] = 255
    return img


def test_an_aircraft_in_the_overlap_of_two_windows_is_counted_once_at_the_right_place():
    img = _picture(planes=[(500, 300, 30), (1200, 800, 24), (100, 100, 20)])      # x=500..530 sits inside the overlap of the first two windows
    eng = AircraftEngine(BrightSquares(), ("aircraft",), tile=640, overlap=0.25)
    found = eng.detect(img)
    assert len(found) == 3
    boxes = sorted(tuple(round(v) for v in d["box"]) for d in found)
    assert boxes == [(100, 100, 120, 120), (500, 300, 530, 330), (1200, 800, 1224, 824)] and all(d["label"] == "aircraft" for d in found)


def test_a_box_cut_by_an_inner_window_edge_is_dropped_but_one_on_the_picture_border_is_kept():
    img = _picture(w=1400, h=700, planes=[(0, 0, 10), (1390, 690, 10)])                       # in the corners: cut by the picture edge only
    assert len(AircraftEngine(BrightSquares(), ("aircraft",), tile=640, overlap=0.25).detect(img)) == 2


def test_black_windows_are_skipped_and_upscaling_maps_boxes_back_to_the_original_pixels():
    img = np.zeros((1280, 1280, 3), np.uint8)
    img[10:20, 10:20] = 40
    img[12:18, 12:18] = 255                                                                   # the only picture (and aircraft) is top-left
    b = BrightSquares()
    found = AircraftEngine(b, ("aircraft",), tile=640, overlap=0.0).detect(img)
    assert b.tiles_seen == 1 and len(found) == 1                                              # 3 of the 4 windows are all black
    up = AircraftEngine(BrightSquares(), ("aircraft",), tile=640, overlap=0.25, upscale=2.0).detect(img)
    assert len(up) == 1 and up[0]["box"][0] == pytest.approx(12, abs=1.5) and up[0]["box"][3] == pytest.approx(18, abs=1.5)
    capped = AircraftEngine(BrightSquares(), ("aircraft",), upscale=4.0, max_pixels=2_000_000)
    assert 1.0 <= capped._scale_for(1280, 1280) < 4.0 and capped._scale_for(100, 100) == 4.0


def test_unknown_class_ids_get_a_name_and_nothing_found_is_an_empty_list():
    eng = AircraftEngine(BrightSquares(), ("aircraft",))
    assert eng.label(0) == "aircraft" and eng.label(5) == "class_5" and eng.detect(_picture()) == []


# ---------------------------------------------------------------------------------------------- georeferencing
def test_world_file_is_centre_based_header_is_corner_based_and_boxes_become_rings():
    a = g.affine_from_world_file([0.001, 0, 0, -0.001, 78.0005, 30.9995])           # centre of the first pixel
    assert a[2] == pytest.approx(78.0) and a[5] == pytest.approx(31.0)
    assert g.pixel_to_lonlat(a, "EPSG:4326", 0, 0) == (pytest.approx(78.0), pytest.approx(31.0))
    lon, lat, ring = g.box_to_lonlat(a, "EPSG:4326", (100, 200, 140, 230))
    assert (lon, lat) == (pytest.approx(78.12), pytest.approx(30.785)) and ring[0] == ring[-1] and len(ring) == 5
    h = g.affine_from_header([0.001, 0, 0, -0.001, 78.0, 31.0])
    assert h == (0.001, 0.0, 78.0, 0.0, -0.001, 31.0)
    assert g.guess_crs(a) == "EPSG:4326" and g.guess_crs((4.77, 0, 8_700_000.0, 0, -4.77, 3_500_000.0)) == "EPSG:3857"
    lon3, lat3 = g.pixel_to_lonlat((4.777, 0, 8_700_000.0, 0, -4.777, 3_500_000.0), "EPSG:3857", 0, 0)
    assert 78.0 < lon3 < 78.3 and 29.0 < lat3 < 31.0
    assert 3.5 < g.ground_size_m((4.777, 0, 8_700_000.0, 0, -4.777, 3_500_000.0), "EPSG:3857", 256, 256) < 4.7                   # ~4.1 m at 30 N


# ---------------------------------------------------------------------------------------------- config
def test_model_is_found_in_the_weights_folder_in_a_fixed_order_or_by_explicit_path(tmp_path, monkeypatch):
    monkeypatch.delenv("GEOINT_AIRCRAFT_MODEL", raising=False)
    assert config.find_model(str(tmp_path)) is None
    (tmp_path / "aircraft").mkdir()
    (tmp_path / "aircraft" / "best.pt").write_bytes(b"x")
    assert config.find_model(str(tmp_path)).endswith("best.pt")
    (tmp_path / "aircraft" / "model.onnx").write_bytes(b"x")
    assert config.find_model(str(tmp_path)).endswith("model.onnx")                           # ONNX wins over .pt
    monkeypatch.setenv("GEOINT_AIRCRAFT_MODEL", str(tmp_path / "nope.onnx"))
    assert config.find_model(str(tmp_path)) is None                                          # an explicit path that does not exist is "no model", not a silent fallback
    monkeypatch.setenv("GEOINT_AIRCRAFT_LABELS", "plane, helicopter")
    monkeypatch.setenv("GEOINT_AIRCRAFT_IMGSZ", "1024")
    c = config.load_config(str(tmp_path), "cpu")
    assert c.labels == ("plane", "helicopter") and c.imgsz == 1024 and c.tile == 1024 and c.enabled


# ---------------------------------------------------------------------------------------------- backends
def test_backends_say_plainly_what_is_missing(tmp_path):
    with pytest.raises(backends.ModelUnavailable, match="Unknown model file type"):
        backends.load_backend(str(tmp_path / "m.bin"), 640, 1, "auto", "cpu")
    p = tmp_path / "m.onnx"; p.write_bytes(b"not a model")
    with pytest.raises(backends.ModelUnavailable):
        backends.load_backend(str(p), 640, 1, "auto", "cpu")                                  # onnxruntime missing, or a bad file: either way a sentence, not a stack trace
    q = tmp_path / "m.pt"; q.write_bytes(b"not a model")
    with pytest.raises(backends.ModelUnavailable, match=r"\.pt file"):
        backends.load_backend(str(q), 640, 1, "auto", "cpu")


def test_a_real_torchscript_model_runs_through_the_whole_engine(tmp_path):
    torch = pytest.importorskip("torch")

    class Tiny(torch.nn.Module):
        """Pretends to be YOLOv8 (1 class): reports one aircraft where the input is brightest, shape (1, 5, 8400-like)."""
        def forward(self, x):
            gray = x.mean(dim=1)[0]                                   # (S, S)
            idx = torch.argmax(gray)
            cy, cx = (idx // gray.shape[1]).float(), (idx % gray.shape[1]).float()
            bright = (gray.max() > 0.9).float()
            out = torch.zeros(1, 5, 4)
            out[0, :, 0] = torch.stack([cx, cy, torch.tensor(24.0), torch.tensor(24.0), bright * 0.95])
            return out

    path = tmp_path / "tiny.torchscript"
    torch.jit.script(Tiny()).save(str(path))
    be = backends.load_backend(str(path), 640, 1, "auto", "cpu")
    assert be.name == "torchscript"
    img = np.full((640, 640, 3), 30, np.uint8)
    img[300:324, 400:424] = 255
    found = AircraftEngine(be, ("aircraft",), tile=640).detect(img)
    assert len(found) == 1 and found[0]["score"] == pytest.approx(0.95, abs=0.01)
    x1, y1, x2, y2 = found[0]["box"]
    assert 395 <= (x1 + x2) / 2 <= 425 and 295 <= (y1 + y2) / 2 <= 330
    assert AircraftEngine(be, ("aircraft",), tile=640).detect(np.full((640, 640, 3), 30, np.uint8)) == []     # nothing bright: nothing reported


# ---------------------------------------------------------------------------------------------- the contract + the client
def test_run_flight_detection_carries_visibility_and_picture_size_and_keeps_gaps():
    class D:
        name, version = "m", "1"
        def detect(self, pic):
            f = Found([Detection(pic.picture_id, 1.0, 2.0, 0.9, box=(1, 2, 3, 4))])
            f.visible_percent, f.width, f.height = (80.0 if pic.picture_id == "a" else 55.0), 640, 480
            return f
    class I:
        def pictures(self, area, day): return [Picture("a", "/x", day), Picture("b", "/y", day)]
    r = run_flight_detection({}, date(2026, 11, 20), I(), D())
    assert r.count == 2 and r.visible_percent == 55.0 and r.sizes == {"a": (640, 480), "b": (640, 480)}


def test_the_result_names_the_model_that_actually_answered_not_the_placeholder():
    class D:
        name, version = "aircraft", "unknown"                          # what InferenceDetector says before it has talked to the service
        def detect(self, pic):
            self.name, self.version = "yolo-air", "v3"
            return Found([])
    class I:
        def pictures(self, area, day): return [Picture("a", "/x", day)]
    r = run_flight_detection({}, date(2026, 11, 20), I(), D())
    assert (r.model, r.model_version) == ("yolo-air", "v3")


def _body(**kw):
    return {"model": "yolo-air", "model_version": "v3", "width": 640, "height": 480, "visible_percent": 91.5, "detections": [
        {"box": [10, 20, 50, 60], "confidence": 0.93, "label": "aircraft", "lon": 78.1, "lat": 30.2, "polygon": [[78, 30]] * 5, "in_cloud": False},
        {"box": [100, 120, 130, 150], "confidence": 0.31, "label": "aircraft", "lon": None, "lat": None, "polygon": None, "in_cloud": True}], **kw}


def test_the_detector_client_parses_answers_and_maps_failures(monkeypatch):
    seen = {}
    def ok(req):
        seen["url"], seen["body"] = str(req.url), req.content.decode()
        return httpx.Response(200, json=_body())
    d = client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(ok))
    f = d.detect(Picture("p1", "/mnt/mosaic.png", date(2026, 11, 20)))
    assert seen["url"] == "http://gpu:8000/detect_paths/aircraft" and "mosaic.png" in seen["body"]
    assert len(f) == 2 and f.visible_percent == 91.5 and (f.width, f.height) == (640, 480) and f[0].polygon and f[1].in_cloud and f[1].lon is None
    assert (d.name, d.version) == ("yolo-air", "v3")
    with pytest.raises(DetectorNotConfigured, match="no model here"):
        client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(lambda r: httpx.Response(503, json={"detail": "no model here"}))).detect(Picture("p", "/x", date.today()))
    with pytest.raises(RuntimeError, match="HTTP 500|picture"):
        client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(lambda r: httpx.Response(500, json={"detail": "picture unreadable"}))).detect(Picture("p", "/x", date.today()))
    def boom(req): raise httpx.ConnectError("down")
    with pytest.raises(RuntimeError, match="cannot be reached"):
        client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(boom)).detect(Picture("p", "/x", date.today()))
    h = client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"aircraft": {"loaded": True, "name": "m"}}))).info()
    assert h == {"reachable": True, "loaded": True, "name": "m"}
    assert client.InferenceDetector("http://gpu:8000", transport=httpx.MockTransport(boom)).info()["reachable"] is False
    monkeypatch.setenv("GEOINT_CHANGE_DETECTION_URL", "http://x:8000/predict_paths/mccanet")
    assert client.inference_base_url() == "http://x:8000"


# ---------------------------------------------------------------------------------------------- the inference endpoint (fake engine, no lifespan)
@pytest.fixture()
def service(monkeypatch):
    from fastapi.testclient import TestClient
    from geoint.modules.medium_resolution.change_detection.gpu import runner as inf

    class Fake:
        labels = ("aircraft",)
        def detect(self, rgb):
            return [{"box": (10.0, 20.0, 50.0, 60.0), "score": 0.93, "cls": 0, "label": "aircraft"}, {"box": (100.0, 120.0, 130.0, 150.0), "score": 0.31, "cls": 0, "label": "aircraft"}]
    monkeypatch.setattr(inf, "_aircraft", {"engine": Fake(), "cfg": config.load_config("/nonexistent", "cpu"), "backend": "fake", "labels": ("aircraft",), "name": "yolo-air", "version": "v3"})
    monkeypatch.setattr(inf, "_aircraft_error", None)
    monkeypatch.setattr(inf, "_cloud_model", None)
    return inf, TestClient(inf.app)


def test_the_endpoint_answers_with_boxes_positions_and_filters_by_confidence(service, tmp_path):
    inf, c = service
    png = tmp_path / "place_2026-11-20.png"
    Image.fromarray(np.full((200, 300, 3), 80, np.uint8)).save(png)
    (tmp_path / "place_2026-11-20.pgw").write_text("\n".join(["0.001", "0", "0", "-0.001", "78.0005", "30.9995"]))
    r = c.post("/detect_paths/aircraft", data={"path": str(png), "min_confidence": "0.5"})
    assert r.status_code == 200
    b = r.json()
    assert b["count"] == 1 and b["georeferenced"] and (b["width"], b["height"]) == (300, 200) and b["model"] == "yolo-air" and b["visible_percent"] is None
    d = b["detections"][0]
    assert d["box"] == [10.0, 20.0, 50.0, 60.0] and d["lon"] == pytest.approx(78.03, abs=1e-6) and d["lat"] == pytest.approx(30.96, abs=1e-6) and len(d["polygon"]) == 5
    assert c.post("/detect_paths/aircraft", data={"path": str(png)}).json()["count"] == 2
    assert c.post("/detect_paths/aircraft", data={"path": str(tmp_path / "missing.png")}).status_code == 400
    bad = tmp_path / "broken.png"; bad.write_bytes(b"nope")
    assert c.post("/detect_paths/aircraft", data={"path": str(bad)}).status_code == 422
    assert c.get("/health").json()["aircraft"]["loaded"] is True


def test_the_endpoint_never_pretends_when_there_is_no_model_and_the_upload_variant_works(service, tmp_path, monkeypatch):
    inf, c = service
    buf = tmp_path / "up.png"
    Image.fromarray(np.full((50, 60, 3), 80, np.uint8)).save(buf)
    with buf.open("rb") as fh:
        r = c.post("/detect/aircraft", files={"file": ("up.png", fh, "image/png")}, data={"min_confidence": "0.0"})
    assert r.status_code == 200 and r.json()["count"] == 2 and r.json()["georeferenced"] is False and r.json()["detections"][0]["lon"] is None
    assert c.post("/detect/aircraft", files={"file": ("x.txt", b"hello", "text/plain")}).status_code == 422
    monkeypatch.setattr(inf, "_aircraft", None); monkeypatch.setattr(inf, "_aircraft_error", "No aircraft model found: put it in /w/aircraft")
    r = c.post("/detect_paths/aircraft", data={"path": str(buf)})
    assert r.status_code == 503 and "No aircraft model found" in r.json()["detail"]
    assert c.get("/health").json()["aircraft"] == {"loaded": False, "error": "No aircraft model found: put it in /w/aircraft"}
