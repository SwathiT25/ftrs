"""imagery_catalog: reads a (read-only) NAS tree, finds only what the owner lacks, delivers one idempotent unit per place."""
import struct
import zlib
from pathlib import Path

import pytest

from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.runner.schedule import Manual, parse_schedule
from ingestion_service.runner.feed import due
from ingestion_service.workers import imagery_catalog as ic


def png(path: Path, w=4, h=3):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def place(root: Path, name: str, dates, pgw="1.0\n0\n0\n-1.0\n78.0\n30.0\n"):
    d = root / name / "mosaics"
    d.mkdir(parents=True)
    for day in dates:
        png(d / f"mosaic_{day}_zoom15.png")
        (d / f"mosaic_{day}_zoom15.pgw").write_text(pgw)


class Known:
    def __init__(self, places=None): self.places = places or {}
    def get(self): return {"places": self.places}


class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


@pytest.fixture
def tree(tmp_path):
    zoom = tmp_path / "nas" / "All locations images" / "zoom_15"
    place(zoom, "Alpha", ["2026-09-01", "2026-09-02"])
    place(zoom, "Beta 2", ["2026-09-01"])
    return tmp_path / "nas", zoom


def feed(root, known=None, sink=None):
    return ic.ImageryCatalogFeed(ic.NasScanner(str(root), "10.0.0.1", "Share", ("Pre", "Fix")), Known(known), sink or Sink(), attempts=1, base=0, cap=0)


def test_png_size_reads_the_header_and_refuses_other_files(tmp_path):
    png(tmp_path / "a.png", 7, 5)
    assert ic.png_size(tmp_path / "a.png") == (7, 5)
    (tmp_path / "b.png").write_bytes(b"not a png at all, just text........")
    with pytest.raises(OSError):
        ic.png_size(tmp_path / "b.png")


def test_new_pictures_are_delivered_one_unit_per_place_with_the_stored_path_the_scan_would_write(tree):
    root, _zoom = tree
    sink, led = Sink(), Ledger(":memory:")
    r = run_feed(feed(root, sink=sink), led)
    assert r.status == "ok" and r.rows_in == 3 and r.rows_out == 3
    by_place = {u["payload"]["place"]: u["payload"]["pictures"] for u in sink.units}
    assert set(by_place) == {"Alpha", "Beta 2"} and [p["date"] for p in by_place["Alpha"]] == ["2026-09-01", "2026-09-02"]
    p = by_place["Alpha"][0]
    assert p["mosaic_path"] == r"\\10.0.0.1\Share\Pre\Fix\All locations images\zoom_15\Alpha\mosaics\mosaic_2026-09-01_zoom15.png"
    assert (p["width_px"], p["height_px"]) == (4, 3) and p["pgw"][4] == 78.0 and p["total_area_sq_m"] > 0


def test_only_what_the_owner_lacks_is_read_and_delivered_and_a_rerun_adds_nothing(tree):
    root, _zoom = tree
    known = {"alpha": [["2026-09-01", 15]], "beta2": [["2026-09-01", 15]]}
    sink, led = Sink(), Ledger(":memory:")
    r = run_feed(feed(root, known, sink), led)
    assert r.rows_in == 1 and [u["payload"]["pictures"][0]["date"] for u in sink.units] == ["2026-09-02"]
    r2 = run_feed(feed(root, known, sink), led)             # same findings again: the ledger key says delivered
    assert r2.rows_out == 0 and len(sink.units) == 1


def test_a_picture_with_a_bad_world_file_is_reported_not_delivered_and_the_run_ends_partial(tree):
    root, zoom = tree
    (zoom / "Alpha" / "mosaics" / "mosaic_2026-09-02_zoom15.pgw").write_text("junk")
    sink = Sink()
    r = run_feed(feed(root, sink=sink), Ledger(":memory:"))
    assert r.status == "partial" and "could not be read" in r.stages[-1]["error"] and r.rows_in == 2
    assert [p["date"] for u in sink.units for p in u["payload"]["pictures"] if u["payload"]["place"] == "Alpha"] == ["2026-09-01"]


def test_an_unreadable_image_is_still_delivered_with_the_size_left_empty(tree):
    root, zoom = tree
    (zoom / "Alpha" / "mosaics" / "mosaic_2026-09-01_zoom15.png").write_bytes(b"broken")
    sink = Sink()
    r = run_feed(feed(root, sink=sink), Ledger(":memory:"))
    alpha = next(u for u in sink.units if u["payload"]["place"] == "Alpha")["payload"]["pictures"][0]
    assert alpha["width_px"] is None and alpha["total_area_sq_m"] is None and r.status == "partial"


def test_places_option_and_dry_run(tree):
    root, _zoom = tree
    sink, led = Sink(), Ledger(":memory:")
    r = run_feed(feed(root, sink=sink), led, options={"places": ["alpha"], "dry_run": True})
    assert r.rows_in == 2 and r.rows_out == 0 and sink.units == []
    r2 = run_feed(feed(root, sink=sink), led, options={"places": ["Beta_2"]})        # matched by normalized name
    assert r2.rows_in == 1 and [u["payload"]["place"] for u in sink.units] == ["Beta 2"]


def test_a_root_without_zoom_15_stops_honestly_and_a_manual_feed_never_starts_by_itself(tmp_path):
    r = run_feed(feed(tmp_path / "empty"), Ledger(":memory:"))
    assert r.status == "failed"
    led = Ledger(":memory:")
    f = feed(tmp_path)
    assert isinstance(f.schedule, Manual) and parse_schedule("manual") == Manual()
    from datetime import datetime, timezone
    assert due(f, led, datetime.now(timezone.utc), None) is False
    led.create_request("imagery_catalog", {})
    assert due(f, led, datetime.now(timezone.utc), None) is True


def test_cancel_stops_the_walk(tree):
    root, zoom = tree
    led = Ledger(":memory:")

    class CancelKnown(Known):
        def get(self):
            return {"places": {}}
    f = feed(root, sink=Sink())
    orig = f.scanner.new_pictures

    def cancelling(zoom_root, d, known):
        led.cancel_run(1)
        return orig(zoom_root, d, known)
    f.scanner.new_pictures = cancelling
    r = run_feed(f, led)
    assert r.status == "cancelled" and r.stages[2]["status"] == "skipped"
