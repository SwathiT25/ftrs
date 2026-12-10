"""The ui's daily cycle with the Fotress pieces connected: no NASA, no real folders. `subprocess.Popen` is replaced by a stand-in that records the command and prints what a downloader prints,
and every folder the cycle touches is a temporary one."""
from __future__ import annotations

import io
import os
import time
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from jpss_live import auto_pipeline as ap
from jpss_live.fotress_store import db, repository

NIGHT = "2026-11-07"


def make_tif(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    a = np.full((10, 10), np.nan, dtype="float32")
    a.flat[:4] = 3.0
    with rasterio.open(path, "w", driver="GTiff", height=10, width=10, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 14.0, 0.1, 0.1), nodata=float("nan")) as dst:
        dst.write(a, 1)


class FakePopen:
    calls: list = []
    plan: list = []                                           # [(returncode, [lines])] consumed in order; the last one repeats

    def __init__(self, cmd, **kw):
        FakePopen.calls.append(list(cmd))
        rc, lines = FakePopen.plan[min(len(FakePopen.calls) - 1, len(FakePopen.plan) - 1)]
        self.returncode = rc
        self.stdout = io.StringIO("".join(l + "\n" for l in lines))

    def wait(self):
        return self.returncode


@pytest.fixture()
def cycle(tmp_path, monkeypatch):
    root = tmp_path / "project"
    data = tmp_path / "nas_jpss"
    conv = tmp_path / "Geoint_Night_Light"
    for d in (root, data, conv):
        d.mkdir(parents=True)
    make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261107_radiance.tif")
    for i in range(60):                                       # a full night of DNB granules and a cloud mask, so the cycle does not treat the night as partial
        for role, short in (("dnb", "VJ202DNB"), ("geo", "VJ203DNB")):                              # every DNB granule has its geolocation granule (the cycle checks both)
            f = data / "raw" / role / "NOAA21" / NIGHT / f"{short}.A2026311.{i:04d}.nc"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
    for role, short in (("img", "VJ202IMG"), ("mod", "VJ202MOD")):                                   # IMG and MOD are part of a complete download
        for i in range(60):
            f = data / "raw" / role / "NOAA21" / NIGHT / f"{short}.A2026311.{i:04d}.nc"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
    (data / "raw/cloud/NOAA21" / NIGHT).mkdir(parents=True)
    for i in range(60):                                       # ... and a cloud mask for each of them (a night without them is a different case: see the cloud-update test below)
        (data / "raw/cloud/NOAA21" / NIGHT / f"CLDMSK_L2_VIIRS_NOAA21.A2026311.{i:04d}.nc").write_bytes(b"x")
    monkeypatch.setattr(ap, "PROJECT_ROOT", root)
    monkeypatch.setattr(ap, "PIPELINE_DIR", root / "download")
    monkeypatch.setattr(ap, "DATA_DIR", data)
    monkeypatch.setattr(ap.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(ap.nas_retention_manager, "scan_dates", lambda: {"pending_count": 0})
    monkeypatch.setattr(ap, "low_priority", lambda cmd, mem=None: cmd)
    monkeypatch.delenv("JPSS_ALLOW_PROCESS_NEW_DATA", raising=False)
    monkeypatch.setenv("JPSS_NIGHTLIGHT_DB", str(tmp_path / "nl.duckdb"))
    monkeypatch.setenv("JPSS_NIGHTLIGHT_ROOT", str(conv))
    db.close_connection()
    FakePopen.calls = []
    mgr = ap.AutoPipelineManager()

    def run():
        mgr.run_daily_cycle(NIGHT)
        for _ in range(2400):                                 # up to two minutes: the cycle runs its whole after-download chain, and a loaded machine is slow
            if not mgr.running:
                break
            time.sleep(0.05)
        return mgr
    yield run, root, conv
    db.close_connection()


OK = [(0, ["[all-data] Total Granules Matched: 5 | Total Files Ingested: 5"])]


def test_with_the_store_connected_the_cycle_downloads_with_fotress_then_registers_the_night(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    FakePopen.plan = OK
    mgr = run()
    cmd = FakePopen.calls[0]
    assert cmd[1:3] == ["-m", "jpss_live.fotress_store.download_cli"] and "--all-data" in cmd and cmd[cmd.index("--start") + 1] == NIGHT and "dnb,cld,img,mod" in cmd
    assert len(FakePopen.calls) == 1                                                                      # it worked: the original downloader is not run
    assert (conv / "nights/2026/2026-11-07/noaa21_2026-11-07_radiance.tif").is_file()                     # copied into the NAS convention folder
    rows = repository.get_night(date(2026, 11, 7))
    assert [r["satellite"] for r in rows] == ["noaa21"] and rows[0]["tif"].startswith(str(conv))          # and registered, from the convention folder
    text = "\n".join(mgr.logs)
    assert "Fotress downloader" in text and "[NIGHT-STORE] copied" in text and "COMPLETED successfully" in text and "Mirrored" in text


def test_if_the_fotress_downloader_fails_the_original_one_runs(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    FakePopen.plan = [(1, ["error: NASA Earthdata token is required"]), (0, ["[all-data] Total Granules Matched: 4 | Total Files Ingested: 4"])]
    mgr = run()
    assert FakePopen.calls[0][1:3] == ["-m", "jpss_live.fotress_store.download_cli"] and FakePopen.calls[1][1].endswith("download.py")
    text = "\n".join(mgr.logs)
    assert "falling back to the original downloader" in text and "COMPLETED successfully" in text


def test_a_night_nasa_has_not_published_waits_for_a_retry_and_registers_nothing(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    FakePopen.plan = [(0, ["[all-data] Total Granules Matched: 0 | Total Files Ingested: 0"])]
    mgr = run()
    assert "No granules published on NASA" in "\n".join(mgr.logs) and mgr.current_stage == "WAITING_FOR_DATA"
    assert not (conv / "nights").exists() and repository.list_nights() == []


def test_with_the_store_off_the_cycle_is_exactly_what_it_was(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.delenv("JPSS_STORE", raising=False)
    FakePopen.plan = OK
    mgr = run()
    assert len(FakePopen.calls) == 1 and FakePopen.calls[0][1].endswith("download.py")
    assert not (conv / "nights").exists() and "NIGHT-STORE" not in "\n".join(mgr.logs) and "COMPLETED successfully" in "\n".join(mgr.logs)


def test_with_process_after_download_on_the_cycle_processes_the_night_before_registering_it(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    monkeypatch.setenv("JPSS_PROCESS_AFTER_DOWNLOAD", "1")
    old = time.time() - 3600
    os.utime(root / "outputs/nightly/2026/11/vnl_noaa21_20261107_radiance.tif", (old, old))            # raster older than the raw files = "late NASA files": the cycle processes the night
    FakePopen.plan = OK
    mgr = run()
    kinds = ["download" if any("download" in str(c) for c in call) else "process" if any("process_new_data" in str(c) for c in call) else "other" for call in FakePopen.calls]
    assert kinds[0] == "download" and "process" in kinds and kinds.index("process") > 0, kinds        # the night is downloaded first, then processed (the later steps are the scheduler's own chain)
    proc = FakePopen.calls[kinds.index("process")]
    assert "--allow-no-cloud" in proc and NIGHT in proc
    text = "\n".join(mgr.logs)
    assert "Starting Data Processing" in text and "[NIGHT-STORE] copied" in text and "COMPLETED" in text   # (with warnings: the stand-in processor writes none of the picture layers [VERIFY] looks for)
    assert text.index("Starting Data Processing") < text.index("[NIGHT-STORE] copied")                # registered only after it is processed


def test_without_it_the_cycle_does_not_process(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    monkeypatch.delenv("JPSS_PROCESS_AFTER_DOWNLOAD", raising=False)
    FakePopen.plan = OK
    run()
    assert len(FakePopen.calls) == 1


def test_a_processed_night_that_only_lacks_cloud_masks_asks_nasa_for_cloud_masks_only(cycle, monkeypatch):
    run, root, conv = cycle
    monkeypatch.setenv("JPSS_STORE", "fotress")
    cloud = sorted((conv.parent / "nas_jpss" / "raw/cloud/NOAA21" / NIGHT).glob("*.nc"))
    for f in cloud[1:]:                                       # the night has its raster and all DNB, but only 1 of 60 cloud masks
        f.unlink()
    FakePopen.plan = [(0, ["[all-data] Total Granules Matched: 0 | Total Files Ingested: 0"])]
    mgr = run()
    cmd = FakePopen.calls[0]
    assert cmd[cmd.index("--products") + 1] == "cld"                                                       # not the whole night again
    text = "\n".join(mgr.logs)
    assert "[CLOUD-UPDATE]" in text and "NASA has no cloud masks" in text and "No granules published on NASA" not in text
    cfg = mgr._load_config()
    assert "pending_target_date" not in cfg and cfg["night_state"][NIGHT]["cloud_full"] is False         # a processed night is not "waiting for NASA"; it is flagged for the UI


def test_cloud_masks_trickling_in_re_process_the_night_once_not_at_every_arrival(cycle, monkeypatch):
    from datetime import datetime
    run, root, conv = cycle
    data = conv.parent / "nas_jpss"
    monkeypatch.setattr(ap, "now_ist", lambda: datetime(2026, 11, 8, 12, 0, tzinfo=ap.IST))             # the night is one day old
    tif = root / "outputs/nightly/2026/11/vnl_noaa21_20261107_radiance.tif"
    old = time.time() - 7200
    for f in list((data / "raw").rglob("*.nc")) + [tif]:
        os.utime(f, (old, old))                                                                           # everything was there when the night was processed ...
    clouds = sorted((data / "raw/cloud/NOAA21" / NIGHT).glob("*.nc"))
    for f in clouds[10:]:
        f.unlink()                                                                                        # ... but only 10 of 60 cloud masks
    os.utime(clouds[0], None)                                                                             # one more cloud mask arrives now
    need, why = ap.night_needs_processing(NIGHT, {})
    assert not need and "still arriving" in why                                                           # wait: do not re-process the whole night for one mask
    for i in range(10, 60):
        (data / "raw/cloud/NOAA21" / NIGHT / f"CLDMSK_L2_VIIRS_NOAA21.A2026311.{i:04d}.nc").write_bytes(b"x")
    need, why = ap.night_needs_processing(NIGHT, {})
    assert need and "late NASA files" in why                                                              # 90% are in: update the night now
    for f in (data / "raw/cloud/NOAA21" / NIGHT).glob("*.nc"):
        f.unlink()
    (data / "raw/cloud/NOAA21" / NIGHT / "CLDMSK_L2_VIIRS_NOAA21.A2026311.0000.nc").write_bytes(b"x")
    (data / "raw/dnb/NOAA21" / NIGHT / "VJ202DNB.A2026311.0000.nc").write_bytes(b"y")                    # a late DNB file is never ignored
    need, why = ap.night_needs_processing(NIGHT, {})
    assert need


def test_a_young_night_waits_for_its_imagery_and_moderate_files_but_not_for_cloud_masks(cycle, monkeypatch):
    from datetime import datetime
    run, root, conv = cycle
    data = conv.parent / "nas_jpss"
    monkeypatch.setenv("JPSS_STORE", "fotress")
    monkeypatch.setattr(ap, "now_ist", lambda: datetime(2026, 11, 8, 12, 0, tzinfo=ap.IST))             # the night is one day old
    FakePopen.plan = OK
    for f in list((data / "raw/mod/NOAA21" / NIGHT).glob("*.nc"))[5:]:
        f.unlink()                                                                                        # most of the MOD files are still missing
    mgr = run()
    assert mgr.current_stage == "WAITING_FOR_DATA" and "still incomplete" in "\n".join(mgr.logs)
    for i in range(60):
        (data / "raw/mod/NOAA21" / NIGHT / f"VJ202MOD.A2026311.{i:04d}.nc").write_bytes(b"x")           # MOD complete ...
    for f in (data / "raw/cloud/NOAA21" / NIGHT).glob("*.nc"):
        f.unlink()                                                                                        # ... and not one cloud mask
    FakePopen.calls = []
    mgr2 = run()
    assert mgr2.current_stage != "WAITING_FOR_DATA" and "Processing WITHOUT waiting" in "\n".join(mgr2.logs)


def test_a_night_with_near_real_time_cloud_masks_keeps_being_checked_and_is_updated_once_they_are_all_replaced(cycle, monkeypatch):
    from datetime import datetime
    run, root, conv = cycle
    data = conv.parent / "nas_jpss"
    monkeypatch.setattr(ap, "now_ist", lambda: datetime(2026, 11, 8, 12, 0, tzinfo=ap.IST))             # the night is one day old
    clouds = sorted((data / "raw/cloud/NOAA21" / NIGHT).glob("*.nc"))
    nrt = [f.rename(f.with_name(f"CLDMSK_L2_VIIRS_NOAA21.A2026311.{i:04d}.001.nrt.nc")) for i, f in enumerate(clouds[:3])]   # 3 of the 60 masks are stand-ins
    tif = root / "outputs/nightly/2026/11/vnl_noaa21_20261107_radiance.tif"
    old = time.time() - 7200
    for f in list((data / "raw").rglob("*.nc")) + [tif]:
        os.utime(f, (old, old))                                                                           # processed with the stand-ins in place
    mgr = ap.AutoPipelineManager()
    due, why = mgr._night_due({"night_state": {NIGHT: {"last_attempt": "2026-11-07T10:00:00+05:30"}}}, NIGHT, datetime(2026, 11, 8, 12, 0, tzinfo=ap.IST))
    assert due and "near-real-time" in why                                                                # complete by the numbers, yet still due: the stand-ins must be replaced
    nrt[0].unlink()                                                                                       # the standard mask of one slot arrives (the NRT file is deleted)
    (data / "raw/cloud/NOAA21" / NIGHT / "CLDMSK_L2_VIIRS_NOAA21.A2026311.0000.002.x.nc").write_bytes(b"x")
    need, why = ap.night_needs_processing(NIGHT, {})
    assert not need and "still to be replaced" in why                                                     # 2 stand-ins left: do not re-process the night for each arrival
    for f in nrt[1:]:
        f.unlink()
    (data / "raw/cloud/NOAA21" / NIGHT / "CLDMSK_L2_VIIRS_NOAA21.A2026311.0001.002.x.nc").write_bytes(b"x")
    need, why = ap.night_needs_processing(NIGHT, {})
    assert need and "late NASA files" in why                                                              # all replaced: update the night now
