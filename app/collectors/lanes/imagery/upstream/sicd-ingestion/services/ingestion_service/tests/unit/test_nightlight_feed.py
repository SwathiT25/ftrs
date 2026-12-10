"""The night-light feed: what it finds in the folder, what it hands over, what it leaves out, and what it says when something is wrong. A temporary folder stands in for the volume;
no network, no NASA."""
import json
import os
from pathlib import Path

import pytest

from ingestion_service.platform.errors import NotConfigured
from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.workers import nightlight as nl


class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


class Known:
    def __init__(self, nights=None): self.nights = nights or {}
    def get(self): return {"nights": self.nights}


def night(root: Path, day: str, sat="noaa21", valid=500, qa=True, png=True, csv=None, masks=False, size=8):
    y, m, d = day.split("-")
    tif = root / "nightly" / y / m / f"vnl_{sat}_{y}{m}{d}_radiance.tif"
    tif.parent.mkdir(parents=True, exist_ok=True)
    tif.write_bytes(b"x" * size)
    if qa:
        q = root / "qa"; q.mkdir(exist_ok=True)
        (q / f"qa_{sat}_{y}{m}{d}.json").write_text(json.dumps({"granules_processed": 4, "surviving_clean_pixels": valid}))
    if png:
        (root / "pngs_bright").mkdir(exist_ok=True); (root / "pngs_bright" / f"{day}.png").write_bytes(b"\x89PNG")
    if masks:
        for k in ("cloud", "quality"):
            (root / "pngs_masks" / k).mkdir(parents=True, exist_ok=True); (root / "pngs_masks" / k / f"{day}.png").write_bytes(b"\x89PNG")
    if csv is not None:
        (root / "nightly_catalogue.csv").write_text("date,satellite,granules,valid_cells,mean_radiance_nW,output_tif,qa_json\n" + "\n".join(csv) + "\n")
    return tif


def feed(root, known=None, sink=None, **kw):
    return nl.NightLightFeed(nl.NightScanner(str(root)), Known(known), sink or Sink(), attempts=1, base=0, cap=0, **kw)


def test_a_night_becomes_one_unit_with_relative_paths_counts_and_the_pictures_it_has(tmp_path):
    night(tmp_path, "2026-11-20", valid=1234, masks=True, csv=["2026-11-20,noaa21,6,1234,2.5,/ignored/a.tif,/ignored/q.json"])
    sink = Sink()
    r = run_feed(feed(tmp_path, sink=sink), Ledger(":memory:"))
    assert r.status == "ok" and r.rows_in == 1 and r.rows_out == 1
    [u] = sink.units
    p = u["payload"]
    assert u["key"] == f"nl:2026-11-20:{p['version']}" and len(p["version"]) == 12
    assert p["date"] == "2026-11-20" and p["display_png"] == "pngs_bright/2026-11-20.png" and p["cloud_png"] == "pngs_masks/cloud/2026-11-20.png" and p["quality_png"].endswith("quality/2026-11-20.png")
    [s] = p["satellites"]
    assert {k: v for k, v in s.items() if k != "version"} == {"satellite": "noaa21", "tif": "nightly/2026/11/vnl_noaa21_20261120_radiance.tif", "granules": 4, "valid_cells": 1234, "mean_radiance_nw": 2.5, "qa": "qa/qa_noaa21_20261120.json"}
    assert s["version"]                                                                   # the raster's own version (mtime-size): what the database compares
    assert not any(str(tmp_path) in json.dumps(u) for _ in [0])                          # no absolute path leaves this container


def test_two_satellites_of_one_night_travel_together_and_a_night_with_no_light_is_still_a_night(tmp_path):
    night(tmp_path, "2026-11-20", sat="noaa20", valid=0); night(tmp_path, "2026-11-20", sat="noaa21", valid=0)
    sink = Sink()
    run_feed(feed(tmp_path, sink=sink), Ledger(":memory:"))
    assert [s["satellite"] for s in sink.units[0]["payload"]["satellites"]] == ["noaa20", "noaa21"] and all(s["valid_cells"] == 0 for s in sink.units[0]["payload"]["satellites"])


