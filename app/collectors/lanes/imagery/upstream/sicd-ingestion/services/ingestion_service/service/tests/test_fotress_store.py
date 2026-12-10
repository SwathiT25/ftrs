"""The Fotress downloader, database and naming convention, connected to the ui project (service/jpss_live/fotress_store). No NASA, no network: a stub stands in for the downloader, the rasters are tiny."""
from __future__ import annotations

import csv
import json
import os
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from jpss_live import fotress_store as fs
from jpss_live.fotress_store import bridge, db, download_cli, index, naming, repository


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("JPSS_NIGHTLIGHT_DB", str(tmp_path / "nl.duckdb"))
    db.close_connection()
    bridge._LAST_INDEX.clear()
    yield
    db.close_connection()


def tif(path, value=3.0, cells=4):
    path.parent.mkdir(parents=True, exist_ok=True)
    a = np.full((10, 10), np.nan, dtype="float32")
    a.flat[:cells] = value
    with rasterio.open(path, "w", driver="GTiff", height=10, width=10, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 14.0, 0.1, 0.1), nodata=float("nan")) as dst:
        dst.write(a, 1)


def test_the_switch_is_off_unless_asked(monkeypatch):
    monkeypatch.delenv("JPSS_STORE", raising=False)
    assert fs.enabled() is False
    monkeypatch.setenv("JPSS_STORE", "fotress")
    assert fs.enabled() is True
    monkeypatch.setenv("JPSS_STORE", "other")
    assert fs.enabled() is False


def test_the_naming_convention_is_the_fotress_one_and_reads_the_ui_layout_too(tmp_path):
    root = tmp_path
    assert naming.radiance_tif_path(root, "2026-11-07", "NOAA21") == root / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif"
    assert naming.qa_json_path(root, "2026-11-07", "noaa21").name == "noaa21_2026-11-07_qa.json"
    assert naming.catalogue_path(root).name == "catalogue.csv" and naming.manifest_path(root).name == "download_manifest.csv"
    assert naming.parse_tif_name("noaa20_2026-11-07_radiance.tif") == ("noaa20", "2026-11-07")
    assert naming.parse_tif_name("vnl_noaa21_20261107_radiance.tif") == ("noaa21", "2026-11-07")           # the ui's own layout
    assert naming.parse_tif_name("rad_persistent.tif") is None


def test_a_night_is_stored_listed_and_replaced_in_the_database():
    d = date(2026, 11, 7)
    assert repository.list_nights() == []
    repository.upsert_night(d, "v1", [{"satellite": "noaa21", "tif": "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", "granules": 2, "valid_cells": 10, "mean_radiance": 4.5, "qa": None}],
                            {"noaa21": (77.0, 13.0, 78.0, 14.0)})
    repository.upsert_night(d, "v1", [{"satellite": "noaa20", "tif": "x/noaa20.tif", "granules": 1, "valid_cells": 10, "mean_radiance": 2.0}])
    rows = repository.get_night(d)
    assert [r["satellite"] for r in rows] == ["noaa20", "noaa21"] and rows[1]["bounds"] == {"west": 77.0, "south": 13.0, "east": 78.0, "north": 14.0} and rows[0]["bounds"] is None
    assert repository.best_product(rows)["satellite"] == "noaa21"                                     # equal cells: NOAA-21 wins
    repository.upsert_night(d, "v2", [{"satellite": "noaa21", "tif": "new.tif", "valid_cells": 99, "mean_radiance": 1.0}])
    assert [(r["tif"], r["version"]) for r in repository.get_night(d, "noaa21")] == [("new.tif", "v2")] and len(repository.list_nights()) == 2     # replaced, not doubled
    assert repository.known_versions() == {"2026-11-07": {"noaa20": "v1", "noaa21": "v2"}} and repository.list_nights(since=date(2026, 11, 8)) == []


