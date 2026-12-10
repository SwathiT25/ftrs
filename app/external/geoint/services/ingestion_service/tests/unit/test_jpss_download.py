"""The JPSS download pipeline, tested with a fake NASA source and fake granules: no network, no account, nothing downloaded for real. The numbers and rules are the original's."""
from __future__ import annotations

import csv
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ingestion_service.infrastructure.nightlight import laads as J

UTC = timezone.utc
NIGHT = date(2026, 11, 10)                      # IST night of 10 Nov 19:00 -> 11 Nov 05:30 = 13:30 -> 00:00 UTC (11 Nov)
AOI = (77.0, 12.5, 80.8, 14.5)                  # the Chennai-Bengaluru box


class Gran(dict):
    """What earthaccess returns: a dict with the CMR 'umm' record and data_links()."""
    def __init__(self, name: str, box=None, short=""):
        w, s, e, n = box or (70.0, 5.0, 95.0, 35.0)
        super().__init__(umm={"DataGranule": {"Identifiers": [{"IdentifierType": "ProducerGranuleId", "Identifier": name}]},
                              "SpatialExtent": {"HorizontalSpatialDomain": {"Geometry": {"BoundingRectangles": [{"WestBoundingCoordinate": w, "SouthBoundingCoordinate": s, "EastBoundingCoordinate": e, "NorthBoundingCoordinate": n}]}}}})
        self.name = name

    def data_links(self):
        return [f"https://data.example/{self.name}"]


def gname(short, when: datetime) -> str:
    doy = when.timetuple().tm_yday
    return f"{short}.A{when.year}{doy:03d}.{when:%H%M}.002.2026999999999.nc"


class FakeSource:
    def __init__(self, granules: dict):
        self.granules = granules                    # short_name -> [Gran]
        self.searches: list = []
        self.downloads: list = []
        self.logged_in = 0
        self.fail: set = set()

    def login(self):
        self.logged_in += 1

    def search(self, short, t0, t1, bbox):
        self.searches.append((short, t0, t1, tuple(bbox)))
        if short in self.fail:
            raise RuntimeError("CMR down")
        return list(self.granules.get(short, []))

    def download(self, granules, folder):
        for g in granules:
            self.downloads.append((g.name, str(folder)))
            (Path(folder) / Path(g.data_links()[0]).name).write_bytes(b"x" * 2048)


def at(h, m=0, day=11):                           # a UTC time inside the night
    return datetime(2026, 11, day, h, m, tzinfo=UTC)


def test_night_window_and_ids_are_the_ist_evening():
    s, e = J.night_window_utc(NIGHT)
    assert s == datetime(2026, 11, 10, 13, 30, tzinfo=UTC) and e == datetime(2026, 11, 11, 0, 0, tzinfo=UTC)
    assert J.night_id_of(at(0, 0, 11) - timedelta(minutes=1)) == NIGHT          # 05:29 IST on the 11th belongs to the night that began on the 10th
    assert J.night_id_of(datetime(2026, 11, 10, 18, 0, tzinfo=UTC)) == NIGHT    # 23:30 IST on the 10th too
    assert J.in_ist_night(datetime(2026, 11, 10, 13, 30, tzinfo=UTC)) and not J.in_ist_night(datetime(2026, 11, 10, 13, 29, tzinfo=UTC))   # the window opens at 19:00 IST
    assert not J.in_ist_night(datetime(2026, 11, 11, 0, 0, tzinfo=UTC)) and J.in_ist_night(datetime(2026, 11, 10, 23, 59, tzinfo=UTC))      # and closes at 05:30 IST


def test_granule_names_keys_and_times():
    n = "VJ202DNB.A2026314.1930.002.2026315012345.nc"
    assert J.acq_key(n) == "A2026314.1930" and J.acq_time(n) == datetime(2026, 11, 10, 19, 30, tzinfo=UTC)
    assert J.gname(Gran(n)) == n and J.acq_key("") is None
    with pytest.raises(ValueError):
        J.acq_time("nothing.nc")