def test_what_the_owner_already_has_is_not_sent_again_but_a_reprocessed_night_is(tmp_path):
    tif = night(tmp_path, "2026-11-20")
    s1 = Sink(); run_feed(feed(tmp_path, sink=s1), Ledger(":memory:"))
    version = s1.units[0]["payload"]["satellites"][0]["version"]                      # a night is known per satellite, by its raster's version
    s2 = Sink(); r = run_feed(feed(tmp_path, known={"2026-11-20": {"noaa21": version}}, sink=s2), Ledger(":memory:"))
    assert r.rows_in == 0 and s2.units == []
    tif.write_bytes(b"changed and longer"); os.utime(tif, (1, 1))                           # the product was rebuilt
    s3 = Sink(); run_feed(feed(tmp_path, known={"2026-11-20": {"noaa21": version}}, sink=s3), Ledger(":memory:"))
    assert len(s3.units) == 1 and s3.units[0]["payload"]["satellites"][0]["version"] != version


def test_options_pick_nights_and_limit_keeps_the_newest(tmp_path):
    for d in ("2026-11-18", "2026-11-19", "2026-11-20"):
        night(tmp_path, d)
    s = Sink(); run_feed(feed(tmp_path, sink=s), Ledger(":memory:"), options={"limit": 2})
    assert [u["payload"]["date"] for u in s.units] == ["2026-11-19", "2026-11-20"]           # newest two, delivered oldest first
    s = Sink(); run_feed(feed(tmp_path, sink=s), Ledger(":memory:"), options={"dates": ["2026-11-18", "junk"]})
    assert [u["payload"]["date"] for u in s.units] == ["2026-11-18"]


def test_dry_run_delivers_nothing_and_a_second_run_does_not_resend(tmp_path):
    night(tmp_path, "2026-11-20")
    s = Sink(); led = Ledger(":memory:")
    assert run_feed(feed(tmp_path, sink=s), led, options={"dry_run": True}).rows_in == 1 and s.units == []
    run_feed(feed(tmp_path, sink=s), led)
    run_feed(feed(tmp_path, sink=s), led)
    assert len(s.units) == 1                                                                   # idempotent by the ledger too


def test_a_night_whose_accepted_cell_count_is_unknown_is_reported_not_guessed(tmp_path):
    night(tmp_path, "2026-11-20", qa=False)                                                     # no QA file, no catalogue row
    night(tmp_path, "2026-11-21", qa=False, csv=["2026-11-21,noaa21,5,77,1.0,/x,/y"])         # the catalogue row is enough
    s = Sink(); r = run_feed(feed(tmp_path, sink=s), Ledger(":memory:"))
    assert [u["payload"]["date"] for u in s.units] == ["2026-11-21"] and s.units[0]["payload"]["satellites"][0]["valid_cells"] == 77
    assert r.status == "partial" and "accepted cells is unknown" in json.dumps(r.stages)


def test_a_night_without_qa_or_catalogue_is_measured_from_the_raster_instead_of_dropped(tmp_path):
    rasterio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    tif = night(tmp_path, "2026-11-20", qa=False)                                               # no QA file, no catalogue row
    data = np.array([[1.0, np.nan], [3.0, 2.0]], dtype="float32")                                # NaN = no data, like the pipeline
    with rasterio.open(tif, "w", driver="GTiff", height=2, width=2, count=1, dtype="float32",
                       crs="EPSG:4326", transform=rasterio.transform.from_origin(0, 2, 1, 1)) as ds:
        ds.write(data, 1)
    s = Sink(); r = run_feed(feed(tmp_path, sink=s), Ledger(":memory:"))
    assert r.status == "ok"
    [u] = s.units
    [sat] = u["payload"]["satellites"]
    assert sat["valid_cells"] == 3 and sat["mean_radiance_nw"] == pytest.approx(2.0)


def test_without_a_mounted_folder_or_a_source_the_feed_says_so_in_words(tmp_path):
    r = run_feed(feed(tmp_path / "missing"), Ledger(":memory:"))
    assert r.status == "failed" and any("INGEST_NIGHTLIGHT_ROOT" in (st.get("error") or "") for st in r.stages)
    night(tmp_path, "2026-11-20")
    r = run_feed(feed(tmp_path), Ledger(":memory:"), options={"acquire": True})
    assert r.status == "failed" and any("no download source" in (st.get("error") or "") for st in r.stages)
    ok = run_feed(feed(tmp_path), Ledger(":memory:"))                                           # not asked to acquire: it never tries
    assert ok.status == "ok"