def test_the_nights_on_disk_are_registered_in_both_layouts_and_only_changes_again(tmp_path):
    out = tmp_path / "outputs"
    tif(out / "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", 5.0, 4)                           # the ui's layout
    tif(out / "nights/2026/2026-11-08/noaa20_2026-11-08_radiance.tif", 2.0, 6)                       # the Fotress layout
    (out / "nightly/2026/11/vnl_noaa20_20261109_radiance.tif").parent.mkdir(parents=True, exist_ok=True)
    (out / "nightly/2026/11/vnl_noaa20_20261109_radiance.tif").write_bytes(b"")                      # an empty file: not a night
    with open(out / "nightly_catalogue.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["date", "satellite", "granules", "valid_cells", "mean_radiance_nW"]); w.writerow(["2026-11-07", "noaa21", 3, 123, 7.5])
    r = index.index_outputs(out)
    assert sorted(r["registered"]) == ["2026-11-07 noaa21", "2026-11-08 noaa20"] and r["errors"] == [] and r["skipped"] == 0
    n7 = repository.get_night(date(2026, 11, 7))[0]
    assert n7["tif"] == "nightly/2026/11/vnl_noaa21_20261107_radiance.tif" and (n7["granules"], n7["valid_cells"], n7["mean_radiance"]) == (3, 123, 7.5) and n7["bounds"]["west"] == 77.0     # numbers from the catalogue
    n8 = repository.get_night(date(2026, 11, 8))[0]
    assert n8["valid_cells"] == 0 and n8["tif"].startswith("nights/")                                # in no catalogue: registered with 0 cells, never read in the request path
    again = index.index_outputs(out)
    assert again["registered"] == [] and again["skipped"] == 2
    assert index.index_outputs(out, measure=True)["registered"] == ["2026-11-08 noaa20"]             # `--measure` reads it, once
    n8 = repository.get_night(date(2026, 11, 8))[0]
    assert n8["valid_cells"] == 6 and n8["mean_radiance"] == pytest.approx(2.0)
    tif(out / "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", 9.0, 8)                            # the file changes: registered again
    assert index.index_outputs(out)["registered"] == ["2026-11-07 noaa21"]


def test_the_bridge_answers_the_ui_in_the_shape_it_already_uses(tmp_path):
    out = tmp_path / "outputs"
    tif(out / "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", 5.0, 4)
    tif(out / "nightly/2026/11/vnl_noaa20_20261107_radiance.tif", 5.0, 4)
    tif(out / "nightly/2026/11/vnl_noaa20_20261108_radiance.tif", 1.0, 2)
    meta = bridge.dates_meta(out)
    assert set(meta) == {"2026-11-07", "2026-11-08"} and meta["2026-11-07"]["satellites"] == {"NOAA20", "NOAA21"} and meta["2026-11-08"]["satellites"] == {"NOAA20"}
    assert bridge.tif_path(out, "2026-11-07").name == "vnl_noaa21_20261107_radiance.tif"             # a tie goes to NOAA-21
    assert bridge.tif_path(out, "2026-11-08").name == "vnl_noaa20_20261108_radiance.tif"
    assert bridge.tif_path(out, "2026-12-01") is None and bridge.tif_path(out, "not-a-date") is None
    (out / "nightly/2026/11/vnl_noaa20_20261108_radiance.tif").unlink()                              # the file is gone: not offered
    assert bridge.tif_path(out, "2026-11-08") is None


def test_the_download_command_takes_the_ui_flags_and_runs_the_fotress_downloader(monkeypatch, tmp_path, capsys):
    seen = {}

    class Out:
        found, selected, downloaded, failed = 5, 5, 5, 0

    class Stub:
        def __init__(self, source, dest, say=None):
            seen["dest"] = dest

        def run(self, req):
            seen["req"] = req
            return Out()

    monkeypatch.setattr(download_cli.laads, "Downloader", Stub)
    monkeypatch.setattr(download_cli.laads, "make_source", lambda pipeline, env: seen.setdefault("pipeline", pipeline) or object())
    monkeypatch.delenv("DATA_DIR", raising=False)
    rc = download_cli.main(["--aoi", "67.5", "5.5", "98.5", "38", "--all-data", "--start", "2026-11-07", "--end", "2026-11-08", "--products", "dnb,cld", "--satellites", "NOAA20,NOAA21",
                            "--dest", str(tmp_path / "data")])
    req = seen["req"]
    assert rc == 0 and req.mode == "all_data" and [str(n) for n in req.nights] == ["2026-11-07", "2026-11-08"] and req.products == ["dnb", "cld"] and req.satellites == ["NOAA20", "NOAA21"]
    assert req.aoi == (67.5, 5.5, 98.5, 38.0) and req.dry_run is False and seen["dest"] == tmp_path / "data" and seen["pipeline"] == "primary"
    download_cli.main(["--latest", "--dry-run", "--no-fire"])                                         # the screened mode; a dry run writes nowhere
    assert seen["req"].mode == "download" and seen["req"].dry_run is True and seen["req"].with_fire is False and seen["dest"] is None and len(seen["req"].nights) == 1
    poly = {"type": "Polygon", "coordinates": [[[70, 10], [72, 10], [72, 12], [70, 12], [70, 10]]]}
    download_cli.main(["--all-data", "--latest", "--polygon", json.dumps(poly), "--dry-run"])         # an outline: its box is searched
    assert seen["req"].aoi == (70.0, 10.0, 72.0, 12.0) and seen["req"].polygon is not None
    assert "mode=all_data" in capsys.readouterr().out


def test_the_ui_token_name_is_understood(monkeypatch, tmp_path):
    monkeypatch.delenv("NASA_TOKEN", raising=False)
    monkeypatch.setenv("LAADS_TOKEN", "abc")
    monkeypatch.setattr(download_cli.laads, "Downloader", lambda *a, **k: type("D", (), {"run": lambda self, r: type("O", (), {"found": 0, "selected": 0, "downloaded": 0, "failed": 0})()})())
    monkeypatch.setattr(download_cli.laads, "make_source", lambda pipeline, env: env.get("NASA_TOKEN") or object())
    try:
        download_cli.main(["--latest", "--dry-run"])
        assert os.environ["NASA_TOKEN"] == "abc"
    finally:
        os.environ.pop("NASA_TOKEN", None)


def test_the_database_is_created_when_it_is_not_there_and_again_if_it_is_deleted(tmp_path):
    target = tmp_path / "nl.duckdb"
    assert not target.exists()
    assert db.init() == target.resolve() and target.exists() and repository.list_nights() == []
    db.close_connection()
    target.unlink()
    assert db.init() == target.resolve() and target.exists()                                          # gone: created again


def test_the_convention_folder_is_read_first_and_its_files_are_stored_by_full_path(tmp_path, monkeypatch):
    out, nas = tmp_path / "outputs", tmp_path / "Geoint_Night_Light"
    tif(out / "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", 5.0, 4)                              # in both places
    tif(nas / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif", 5.0, 4)
    tif(out / "nightly/2026/11/vnl_noaa21_20261109_radiance.tif", 5.0, 4)                              # only the ui has it (not synced yet)
    with open(nas / "catalogue.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["date", "satellite", "granules", "valid_cells", "mean_radiance_nW"]); w.writerow(["2026-11-07", "noaa21", 4, 321, 6.5])
    monkeypatch.setenv("JPSS_NIGHTLIGHT_ROOT", str(nas))
    r = index.index_outputs(out)
    assert sorted(r["registered"]) == ["2026-11-07 noaa21", "2026-11-09 noaa21"]
    a = repository.get_night(date(2026, 11, 7))[0]
    assert a["tif"] == (nas / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif").as_posix() and a["valid_cells"] == 321      # the convention folder's file and catalogue
    assert repository.get_night(date(2026, 11, 9))[0]["tif"] == "nightly/2026/11/vnl_noaa21_20261109_radiance.tif"                   # the ui's own, stored relative
    assert bridge.tif_path(out, "2026-11-07") == nas / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif" and bridge.tif_path(out, "2026-11-09").parent == out / "nightly/2026/11"
    monkeypatch.setenv("JPSS_NIGHTLIGHT_ROOT", str(tmp_path / "not-mounted"))                         # a folder that is not there is ignored, not an error
    assert index.convention_root() is None


def test_sync_reports_what_the_convention_folder_lacks_and_copies_it_only_when_asked(tmp_path):
    from jpss_live.fotress_store import sync
    out, nas = tmp_path / "outputs", tmp_path / "nas"
    tif(out / "nightly/2026/11/vnl_noaa21_20261107_radiance.tif", 5.0, 4)
    tif(out / "nightly/2026/11/vnl_noaa21_20261108_radiance.tif", 6.0, 4)
    (out / "qa").mkdir(parents=True); (out / "qa/qa_noaa21_20261108.json").write_text('{"surviving_clean_pixels": 4}')
    tif(nas / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif", 5.0, 4)                         # already there
    tif(nas / "nights/2026/2026-11-01/noaa20_2026-11-01_radiance.tif", 1.0, 1)                         # only there
    p = sync.plan(out, nas)
    assert p["present"] == 1 and [m["date"] for m in p["missing"]] == ["2026-11-08"] and p["extra"] == ["2026-11-01 noaa20"]
    assert not (nas / "nights/2026/2026-11-08").exists() and sync.main(["--outputs", str(out), "--root", str(nas)]) == 1       # a plain run changes nothing and says it is not in sync
    done = sync.apply(out, nas)
    assert done == {"copied": ["2026-11-08 noaa21"], "errors": []}
    d = nas / "nights/2026/2026-11-08"
    assert (d / "noaa21_2026-11-08_radiance.tif").is_file() and (d / "noaa21_2026-11-08_qa.json").is_file() and not list(d.glob("*.tmp"))
    assert sync.plan(out, nas)["missing"] == [] and sync.main(["--outputs", str(out), "--root", str(nas)]) == 0
    (d / "noaa21_2026-11-08_radiance.tif").write_bytes(b"keep me")                                       # never overwritten
    sync.apply(out, nas)
    assert (d / "noaa21_2026-11-08_radiance.tif").read_bytes() == b"keep me"


def test_without_an_area_the_download_covers_the_configured_domain_like_the_original(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("domain:\n  lat_min: -15.0\n  lat_max: 75.0\n  lon_min: 25.0\n  lon_max: 180.0\n")
    assert download_cli.default_aoi(cfg) == (25.0, -15.0, 180.0, 75.0)                              # W, S, E, N
    assert download_cli.default_aoi(tmp_path / "missing.yaml") == tuple(download_cli.laads.DEFAULT_AOI)   # no config: the Fotress default
    seen = {}

    class Out:
        found = selected = downloaded = failed = 0

    class Stub:
        def __init__(self, source, dest, say=None): pass

        def run(self, req):
            seen["aoi"] = req.aoi
            return Out()
    monkeypatch.setattr(download_cli.laads, "Downloader", Stub)
    monkeypatch.setattr(download_cli.laads, "make_source", lambda p, e: object())
    download_cli.main(["--latest", "--dry-run"])                                                      # the daily cycle passes no area
    assert seen["aoi"] == download_cli.default_aoi()
    download_cli.main(["--latest", "--dry-run", "--aoi", "70", "10", "80", "20"])                     # an explicit area still wins
    assert seen["aoi"] == (70.0, 10.0, 80.0, 20.0)