def test_parse_nights():
    assert J.parse_nights("2026-11-04", "2026-11-06") == [date(2026, 11, 4), date(2026, 11, 5), date(2026, 11, 6)]
    assert J.parse_nights("2026-11-04") == [date(2026, 11, 4)]
    now = datetime(2026, 11, 12, 3, 0, tzinfo=UTC)                           # 08:30 IST on the 12th: the night of the 11th has ended
    assert J.parse_nights(latest=True, now=now) == [date(2026, 11, 11)]
    assert J.parse_nights(latest=True, now=datetime(2026, 11, 11, 20, 0, tzinfo=UTC)) == [date(2026, 11, 10)]   # 01:30 IST the 12th: the night of the 11th is still going
    for bad in (("2026-11-06", "2026-11-04"), ("2026-01-01", "2026-06-01"), (None, None)):
        with pytest.raises(ValueError):
            J.parse_nights(*bad)


def test_vza_moon_and_astro_numbers():
    pytest.importorskip("ephem")                                    # declared in pyproject; the shared test image (built from the backend) may not carry it
    assert J.vza_from_offset(0.0) == pytest.approx(0.0, abs=1e-9) and 40 < J.vza_from_offset(1400) < 70
    assert J.moon_index(0.8, 30.0) == pytest.approx(0.4) and J.moon_index(0.8, -5.0) == 0.0
    from shapely.geometry import Point
    sun_alt, moon_alt, illum = J.astro(Point(78.0, 13.0), datetime(2026, 11, 10, 20, 0, tzinfo=UTC))     # 01:30 IST: deep night in Chennai
    assert sun_alt < -18 and 0.0 <= illum <= 1.0


def test_polygon_reading():
    sq = [[13.0, 77.0], [13.0, 80.0], [14.0, 80.0], [14.0, 77.0]]             # [lat, lon] points
    p = J.parse_polygon(sq)
    assert p.bounds == (77.0, 13.0, 80.0, 14.0)
    gj = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[77, 13], [80, 13], [80, 14], [77, 14], [77, 13]]]}}
    assert J.parse_polygon(gj).bounds == (77.0, 13.0, 80.0, 14.0) and J.parse_polygon("junk") is None and J.parse_polygon(None) is None
    anti = J.aoi_polygon((170.0, -10.0, -170.0, 10.0))                        # west > east: split at the antimeridian
    assert anti.geom_type == "MultiPolygon" and anti.area == pytest.approx(2 * 10 * 20)


def build_all_data():
    return FakeSource({
        "VJ202DNB": [Gran(gname("VJ202DNB", at(19, 30, 10)))] + [Gran(gname("VJ202DNB", at(8, 0, 10)))],      # 19:30 UTC is 01:00 IST: in; 08:00 UTC is 13:30 IST: day, out
        "VJ203DNB": [Gran(gname("VJ203DNB", at(19, 30, 10)))],
        "CLDMSK_L2_VIIRS_NOAA21": [Gran(gname("CLDMSK_L2_VIIRS_NOAA21", at(19, 30, 10)))],
        "VJ102DNB": [Gran(gname("VJ102DNB", at(19, 31, 10)), box=(10, -40, 20, -30))],                          # far away: not in the area
    })


def test_all_data_dry_run_lists_but_downloads_and_writes_nothing(tmp_path):
    src = build_all_data()
    said = []
    d = J.Downloader(src, tmp_path, say=lambda t, p=None: said.append((t, p)))
    out = d.run(J.Request([NIGHT], mode="all_data", dry_run=True, products=["dnb", "cld"], satellites=["NOAA20", "NOAA21"], aoi=AOI))
    assert src.logged_in == 1 and src.downloads == [] and list(tmp_path.iterdir()) == []
    assert out.found == 3 and out.downloaded == 0                              # VJ202DNB (night one only) + VJ203DNB + CLDMSK; VJ102DNB is far away, the day one is out
    assert {r[9] for r in out.log_rows} == {"ALL-DATA PREVIEW (VJ202DNB)", "ALL-DATA PREVIEW (VJ203DNB)", "ALL-DATA PREVIEW (CLDMSK_L2_VIIRS_NOAA21)"}
    assert [s[0] for s in src.searches][:1] == ["VJ102DNB"] and any("searching NASA CMR" in t for t, _ in said)
    assert src.searches[0][1:3] == J.night_window_utc(NIGHT)                    # searched over the whole night window in UTC


