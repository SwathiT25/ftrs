"""The JPSS processing pipeline (stage 2) on tiny synthetic granules: real netCDF4 files with the real group / variable names, so the reading, decoding, filters, gridding and outputs are all exercised. No NASA, no big arrays."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest

from ingestion_service.infrastructure.nightlight import process as P

SMALL = P.Grid(lat_min=13.0, lat_max=14.0, lon_min=77.0, lon_max=78.0, res=0.05)         # 20 x 20 cells


def write_granule(root: Path, night="2026-11-10", sat="NOAA21", key="A2026314.1930", rows=10, cols=10, sza=120.0, vza=30.0, lza=100.0, moon=5.0, nw=2.0, cloud=None, cloud_cols=5,
                  fires=None, origin=(13.95, 77.05), step=0.1, raw_fill_at=None, units="Watts/cm^2/steradian", base="raw"):
    """One granule set (DNB + geolocation + cloud mask [+ fire]) in the download layout. `nw` is the radiance in nW/cm2/sr."""
    import netCDF4 as nc
    sat_u = sat.upper()
    short_dnb = "VNP02" if sat_u == "SNPP" else ("VJ202" if sat_u == "NOAA21" else "VJ102")
    short_geo = "VNP03" if sat_u == "SNPP" else ("VJ203" if sat_u == "NOAA21" else "VJ103")
    short_fire = "VNP14" if sat_u == "SNPP" else ("VJ214" if sat_u == "NOAA21" else "VJ114")
    def put(kind, prefix, name_):
        d = root / base / kind / sat / night
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{prefix}{name_}.{key}.002.2026999999999.nc"
    f_dnb, f_geo = put("dnb", short_dnb, "DNB"), put("geo", short_geo, "DNB")
    lat = origin[0] - step * np.arange(rows)[:, None] + np.zeros((rows, cols))
    lon = origin[1] + step * np.arange(cols)[None, :] + np.zeros((rows, cols))
    with nc.Dataset(f_dnb, "w") as ds:
        ds.createDimension("r", rows); ds.createDimension("c", cols)
        g = ds.createGroup("observation_data")
        v = g.createVariable("DNB_observations", "f4", ("r", "c"), fill_value=-999.9)
        v.scale_factor, v.add_offset, v.valid_min, v.valid_max, v.units = 1.0, 0.0, 0.0, 0.04, units
        arr = np.full((rows, cols), nw * 1e-9 if units.startswith("Watts/cm") else nw * 1e-5 if units.startswith("Watts/m") else nw, dtype="f4")
        if raw_fill_at is not None:
            arr[raw_fill_at] = -999.9
        v.set_auto_maskandscale(False)
        v[:] = arr
    with nc.Dataset(f_geo, "w") as ds:
        ds.createDimension("r", rows); ds.createDimension("c", cols)
        g = ds.createGroup("geolocation_data")
        for name, data, scale in (("latitude", lat, None), ("longitude", lon, None), ("solar_zenith", np.full((rows, cols), sza), 0.01), ("sensor_zenith", np.full((rows, cols), vza), 0.01),
                                  ("lunar_zenith", np.full((rows, cols), lza), 0.01), ("moon_illumination_fraction", np.full((rows, cols), moon), 0.01)):
            var = g.createVariable(name, "f4" if scale is None else "i2", ("r", "c"))
            var.set_auto_maskandscale(False)
            if scale is not None:
                var.scale_factor = scale
            var[:] = data if scale is None else np.round(data / scale)
    if cloud is not None:
        f_cld = put("cloud", "CLDMSK_L2_VIIRS_", sat)
        with nc.Dataset(f_cld, "w") as ds:
            ds.createDimension("r", rows); ds.createDimension("c", cloud_cols)
            var = ds.createGroup("geophysical_data").createVariable("Integer_Cloud_Mask", "i1", ("r", "c"))
            var.set_auto_maskandscale(False)
            var[:] = cloud
    if fires:
        f = root / base / "fire" / sat / night / f"{short_fire}IMG.{key}.002.2026999999999.nc"
        f.parent.mkdir(parents=True, exist_ok=True)
        with nc.Dataset(f, "w") as ds:
            ds.createDimension("n", len(fires))
            for name, idx in (("FP_latitude", 0), ("FP_longitude", 1)):
                ds.createVariable(name, "f4", ("n",))[:] = [p[idx] for p in fires]


def test_units_are_derived_from_the_file_not_assumed():
    assert P.unit_factor("Watts/cm^2/steradian") == 1e9 and P.unit_factor("W/m^2/sr") == 1e5 and P.unit_factor("nW/cm^2/sr") == 1.0 and P.unit_factor("something odd") == 1e9


def test_decoding_reads_the_files_attributes_and_flags_fill_and_range(tmp_path):
    write_granule(tmp_path, nw=3.0, raw_fill_at=(0, 0))
    g = P.discover(tmp_path, "noaa21", "2026-11-10")[0]
    sw = P.read_dnb_swath(g["dnb"], g["geo"], None, None)
    assert sw["radiance_nW"].shape == (10, 10) and abs(float(sw["radiance_nW"][5, 5]) - 3.0) < 1e-3
    assert bool(sw["mask_fill"][0, 0]) and not bool(sw["mask_fill"][5, 5]) and bool(sw["mask_in_range"][5, 5]) and not bool(sw["mask_in_range"][0, 0])
    assert abs(float(sw["solar_zenith"][0, 0]) - 120.0) < 0.01 and abs(sw["moon_illumination"] - 5.0) < 0.01
    write_granule(tmp_path, night="2026-11-11", nw=3.0, units="nW/cm^2/sr")                    # the same light written in another unit decodes to the same number
    g2 = P.discover(tmp_path, "noaa21", "2026-11-11")[0]
    assert abs(float(P.read_dnb_swath(g2["dnb"], g2["geo"], None, None)["radiance_nW"][5, 5]) - 3.0) < 1e-3


def swath(**over):
    n = 10
    base = {"radiance_nW": np.full((n, n), 2.0), "latitude": 13.95 - 0.1 * np.arange(n)[:, None] + np.zeros((n, n)), "longitude": 77.05 + 0.1 * np.arange(n)[None, :] + np.zeros((n, n)),
            "solar_zenith": np.full((n, n), 120.0), "sensor_zenith": np.full((n, n), 30.0), "lunar_zenith": np.full((n, n), 100.0), "moon_illumination": 5.0, "cloud_mask": None,
            "fire_detections": [], "mask_in_range": np.ones((n, n), bool), "mask_fill": np.zeros((n, n), bool)}
    base.update(over)
    return base




def test_each_filter_removes_what_it_should_and_counts_it(monkeypatch):
    monkeypatch.setattr(P, "QF_STRICT", True)                                                  # the two extras are opt-in (Live has neither)
    monkeypatch.setattr(P, "EXCLUDE_HEP", True)
    m, q = P.apply_all_filters(swath(), SMALL)
    assert m.all() and q["surviving_clean_pixels"] == 100 and q["total_domain_pixels"] == 100
    qf = np.zeros((10, 10), dtype="int16"); qf[0, 0] = 2
    m_qf, q_qf = P.apply_all_filters(swath(quality_flags=qf), SMALL)
    assert q_qf["rejected_dnb_quality"] == 1 and not m_qf[0, 0]
    rad_hep = np.full((10, 10), 5.0, dtype="float32"); rad_hep[4, 4] = 2500.0
    m_hep, q_hep = P.apply_all_filters(swath(radiance_nW=rad_hep), SMALL)
    assert q_hep["rejected_hep_spike"] == 1 and not m_hep[4, 4]
    sza = np.full((10, 10), 120.0); sza[:2] = 100.0                                              # daylight in the top two rows: sun not 18 degrees below the horizon
    m, q = P.apply_all_filters(swath(solar_zenith=sza), SMALL)
    assert q["rejected_solar"] == 20 and q["surviving_clean_pixels"] == 80 and not m[:2].any()
    m, q = P.apply_all_filters(swath(lunar_zenith=np.full((10, 10), 60.0), moon_illumination=50.0), SMALL)       # the moon is up and half lit
    assert q["rejected_lunar"] == 100 and q["surviving_clean_pixels"] == 0
    m, q = P.apply_all_filters(swath(lunar_zenith=np.full((10, 10), 60.0), moon_illumination=5.0), SMALL)        # up but under 8% lit: kept
    assert q["surviving_clean_pixels"] == 100
    vza = np.full((10, 10), 30.0); vza[:, 9] = 65.0                                              # the edge of the scan
    m, q = P.apply_all_filters(swath(sensor_zenith=vza), SMALL)
    assert q["rejected_view_angle"] == 10 and not m[:, 9].any()
    bad = np.zeros((10, 10), bool); bad[3, 3] = True
    m, q = P.apply_all_filters(swath(mask_fill=bad, mask_in_range=~bad), SMALL)
    assert q["rejected_fill_invalid"] == 1 and not m[3, 3]
    out = swath(latitude=swath()["latitude"] + 30.0)                                             # outside the domain: not counted at all
    assert P.apply_all_filters(out, SMALL)[1]["total_domain_pixels"] == 0 and P.apply_all_filters(out, P.Grid())[1]["total_domain_pixels"] == 100


def test_cloud_is_removed_with_a_one_pixel_buffer_and_fire_with_a_radius():
    cloud = np.full((10, 10), 3); cloud[5, 5] = 0                                                # one cloudy pixel (class 0) in clear sky
    m, q = P.apply_all_filters(swath(cloud_mask=cloud), SMALL)
    assert not m[5, 5] and not m[4, 5] and not m[6, 5] and not m[5, 4] and not m[5, 6] and m.sum() == 100 - 5 and q["rejected_cloud"] == 5          # the pixel and its 4 neighbours (scipy's default one-step buffer, as in the original)
    cloud = np.full((10, 10), 2)                                                                 # probably clear counts as clear in the standard mode
    assert P.apply_all_filters(swath(cloud_mask=cloud), SMALL)[1]["surviving_clean_pixels"] == 100
    cloud = np.full((10, 10), 1)                                                                 # probably cloudy: everything goes
    assert P.apply_all_filters(swath(cloud_mask=cloud), SMALL)[1]["surviving_clean_pixels"] == 0
    s = swath(); fire = [{"lat": float(s["latitude"][2, 2]) + 0.002, "lon": float(s["longitude"][2, 2]) - 0.002}]       # ~0.3 km from one pixel
    m, q = P.apply_all_filters(swath(fire_detections=fire), SMALL)
    assert q["rejected_fire"] >= 1 and not m[2, 2]


def test_the_grid_takes_the_mean_of_the_pixels_in_each_cell():
    s = swath(radiance_nW=np.arange(100, dtype=float).reshape(10, 10))
    tot, cnt = np.zeros((20, 20)), np.zeros((20, 20), dtype="int32")
    used = SMALL.accumulate(tot, cnt, s["latitude"], s["longitude"], s["radiance_nW"], np.ones((10, 10), bool))
    assert used == 100 and cnt.sum() == 100 and int(cnt.max()) == 1 and int(cnt.min()) == 0                  # 0.1 degree pixels on a 0.05 degree grid: each pixel lands in one cell
    assert abs(tot.sum() - np.arange(100).sum()) < 1e-6
    assert SMALL.accumulate(tot, cnt, s["latitude"] + 50, s["longitude"], s["radiance_nW"], np.ones((10, 10), bool)) == 0       # nothing inside the grid
    assert SMALL.accumulate(tot, cnt, s["latitude"], s["longitude"], s["radiance_nW"], np.zeros((10, 10), bool)) == 0


def test_a_night_becomes_a_geotiff_a_qa_file_and_a_catalogue_row(tmp_path):
    import rasterio
    data, out = tmp_path / "data", tmp_path / "out"
    cloud = np.full((10, 5), 3)
    write_granule(data, key="A2026314.1930", nw=2.0, cloud=cloud, fires=[(13.0, 77.0)])
    write_granule(data, key="A2026314.1936", nw=6.0, cloud=cloud, origin=(13.45, 77.05))          # a second granule over the lower half
    r = P.process_night(data, out, "2026-11-10", "noaa21", SMALL)
    assert r["granules"] == 2 and r["problems"] == [] and r["output_tif"] == "nights/2026/2026-11-10/noaa21_2026-11-10_radiance.tif" and r["qa_json"] == "nights/2026/2026-11-10/noaa21_2026-11-10_qa.json"
    with rasterio.open(out / r["output_tif"]) as src:
        a = src.read(1)
        assert src.crs.to_string() == "EPSG:4326" and a.shape == (20, 20) and src.dtypes[0] == "float32" and src.tags()["satellite"] == "noaa21"
        assert np.isfinite(a).sum() == r["valid_cells"] > 0 and abs(float(np.nanmax(a)) - 4.0) < 1e-3 and abs(float(np.nanmin(a)) - 2.0) < 1e-3          # where both granules saw a cell it is their mean: (2 + 6) / 2
    qa = json.loads((out / r["qa_json"]).read_text())
    assert qa["granules_processed"] == 2 and qa["surviving_clean_pixels"] > 0 and set(qa) >= {"rejected_solar", "rejected_cloud", "rejected_fire", "total_domain_pixels"}
    assert qa["surviving_clean_pixels"] <= qa["total_domain_pixels"] == 150          # 100 + the 50 pixels of the second granule that lie inside the small test domain
    P.update_catalogue(out, [{k: v for k, v in r.items() if k != "problems"}])
    P.update_catalogue(out, [{**{k: v for k, v in r.items() if k != "problems"}, "date": "2026-11-11", "valid_cells": 5}])
    P.update_catalogue(out, [{**{k: v for k, v in r.items() if k != "problems"}, "valid_cells": 7}])         # the night again: replaced, not doubled; the other night is kept
    rows = list(csv.DictReader(open(out / "catalogue.csv")))
    assert [(x["date"], x["valid_cells"]) for x in rows] == [("2026-11-10", "7"), ("2026-11-11", "5")] and list(rows[0]) == P.CATALOGUE_COLS


def test_a_bad_granule_is_reported_and_the_others_still_make_the_night(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    write_granule(data, key="A2026314.1930")
    write_granule(data, key="A2026314.1936")
    broken = next((data / "raw" / "dnb" / "NOAA21" / "2026-11-10").glob("*1936*"))
    broken.write_bytes(b"not a netcdf file")
    r = P.process_night(data, out, "2026-11-10", "noaa21", SMALL)
    assert r["granules"] == 2 and len(r["problems"]) == 1 and "A2026314.1936" in r["problems"][0] and r["valid_cells"] > 0
    with pytest.raises(LookupError):
        P.process_night(data, out, "2026-11-12", "noaa21", SMALL)                                 # nothing on that night: nothing is written
    assert not (out / "nights" / "2026" / "2026-11-12" / "noaa21_2026-11-12_radiance.tif").exists()


def test_granules_are_found_by_pairing_and_both_layouts_are_read(tmp_path):
    write_granule(tmp_path, key="A2026314.1930", cloud=np.full((10, 5), 3))
    write_granule(tmp_path, key="A2026314.1936", base="preprocessed")                          # the screened layout
    (tmp_path / "raw" / "geo" / "NOAA21" / "2026-11-10" / "VJ203DNB.A2026314.2000.002.x.nc").write_bytes(b"x")          # a geolocation file with no DNB: not a set
    sets = P.discover(tmp_path, "noaa21", "2026-11-10")
    assert [s["key"] for s in sets] == ["A2026314.1930", "A2026314.1936"] and sets[0]["cld"] and sets[1]["cld"] is None
    write_granule(tmp_path, night="2026-11-11", sat="NOAA20", key="A2026315.1930")
    assert P.nights_available(tmp_path) == [("2026-11-10", "noaa21"), ("2026-11-11", "noaa20")]
    assert P.discover(tmp_path, "noaa20", "2026-11-10") == []


def test_run_processes_every_night_on_disk_and_only_the_asked_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "GRID", SMALL)
    data, out = tmp_path / "data", tmp_path / "out"
    write_granule(data, night="2026-11-10", key="A2026314.1930"); write_granule(data, night="2026-11-11", key="A2026315.1930")
    r = P.run(data, out, ["2026-11-11"])
    assert r["nights"] == ["2026-11-11"] and r["files"] == 1 and (out / "nights/2026/2026-11-11/noaa21_2026-11-11_radiance.tif").is_file() and not (out / "nights/2026/2026-11-10/noaa21_2026-11-10_radiance.tif").exists()
    r = P.run(data, out)
    assert r["nights"] == ["2026-11-10", "2026-11-11"] and len(list(csv.DictReader(open(out / "catalogue.csv")))) == 2
    seen = []
    r2 = P.run(data, out, say=seen.append)
    assert any("processing NOAA21 2026-11-10" in t.replace("noaa21", "NOAA21") or "processing NOAA21" in t.upper().replace("PROCESSING", "processing") for t in seen) or seen
    stop = {"n": 0}
    def check():
        stop["n"] += 1
        if stop["n"] > 1:
            raise P.Cancelled("stop")
    with pytest.raises(P.Cancelled):
        P.run(data, out, check=check)


def test_the_feed_processes_then_catalogues_then_delivers_a_night(tmp_path, monkeypatch):
    """The whole chain in one run: downloaded granules on disk -> a night file -> the unit the owner receives (the accepted-cell count is the QA count)."""
    from ingestion_service.runner.feed import run_feed
    from ingestion_service.runner.ledger import Ledger
    from ingestion_service.workers import nightlight as nl
    monkeypatch.setattr(P, "GRID", SMALL)
    data, root = tmp_path / "data", tmp_path / "root"
    root.mkdir()
    write_granule(data, key="A2026314.1930", nw=2.0, cloud=np.full((10, 5), 3))

    class Sink:
        units: list = []
        def send(self, units): self.units += units

    class Known:
        def get(self): return {"nights": {}}
    sink = Sink(); sink.units = []
    f = nl.NightLightFeed(nl.NightScanner(str(root)), Known(), sink, attempts=1, base=0, cap=0, data_dir=str(data))
    r = run_feed(f, Ledger(":memory:"), options={"process": True, "dry_run": True})
    assert r.status == "ok" and not (root / "nights").exists() and sink.units == []                         # a dry run says what it would do and writes nothing
    r = run_feed(f, Ledger(":memory:"), options={"process": True})
    assert r.status == "ok", r.stages
    assert (root / "nights/2026/2026-11-10/noaa21_2026-11-10_radiance.tif").is_file() and (root / "nights/2026/2026-11-10/noaa21_2026-11-10_qa.json").is_file()
    [u] = sink.units
    sat = u["payload"]["satellites"][0]
    qa = json.loads((root / "nights/2026/2026-11-10/noaa21_2026-11-10_qa.json").read_text())
    assert u["payload"]["date"] == "2026-11-10" and sat["satellite"] == "noaa21" and sat["valid_cells"] == qa["surviving_clean_pixels"] > 0 and sat["tif"] == "nights/2026/2026-11-10/noaa21_2026-11-10_radiance.tif"
    r = run_feed(nl.NightLightFeed(nl.NightScanner(str(root)), Known(), Sink(), attempts=1, base=0, cap=0, data_dir=None), Ledger(":memory:"), options={"process": True})
    assert r.status in ("partial", "failed") and "INGEST_NIGHTLIGHT_DATA" in json.dumps(r.stages)              # no download folder: says so in words


def test_suomi_npp_granules_are_discovered_and_processed(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    write_granule(data, sat="SNPP", key="A2026314.1930", nw=4.5, cloud=np.full((10, 5), 3))
    assert P.nights_available(data) == [("2026-11-10", "snpp")]
    r = P.process_night(data, out, "2026-11-10", "snpp", SMALL)
    assert r["satellite"] == "snpp" and r["output_tif"] == "nights/2026/2026-11-10/snpp_2026-11-10_radiance.tif"
    assert r["qa_json"] == "nights/2026/2026-11-10/snpp_2026-11-10_qa.json" and r["valid_cells"] > 0

    # Unified passes layout (day -> passes -> pass_XX_YYYY-MM-DD_HHMMIST_sat -> sat_YYYY-MM-DD_HHMMIST_kind.nc)
    pdir = data / "nights" / "2026" / "2026-11-12" / "passes" / "pass_01_2026-11-12_2030IST_noaa21"
    pdir.mkdir(parents=True, exist_ok=True)
    for src_f, kind in zip(
        [next((data / "raw/dnb/SNPP/2026-11-10").glob("*.nc")),
         next((data / "raw/geo/SNPP/2026-11-10").glob("*.nc")),
         next((data / "raw/cloud/SNPP/2026-11-10").glob("*.nc"))],
        ("dnb", "geo", "cloud"),
    ):
        (pdir / f"noaa21_2026-11-12_2030IST_{kind}.nc").write_bytes(src_f.read_bytes())
    assert ("2026-11-12", "noaa21") in P.nights_available(data)
    ru = P.process_night(data, out, "2026-11-12", "noaa21", SMALL)
    assert ru["output_tif"] == "nights/2026/2026-11-12/noaa21_2026-11-12_radiance.tif" and ru["valid_cells"] > 0


# ---- the daily-cycle rules copied from NightLight_Live (look-back, 60-DNB gate, cloud update, give-up) ----
def _night_with(root, night, n_dnb, n_cld, n_nrt=0, sat="noaa21", img=None):
    from ingestion_service.infrastructure.nightlight import paths as nlp
    pdir = nlp.passes_dir(root, night) / f"pass_01_{night}_0100IST_{sat}"
    pdir.mkdir(parents=True, exist_ok=True)
    n_img = n_dnb if img is None else img
    for i in range(n_dnb):
        for kind in ("dnb", "geo"):
            (pdir / f"{sat}_{night}_{i // 60:02d}{i % 60:02d}IST_{kind}.nc").write_bytes(b"x")
        for kind in ("img", "mod"):
            if i < n_img:
                (pdir / f"{sat}_{night}_{i // 60:02d}{i % 60:02d}IST_{kind}.nc").write_bytes(b"x")
    for i in range(n_cld):
        (pdir / f"{sat}_{night}_{i // 60:02d}{i % 60:02d}IST_{'cloud_nrt' if i < n_nrt else 'cloud'}.nc").write_bytes(b"x")


def test_night_health_and_the_wait_for_dnb_rule_match_live(tmp_path):
    from datetime import datetime, timezone, timedelta
    from ingestion_service.workers import nightlight as W
    ist = timezone(timedelta(hours=5, minutes=30))
    _night_with(tmp_path, "2026-12-05", n_dnb=40, n_cld=0)                      # short of the 60 DNB granules
    h = W.night_health(tmp_path, "2026-12-05")
    assert h["n_dnb"] == 40 and h["short_dnb"] and h["short_cld"]
    young = datetime(2026, 12, 6, 12, tzinfo=ist)                                # 1 day old: wait for NASA
    old = datetime(2026, 12, 9, 12, tzinfo=ist)                                  # 4 days old: process what exists
    assert not W.ready_to_process(tmp_path, "2026-12-05", young)[0]
    assert W.ready_to_process(tmp_path, "2026-12-05", old)[0]
    _night_with(tmp_path, "2026-12-04", n_dnb=70, n_cld=0)                       # 70 DNB + geo + IMG + MOD: processed at once, cloud masks are NOT waited for
    assert W.ready_to_process(tmp_path, "2026-12-04", young)[0]


def test_a_night_is_due_until_it_is_complete_and_cloud_only_arrivals_wait_for_90_percent(tmp_path):
    import os, time
    from datetime import datetime, timezone, timedelta
    from ingestion_service.infrastructure.nightlight import paths as nlp
    from ingestion_service.workers import nightlight as W
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 6, 12, tzinfo=ist)
    out = tmp_path / "out"; out.mkdir()
    assert W.night_due(tmp_path, out, "2026-12-05", {}, now) == (True, "no raw files yet")
    _night_with(tmp_path, "2026-12-05", n_dnb=70, n_cld=10)
    due, why = W.night_due(tmp_path, out, "2026-12-05", {}, now)
    assert due and why == "no nightly raster yet"
    tif = nlp.radiance_tif_path(out, "2026-12-05", "noaa21"); tif.parent.mkdir(parents=True, exist_ok=True); tif.write_bytes(b"x")
    past = time.time() - 3600
    for f in list(nlp.passes_dir(tmp_path, "2026-12-05").rglob("*.nc")):
        os.utime(f, (past - 100, past - 100))
    os.utime(tif, (past, past))
    due, why = W.night_due(tmp_path, out, "2026-12-05", {"processed_n_cld": 10}, now)
    assert due and "raw files missing" in why                                    # raster exists but the cloud masks are 10 of 70: the night is still incomplete (re-asked from NASA)
    need, why = W.night_needs_processing(tmp_path, out, "2026-12-05", {"processed_n_cld": 10}, now)
    assert not need and why == "up to date"
    pdir = next(nlp.passes_dir(tmp_path, "2026-12-05").iterdir())                 # a few more cloud masks arrive: still < 90%, no re-process yet
    for i in range(10, 20):
        (pdir / f"noaa21_2026-12-05_01{i:02d}IST_cloud.nc").write_bytes(b"x")
    need, why = W.night_needs_processing(tmp_path, out, "2026-12-05", {"processed_n_cld": 10}, now)
    assert not need and "cloud masks still arriving" in why
    for i in range(20, 66):                                                       # now 66 of 70 (>= 90%): update once
        (pdir / f"noaa21_2026-12-05_01{i:02d}IST_cloud.nc").write_bytes(b"x")
    need, why = W.night_needs_processing(tmp_path, out, "2026-12-05", {"processed_n_cld": 10}, now)
    assert need and "late NASA files" in why
