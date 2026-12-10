"""The LAADS archive fallback of the Fotress downloader: a night NASA's CMR has not indexed yet (it lags about three days) is still found on the LAADS archive, with standard file names.
This is the bug that made a night "partial" for days (0 DNB / 0 cloud granules) although the files were on the server. A fake HTTP session stands in for NASA; no network."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from jpss_live.fotress_store import downloader as d

T0 = datetime(2026, 11, 28, 13, 30, tzinfo=timezone.utc)      # night 2026-11-28 in IST: 19:00 -> 05:30
T1 = datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)
BBOX = (25.0, -15.0, 180.0, 75.0)


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text, self.headers = status, body if body is not None else {}, text, {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def archive_item(short, hhmm, day="332", version="021"):
    name = f"{short}.A2026{day}.{hhmm}.{version}.2026{day}190000.nc"
    return {"name": name, "downloadsLink": f"https://ladsweb.example/archive/{name}"}


class FakeNasa:
    """CMR with nothing indexed for the standard product, a LAADS archive listing, and CMR footprints for the NRT twin."""

    def __init__(self, archive, nrt_keys=(), standard_hits=(), auth=200):
        self.archive, self.nrt_keys, self.standard_hits, self.auth, self.calls = archive, set(nrt_keys), standard_hits, auth, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        self.calls.append((url, dict(params or {})))
        if "ladsweb" in url and "/api/v2/content/details/allData/" in url:
            if self.auth in (401, 403):
                return Resp(self.auth)
            short, yyyy, ddd = url.rstrip("/").split("/")[-3:]
            return Resp(200, {"content": self.archive.get((short, ddd), [])}) if (short, ddd) in self.archive else Resp(404)
        if "cmr.earthdata" in url:
            sn = params["short_name"]
            if sn.endswith("_NRT"):
                ents = [{"producer_granule_id": f"{sn}.A2026332.{k}.021.x.nc", "boxes": ["-10 20 10 60"]} for k in sorted(self.nrt_keys)]
                return Resp(200, {"feed": {"entry": ents}})
            return Resp(200, {"feed": {"entry": list(self.standard_hits)}})
        return Resp(404)


def source(fake):
    return d.PrimaryTokenSource(token="t", tries=1, sleep=lambda s: None, session_factory=lambda: fake)


def test_cmr_has_nothing_so_the_archive_listing_gives_the_night_with_standard_names():
    arch = {("VJ102DNB", "332"): [archive_item("VJ102DNB", "1354"), archive_item("VJ102DNB", "1400"), archive_item("VJ102DNB", "1406")]}
    g = source(FakeNasa(arch, nrt_keys={"1354", "1400", "1406"})).search("VJ102DNB", T0, T1, BBOX)
    assert [d.gname(x) for x in g] == ["VJ102DNB.A2026332.1354.021.2026332190000.nc", "VJ102DNB.A2026332.1400.021.2026332190000.nc", "VJ102DNB.A2026332.1406.021.2026332190000.nc"]
    assert all("NRT" not in d.local_name(x) for x in g)


def test_only_granules_that_touch_the_area_are_kept_when_footprints_are_known():
    arch = {("VJ202DNB", "332"): [archive_item("VJ202DNB", "1354"), archive_item("VJ202DNB", "1400"), archive_item("VJ202DNB", "1406")]}
    g = source(FakeNasa(arch, nrt_keys={"1400"})).search("VJ202DNB", T0, T1, BBOX)
    assert [d.acq_key(d.gname(x)) for x in g] == ["A2026332.1400"]


def test_when_no_footprint_is_known_every_granule_of_the_window_is_kept():
    arch = {("VJ102DNB", "332"): [archive_item("VJ102DNB", "1354"), archive_item("VJ102DNB", "1400")]}
    assert len(source(FakeNasa(arch, nrt_keys=())).search("VJ102DNB", T0, T1, BBOX)) == 2


def test_files_outside_the_night_window_are_ignored():
    arch = {("VJ102DNB", "332"): [archive_item("VJ102DNB", "0100"), archive_item("VJ102DNB", "1354"), archive_item("VJ102DNB", "2359")]}   # 01:00Z is before 13:30Z; 23:59Z is inside
    g = source(FakeNasa(arch)).search("VJ102DNB", T0, T1, BBOX)
    assert [d.acq_key(d.gname(x)) for x in g] == ["A2026332.1354", "A2026332.2359"]


def test_a_cloud_mask_follows_the_time_slots_of_its_satellites_dnb():
    arch = {("CLDMSK_L2_VIIRS_NOAA21", "332"): [archive_item("CLDMSK_L2_VIIRS_NOAA21", "1354", version="001"), archive_item("CLDMSK_L2_VIIRS_NOAA21", "1420", version="001")]}
    fake = FakeNasa(arch, nrt_keys={"1354"})
    g = source(fake).search("CLDMSK_L2_VIIRS_NOAA21", T0, T1, BBOX)
    assert [d.acq_key(d.gname(x)) for x in g] == ["A2026332.1354"]
    assert any(p.get("short_name") == "VJ202DNB_NRT" for _, p in fake.calls)         # the footprints came from the NOAA-21 DNB twin


def test_the_standard_cmr_result_still_wins_for_the_slots_it_lists():
    hit = {"producer_granule_id": "VJ102DNB.A2026332.1354.021.x.nc", "links": [{"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": "https://cmr.example/VJ102DNB.A2026332.1354.021.x.nc"}]}
    fake = FakeNasa({("VJ102DNB", "332"): [archive_item("VJ102DNB", "1354")]}, nrt_keys={"1354"}, standard_hits=[hit])
    g = source(fake).search("VJ102DNB", T0, T1, BBOX)
    assert [d.gname(x) for x in g] == ["VJ102DNB.A2026332.1354.021.x.nc"]            # the archive lists the same slot: CMR's entry is kept, nothing is doubled


def test_when_cmr_knows_only_part_of_the_night_the_archive_adds_the_missing_slots():
    """The 2026-11-25 bug: CMR listed only the late half of the DNB files and the archive was never asked, so the early half was never downloaded."""
    hit = {"producer_granule_id": "VJ102DNB.A2026332.1400.021.x.nc", "links": [{"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": "https://cmr.example/VJ102DNB.A2026332.1400.021.x.nc"}]}
    arch = {("VJ102DNB", "332"): [archive_item("VJ102DNB", "1354"), archive_item("VJ102DNB", "1400"), archive_item("VJ102DNB", "1406")]}
    g = source(FakeNasa(arch, nrt_keys={"1354", "1400", "1406"}, standard_hits=[hit])).search("VJ102DNB", T0, T1, BBOX)
    assert sorted(d.acq_key(d.gname(x)) for x in g) == ["A2026332.1354", "A2026332.1400", "A2026332.1406"]
    assert [d.gname(x) for x in g if d.acq_key(d.gname(x)) == "A2026332.1400"] == ["VJ102DNB.A2026332.1400.021.x.nc"]    # the CMR entry, not the archive copy


def test_a_failing_archive_never_loses_the_cmr_list():
    hit = {"producer_granule_id": "VJ102DNB.A2026332.1354.021.x.nc", "links": [{"rel": "http://esipfed.org/ns/fedsearch/1.1/data#", "href": "https://cmr.example/VJ102DNB.A2026332.1354.021.x.nc"}]}
    fake = FakeNasa({("VJ102DNB", "332"): [archive_item("VJ102DNB", "1400")]}, standard_hits=[hit])
    real = fake.get
    fake.get = lambda url, *a, **k: (_ for _ in ()).throw(RuntimeError("archive down")) if "ladsweb" in url else real(url, *a, **k)
    assert len(source(fake).search("VJ102DNB", T0, T1, BBOX)) == 1


def test_a_day_the_archive_does_not_have_yet_is_not_an_error():
    assert source(FakeNasa({})).search("VJ102DNB", T0, T1, BBOX) == []


def test_a_bad_token_is_reported_not_swallowed():
    with pytest.raises(PermissionError):
        source(FakeNasa({("VJ102DNB", "332"): [archive_item("VJ102DNB", "1354")]}, auth=401)).search("VJ102DNB", T0, T1, BBOX)


def test_an_unknown_product_has_no_archive_fallback():
    assert source(FakeNasa({})).search("VNP02DNB", T0, T1, BBOX) == []


# ---------------------------------------------------------------------------------------------------- the hand-off into raw/ (what the processing and the daily job read)
from datetime import date  # noqa: E402


class StubSource:
    """A NASA that has two DNB and two geolocation granules for NOAA-20 on the night of 2026-11-28 (UTC 13:54 and 14:00)."""

    def __init__(self):
        self.downloads = 0

    def login(self):
        pass

    def search(self, short, t0, t1, bbox):
        names = {"VJ102DNB": ["VJ102DNB.A2026332.1354.021.2026332190000.nc", "VJ102DNB.A2026332.1400.021.2026332190001.nc"],
                 "VJ103DNB": ["VJ103DNB.A2026332.1354.021.2026332190002.nc", "VJ103DNB.A2026332.1400.021.2026332190003.nc"]}.get(short, [])
        return [d.CmrGranule(n, f"https://nasa.example/{n}", d._cmr_spatial_extent({}, bbox)) for n in names]

    def download(self, granules, folder):
        folder.mkdir(parents=True, exist_ok=True)
        for g in granules:
            (folder / d.local_name(g)).write_bytes(b"netcdf-bytes" * 10)
            self.downloads += 1


def run_download(tmp_path, src):
    req = d.Request(nights=[date(2026, 11, 28)], mode="all_data", products=["dnb"], satellites=["NOAA20"], aoi=(60.0, 5.0, 100.0, 40.0))
    return d.Downloader(src, tmp_path).run(req)


def test_downloaded_granules_appear_in_raw_with_nasas_own_names(tmp_path):
    out = run_download(tmp_path, StubSource())
    assert out.downloaded == 4 and out.failed == 0
    dnb = sorted(p.name for p in (tmp_path / "raw" / "dnb" / "NOAA20" / "2026-11-28").glob("*.nc"))
    geo = sorted(p.name for p in (tmp_path / "raw" / "geo" / "NOAA20" / "2026-11-28").glob("*.nc"))
    assert dnb == ["VJ102DNB.A2026332.1354.021.2026332190000.nc", "VJ102DNB.A2026332.1400.021.2026332190001.nc"]
    assert len(geo) == 2 and geo[0].startswith("VJ103DNB.")                          # a DNB granule is useless without its geolocation


def test_the_raw_copy_costs_no_space_and_a_rerun_changes_nothing(tmp_path):
    src = StubSource()
    run_download(tmp_path, src)
    raws = {p.stat().st_ino for p in (tmp_path / "raw" / "dnb" / "NOAA20" / "2026-11-28").glob("*.nc")}
    passes = {p.stat().st_ino for p in (tmp_path / "nights").rglob("*_dnb.nc")}
    assert raws and raws == passes                                                    # hard links: the same files under two names
    before = src.downloads
    again = run_download(tmp_path, src)
    assert src.downloads == before and again.downloaded == 4                          # nothing is fetched twice
    assert not list(tmp_path.rglob("*.part"))                                         # no temporary file is left behind


def test_the_hand_off_falls_back_to_a_copy_when_links_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(d.os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError("links not supported")))
    run_download(tmp_path, StubSource())
    raw = next((tmp_path / "raw" / "dnb" / "NOAA20" / "2026-11-28").glob("*.nc"))
    assert raw.stat().st_size > 0 and raw.stat().st_nlink == 1


def test_an_existing_raw_file_is_never_overwritten(tmp_path):
    run_download(tmp_path, StubSource())
    raw = next((tmp_path / "raw" / "dnb" / "NOAA20" / "2026-11-28").glob("*.nc"))
    raw.unlink()
    raw.write_bytes(b"older, already processed")
    run_download(tmp_path, StubSource())
    assert raw.read_bytes() == b"older, already processed"