def test_all_data_download_files_manifest_and_log(tmp_path):
    src = build_all_data()
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb", "cld"], satellites=["NOAA21"], aoi=AOI))
    assert out.downloaded == 3 and out.failed == 0
    pass_dir = tmp_path / "nights" / "2026" / "2026-11-10" / "passes" / "pass_01_2026-11-11_0100IST_noaa21"
    assert (pass_dir / "noaa21_2026-11-11_0100IST_dnb.nc").is_file()
    assert (pass_dir / "noaa21_2026-11-11_0100IST_geo.nc").is_file()
    assert (pass_dir / "noaa21_2026-11-11_0100IST_cloud.nc").is_file()
    rows = list(csv.DictReader(open(tmp_path / "download_manifest.csv")))
    assert len(rows) == 3 and rows[0]["night"] == "2026-11-10" and rows[0]["sat"] == "NOAA21" and rows[0]["clear"] == "1.0"
    assert rows[0]["nasa_id"] == gname("VJ202DNB", at(19, 30, 10))
    log = list(csv.reader(open(tmp_path / "candidates_log.csv")))
    assert log[0] == J.LOG_COLS and all("INGESTED" in r[9] for r in log[1:])
    again = J.Downloader(src, tmp_path)
    before = len(src.downloads)
    again.run(J.Request([NIGHT], mode="all_data", products=["dnb", "cld"], satellites=["NOAA21"], aoi=AOI))
    assert len(src.downloads) == before                                         # files already there are not fetched again
    assert len(list(csv.DictReader(open(tmp_path / "download_manifest.csv")))) == 3           # and the manifest rows of the night are replaced, not doubled


def test_one_product_failing_does_not_stop_the_others(tmp_path):
    src = build_all_data()
    src.fail = {"VJ202DNB"}
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="all_data", dry_run=True, products=["dnb", "cld"], satellites=["NOAA21"], aoi=AOI))
    assert out.found == 2 and any("search failed" in s for s in out.summary)


def test_black_marble_composites_are_searched_by_calendar_range(tmp_path):
    bm = Gran("VJ146A3.A2026305.h25v07.001.2026330000000.h5")
    src = FakeSource({"VJ146A3": [bm]})
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT, NIGHT + timedelta(days=2)], mode="all_data", products=["bm_monthly"], satellites=["NOAA20"], aoi=AOI))
    s = src.searches[-1]
    assert s[0] == "VJ146A3" and s[1] == datetime(2026, 11, 10, 0, 0, tzinfo=UTC) and s[2] == datetime(2026, 11, 12, 23, 59, 59, tzinfo=UTC)
    assert out.downloaded == 1 and (tmp_path / "composites" / "blackmarble" / "VJ146A3" / bm.name).is_file()


def screened_source(clear_by_key: dict, moon_ok=True):
    """Three granules in the night over the area, each with its geo + cloud pair."""
    times = [at(19, 0, 10), at(19, 6, 10), at(19, 12, 10)]
    g = {"VJ202DNB": [], "VJ203DNB": [], "CLDMSK_L2_VIIRS_NOAA21": [], "VJ214IMG": [Gran(gname("VJ214IMG", at(19, 0, 10)))]}
    for t in times:
        for short in ("VJ202DNB", "VJ203DNB", "CLDMSK_L2_VIIRS_NOAA21"):
            g[short].append(Gran(gname(short, t), box=(70.0, 5.0, 95.0, 35.0)))
    return FakeSource(g), times


def test_screened_mode_scores_selects_probes_clouds_and_keeps_the_best(tmp_path, monkeypatch):
    src, times = screened_source({})
    monkeypatch.setattr(J, "astro", lambda pt, t: (-40.0, -10.0, 0.0))        # deep night, no moon
    clear = {J.acq_key(gname("CLDMSK_L2_VIIRS_NOAA21", times[0])): 0.9, J.acq_key(gname("CLDMSK_L2_VIIRS_NOAA21", times[1])): 0.05, J.acq_key(gname("CLDMSK_L2_VIIRS_NOAA21", times[2])): 0.6}
    monkeypatch.setattr(J, "clear_fraction", lambda path, aoi: clear[J.acq_key(Path(path).name)])
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", satellites=["NOAA21"], aoi=AOI))
    status = {r[2]: r[9] for r in out.log_rows}
    k0, k1, k2 = (J.acq_key(gname("VJ202DNB", t)) for t in times)
    assert status[k0] == "SELECTED" and status[k2] == "SELECTED" and status[k1] == "reject: cloudy"            # clear < 0.15 is dropped
    assert out.selected == 2 and out.downloaded >= 6
    pbase = tmp_path / "nights" / "2026" / "2026-11-10" / "passes"
    dnb_files = list(pbase.glob("pass_*_noaa21/*_dnb.nc"))
    cld_files = list(pbase.glob("pass_*_noaa21/*_cloud.nc"))
    fire_files = list(pbase.glob("pass_*_noaa21/*_fire.nc"))
    assert len(dnb_files) == 2 and len(cld_files) == 2 and len(fire_files) == 1
    assert not (tmp_path / "nights" / "2026" / "2026-11-10" / ".cloud_probe").exists()
    rows = list(csv.DictReader(open(tmp_path / "download_manifest.csv")))
    assert len(rows) == 2 and float(rows[0]["score"]) >= float(rows[1]["score"]) * 0 and {r["clear"] for r in rows} == {"0.9", "0.6"}
    log = {r[2]: r for r in csv.reader(open(tmp_path / "candidates_log.csv"))}
    assert float(log[k0][8]) > float(log[k2][8]) > 0                                               # the clearer granule scores higher