def test_only_well_named_files_are_taken(tmp_path):
    night(tmp_path, "2026-11-20")
    (tmp_path / "nightly" / "2026" / "11" / "notes.tif").write_bytes(b"x")
    (tmp_path / "nightly" / "2026" / "11" / "vnl_goes16_20261120_radiance.tif").write_bytes(b"x")
    s = Sink(); run_feed(feed(tmp_path, sink=s), Ledger(":memory:"))
    assert len(s.units) == 1 and len(s.units[0]["payload"]["satellites"]) == 1


def test_the_download_runs_inside_the_feed_with_the_jpss_options_and_reports_progress(tmp_path):
    from datetime import datetime, timezone
    from ingestion_service.runner import options as opts
    from ingestion_service.infrastructure.nightlight import laads as J
    from test_jpss_download import FakeSource, Gran, gname                  # the fake NASA of the download tests

    t = datetime(2026, 11, 10, 19, 30, tzinfo=timezone.utc)
    src = FakeSource({"VJ202DNB": [Gran(gname("VJ202DNB", t))], "VJ203DNB": [Gran(gname("VJ203DNB", t))]})
    data = tmp_path / "data"
    f = feed(tmp_path / "root", source=src, data_dir=str(data))
    (tmp_path / "root").mkdir()
    spec = opts.spec_for(nl.OPTIONS)
    given = {"acquire": True, "mode": "all_data", "start": "2026-11-10", "products": ["dnb"], "satellites": ["NOAA21"], "aoi": "77,12.5,80.8,14.5"}
    clean = opts.validate(spec, given)
    led = Ledger(":memory:")
    r = run_feed(f, led, options=clean)
    assert r.status == "ok", r.stages
    assert len(src.downloads) == 2 and (data / "nights" / "2026" / "2026-11-10" / "passes" / "pass_01_2026-11-11_0100IST_noaa21" / "noaa21_2026-11-11_0100IST_dnb.nc").is_file()
    # the same request as a dry run downloads nothing more and needs no data folder
    src2 = FakeSource({"VJ202DNB": [Gran(gname("VJ202DNB", t))]})
    r2 = run_feed(feed(tmp_path / "root", source=src2, data_dir=None), Ledger(":memory:"), options=opts.validate(spec, {**given, "dry_run": True}))
    assert r2.status == "ok" and src2.downloads == []
    # a request that cannot be understood is a sentence and ends the run
    bad = run_feed(feed(tmp_path / "root", source=src), Ledger(":memory:"), options={"acquire": True, "start": "2026-11-10", "aoi": "1,2,3"})
    assert bad.status == "failed" and any("aoi must be four numbers" in (st.get("error") or "") for st in bad.stages)
    nothing = run_feed(feed(tmp_path / "root", source=src), Ledger(":memory:"), options={"acquire": True})
    assert nothing.status == "failed" and any("start night" in (st.get("error") or "") for st in nothing.stages)
    # the control API validates the new options too
    assert opts.validate(spec, {"mode": "download", "latest": True, "polygon": "[[13,77],[13,80],[14,80]]"})["mode"] == "download"
    for wrong in ({"mode": "everything"}, {"start": "yesterday"}, {"aoi": 5}, {"products": "dnb"}, {"polygon": "x" * 70000}):
        with pytest.raises(ValueError):
            opts.validate(spec, wrong)


def test_a_polygon_sets_the_searched_box_and_its_outline_is_the_overlap_area():
    req = nl.request_from_options({"acquire": True, "start": "2026-11-10", "polygon": json.dumps([[13.0, 77.0], [13.0, 80.0], [14.0, 80.0], [14.0, 77.0]])})
    assert req.aoi == (77.0, 13.0, 80.0, 14.0) and req.polygon is not None and req.nights == [__import__("datetime").date(2026, 11, 10)]
    assert nl.request_from_options({"start": "2026-11-10"}).aoi == (25.0, -15.0, 180.0, 75.0)                 # the Asia domain by default
    assert nl.request_from_options({"start": "2026-11-10"}).satellites == ["NOAA20", "NOAA21"]
    with pytest.raises(ValueError, match="outside the world"):
        nl.request_from_options({"start": "2026-11-10", "aoi": "10,50,20,40"})                             # south above north


def test_suomi_npp_geotiff_is_catalogued_alongside_noaa(tmp_path):
    night(tmp_path, "2026-11-20", sat="snpp", valid=321)
    s = Sink()
    r = run_feed(feed(tmp_path, sink=s), Ledger(":memory:"))
    assert r.status == "ok" and len(s.units) == 1
    assert s.units[0]["payload"]["satellites"][0]["satellite"] == "snpp"


