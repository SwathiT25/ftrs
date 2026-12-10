"""The ingestion container's imagery_catalog path and the in-process NAS scan must write the SAME rows.

Both walk the same tree: the old scan (`scanner.ingest_mosaics`) into one database, the new path (the container's discover step, then the backend's
`imagery_feed.register`) into another. Every column of `locations` and `mosaics` must match. Skipped when the ingestion service is not on the path.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

pytest.importorskip("ingestion_service")
from ingestion_service.runner.feed import run_feed  # noqa: E402
from ingestion_service.runner.ledger import Ledger  # noqa: E402
from ingestion_service.workers import imagery_catalog as ic  # noqa: E402

from geoint.infrastructure.database.schema import run_migrations  # noqa: E402
from geoint.platform.database import get_shared_duckdb  # noqa: E402
from fortress.modules.imagery.ingestion.application import imagery_feed, scanner  # noqa: E402

PGW = "4.29e-05\n0\n0\n-3.81e-05\n77.1\n28.9\n"


def _place(root: Path, name: str, dates, size=(8, 6), pgw=PGW):
    d = root / name / "mosaics"
    d.mkdir(parents=True)
    for day in dates:
        Image.new("RGB", size).save(d / f"mosaic_{day}_zoom15.png")
        (d / f"mosaic_{day}_zoom15.pgw").write_text(pgw)


class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


class KnownFromDb:
    def __init__(self, db): self.db = db
    def get(self): return {"places": scanner.known_mosaics(str(self.db))}


def rows(db: Path):
    c = get_shared_duckdb(str(db), load_spatial=True, read_only=False).cursor()
    loc = c.execute("SELECT location_id, location_name, center_lat, center_lon, radius_m, ST_AsText(geom) FROM locations ORDER BY location_id").fetchall()
    mos = c.execute("SELECT mosaic_id, location_id, mosaic_no, CAST(acquisition_date AS VARCHAR), zoom_level, mosaic_filename, mosaic_path, pixel_size_x, pixel_size_y, "
                    "rotation_x, rotation_y, top_left_x, top_left_y, image_width_px, image_height_px, total_area_sq_m FROM mosaics ORDER BY mosaic_id").fetchall()
    return loc, mos


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    zoom = tmp_path / "nas" / "All locations images" / "zoom_15"
    _place(zoom, "Alpha", ["2026-09-01", "2026-09-02", "2026-09-05"])
    _place(zoom, "Beta 2", ["2026-09-01"], size=(12, 9))
    _place(zoom, "Khurnak_1", ["2026-08-30"])
    old, new = tmp_path / "old.duckdb", tmp_path / "new.duckdb"
    run_migrations(str(old)); run_migrations(str(new))
    monkeypatch.setattr(imagery_feed, "get_settings", lambda: SimpleNamespace(mosaic_db_path=str(new)))
    return tmp_path, zoom, old, new


def container_scan(tmp_path, zoom, db, only=None):
    sink = Sink()
    feed = ic.ImageryCatalogFeed(ic.NasScanner(str(tmp_path / "nas"), "10.1.1.1", "Share", ("A", "B")), KnownFromDb(db), sink, attempts=1, base=0, cap=0)
    run_feed(feed, Ledger(":memory:"), options={"places": only} if only else {})
    return sink.units


def test_same_rows_as_the_in_process_scan_and_a_second_pass_changes_nothing(world):
    tmp_path, zoom, old, new = world
    scanner.ingest_mosaics(str(zoom), str(old), nas_server="10.1.1.1", nas_share="Share", unc_prefix=("A", "B"))
    out = imagery_feed.register(container_scan(tmp_path, zoom, new))
    assert out["inserted"] == 5 and out["rejected"] == []
    ln, lo = rows(new), rows(old)
    for a, b in zip(ln[1], lo[1]):
        assert a == b, [(x, y) for x, y in zip(a, b) if x != y]
    assert ln == lo and len(ln[1]) == 5
    assert container_scan(tmp_path, zoom, new) == []                      # nothing new: the container finds nothing to deliver
    assert imagery_feed.register(container_scan(tmp_path, zoom, new))["inserted"] == 0


def test_a_new_day_for_a_known_place_extends_its_numbering_the_same_way(world):
    tmp_path, zoom, old, new = world
    scanner.ingest_mosaics(str(zoom), str(old), nas_server="10.1.1.1", nas_share="Share", unc_prefix=("A", "B"))
    imagery_feed.register(container_scan(tmp_path, zoom, new))
    d = zoom / "Alpha" / "mosaics"
    Image.new("RGB", (8, 6)).save(d / "mosaic_2026-09-09_zoom15.png"); (d / "mosaic_2026-09-09_zoom15.pgw").write_text(PGW)
    scanner.ingest_mosaics(str(zoom), str(old), nas_server="10.1.1.1", nas_share="Share", unc_prefix=("A", "B"))
    units = container_scan(tmp_path, zoom, new)
    assert [p["date"] for u in units for p in u["payload"]["pictures"]] == ["2026-09-09"]
    imagery_feed.register(units)
    assert rows(new) == rows(old)


def test_a_resent_unit_adds_nothing_and_bad_units_are_rejected_not_stored(world):
    tmp_path, zoom, old, new = world
    units = container_scan(tmp_path, zoom, new)
    imagery_feed.register(units)
    again = imagery_feed.register(units)
    assert again["inserted"] == 0 and again["skipped_existing"] == 5
    good = units[0]["payload"]["pictures"][0]
    bad = [{"key": "k1", "payload": {"place": "../x", "pictures": [good]}},
           {"key": "k2", "payload": {"place": "Fine", "pictures": [{**good, "pgw": [1, 2]}]}},
           {"key": "k3", "payload": {"place": "Fine", "pictures": [{**good, "filename": "evil.png"}]}},
           {"key": "k4", "payload": {"place": "Fine", "pictures": []}},
           {"key": "k5", "payload": {"place": "Fine"}}, {"nope": 1}]
    before = rows(new)
    out = imagery_feed.register(bad)
    assert out["places"] == 0 and len(out["rejected"]) == 6 and rows(new) == before


def test_the_known_list_is_what_the_container_needs(world):
    tmp_path, zoom, old, new = world
    assert scanner.known_mosaics(str(new)) == {}
    imagery_feed.register(container_scan(tmp_path, zoom, new))
    k = scanner.known_mosaics(str(new))
    assert sorted(k) == ["alpha", "beta2", "khurnak1"] and sorted(k["alpha"]) == [["2026-09-01", 15], ["2026-09-02", 15], ["2026-09-05", 15]]


def test_machine_routes_need_the_collector_token(world, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fortress.modules.imagery.ingestion.api.internal import router
    tmp_path, zoom, old, new = world
    app = FastAPI(); app.include_router(router)
    c = TestClient(app)
    monkeypatch.delenv("GEOINT_INGEST_TOKEN", raising=False)
    assert c.get("/internal/v1/imagery/known-mosaics").status_code == 401
    monkeypatch.setenv("GEOINT_INGEST_TOKEN", "tok")
    assert c.get("/internal/v1/imagery/known-mosaics", headers={"authorization": "Bearer nope"}).status_code == 401
    H = {"authorization": "Bearer tok"}
    assert c.get("/internal/v1/imagery/known-mosaics", headers=H).json() == {"places": {}}
    r = c.post("/internal/v1/ingest/mosaics", headers=H, json={"units": container_scan(tmp_path, zoom, new)})
    assert r.status_code == 200 and r.json()["inserted"] == 5
    assert c.post("/internal/v1/ingest/mosaics", headers=H, json={"units": [{"key": "x", "payload": {}}]}).status_code == 422


# ---------------------------------------------------------------------------------------------------------- annotations
import json  # noqa: E402
import zipfile  # noqa: E402

from ingestion_service.workers import annotations as an  # noqa: E402

COORD = "15_12345_23456"


def _pair(base: Path, color="#CA8A04"):
    for sub in ("past", "present", "json"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    (base / "past" / f"x_{COORD}.png").write_bytes(b"png")
    (base / "present" / f"x_{COORD}.png").write_bytes(b"png")
    (base / "present" / f"x_{COORD}.pgw").write_text("0.00001\n0\n0\n-0.00001\n77.1\n28.9\n")
    ann = {"annotations_b": [{"color": color, "points": [[{"x": 0, "y": 0}, {"x": 100, "y": 0}, {"x": 100, "y": 100}, {"x": 0, "y": 100}],
                                                           [{"x": 10, "y": 10}, {"x": 30, "y": 10}, {"x": 20, "y": 40}]]}],
           "annotations_a": [{"color": "#15803d", "points": [[{"x": 5, "y": 5}, {"x": 60, "y": 5}, {"x": 5, "y": 60}]]},
                             {"color": "#000000", "points": [[{"x": 1, "y": 1}, {"x": 9, "y": 1}, {"x": 1, "y": 9}]]}]}
    (base / "json" / f"x_{COORD}.json").write_text(json.dumps(ann))


def _zip(src: Path, out: Path):
    with zipfile.ZipFile(out, "w") as zf:
        for f in src.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(src))


def ann_rows(db: Path):
    """The stored change pairs and shapes, WITHOUT the surrogate ids and timestamps (the two paths may number in a different order)."""
    c = get_shared_duckdb(str(db), load_spatial=True, read_only=False).cursor()
    ch = c.execute("SELECT l.location_name, b.mosaic_no, a.mosaic_no, cd.predict_file FROM change_detection cd JOIN locations l USING (location_id) "
                   "JOIN mosaics b ON b.location_id = cd.location_id AND b.mosaic_no = cd.before_mosaic_no "
                   "JOIN mosaics a ON a.location_id = cd.location_id AND a.mosaic_no = cd.after_mosaic_no ORDER BY 1, 2, 3").fetchall()
    sh = c.execute("SELECT l.location_name, f.mosaic_no, f.source_type, f.feature_class, f.area_sq_m, f.geometry_wkt, ST_AsText(f.geom) FROM feature_shapes f "
                   "JOIN locations l USING (location_id) ORDER BY 1, 2, 4, 5, 6").fetchall()
    return ch, sh


@pytest.fixture()
def ann_world(world):
    tmp_path, zoom, old, new = world
    root = tmp_path / "annotations" / "Alpha"
    root.mkdir(parents=True)
    _pair(tmp_path / "w1"); _zip(tmp_path / "w1", root / "Alpha_2026-09-01_2026-09-02.zip")
    _pair(root / "Alpha_2026-09-02_2026-09-05", color="#1d4ed8")                          # an already-unzipped pair
    (tmp_path / "annotations" / "Beta 2").mkdir()
    _pair(tmp_path / "w2"); _zip(tmp_path / "w2", tmp_path / "annotations" / "Beta 2" / "Beta 2_2026-09-01_2026-09-09.zip")   # no 2026-09-09 picture: skipped
    scanner.ingest_mosaics(str(zoom), str(old), nas_server="10.1.1.1", nas_share="Share", unc_prefix=("A", "B"))
    imagery_feed.register(container_scan(tmp_path, zoom, new))
    return tmp_path, old, new


class KnownMosaicsDb:
    def __init__(self, db): self.db = db
    def get(self): return {"places": scanner.known_mosaics(str(self.db))}


class KnownPairsDb:
    def __init__(self, db): self.db = db
    def get(self): return {"places": scanner.known_annotations(str(self.db))}


def container_annotations(tmp_path, db, **opts):
    sink = Sink()
    feed = an.AnnotationsFeed(an.AnnotationScanner(str(tmp_path / "annotations")), KnownMosaicsDb(db), KnownPairsDb(db), sink, attempts=1, base=0, cap=0)
    run_feed(feed, Ledger(":memory:"), options=opts)
    return sink.units


def test_annotations_store_the_same_pairs_and_shapes_as_the_in_process_scan(ann_world):
    tmp_path, old, new = ann_world
    res = scanner.ingest_annotations(str(tmp_path / "annotations"), str(old))
    assert res.inserted > 0 and res.errors == []
    units = container_annotations(tmp_path, new)
    assert len(units) == 2                                    # the Beta 2 pair has no matching picture: never opened
    out = imagery_feed.register_annotations(units)
    assert out["stored"] == 2 and out["shapes"] == res.inserted and out["rejected"] == []
    assert ann_rows(new) == ann_rows(old) and len(ann_rows(new)[1]) == res.inserted
    # second pass: the owner says both pairs have shapes, so the container opens nothing, and a re-sent unit adds nothing
    assert container_annotations(tmp_path, new) == []
    again = imagery_feed.register_annotations(units)
    assert again["stored"] == 0 and again["skipped"] == 2 and ann_rows(new) == ann_rows(old)


def test_a_bad_annotation_unit_is_rejected_and_stores_nothing(ann_world):
    tmp_path, old, new = ann_world
    good = container_annotations(tmp_path, new)[0]
    base = good["payload"]
    bad = [{"key": "a", "payload": {**base, "place": "../x"}}, {"key": "b", "payload": {**base, "before": "nope"}},
           {"key": "c", "payload": {**base, "shapes": []}}, {"key": "d", "payload": {**base, "shapes": [{"feature_class": "Road", "area_sq_m": 1, "geometry_wkt": "DROP TABLE"}]}},
           {"key": "e", "payload": {**base, "place": "Nowhere"}}]
    before = ann_rows(new)
    out = imagery_feed.register_annotations(bad)
    assert len(out["rejected"]) == 4 and out["no_place"] == 1 and out["stored"] == 0 and ann_rows(new) == before


def test_annotation_machine_routes_need_the_token(ann_world, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from fortress.modules.imagery.ingestion.api.internal import router
    tmp_path, old, new = ann_world
    app = FastAPI(); app.include_router(router)
    c = TestClient(app)
    monkeypatch.setenv("GEOINT_INGEST_TOKEN", "tok")
    assert c.get("/internal/v1/imagery/known-annotations").status_code == 401 and c.post("/internal/v1/ingest/annotations", json={"units": []}).status_code == 401
    H = {"authorization": "Bearer tok"}
    assert c.get("/internal/v1/imagery/known-annotations", headers=H).json() == {"places": {}}
    r = c.post("/internal/v1/ingest/annotations", headers=H, json={"units": container_annotations(tmp_path, new)})
    assert r.status_code == 200 and r.json()["stored"] == 2
    assert c.get("/internal/v1/imagery/known-annotations", headers=H).json()["places"]["alpha"]