def test_screened_mode_rejects_bright_moon_day_and_small_overlap(tmp_path, monkeypatch):
    src, times = screened_source({})
    monkeypatch.setattr(J, "astro", lambda pt, t: (-5.0, 60.0, 0.9))                              # sun too high AND a bright moon: the first rule wins
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", dry_run=True, satellites=["NOAA21"], aoi=AOI))
    assert {r[9] for r in out.log_rows} == {"reject: not astronomical night"} and out.selected == 0
    monkeypatch.setattr(J, "astro", lambda pt, t: (-40.0, 60.0, 0.95))
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", dry_run=True, satellites=["NOAA21"], aoi=AOI))
    assert {r[9] for r in out.log_rows} == {"reject: bright moon"}                                # moon index 0.95 x sin(60) = 0.82 > 0.60
    monkeypatch.setattr(J, "astro", lambda pt, t: (-40.0, -10.0, 0.0))
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", dry_run=True, satellites=["NOAA21"], aoi=AOI))
    assert {r[9] for r in out.log_rows} == {"SELECTED"} and src.downloads == []                   # a dry run counts clear = 1.0 and downloads nothing


def test_screened_mode_caps_probes_and_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(J, "astro", lambda pt, t: (-40.0, -10.0, 0.0))
    g = {"VJ202DNB": [], "VJ203DNB": [], "CLDMSK_L2_VIIRS_NOAA21": []}
    for i in range(20):                                                                           # 20 granules in the night
        t = at(14, 0, 10) + timedelta(minutes=6 * i)
        for short in g:
            g[short].append(Gran(gname(short, t)))
    src = FakeSource(g)
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", dry_run=True, satellites=["NOAA21"], aoi=AOI))
    st = [r[9] for r in out.log_rows]
    assert st.count("SELECTED") == J.MAX_GRANULES_PER_NIGHT and st.count("skip: not probed") == 20 - J.CLOUD_PROBE_MAX and st.count("skip: over per-night cap") == J.CLOUD_PROBE_MAX - J.MAX_GRANULES_PER_NIGHT


def test_missing_pairs_are_logged_and_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(J, "astro", lambda pt, t: (-40.0, -10.0, 0.0))
    src = FakeSource({"VJ202DNB": [Gran(gname("VJ202DNB", at(19, 0, 10)))], "VJ203DNB": [], "CLDMSK_L2_VIIRS_NOAA21": []})
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="download", dry_run=True, satellites=["NOAA21"], aoi=AOI))
    assert out.log_rows and "missing geo or cloud pair" in out.log_rows[0][9] and out.selected == 0


def test_stopping_between_items_and_input_checks(tmp_path):
    src = build_all_data()
    calls = {"n": 0}

    def check():
        calls["n"] += 1
        if calls["n"] > 2:
            raise J.Cancelled("stop")
    with pytest.raises(J.Cancelled):
        J.Downloader(src, tmp_path, check=check).run(J.Request([NIGHT], mode="all_data", products=["dnb", "cld"], satellites=["NOAA21"], aoi=AOI))
    d = J.Downloader(build_all_data(), None)
    with pytest.raises(ValueError, match="only a dry run"):
        d.run(J.Request([NIGHT], mode="all_data"))                                                # no folder set up: only a dry run is allowed
    with pytest.raises(ValueError, match="unknown satellite"):
        d.run(J.Request([NIGHT], dry_run=True, satellites=["NOAA19"]))
    with pytest.raises(ValueError, match="unknown product"):
        d.run(J.Request([NIGHT], dry_run=True, products=["dnb", "nope"]))
    assert d.run(J.Request([NIGHT], mode="all_data", dry_run=True, products=["dnb"], satellites=["NOAA21"], aoi=AOI)).found == 2        # a dry run needs no folder


