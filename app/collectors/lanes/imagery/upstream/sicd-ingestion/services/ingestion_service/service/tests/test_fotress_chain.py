"""The chain that follows a download: process the night, copy it to the NAS convention folder, register it. A stand-in replaces every subprocess; every folder is a temporary one."""
from __future__ import annotations

import io
import time
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from jpss_live.fotress_store import chain, db, repository


def make_tif(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    a = np.full((10, 10), np.nan, dtype="float32")
    a.flat[:4] = 3.0
    with rasterio.open(path, "w", driver="GTiff", height=10, width=10, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 14.0, 0.1, 0.1), nodata=float("nan")) as dst:
        dst.write(a, 1)


class Proc:
    def __init__(self, rc=0, lines=("[step 1/6] rescanning raw archive", "[step 3/6] preprocess + grid")):
        self.returncode = rc
        self.stdout = io.StringIO("".join(l + "\n" for l in lines))
        self.cmd = None

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode


@pytest.fixture()
def env(tmp_path, monkeypatch):
    root, conv = tmp_path / "project", tmp_path / "Geoint_Night_Light"
    conv.mkdir()
    make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261127_radiance.tif")
    monkeypatch.setenv("JPSS_NIGHTLIGHT_DB", str(tmp_path / "nl.duckdb"))
    monkeypatch.setenv("JPSS_NIGHTLIGHT_ROOT", str(conv))
    db.close_connection()
    yield root, conv
    db.close_connection()


def test_the_switch_needs_both_settings(monkeypatch):
    monkeypatch.delenv("JPSS_STORE", raising=False)
    monkeypatch.delenv("JPSS_PROCESS_AFTER_DOWNLOAD", raising=False)
    assert chain.enabled() is False
    monkeypatch.setenv("JPSS_STORE", "fotress")
    assert chain.enabled() is False
    monkeypatch.setenv("JPSS_PROCESS_AFTER_DOWNLOAD", "1")
    assert chain.enabled() is True


def test_the_nights_come_from_the_download_command():
    assert chain.nights_from_cmd(["py", "-m", "x.download_cli", "--start", "2026-11-27", "--end", "2026-11-28", "--all-data"]) == ["2026-11-27", "2026-11-28"]
    assert chain.nights_from_cmd(["py", "-m", "x.download_cli", "--start", "2026-11-27"]) == ["2026-11-27"]
    assert len(chain.nights_from_cmd(["py", "-m", "x.download_cli", "--latest"])) == 1


def test_the_chain_processes_then_copies_then_registers(env):
    root, conv = env
    seen, calls = [], []

    def popen(cmd, **kw):
        calls.append(cmd)
        return Proc()
    r = chain.run(["2026-11-27"], seen.append, root, "python3", popen)
    cmd = calls[0]
    assert "tools/process_new_data.py" in " ".join(cmd) and cmd[-2:] == ["2026-11-27", "--allow-no-cloud"]
    assert r["processed"] is True and r["errors"] == [] and r["copied"] == ["2026-11-27 noaa21"] and r["registered"] == ["2026-11-27 noaa21"]
    assert (conv / "nights/2026/2026-11-27/noaa21_2026-11-27_radiance.tif").is_file()
    row = repository.get_night(date(2026, 11, 27))[0]
    assert row["satellite"] == "noaa21" and row["tif"].startswith(str(conv))
    text = "\n".join(seen)
    assert "[PROCESS] [step 1/6]" in text and "[NIGHT-STORE] copied" in text and "[NIGHT-STORE] database" in text


def test_if_processing_fails_it_is_reported_and_what_exists_is_still_registered(env):
    root, conv = env
    r = chain.run(["2026-11-27"], lambda m: None, root, "python3", lambda cmd, **kw: Proc(rc=2))
    assert r["processed"] is False and r["exit_code"] == 2 and any("code 2" in e for e in r["errors"])
    assert r["registered"] == ["2026-11-27 noaa21"]


def test_the_download_button_chains_after_a_successful_download_only(env, monkeypatch):
    from jpss_live import api
    root, conv = env
    monkeypatch.setenv("JPSS_STORE", "fotress")
    monkeypatch.setenv("JPSS_PROCESS_AFTER_DOWNLOAD", "1")
    ran = []
    monkeypatch.setattr(chain, "run", lambda nights, say, project_root, python: (ran.append(nights), say("[CHAIN] ran"), {"processed": True, "copied": [], "registered": [], "errors": []})[2])

    class Dl:
        def __init__(self, cmd, **kw):
            self.returncode = kw.pop("rc", 0)
            self.stdout = io.StringIO("[all-data] Total Granules Matched: 3 | Total Files Ingested: 3\n")

        def wait(self):
            return self.returncode

        def poll(self):
            return self.returncode

    def job(cmd, rc=0):
        runner = api.DownloadPipelineRunner()

        class P(Dl):
            def __init__(s, c, **kw):
                super().__init__(c, **kw)
                s.returncode = rc
        monkeypatch.setattr(api.subprocess, "Popen", P)
        runner.start(cmd)
        for _ in range(100):
            if not runner.running:
                break
            time.sleep(0.05)
        return runner
    good = ["python", "-m", "jpss_live.fotress_store.download_cli", "--start", "2026-11-27", "--end", "2026-11-27", "--all-data"]
    r = job(good)
    assert ran == [["2026-11-27"]] and "[CHAIN] ran" in "".join(r.logs) and r.exit_code == 0 and r.progress["status"] == "completed"
    job(good + ["--dry-run"]); assert len(ran) == 1                                    # a dry run: nothing is processed
    job(good, rc=1); assert len(ran) == 1                                              # a failed download: nothing is processed
    job(["python", "download/download.py", "--start", "2026-11-27"]); assert len(ran) == 1      # the original downloader: not chained
