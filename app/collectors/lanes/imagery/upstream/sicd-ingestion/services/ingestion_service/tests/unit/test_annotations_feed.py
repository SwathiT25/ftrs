"""annotations: only pairs whose pictures exist and that have no shapes are opened; zips and folders both work; unsafe or corrupt zips are reported."""
import json
import zipfile
from pathlib import Path

import pytest

from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.workers import annotations as an

COORD = "15_12345_23456"


def pair_tree(base: Path, with_pgw=True):
    for sub in ("past", "present", "json"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    (base / "past" / f"x_{COORD}.png").write_bytes(b"png")
    (base / "present" / f"x_{COORD}.png").write_bytes(b"png")
    if with_pgw:
        (base / "present" / f"x_{COORD}.pgw").write_text("0.00001\n0\n0\n-0.00001\n78.0\n30.0\n")
    ann = {"annotations_b": [{"color": "#CA8A04", "points": [[{"x": 0, "y": 0}, {"x": 100, "y": 0}, {"x": 100, "y": 100}, {"x": 0, "y": 100}]]}],
           "annotations_a": [{"color": "#123456", "points": [[{"x": 0, "y": 0}, {"x": 5, "y": 0}, {"x": 5, "y": 5}]]},          # not a real class: noise
                             {"color": "#1d4ed8", "points": [[{"x": 1, "y": 1}, {"x": 2, "y": 2}]]}]}                       # fewer than 3 points
    (base / "json" / f"x_{COORD}.json").write_text(json.dumps(ann))


def zip_of(dirpath: Path, out: Path):
    with zipfile.ZipFile(out, "w") as zf:
        for f in dirpath.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(dirpath))


class Known:
    def __init__(self, places): self.places = places
    def get(self): return {"places": self.places}


class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


@pytest.fixture
def nas(tmp_path):
    root = tmp_path / "annotations" / "Alpha"
    root.mkdir(parents=True)
    pair_tree(tmp_path / "work1")
    zip_of(tmp_path / "work1", root / "Alpha_2026-09-01_2026-09-02.zip")
    pair_tree(root / "Alpha_2026-09-02_2026-09-05")                     # an already-unzipped folder pair
    pair_tree(tmp_path / "work3")
    zip_of(tmp_path / "work3", root / "Alpha_2026-08-01_2026-08-02.zip")     # pictures not in the database
    return tmp_path


def feed(tmp, dates, done, sink):
    return an.AnnotationsFeed(an.AnnotationScanner(str(tmp / "annotations")), Known(dates), Known(done), sink, attempts=1, base=0, cap=0)


DATES = {"alpha": [["2026-09-01", 15], ["2026-09-02", 15], ["2026-09-05", 15]]}


def test_shapes_are_made_with_the_scan_maths(nas):
    shapes = an.pair_shapes(nas / "annotations" / "Alpha" / "Alpha_2026-09-02_2026-09-05")
    assert len(shapes) == 1 and shapes[0]["feature_class"] == "Road" and shapes[0]["geometry_wkt"].startswith("POLYGON")
    assert shapes[0]["area_sq_m"] > 0


def test_only_pairs_with_pictures_in_the_database_are_opened_and_delivered(nas):
    sink, led = Sink(), Ledger(":memory:")
    r = run_feed(feed(nas, DATES, {}, sink), led)
    assert r.status == "ok" and r.rows_in == 2 and r.rows_out == 2
    assert sorted((u["payload"]["before"], u["payload"]["after"]) for u in sink.units) == [("2026-09-01", "2026-09-02"), ("2026-09-02", "2026-09-05")]
    assert all(u["payload"]["shapes"][0]["feature_class"] == "Road" for u in sink.units)


def test_pairs_that_already_have_shapes_are_not_opened_again(nas):
    sink = Sink()
    done = {"alpha": [["2026-09-01", "2026-09-02"]]}
    r = run_feed(feed(nas, DATES, done, sink), Ledger(":memory:"))
    assert [(u["payload"]["before"]) for u in sink.units] == ["2026-09-02"] and r.rows_in == 1


def test_a_corrupt_or_unsafe_zip_is_reported_and_the_rest_still_runs(nas):
    (nas / "annotations" / "Alpha" / "Alpha_2026-09-01_2026-09-02.zip").write_bytes(b"truncated")
    bad = nas / "annotations" / "Alpha" / "Alpha_2026-09-05_2026-09-06.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "x")
    sink = Sink()
    dates = {"alpha": DATES["alpha"] + [["2026-09-06", 15]]}
    r = run_feed(feed(nas, dates, {}, sink), Ledger(":memory:"))
    assert r.status == "partial" and "could not be read" in r.stages[-1]["error"]
    assert [u["payload"]["before"] for u in sink.units] == ["2026-09-02"] and not (nas / "annotations" / "evil.txt").exists()


def test_dry_run_and_places_filter(nas):
    sink = Sink()
    r = run_feed(feed(nas, DATES, {}, sink), Ledger(":memory:"), options={"dry_run": True, "places": ["alpha"]})
    assert r.rows_in == 2 and r.rows_out == 0 and sink.units == []
    r = run_feed(feed(nas, DATES, {}, sink), Ledger(":memory:"), options={"places": ["nobody"]})
    assert r.rows_in == 0 and sink.units == []


def test_no_annotations_folder_is_an_honest_failure(tmp_path):
    r = run_feed(an.AnnotationsFeed(an.AnnotationScanner(str(tmp_path)), Known({}), Known({}), Sink(), attempts=1), Ledger(":memory:"))
    assert r.status == "failed"