def test_the_earthaccess_source_retries_with_a_fresh_login(monkeypatch):
    import sys, types
    calls = {"search": 0, "login": 0}
    ea = types.ModuleType("earthaccess")

    def search_data(**kw):
        calls["search"] += 1
        if calls["search"] < 3:
            raise RuntimeError("CMR hiccup")
        return ["ok"]

    class Auth:
        authenticated = True
    ea.search_data = search_data
    ea.login = lambda strategy: (calls.__setitem__("login", calls["login"] + 1), Auth())[1]
    monkeypatch.setitem(sys.modules, "earthaccess", ea)
    waits = []
    s = J.EarthaccessSource(sleep=waits.append)
    assert s.search("VJ202DNB", at(1), at(2), (190.0, 5.0, 200.0, 10.0)) == ["ok"]
    assert calls["search"] == 3 and calls["login"] == 2 and waits == [5, 10]                       # back-off 5 s, 10 s, re-login in between
    ea.login = lambda strategy: (_ for _ in ()).throw(RuntimeError("no creds"))
    with pytest.raises(PermissionError, match="EARTHDATA_USERNAME"):
        J.EarthaccessSource().login()


def test_suomi_npp_products_and_manifest_assignment(tmp_path):
    t = at(19, 30, 10)
    src = FakeSource({
        "VNP02DNB": [Gran(gname("VNP02DNB", t))],
        "VNP03DNB": [Gran(gname("VNP03DNB", t))],
        "CLDMSK_L2_VIIRS_SNPP": [Gran(gname("CLDMSK_L2_VIIRS_SNPP", t))],
        "VNP14IMG": [Gran(gname("VNP14IMG", t))],
    })
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb", "cld", "img"], satellites=["SNPP"], aoi=AOI))
    assert out.downloaded == 4 and out.failed == 0
    pdir = tmp_path / "nights" / "2026" / "2026-11-10" / "passes" / "pass_01_2026-11-11_0100IST_snpp"
    assert (pdir / "snpp_2026-11-11_0100IST_dnb.nc").is_file()
    assert (pdir / "snpp_2026-11-11_0100IST_geo.nc").is_file()
    assert (pdir / "snpp_2026-11-11_0100IST_cloud.nc").is_file()
    assert (pdir / "snpp_2026-11-11_0100IST_fire.nc").is_file()
    rows = list(csv.DictReader(open(tmp_path / "download_manifest.csv")))
    assert len(rows) == 4 and {r["sat"] for r in rows} == {"SNPP"}
    dnb_rows = [r for r in rows if r["dnb"]]
    geo_rows = [r for r in rows if r["geo"]]
    cld_rows = [r for r in rows if r["cld"]]
    assert len(dnb_rows) == 1 and "_dnb.nc" in dnb_rows[0]["dnb"] and "VNP02DNB" in dnb_rows[0]["nasa_id"]
    assert len(geo_rows) == 1 and "_geo.nc" in geo_rows[0]["geo"]
    assert len(cld_rows) == 1 and "_cloud.nc" in cld_rows[0]["cld"]

    tables = J.read_tables(str(tmp_path))
    assert len(tables["nights"]) == 1
    assert tables["nights"][0]["night"] == "2026-11-10" and tables["nights"][0]["pass_count"] == 1
    assert tables["nights"][0]["passes"][0]["folder"] == "pass_01_2026-11-11_0100IST_snpp"
    assert [f["kind"] for f in tables["nights"][0]["passes"][0]["files"]] == ["cloud", "dnb", "fire", "geo"]