def test_unified_nights_layout_is_scanned_and_delivered(tmp_path):
    ndir = tmp_path / "nights" / "2026" / "2026-11-24"
    ndir.mkdir(parents=True, exist_ok=True)
    tif = ndir / "noaa21_2026-11-24_radiance.tif"
    tif.write_bytes(b"tifbytes")
    (ndir / "noaa21_2026-11-24_qa.json").write_text(json.dumps({"granules_processed": 5, "surviving_clean_pixels": 432, "mean_radiance_nw": 3.4}))
    s = Sink()
    r = run_feed(feed(tmp_path, sink=s), Ledger(":memory:"))
    assert r.status == "ok" and len(s.units) == 1
    [sat] = s.units[0]["payload"]["satellites"]
    assert sat["tif"] == "nights/2026/2026-11-24/noaa21_2026-11-24_radiance.tif"
    assert sat["qa"] == "nights/2026/2026-11-24/noaa21_2026-11-24_qa.json"
    assert sat["valid_cells"] == 432 and sat["mean_radiance_nw"] == 3.4


def test_default_scrape_schedule_runs_every_hour_ist():
    from datetime import datetime, timedelta, timezone
    from ingestion_service.platform.config import load_settings
    from ingestion_service.runner.schedule import parse_schedule

    IST_TZ = timezone(timedelta(hours=5, minutes=30))
    sch = parse_schedule(load_settings({}).nightlight_run_at)
    # NASA is checked every hour on the hour: 20:30 -> 21:00, 06:30 -> 07:00, 07:30 -> 08:00
    assert sch.next_after(datetime(2026, 11, 25, 20, 30, tzinfo=IST_TZ)).astimezone(IST_TZ).hour == 21
    assert sch.next_after(datetime(2026, 11, 26, 6, 30, tzinfo=IST_TZ)).astimezone(IST_TZ).hour == 7
    assert sch.next_after(datetime(2026, 11, 26, 7, 30, tzinfo=IST_TZ)).astimezone(IST_TZ).hour == 8


def test_scheduled_auto_run_acquires_without_blocking_on_one_partial_failure(tmp_path):
    from datetime import datetime, timezone
    from ingestion_service.infrastructure.nightlight import laads as J
    from test_jpss_download import FakeSource, Gran, gname

    cur = J.night_id_of(datetime.now(timezone.utc))
    t_ok = datetime(cur.year, cur.month, cur.day, 19, 30, tzinfo=timezone.utc)
    if t_ok.date() != cur:
        t_ok = t_ok.replace(year=cur.year, month=cur.month, day=cur.day)

    class PartialSource(FakeSource):
        def download(self, granules, folder):
            super().download([g for g in granules if "CLDMSK" not in g.data_links()[0]], folder)

    src = PartialSource({
        "VJ202DNB": [Gran(gname("VJ202DNB", t_ok))],
        "VJ203DNB": [Gran(gname("VJ203DNB", t_ok))],
        "CLDMSK_L2_VIIRS_NOAA21": [Gran(gname("CLDMSK_L2_VIIRS_NOAA21", t_ok))],
    })
    (tmp_path / "root").mkdir()
    data = tmp_path / "data"
    f = feed(tmp_path / "root", source=src, data_dir=str(data))
    r = run_feed(f, Ledger(":memory:"))  # empty options -> scheduled auto-run
    assert r.status in ("ok", "partial")
    assert any(st["stage"] == "acquire" and st["status"] == "ok" for st in r.stages)
    assert any(st["stage"] == "process" and st["status"] == "ok" for st in r.stages)


def test_feed_default_pipeline_is_primary_and_download_script_dry_run(monkeypatch, tmp_path):
    from ingestion_service.platform.config import load_settings
    from ingestion_service.infrastructure.nightlight import download_script, laads as J

    s = load_settings({})
    assert s.nightlight_pipeline == "primary"
    assert s.nightlight_run_at.startswith("times:00:00") and s.nightlight_run_at.count(":00") >= 24

    called = {}

    class _DummySource:
        def login(self): called["login"] = True
        def search(self, short_name, t0, t1, bbox): return []
        def download(self, granules, folder): pass

    monkeypatch.setattr(J, "make_source", lambda pipeline, env: called.update(pipeline=pipeline) or _DummySource())
    rc = download_script.main(["--start", "2026-11-23", "--dry-run", "--dest", str(tmp_path)])
    assert rc == 0 and called["pipeline"] == "primary" and called.get("login") is True
