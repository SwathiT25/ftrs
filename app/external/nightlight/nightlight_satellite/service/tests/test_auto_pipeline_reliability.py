"""Reliability tests for AutoPipelineManager and resumable processing."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin

from jpss_live import auto_pipeline as ap

NIGHT = "2026-11-29"


def _make_tif(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.full((10, 10), 2.0, dtype="float32")
    with rasterio.open(
        path, "w", driver="GTiff", height=10, width=10, count=1,
        dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 14.0, 0.1, 0.1), nodata=float("nan"),
    ) as dst:
        dst.write(arr, 1)


def _seed_raw_night(data: Path, night: str = NIGHT, count: int = 60) -> None:
    doy = datetime.strptime(night, "%Y-%m-%d").strftime("%Y%j")
    for i in range(count):
        for role, short in (("dnb", "VJ202DNB"), ("geo", "VJ203DNB"), ("img", "VJ202IMG"), ("mod", "VJ202MOD")):
            f = data / "raw" / role / "NOAA21" / night / f"{short}.A{doy}.{i:04d}.nc"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")
        c = data / "raw" / "cloud" / "NOAA21" / night / f"CLDMSK_L2_VIIRS_NOAA21.A{doy}.{i:04d}.nc"
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_bytes(b"x")


@pytest.fixture()
def env_setup(tmp_path, monkeypatch):
    root = tmp_path / "project"
    data = tmp_path / "nas"
    root.mkdir(parents=True)
    data.mkdir(parents=True)
    _seed_raw_night(data, NIGHT, count=60)
    monkeypatch.setattr(ap, "PROJECT_ROOT", root)
    monkeypatch.setattr(ap, "PIPELINE_DIR", root / "download")
    monkeypatch.setattr(ap, "DATA_DIR", data)
    monkeypatch.setattr(ap, "STAGE_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(ap, "MAX_STAGE_RETRIES", 2)
    monkeypatch.setattr(ap, "low_priority", lambda cmd, mem=None: cmd)
    monkeypatch.setattr(ap.nas_retention_manager, "scan_dates", lambda: {"pending_count": 0})
    monkeypatch.delenv("JPSS_STORE", raising=False)
    monkeypatch.setenv("JPSS_ALLOW_PROCESS_NEW_DATA", "1")
    return root, data


def _wait_idle(mgr: ap.AutoPipelineManager, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while mgr.running and time.time() < deadline:
        time.sleep(0.05)
    assert not mgr.running, f"Pipeline still running at stage {mgr.current_stage}"


def test_automatic_retry_on_temporary_download_and_process_failure(env_setup, monkeypatch):
    root, _ = env_setup
    calls: list[list[str]] = []

    class RetryFakePopen:
        def __init__(self, cmd, **kw):
            calls.append(list(cmd))
            joined = " ".join(str(x) for x in cmd)
            if "download.py" in joined:
                dl_n = sum(1 for c in calls if "download.py" in " ".join(str(x) for x in c))
                if dl_n == 1:
                    self.returncode = 1
                    self.stdout = io.StringIO("transient network error\n")
                else:
                    self.returncode = 0
                    self.stdout = io.StringIO("[all-data] Total Granules Matched: 60 | Total Files Ingested: 60\n")
            elif "process_new_data.py" in joined:
                pr_n = sum(1 for c in calls if "process_new_data.py" in " ".join(str(x) for x in c))
                if pr_n == 1:
                    self.returncode = 1
                    self.stdout = io.StringIO("transient processing error\n")
                else:
                    _make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261129_radiance.tif")
                    self.returncode = 0
                    self.stdout = io.StringIO("All done.\n")
            else:
                self.returncode = 0
                self.stdout = io.StringIO("ok\n")

        def wait(self):
            return self.returncode

    monkeypatch.setattr(ap.subprocess, "Popen", RetryFakePopen)
    mgr = ap.AutoPipelineManager()
    mgr.run_daily_cycle(NIGHT)
    _wait_idle(mgr)

    dl_calls = [c for c in calls if "download.py" in " ".join(c)]
    pr_calls = [c for c in calls if "process_new_data.py" in " ".join(c)]
    assert len(dl_calls) == 2
    assert len(pr_calls) == 2

    cfg = mgr._load_config()
    assert cfg["last_date_processed"] == NIGHT
    assert cfg["night_state"][NIGHT]["processed_n_cld"] == 60
    assert cfg["night_state"][NIGHT].get("processed_at")
    assert "active_run" not in cfg
    assert any("[RETRY] Stage 'download' failed" in ln for ln in mgr.logs)
    assert any("[RETRY] Stage 'process' failed" in ln for ln in mgr.logs)


def test_permanent_failure_does_not_mark_date_completed(env_setup, monkeypatch):
    _, _ = env_setup

    class AlwaysFailProcessPopen:
        def __init__(self, cmd, **kw):
            joined = " ".join(str(x) for x in cmd)
            if "download.py" in joined:
                self.returncode = 0
                self.stdout = io.StringIO("[all-data] Total Granules Matched: 60 | Total Files Ingested: 60\n")
            else:
                self.returncode = 2
                self.stdout = io.StringIO("fatal error\n")

        def wait(self):
            return self.returncode

    monkeypatch.setattr(ap.subprocess, "Popen", AlwaysFailProcessPopen)
    mgr = ap.AutoPipelineManager()
    mgr.run_daily_cycle(NIGHT)
    _wait_idle(mgr)

    cfg = mgr._load_config()
    assert mgr.current_stage == "ERROR"
    assert cfg.get("last_date_processed") is None
    assert cfg["last_status"].startswith("ERROR:")
    assert not cfg.get("night_state", {}).get(NIGHT, {}).get("processed_at")
    assert cfg["active_run"]["status"] == "error"
    assert cfg["active_run"]["completed_stages"] == ["download"]


def test_recovery_after_server_restart_resumes_from_last_completed_stage(env_setup, monkeypatch):
    root, _ = env_setup
    _make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261129_radiance.tif")
    (root / "outputs/pngs_bright").mkdir(parents=True, exist_ok=True)
    (root / "outputs/pngs_bright" / f"{NIGHT}.png").write_bytes(b"png")
    (root / "outputs/pngs_raw").mkdir(parents=True, exist_ok=True)
    (root / "outputs/pngs_raw" / f"{NIGHT}.png").write_bytes(b"png")
    (root / "outputs/pngs_masks/quality").mkdir(parents=True, exist_ok=True)
    (root / "outputs/pngs_masks/quality" / f"{NIGHT}.png").write_bytes(b"png")

    calls: list[list[str]] = []

    class ResumeFakePopen:
        def __init__(self, cmd, **kw):
            calls.append(list(cmd))
            self.returncode = 0
            self.stdout = io.StringIO("ok\n")

        def wait(self):
            return 0

    monkeypatch.setattr(ap.subprocess, "Popen", ResumeFakePopen)
    monkeypatch.delenv("JPSS_NO_SCHEDULER", raising=False)

    # Seed persisted config simulating a server crash right before change:region-quality
    pre_mgr = ap.AutoPipelineManager()
    cfg = pre_mgr._load_config()
    cfg["enabled"] = True
    cfg["active_run"] = {
        "date": NIGHT,
        "status": "running",
        "started_at": ap.now_ist().isoformat(timespec="seconds"),
        "current_stage": "change:region-quality",
        "completed_stages": [
            "download", "process", "nas_mirror", "night_store", "maps",
            "change:raw-frames", "change:raw-layer", "change:night-moon",
        ],
        "stage_retries": {},
        "chain_status": {"raw-frames": "OK", "raw-layer": "OK", "night-moon": "OK"},
        "skip_heavy": False,
        "had_tifs": True,
        "pid": None,
        "log_file": None,
        "process_ckpt": str(root / "data/pipeline_runs" / f"{NIGHT}_process_ckpt.json"),
    }
    pre_mgr._save_config(cfg)

    # Fresh manager (simulating server restart) immediately resumes via start_scheduler()
    restarted_mgr = ap.AutoPipelineManager()
    restarted_mgr.start_scheduler()

    deadline = time.time() + 15.0
    while time.time() < deadline:
        c = restarted_mgr._load_config()
        if "active_run" not in c and not restarted_mgr.running:
            break
        time.sleep(0.05)

    called_scripts = [Path(c[-1] if "01_grid" in " ".join(c) else next((x for x in c if str(x).endswith(".py")), c[0])).name for c in calls]
    joined_all = " ".join(" ".join(c) for c in calls)
    assert "download.py" not in joined_all
    assert "process_new_data.py" not in joined_all
    assert "precompute_map_cache.py" not in joined_all
    assert "prerender_region_raw.py" not in joined_all
    assert "build_raw_dnb_layers.py" not in joined_all
    assert "build_night_moon.py" not in joined_all
    assert "region_night_quality.py" in joined_all
    assert "build_region_thick_cloud.py" in joined_all
    assert "13_heat.py" in joined_all

    final_cfg = restarted_mgr._load_config()
    assert final_cfg["last_status"] == "SUCCESS"
    assert final_cfg["last_date_processed"] == NIGHT
    assert final_cfg["night_state"][NIGHT]["processed_n_cld"] == 60
    assert len(called_scripts) == 7  # only the remaining 7 change steps ran


def test_recovery_reattaches_to_live_detached_process(env_setup, monkeypatch):
    root, _ = env_setup
    ckpt_path = root / "data/pipeline_runs" / f"{NIGHT}_process_ckpt.json"
    log_path = root / "data/pipeline_runs" / f"{NIGHT}_process.log"
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    _make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261129_radiance.tif")

    # Spawn a detached live child whose cmdline matches 'process_new_data.py'
    child_code = (
        "import json, pathlib, time; "
        f"p = pathlib.Path({str(ckpt_path)!r}); "
        "time.sleep(0.8); "
        "p.write_text(json.dumps({'completed': True, 'step3_done': True, 'step4_done': True, 'step5_done': True, 'step6_done': True})); "
        "print('All done.')"
    )
    with open(log_path, "w", encoding="utf-8") as lfp:
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code, "process_new_data.py"],
            stdout=lfp, stderr=subprocess.STDOUT, start_new_session=True,
        )

    try:
        calls: list[list[str]] = []
        real_popen = subprocess.Popen

        def fake_downstream_popen(cmd, **kw):
            calls.append(list(cmd))

            class _Ok:
                returncode = 0
                stdout = io.StringIO("ok\n")

                def wait(self):
                    return 0

            return _Ok()

        mgr0 = ap.AutoPipelineManager()
        cfg = mgr0._load_config()
        cfg["active_run"] = {
            "date": NIGHT,
            "status": "running",
            "started_at": ap.now_ist().isoformat(timespec="seconds"),
            "current_stage": "process",
            "completed_stages": ["download"],
            "stage_retries": {},
            "chain_status": {},
            "skip_heavy": False,
            "had_tifs": False,
            "pid": proc.pid,
            "log_file": str(log_path),
            "process_ckpt": str(ckpt_path),
        }
        mgr0._save_config(cfg)

        monkeypatch.setattr(ap.subprocess, "Popen", fake_downstream_popen)
        mgr1 = ap.AutoPipelineManager()
        mgr1.run_daily_cycle(NIGHT, resume=True, manual=False)
        _wait_idle(mgr1)

        joined_all = " ".join(" ".join(c) for c in calls)
        assert "download.py" not in joined_all
        assert "process_new_data.py" not in joined_all  # re-attached and finished without re-running!
        assert any("Re-attaching to still-running stage 'process'" in ln for ln in mgr1.logs)
        assert mgr1._load_config()["last_date_processed"] == NIGHT
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)


def test_manual_stop_terminates_safely_and_prevents_auto_restart(env_setup, monkeypatch):
    _, _ = env_setup

    mgr = ap.AutoPipelineManager()
    # Keep real subprocess.Popen for a slow download child so stop() kills it cleanly
    started_event = __import__("threading").Event()
    real_popen = subprocess.Popen

    def slow_popen(cmd, **kw):
        kw_clean = dict(kw)
        p = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=kw_clean.get("stdout"), stderr=kw_clean.get("stderr"), start_new_session=True)
        started_event.set()
        return p

    monkeypatch.setattr(ap.subprocess, "Popen", slow_popen)
    mgr.run_daily_cycle(NIGHT)
    assert started_event.wait(timeout=5.0)
    time.sleep(0.15)

    res = mgr.stop()
    assert res["stopped"] is True
    assert not mgr.running
    assert mgr.current_stage == "STOPPED"

    cfg = mgr._load_config()
    assert "active_run" not in cfg
    assert NIGHT in (cfg.get("manual_stops") or {})
    assert cfg["last_status"].startswith("STOPPED:")
    assert cfg.get("last_date_processed") is None

    # Scheduler / _night_due must NOT auto-restart the manually stopped job
    due, why = mgr._night_due(cfg, NIGHT, ap.now_ist())
    assert not due and "manually stopped" in why
    sched_res = mgr.run_daily_cycle(NIGHT, manual=False)
    assert sched_res["status"] == "stopped"

    # Restarted manager must also respect manual stop
    mgr2 = ap.AutoPipelineManager()
    due2, _ = mgr2._night_due(mgr2._load_config(), NIGHT, ap.now_ist())
    assert not due2


def test_api_manual_stop_endpoint(env_setup, monkeypatch):
    monkeypatch.setenv("JPSS_NO_SCHEDULER", "1")
    from fastapi.testclient import TestClient
    from jpss_live import api

    mgr = ap.AutoPipelineManager()
    monkeypatch.setattr(api, "auto_pipeline_manager", mgr)
    cfg = mgr._load_config()
    cfg["pending_target_date"] = NIGHT
    mgr._save_config(cfg)

    client = TestClient(api.app)
    resp = client.post("/api/v1/auto-pipeline/stop", json={"date": NIGHT})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"]["current_stage"] == "STOPPED"
    assert NIGHT in body["status"]["manual_stops"]


def test_process_new_data_checkpoint_skips_completed_steps_and_builds_cloud_masks(tmp_path, monkeypatch):
    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    import process_new_data as pnd

    root = tmp_path / "proj"
    (root / "service/config").mkdir(parents=True)
    (root / "data").mkdir(parents=True)
    (root / "outputs/nightly/2026/11").mkdir(parents=True)
    (root / "outputs/pngs_bright").mkdir(parents=True)
    (root / "outputs/pngs_masks/cloud").mkdir(parents=True)
    (root / "outputs/pngs_masks/quality").mkdir(parents=True)
    (root / "service/config/config.yaml").write_text("domain:\n  lat_min: -15.0\n  lat_max: 75.0\n  lon_min: 25.0\n  lon_max: 180.0\n", encoding="utf-8")

    df = pd.DataFrame([{
        "date": NIGHT, "satellite": "noaa21", "overlaps_india": True, "is_night": True,
        "dnb_path": "d.nc", "geo_path": "g.nc", "cld_path": __file__, "fire_path": None,
    }])

    import viirs_india.manifest as vm
    import viirs_india.process_full_asia as pfa
    import jpss_live.dnb_render as dr
    import build_filter_masks as bfm
    import make_web_pngs as web

    step_calls: list[str] = []
    monkeypatch.setattr(pnd, "ROOT", root)
    monkeypatch.setattr(vm, "scan_raw_archive", lambda cfg: df)

    def fake_asia(dates, rebuild_merged=False):
        step_calls.append("step3")
        _make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261129_radiance.tif")

    def fake_bright(tifs, out_png):
        step_calls.append("step4")
        if step_calls.count("step4") == 1:
            raise RuntimeError("simulated interruption after step 3!")
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(b"bright")

    def fake_masks(d, man):
        step_calls.append("step5_cloud_masks")
        (root / "outputs/pngs_masks/cloud" / f"{d}.png").write_bytes(b"cloud")
        (root / "outputs/pngs_masks/quality" / f"{d}.png").write_bytes(b"qual")
        (root / "outputs/pngs_masks" / f"stats_{d}.json").write_text(json.dumps({"date": d}))

    def fake_web(folder):
        step_calls.append(f"step6_{folder.name}")

    monkeypatch.setattr(pfa, "run_asia_pipeline", fake_asia)
    monkeypatch.setattr(dr, "render_dnb_png", fake_bright)
    monkeypatch.setattr(bfm, "build_date", fake_masks)
    monkeypatch.setattr(web, "ROOT", root / "outputs")
    monkeypatch.setattr(web, "run", fake_web)

    ckpt = root / "data/ckpt.json"
    monkeypatch.setattr(sys, "argv", ["process_new_data.py", NIGHT, "--allow-no-cloud", "--force", "--checkpoint", str(ckpt)])
    with pytest.raises(RuntimeError, match="simulated interruption"):
        pnd.main()

    assert step_calls == ["step3", "step4"]
    assert json.loads(ckpt.read_text())["step3_done"] is True

    # Resume with the same checkpoint: Step 3 (Merged Asia Composite) must NOT repeat!
    pnd.main()
    assert step_calls.count("step3") == 1
    assert "step5_cloud_masks" in step_calls
    assert (root / "outputs/pngs_masks/cloud" / f"{NIGHT}.png").is_file()
    assert json.loads(ckpt.read_text())["completed"] is True


def test_daily_processing_dual_sat_cloud_masks_counters_and_manual_rerun(tmp_path, monkeypatch):
    root = tmp_path / "project"
    data = tmp_path / "nas"
    root.mkdir(parents=True)
    data.mkdir(parents=True)
    doy = datetime.strptime(NIGHT, "%Y-%m-%d").strftime("%Y%j")
    for sat, dnb_p, geo_p, img_p, mod_p in (
        ("NOAA20", "VJ102DNB", "VJ103DNB", "VJ102IMG", "VJ102MOD"),
        ("NOAA21", "VJ202DNB", "VJ203DNB", "VJ202IMG", "VJ202MOD"),
    ):
        for i in range(35):
            for role, short in (("dnb", dnb_p), ("geo", geo_p), ("img", img_p), ("mod", mod_p)):
                f = data / "raw" / role / sat / NIGHT / f"{short}.A{doy}.{i:04d}.nc"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"x")
            c = data / "raw" / "cloud" / sat / NIGHT / f"CLDMSK_L2_VIIRS_{sat}.A{doy}.{i:04d}.nc"
            c.parent.mkdir(parents=True, exist_ok=True)
            c.write_bytes(b"x")

    monkeypatch.setattr(ap, "PROJECT_ROOT", root)
    monkeypatch.setattr(ap, "PIPELINE_DIR", root / "download")
    monkeypatch.setattr(ap, "DATA_DIR", data)
    monkeypatch.setattr(ap, "STAGE_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(ap, "low_priority", lambda cmd, mem=None: cmd)
    monkeypatch.setattr(ap.nas_retention_manager, "scan_dates", lambda: {"pending_count": 0})
    monkeypatch.delenv("JPSS_STORE", raising=False)
    monkeypatch.setenv("JPSS_ALLOW_PROCESS_NEW_DATA", "1")

    calls: list[list[str]] = []

    class FullDayFakePopen:
        def __init__(self, cmd, **kw):
            calls.append(list(cmd))
            joined = " ".join(str(x) for x in cmd)
            if "download.py" in joined:
                self.stdout = io.StringIO("[all-data] Total Granules Matched: 70 | Total Files Ingested: 70\n")
            elif "process_new_data.py" in joined:
                _make_tif(root / "outputs/nightly/2026/11/vnl_noaa20_20261129_radiance.tif")
                _make_tif(root / "outputs/nightly/2026/11/vnl_noaa21_20261129_radiance.tif")
                (root / "outputs/pngs_bright").mkdir(parents=True, exist_ok=True)
                (root / "outputs/pngs_bright" / f"{NIGHT}.png").write_bytes(b"p")
                (root / "outputs/pngs_raw").mkdir(parents=True, exist_ok=True)
                (root / "outputs/pngs_raw" / f"{NIGHT}.png").write_bytes(b"p")
                (root / "outputs/pngs_masks/cloud").mkdir(parents=True, exist_ok=True)
                (root / "outputs/pngs_masks/cloud" / f"{NIGHT}.png").write_bytes(b"c")
                (root / "outputs/pngs_masks/quality").mkdir(parents=True, exist_ok=True)
                (root / "outputs/pngs_masks/quality" / f"{NIGHT}.png").write_bytes(b"q")
                self.stdout = io.StringIO("All done.\n")
            else:
                self.stdout = io.StringIO("ok\n")
            self.returncode = 0

        def wait(self):
            return 0

    monkeypatch.setattr(ap.subprocess, "Popen", FullDayFakePopen)
    mgr = ap.AutoPipelineManager()

    # Pre-mark as manually stopped, then verify explicit manual run_daily_cycle clears hold and completes
    mgr.stop(NIGHT)
    assert NIGHT in (mgr._load_config().get("manual_stops") or {})

    mgr.run_daily_cycle(NIGHT)
    _wait_idle(mgr)

    joined_all = " ".join(" ".join(c) for c in calls)
    assert "NOAA20,NOAA21" in joined_all
    assert "process_new_data.py" in joined_all
    assert "build_region_thick_cloud.py" in joined_all
    assert "03_masks.py" in joined_all

    cfg = mgr._load_config()
    assert NIGHT not in (cfg.get("manual_stops") or {})
    assert cfg["last_status"] == "SUCCESS"
    assert cfg["last_date_processed"] == NIGHT
    ns = cfg["night_state"][NIGHT]
    assert ns["n_dnb"] == 70 and ns["n_geo"] == 70 and ns["n_cld"] == 70
    assert ns["complete"] is True and ns["cloud_full"] is True and ns["cloud_nrt"] == 0
    assert ns["processed_n_cld"] == 70
    assert len(cfg["last_change_status"]) == 10
    assert all(v == "OK" for v in cfg["last_change_status"].values())