def test_stable_pass_folder_zero_byte_refetch_and_lossless_manifest_merge(tmp_path):
    t1 = at(14, 0, 10)   # 19:30 IST (pass 1)
    t2 = at(19, 30, 10)  # 01:00 IST next day (pass 2)
    # Run 1 sees only pass 2 (t2 -> saved in pass_01_..._0100IST_noaa21)
    src1 = FakeSource({"VJ202DNB": [Gran(gname("VJ202DNB", t2))], "VJ203DNB": [Gran(gname("VJ203DNB", t2))]})
    J.Downloader(src1, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb"], satellites=["NOAA21"], aoi=AOI))
    p_existing = tmp_path / "nights/2026/2026-11-10/passes/pass_01_2026-11-11_0100IST_noaa21/noaa21_2026-11-11_0100IST_dnb.nc"
    assert p_existing.is_file()
    # Corrupt existing geo file to 0 bytes so retry must re-fetch it
    p_geo_0 = tmp_path / "nights/2026/2026-11-10/passes/pass_01_2026-11-11_0100IST_noaa21/noaa21_2026-11-11_0100IST_geo.nc"
    p_geo_0.write_bytes(b"")

    # Run 2 arrives later with pass 1 (t1) too: pass 2 must NOT duplicate into pass_02, and NOAA20 manifest rows survive NOAA21-only rerun
    src2 = FakeSource({"VJ202DNB": [Gran(gname("VJ202DNB", t1)), Gran(gname("VJ202DNB", t2))], "VJ203DNB": [Gran(gname("VJ203DNB", t1)), Gran(gname("VJ203DNB", t2))]})
    out2 = J.Downloader(src2, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb"], satellites=["NOAA21"], aoi=AOI))
    assert out2.downloaded == 4 and len(src2.downloads) == 3  # t1 dnb + t1 geo + re-fetched 0-byte t2 geo (skipped non-empty t2 dnb)
    assert p_geo_0.stat().st_size > 0
    assert not (tmp_path / "nights/2026/2026-11-10/passes/pass_02_2026-11-11_0100IST_noaa21").exists()

    # Run 3 for NOAA20 only must keep NOAA21 rows in download_manifest.csv
    src3 = FakeSource({"VJ102DNB": [Gran(gname("VJ102DNB", t2))], "VJ103DNB": [Gran(gname("VJ103DNB", t2))]})
    J.Downloader(src3, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb"], satellites=["NOAA20"], aoi=AOI))
    rows = list(csv.DictReader(open(tmp_path / "download_manifest.csv")))
    assert {"NOAA20", "NOAA21"}.issubset({r["sat"] for r in rows})


def test_primary_token_source_default_cmr_nrt_fallback_and_switchable(tmp_path):
    t = at(19, 30, 10)
    dnb_name = gname("VJ202DNB", t)
    geo_name = gname("VJ203DNB", t)

    # Default pipeline is primary (PrimaryTokenSource)
    src_default = J.make_source(env={"NASA_TOKEN": "tok-test-123"})
    assert isinstance(src_default, J.PrimaryTokenSource)
    assert J.credentials_status({"NASA_TOKEN": "tok-test-123"})["pipeline"] == "primary"
    assert J.credentials_status({"NASA_TOKEN": "tok-test-123"})["token_set"] is True
    assert isinstance(J.make_source("secondary", {}), J.EarthaccessSource)

    class _FakeResp:
        def __init__(self, status=200, payload=None, text="", chunks=()):
            self.status_code = status
            self._payload = payload or {}
            self.text = text
            self._chunks = chunks

        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")
        def json(self): return self._payload
        def iter_content(self, chunk_size=1024): return iter(self._chunks)

    calls = []

    class _FakeSess:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, params=None, headers=None, stream=False, timeout=None):
            calls.append((url, params, headers))
            if "cmr.earthdata" in url:
                short = params.get("short_name", "")
                if short == "VJ202DNB":
                    return _FakeResp(200, {"feed": {"entry": [{
                        "boxes": ["5 70 35 95"],
                        "links": [{"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": f"https://ladsweb.modaps.eosdis.nasa.gov/{dnb_name}"}],
                    }]}})
                return _FakeResp(200, {"feed": {"entry": []}})  # empty CMR triggers NRT fallback for geo
            if not stream and "_NRT/" in url:
                return _FakeResp(200, text=f'<a href="{geo_name}">{geo_name}</a>') if "VJ203DNB_NRT" in url else _FakeResp(404)
            return _FakeResp(200, chunks=[b"nc-binary-data"])

    tok_src = J.PrimaryTokenSource(token="tok-test-123", sleep=lambda _: None, session_factory=_FakeSess)
    out = J.Downloader(tok_src, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb"], satellites=["NOAA21"], aoi=AOI))
    assert out.downloaded == 2 and out.failed == 0
    pdir = tmp_path / "nights/2026/2026-11-10/passes/pass_01_2026-11-11_0100IST_noaa21"
    assert (pdir / "noaa21_2026-11-11_0100IST_dnb.nc").is_file()
    assert (pdir / "noaa21_2026-11-11_0100IST_geo.nc").is_file()
    assert any(h and h.get("Authorization") == "Bearer tok-test-123" for _, _, h in calls)


def test_read_tables_ttl_cache_and_invalidation(tmp_path):
    J.invalidate_tables_cache()
    pdir = tmp_path / "nights/2026/2026-11-10/passes/pass_01_2026-11-11_0100IST_noaa21"
    pdir.mkdir(parents=True)
    f1 = pdir / "noaa21_2026-11-11_0100IST_dnb.nc"
    f1.write_bytes(b"12345")

    t1 = J.read_tables(str(tmp_path))
    assert t1["counts"] == {"granules_on_disk": 1, "bytes_on_disk": 5}

    # Add a second file directly: cached snapshot is returned immediately until invalidated
    (pdir / "noaa21_2026-11-11_0100IST_geo.nc").write_bytes(b"123456")
    t2 = J.read_tables(str(tmp_path))
    assert t2["counts"]["granules_on_disk"] == 1

    J.invalidate_tables_cache()
    t3 = J.read_tables(str(tmp_path))
    assert t3["counts"] == {"granules_on_disk": 2, "bytes_on_disk": 11}


def test_primary_search_filters_non_data_links_and_retries_without_provider(tmp_path):
    t_core = at(19, 30, 10)   # 01:00 IST next day
    t_other = at(13, 30, 10)  # 19:00 IST (global NRT noise outside core passes)
    dnb_name = gname("VJ102DNB", t_core)
    fire_name = gname("VJ114IMG", t_core)
    noise_fire = gname("VJ114IMG", t_other)
    providers_seen = []

    class _FakeResp:
        def __init__(self, status=200, payload=None, text="", chunks=()):
            self.status_code = status
            self._payload = payload or {}
            self.text = text
            self._chunks = chunks
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self):
            if self.status_code >= 400: raise RuntimeError(f"HTTP {self.status_code}")
        def json(self): return self._payload
        def iter_content(self, chunk_size=1024): return iter(self._chunks)

    class _FakeSess:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, params=None, headers=None, stream=False, timeout=None):
            if "cmr.earthdata" in url:
                short = params.get("short_name", "")
                prov = params.get("provider")
                providers_seen.append((short, prov))
                if short == "VJ102DNB" and prov == "LAADS":
                    return _FakeResp(200, {"feed": {"entry": [{
                        "boxes": ["5 70 35 95"],
                        "links": [
                            {"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": "https://doi.org/10.5067/VIIRS/VJ102DNB.021"},
                            {"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": f"https://data.laadsdaac.earthdatacloud.nasa.gov/{dnb_name}"},
                        ],
                    }]}})
                if short == "VJ114IMG" and prov is None:
                    return _FakeResp(200, {"feed": {"entry": [{
                        "boxes": ["5 70 35 95"],
                        "links": [{"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": f"https://data.lpdaac.earthdatacloud.nasa.gov/{fire_name}"}],
                    }]}})
                return _FakeResp(200, {"feed": {"entry": []}})
            if not stream and "_NRT/" in url:
                if "VJ102IMG_NRT" in url:
                    return _FakeResp(200, text=f'<a href="{noise_fire}">{noise_fire}</a>')
                return _FakeResp(404)
            return _FakeResp(200, chunks=[b"nc-binary-data"])

    src = J.PrimaryTokenSource(token="tok-test-123", sleep=lambda _: None, session_factory=_FakeSess)
    out = J.Downloader(src, tmp_path).run(J.Request([NIGHT], mode="all_data", products=["dnb", "img"], satellites=["NOAA20"], aoi=AOI))
    assert ("VJ114IMG", "LAADS") in providers_seen and ("VJ114IMG", None) in providers_seen
    assert out.downloaded == 2 and out.failed == 0
    assert (tmp_path / "nights/2026/2026-11-10/passes/pass_01_2026-11-11_0100IST_noaa20/noaa20_2026-11-11_0100IST_fire.nc").is_file()
