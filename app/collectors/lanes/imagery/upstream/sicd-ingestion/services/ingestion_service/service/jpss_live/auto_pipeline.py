"""Automated Daily Ingestion & Processing Pipeline Manager.

Coordinates:
  1. Automated daily raw satellite data downloading to NAS (Earthdata CMR -> NAS raw/).
  2. Automated processing pipeline execution (calibrated GeoTIFFs, Web Mercator Black Marble PNGs, NetCDF) stored in NAS.
  3. Automatic 20-day retention evaluation to surface deletion/preservation alerts for aging datasets.
  4. Background daily scheduler daemon with live logging and UI status reporting.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .retention import nas_retention_manager

LOGGER = logging.getLogger("jpss_live.auto_pipeline")

# All schedule / download timestamps are IST (UTC+05:30), independent of the server timezone.
IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def default_target_date() -> str:
    """Live mode: the previous IST calendar day (yesterday's night), not today-2."""
    return (now_ist().date() - timedelta(days=1)).strftime("%Y-%m-%d")

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def low_priority(cmd: list[str], mem: str | None = None) -> list[str]:
    """Run a pipeline step politely: lowest CPU/IO priority and (optionally) a hard memory cap."""
    pre: list[str] = []
    if mem and shutil.which("systemd-run"):
        pre += ["systemd-run", "--user", "--scope", "--quiet", "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0"]
    if shutil.which("nice"):
        pre += ["nice", "-n", "15"]
    if shutil.which("ionice"):
        pre += ["ionice", "-c3"]
    return pre + cmd


# one thread per numeric library + few workers: the pipeline must not saturate the shared machine
LOW_ENV = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1",
           "POLARS_MAX_THREADS": "1", "JPSS_HEAVY_CONCURRENCY": "1", "ADAPT_MAX_WORKERS": "2", "JPSS_WORKERS": "2",
           "GDAL_CACHEMAX": "256"}   # GDAL default = 5% of RAM (~6 GB here)
PIPELINE_DIR = PROJECT_ROOT / "download"


def _fotress_store_on() -> bool:
    """True when JPSS_STORE=fotress: the daily cycle then downloads with the Fotress downloader and registers the night in the Fotress naming convention and database."""
    return os.environ.get("JPSS_STORE", "").strip().lower() == "fotress"
def _fotress_process_after_download() -> bool:
    """True when JPSS_STORE=fotress and JPSS_PROCESS_AFTER_DOWNLOAD=1: the night is processed right after it is downloaded (the nightly rasters only; the heavy RGB / map / change steps stay
    behind JPSS_ALLOW_PROCESS_NEW_DATA)."""
    return _fotress_store_on() and os.environ.get("JPSS_PROCESS_AFTER_DOWNLOAD", "").strip() == "1"


RETRY_HOURS = 1  # re-check NASA this often while a night is still unpublished
MIN_DNB_GRANULES = 60  # NOAA-20 + NOAA-21 DNB granules; a full night has ~76
MAX_PARTIAL_RETRIES = 6
DATA_DIR = Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"))

# ---- self-healing: catch-up of missed nights, late NASA files, full processing after every download ----
LOOKBACK_DAYS = 7          # the last N finished nights are re-checked for missing / late files
CLOUD_GRACE_DAYS = 0       # a night is processed as soon as DNB / geolocation are in: it does NOT wait for the (late) cloud masks
CLOUD_UPDATE_DAYS = 2      # the cloud masks are fetched every RETRY_HOURS; the night is re-processed once 90% are in, or at this age with what exists
PARTIAL_GIVE_UP_DAYS = 3   # a night still short of DNB / geolocation files after this long is processed with what exists
MAX_STAGE_RETRIES = 3      # automatic retries for temporary errors within a stage
STAGE_RETRY_DELAYS = (5, 15, 30)
SATS = ("NOAA20", "NOAA21")


class _StoppedByUser(Exception):
    """Internal control-flow signal raised when manual stop interrupts an active run."""


def _full_processing_on() -> bool:
    """Everything after the download (nightly rasters, PNG layers, masks, RGB, map cache, change detection) runs unless explicitly switched off."""
    return os.environ.get("JPSS_ALLOW_PROCESS_NEW_DATA") == "1" or _fotress_process_after_download()


def _raw_files(kind: str, date_str: str) -> list[Path]:
    out: list[Path] = []
    for sat in SATS:
        d = DATA_DIR / "raw" / kind / sat / date_str
        if d.is_dir():
            out.extend(d.glob("*.nc"))
    return out


def _nrt_cloud_files(date_str: str) -> list[Path]:
    """Near-real-time cloud masks (`...001.nrt.nc`) standing in for standard ones that NASA has not published yet."""
    return [f for f in _raw_files("cloud", date_str) if ".nrt." in f.name.lower()]


def night_health(date_str: str) -> dict[str, Any]:
    """How complete is the raw download of a night? (counts of DNB, geolocation and cloud-mask granules, both satellites)"""
    n_dnb, n_geo, n_cld, n_img, n_mod = (len(_raw_files(k, date_str)) for k in ("dnb", "geo", "cloud", "img", "mod"))
    short_dnb = n_dnb < MIN_DNB_GRANULES or n_geo < 0.95 * n_dnb
    # DNB behind its geolocation: NASA publishes a granule's geolocation (VJ103DNB) before its radiance (VJ102DNB), so geo > DNB means DNB granules are still to come.
    # This does NOT hold processing back (a night with >= MIN_DNB_GRANULES is processed and shown at once, then re-processed when the late DNB arrive); it only keeps the night
    # "incomplete" so the hourly cycle fetches ALL products again, not just cloud masks (before: the missing DNB granules were never re-requested).
    dnb_behind = n_dnb < 0.98 * n_geo
    short_cld = n_cld < 0.9 * n_dnb
    short_aux = n_img < 0.9 * n_dnb or n_mod < 0.9 * n_dnb          # the imagery (IMG) and moderate-resolution (MOD) files are part of "downloaded" too; the cloud masks are not
    return {"n_dnb": n_dnb, "n_geo": n_geo, "n_cld": n_cld, "n_img": n_img, "n_mod": n_mod, "short_dnb": short_dnb, "short_cld": short_cld, "short_aux": short_aux, "dnb_behind": dnb_behind,
            "complete": not short_dnb and not short_cld and not short_aux and not dnb_behind}


def _nightly_tifs(date_str: str) -> list[Path]:
    y, m, _ = date_str.split("-")
    base = PROJECT_ROOT / "outputs" / "nightly" / y / m
    return [f for f in base.glob(f"vnl_noaa2*_{date_str.replace('-', '')}_radiance.tif") if f.is_file() and f.stat().st_size > 0] if base.is_dir() else []


def night_needs_processing(date_str: str, state: dict[str, Any] | None = None) -> tuple[bool, str]:
    """True when the night has no nightly raster yet, or raw files (e.g. cloud masks that NASA published later) are newer than it."""
    state = state or {}
    raw = [f for k in ("dnb", "geo", "cloud") for f in _raw_files(k, date_str)]
    if not raw:
        return False, "no raw files"
    newest_raw = max(f.stat().st_mtime for f in raw)
    tifs = _nightly_tifs(date_str)
    if not tifs:
        pa = state.get("processed_at")
        if pa and newest_raw <= datetime.fromisoformat(pa).timestamp():
            return False, "processed already, the processor produced no raster (nothing usable)"
        return True, "no nightly raster yet"
    oldest_tif = min(f.stat().st_mtime for f in tifs)
    if newest_raw > oldest_tif + 60:
        late_non_cloud = any(f.stat().st_mtime > oldest_tif + 60 for k in ("dnb", "geo") for f in _raw_files(k, date_str))
        if not late_non_cloud:                              # only cloud masks arrived: re-process ONCE, when (nearly) all are in, not at every arrival
            h = night_health(date_str)
            age_days = (now_ist().date() - date.fromisoformat(date_str)).days
            nrt_left = len(_nrt_cloud_files(date_str))
            if h["short_cld"] and age_days < CLOUD_UPDATE_DAYS:
                return False, f"cloud masks still arriving ({h['n_cld']} of {h['n_dnb']}): the night is updated when 90% are in"
            if nrt_left and age_days < CLOUD_UPDATE_DAYS:
                return False, f"{nrt_left} near-real-time cloud masks are still to be replaced by the standard ones: the night is updated when they all are"
        return True, "raw files newer than the nightly raster (late NASA files)"
    if state.get("processed_n_cld") is not None:
        h = night_health(date_str)
        age_days = (now_ist().date() - date.fromisoformat(date_str)).days
        nrt_left = len(_nrt_cloud_files(date_str))
        if h["n_cld"] > int(state["processed_n_cld"]) and (not h["short_cld"] or age_days >= CLOUD_UPDATE_DAYS) and not (nrt_left and age_days < CLOUD_UPDATE_DAYS):
            return True, "new cloud masks arrived since last completed processing"
    return False, "up to date"



class AutoPipelineManager:
    def __init__(self):
        self.config_path = PROJECT_ROOT / "data" / "auto_pipeline_config.json"
        self.log_path = PROJECT_ROOT / "data" / "auto_pipeline.log"
        self._lock = threading.Lock()
        self._cfg_lock = threading.RLock()
        self._stop_event = threading.Event()
        self.running: bool = False
        self.current_stage: str = "IDLE"
        self.logs: list[str] = []
        self.max_logs: int = 2000
        self.current_process: subprocess.Popen | None = None
        self._attached_pid: int | None = None
        self._worker_thread: threading.Thread | None = None
        self._ensure_config()
        self._scheduler_started = False
        try:                                                   # the crawler writes this file too: its last lines are shown in the log panel
            if self.log_path.is_file():
                self.logs = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
        except OSError:
            pass
        # NOTE: the scheduler is NOT started here. Importing this module (scripts, tests, one-off tools) must
        # never start a live NASA download scheduler. The API server calls start_scheduler() on app startup.

    @property
    def _runs_dir(self) -> Path:
        return self.config_path.parent / "pipeline_runs"

    def _ensure_config(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.config_path.is_file():
            self._save_config({
                "enabled": False,
                "schedule_hour_ist": 6,  # 06:00 AM IST
                "schedule_interval_hours": 24,
                "target_nas_raw": str(DATA_DIR / "raw"),
                "target_nas_processed": str(DATA_DIR / "years" / "NOAA21" / "outputs" / "data" / "processed"),
                "last_run_at": None,
                "last_status": "IDLE",
                "last_date_processed": None,
                "retention_threshold_days": 90,
            })

    def _load_config(self) -> dict[str, Any]:
        with self._cfg_lock:
            try:
                if self.config_path.is_file():
                    return json.loads(self.config_path.read_text(encoding="utf-8"))
            except Exception as e:
                LOGGER.warning("Could not read auto pipeline config: %s", e)
            return {
                "enabled": False,
                "schedule_hour_ist": 6,
                "schedule_interval_hours": 24,
                "target_nas_raw": str(DATA_DIR / "raw"),
                "target_nas_processed": str(DATA_DIR / "years" / "NOAA21" / "outputs" / "data" / "processed"),
                "last_run_at": None,
                "last_status": "IDLE",
                "last_date_processed": None,
                "retention_threshold_days": 90,
            }

    def _save_config(self, cfg: dict[str, Any]) -> None:
        with self._cfg_lock:
            try:
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
                os.replace(tmp, self.config_path)
            except Exception as e:
                LOGGER.error("Failed to write auto pipeline config: %s", e)

    def _update_config(self, updater: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._cfg_lock:
            cfg = self._load_config()
            updater(cfg)
            self._save_config(cfg)
            return cfg

    def log(self, message: str) -> None:
        ts = now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
        entry = f"[{ts}] {message}"
        with self._lock:
            self.logs.append(entry)
            if len(self.logs) > self.max_logs:
                self.logs.pop(0)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(entry + "\n")
        except Exception:
            pass

    def _tail_logs(self) -> list[str]:
        """This process's own lines plus whatever the crawler wrote to the same file since (re-read when the file changes)."""
        try:
            m = self.log_path.stat().st_mtime
            if m != getattr(self, "_log_mtime", None):
                self._log_mtime = m
                self.logs = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
        except OSError:
            pass
        return self.logs

    def get_status(self) -> dict[str, Any]:
        cfg = self._load_config()
        retention_summary = nas_retention_manager.get_summary()

        # Compute next scheduled run time
        now = now_ist()
        sched_hour = int(cfg.get("schedule_hour_ist", 6))
        next_run = now.replace(hour=sched_hour, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)

        return {
            "enabled": bool(cfg.get("enabled", True)),
            "running": self.running,
            "current_stage": self.current_stage,
            "schedule": f"Daily at {sched_hour:02d}:00 IST",
            "next_run_at": next_run.isoformat(),
            "last_run_at": cfg.get("last_run_at"),
            "last_status": cfg.get("last_status", "IDLE"),
            "last_date_processed": cfg.get("last_date_processed"),
            "last_rgb_status": cfg.get("last_rgb_status"),
            "last_rgb_at_ist": cfg.get("last_rgb_at_ist"),
            "pending_target_date": cfg.get("pending_target_date"),
            "retry_at_ist": cfg.get("retry_at_ist"),
            "last_download_at_ist": cfg.get("last_download_at_ist"),
            "last_download_date": cfg.get("last_download_date"),
            "download_history": cfg.get("download_history", {}),
            "next_target_date": (next_run.date() - timedelta(days=1)).strftime("%Y-%m-%d"),
            "today_target_date": default_target_date(),
            "target_nas_raw": cfg.get("target_nas_raw"),
            "target_nas_processed": cfg.get("target_nas_processed"),
            "retention_threshold_days": cfg.get("retention_threshold_days", 20),
            "retention_pending_alerts_count": retention_summary.get("pending_count", 0),
            "active_run": cfg.get("active_run"),
            "manual_stops": list((cfg.get("manual_stops") or {}).keys()),
            "recent_logs": self._tail_logs()[-50:] or ["Auto-pipeline initialized and ready."],
        }

    def toggle(self, enable: bool) -> dict[str, Any]:
        self._update_config(lambda cfg: cfg.__setitem__("enabled", bool(enable)))
        self.log(f"Automatic daily downloading & processing scheduler set to: {'ENABLED' if enable else 'DISABLED'}")
        return self.get_status()

    @staticmethod
    def _terminate_pid(pid: int | None) -> None:
        if not pid or pid <= 0:
            return
        try:
            pgid = os.getpgid(pid)
        except OSError:
            pgid = None
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                if pgid:
                    os.killpg(pgid, sig)
                else:
                    os.kill(pid, sig)
            except OSError:
                return
            if sig == signal.SIGTERM:
                deadline = time.time() + 2.5
                while time.time() < deadline:
                    try:
                        os.kill(pid, 0)
                    except OSError:
                        return
                    time.sleep(0.1)

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            AutoPipelineManager._terminate_pid(pid)
        try:
            poll = getattr(proc, "poll", None)
            if callable(poll) and poll() is None:
                proc.terminate()
                time.sleep(0.3)
                if poll() is None:
                    proc.kill()
        except Exception:
            pass

    def stop(self, target_date: str | None = None) -> dict[str, Any]:
        """Safely stop any active pipeline run and prevent automatic restart of that job."""
        self._stop_event.set()
        with self._lock:
            proc = self.current_process
            attached = self._attached_pid
            worker = self._worker_thread
            was_running = self.running

        def _mark_manual_stop(cfg: dict[str, Any]) -> None:
            ar = cfg.get("active_run") or {}
            stop_date = target_date or ar.get("date") or cfg.get("pending_target_date")
            if stop_date:
                ms = cfg.setdefault("manual_stops", {})
                ms[stop_date] = now_ist().isoformat(timespec="seconds")
                cfg["manual_stops"] = dict(sorted(ms.items())[-30:])
                cfg["last_status"] = f"STOPPED: manually stopped for night {stop_date}"
            else:
                cfg["last_status"] = "STOPPED: manually stopped by user"
            cfg["last_run_at"] = now_ist().isoformat(timespec="seconds")
            cfg.pop("active_run", None)
            cfg.pop("pending_target_date", None)
            cfg.pop("retry_at_ist", None)

        cfg = self._update_config(_mark_manual_stop)
        self._terminate_proc(proc)
        if attached and (proc is None or getattr(proc, "pid", None) != attached):
            self._terminate_pid(attached)
        if worker and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=5.0)
        with self._lock:
            self.current_process = None
            self._attached_pid = None
            if not (self._worker_thread and self._worker_thread.is_alive()):
                self.running = False
            self.current_stage = "STOPPED"
        self.log(f"Pipeline manually stopped by user (was_running={was_running}; {cfg.get('last_status')}).")
        return {
            "stopped": bool(was_running or proc is not None or attached is not None),
            "status": self.get_status(),
        }

    def _mark_attempt(self, date_str: str) -> None:
        def _upd(cfg: dict[str, Any]) -> None:
            ns = cfg.setdefault("night_state", {})
            st = ns.get(date_str, {})
            st["last_attempt"] = now_ist().isoformat(timespec="seconds")
            st["attempts"] = int(st.get("attempts", 0)) + 1
            ns[date_str] = st
            cfg["night_state"] = dict(sorted(ns.items())[-30:])
        self._update_config(_upd)

    def _mark_done(self, date_str: str, processed: bool) -> None:
        h = night_health(date_str)
        nrt_count = sum(1 for f in _raw_files("cloud", date_str) if ".nrt." in f.name.lower())

        def _upd(cfg: dict[str, Any]) -> None:
            st = cfg.setdefault("night_state", {}).get(date_str, {})
            st.update({"n_dnb": h["n_dnb"], "n_geo": h["n_geo"], "n_cld": h["n_cld"], "n_img": h["n_img"], "n_mod": h["n_mod"], "complete": h["complete"],
                       "cloud_full": not h["short_cld"], "cloud_checked_at": now_ist().isoformat(timespec="seconds"),
                       "cloud_nrt": nrt_count})   # near-real-time masks standing in for standard ones that are not published yet
            if processed:
                st["processed_at"] = now_ist().isoformat(timespec="seconds")
                st["processed_n_cld"] = h["n_cld"]              # how many cloud masks the processed result used (0 = processed without cloud filtering)
            cfg["night_state"][date_str] = st
        self._update_config(_upd)

    def _verify_night(self, date_str: str, chain_status: dict[str, str]) -> list[str]:
        """After processing: every layer the UI reads for this night must exist, and the API must list the night. Returns the problems found."""
        out = PROJECT_ROOT / "outputs"
        problems: list[str] = []
        if not _nightly_tifs(date_str):
            problems.append("no nightly raster")
        for rel, label in ((f"pngs_bright/{date_str}.png", "night-light image"), (f"pngs_raw/{date_str}.png", "raw DNB layer"),
                           (f"pngs_masks/quality/{date_str}.png", "quality mask")):
            if not (out / rel).is_file():
                problems.append(f"{label} missing")
        failed = [t for t, v in chain_status.items() if v != "OK"]
        if failed:
            problems.append("steps failed: " + ", ".join(failed))
        elif chain_status:
            try:   # the change-detection heat maps must now list this night
                heat = next(iter(sorted((out / "change_pixel" / "heat").glob("*_r20.json"))), None)
                if heat is not None and date_str not in {n.get("night") for n in json.loads(heat.read_text(encoding="utf-8")).get("nights", [])}:
                    problems.append("change-detection heat maps do not list the night")
            except Exception as exc:  # noqa: BLE001
                problems.append(f"heat-map check failed: {str(exc)[:60]}")
        try:   # the running API must offer the night to the UI
            import urllib.request
            port = os.environ.get("UI_PORT", "8099")
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/intensity/dates", timeout=30) as r:
                listed = {d.get("date") for d in json.loads(r.read().decode("utf-8")).get("available_dates", [])}
            if date_str not in listed:
                problems.append("the API does not list the night yet (cache refreshes within minutes)")
        except Exception:  # noqa: BLE001 - API not reachable from here: file checks above still apply
            pass
        return problems

    def _night_due(self, cfg: dict[str, Any], date_str: str, now: datetime) -> tuple[bool, str]:
        """Does this finished night need a run: nothing processed yet, files still missing on disk, or late files newer than the outputs?"""
        if date_str in (cfg.get("manual_stops") or {}):
            return False, "manually stopped by user"
        st = cfg.get("night_state", {}).get(date_str, {})
        last = st.get("last_attempt")
        if last and now - datetime.fromisoformat(last) < timedelta(hours=RETRY_HOURS):
            return False, "tried recently"
        if last and (now.date() - date.fromisoformat(date_str)).days >= PARTIAL_GIVE_UP_DAYS and now - datetime.fromisoformat(last) < timedelta(hours=24):
            return False, "old night: checked once a day (NASA does not publish more after a few days)"
        if not any(_raw_files(k, date_str) for k in ("dnb", "geo", "cloud")):
            return True, "no raw files yet"
        need, why = night_needs_processing(date_str, st)
        if need:
            return True, why
        h = night_health(date_str)
        if not h["complete"]:
            return True, f"raw files missing ({h['n_dnb']} DNB / {h['n_geo']} geolocation / {h['n_cld']} cloud)"
        age_days = (now.date() - date.fromisoformat(date_str)).days
        if _nrt_cloud_files(date_str) and age_days <= CLOUD_UPDATE_DAYS + 1:
            return True, "near-real-time cloud masks are still to be replaced by the standard ones"
        return False, "complete"

    def _next_due_night(self, cfg: dict[str, Any], now: datetime) -> tuple[str, str] | None:
        """Oldest first, over the last LOOKBACK_DAYS finished nights (yesterday's night only counts after the daily hour)."""
        sched_hour = int(cfg.get("schedule_hour_ist", 6))
        newest = now.date() - timedelta(days=1 if now.hour >= sched_hour else 2)
        for k in range(LOOKBACK_DAYS - 1, -1, -1):
            d = (newest - timedelta(days=k)).isoformat()
            due, why = self._night_due(cfg, d, now)
            if due:
                return d, why
        return None

    @staticmethod
    def _stage_markers(stage: str) -> tuple[str, ...]:
        if stage == "download":
            return ("download_cli", "download.py")
        if stage == "process":
            return ("process_new_data.py",)
        if stage == "rgb":
            return ("build_rgb_composites.py",)
        if stage == "maps":
            return ("precompute_map_cache.py",)
        if stage.startswith("change:"):
            mapping = {
                "change:raw-frames": ("prerender_region_raw.py",),
                "change:raw-layer": ("build_raw_dnb_layers.py",),
                "change:night-moon": ("build_night_moon.py",),
                "change:region-quality": ("region_night_quality.py",),
                "change:thick-cloud": ("build_region_thick_cloud.py",),
                "change:change-alerts": ("region_change_alerts.py",),
                "change:pixel-grid": ("01_grid.py",),
                "change:pixel-quality": ("02_quality.py",),
                "change:pixel-masks": ("03_masks.py",),
                "change:pixel-heat": ("13_heat.py",),
            }
            return mapping.get(stage, ())
        return ()

    @staticmethod
    def _pid_matches_stage(pid: int | None, stage: str) -> bool:
        if not pid or pid <= 0:
            return False
        stat_p = Path(f"/proc/{pid}/stat")
        cmd_p = Path(f"/proc/{pid}/cmdline")
        if not stat_p.exists() or not cmd_p.exists():
            return False
        try:
            stat_txt = stat_p.read_text(encoding="utf-8", errors="replace")
            rparen = stat_txt.rfind(")")
            if rparen != -1:
                state_ch = stat_txt[rparen + 2:rparen + 3]
                if state_ch == "Z":
                    return False
            cmdline = cmd_p.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace")
        except OSError:
            return False
        markers = AutoPipelineManager._stage_markers(stage)
        return any(m in cmdline for m in markers) if markers else True

    def _save_active_run(self, active_run: dict[str, Any] | None) -> None:
        if active_run is not None and self._stop_event.is_set():
            return
        def _upd(cfg: dict[str, Any]) -> None:
            if active_run is None:
                cfg.pop("active_run", None)
            elif not self._stop_event.is_set():
                cfg["active_run"] = dict(active_run)
        self._update_config(_upd)

    def _run_subprocess(
        self,
        cmd: list[str],
        cwd: Path,
        run_env: dict[str, str],
        prefix: str,
        log_file: Path,
        active_run: dict[str, Any],
        mem: str | None = None,
        on_line: Callable[[str], None] | None = None,
        line_filter: Callable[[str], str | None] | None = None,
    ) -> int:
        if self._stop_event.is_set():
            raise _StoppedByUser()
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_fp = open(log_file, "w", encoding="utf-8", buffering=1)
        proc: subprocess.Popen | None = None
        try:
            full_cmd = low_priority(cmd, mem=mem)
            try:
                proc = subprocess.Popen(
                    full_cmd,
                    cwd=str(cwd),
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=run_env,
                    start_new_session=True,
                )
            except TypeError:
                proc = subprocess.Popen(
                    full_cmd,
                    cwd=str(cwd),
                    stdout=log_fp,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env=run_env,
                )
            with self._lock:
                self.current_process = proc

            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, ""):
                    if self._stop_event.is_set():
                        self._terminate_proc(proc)
                        raise _StoppedByUser()
                    if raw_line:
                        s = raw_line.strip()
                        if on_line:
                            on_line(s)
                        out_s = line_filter(s) if line_filter else s
                        if out_s:
                            self.log(f"[{prefix}] {out_s}")
                rc = proc.wait()
            else:
                pid = getattr(proc, "pid", None)
                active_run["pid"] = pid
                active_run["log_file"] = str(log_file)
                self._save_active_run(active_run)
                with open(log_file, "r", encoding="utf-8", errors="replace") as rf:
                    while True:
                        while True:
                            ln = rf.readline()
                            if not ln:
                                break
                            s = ln.strip()
                            if on_line:
                                on_line(s)
                            out_s = line_filter(s) if line_filter else s
                            if out_s:
                                self.log(f"[{prefix}] {out_s}")
                        if self._stop_event.is_set():
                            self._terminate_proc(proc)
                            raise _StoppedByUser()
                        if proc.poll() is not None:
                            # Drain any remaining lines written right before exit
                            for ln in rf:
                                s = ln.strip()
                                if on_line:
                                    on_line(s)
                                out_s = line_filter(s) if line_filter else s
                                if out_s:
                                    self.log(f"[{prefix}] {out_s}")
                            break
                        self._stop_event.wait(0.25)
                rc = proc.returncode
        finally:
            with self._lock:
                self.current_process = None
            try:
                log_fp.close()
            except Exception:
                pass
            active_run["pid"] = None
            self._save_active_run(active_run)
        if self._stop_event.is_set():
            raise _StoppedByUser()
        return int(rc if rc is not None else 1)

    def _reattach_if_needed(self, active_run: dict[str, Any]) -> dict[str, Any]:
        """On startup recovery, re-attach to a still-running detached subprocess or inspect its checkpoint/log."""
        stage = str(active_run.get("current_stage") or "")
        pid = active_run.get("pid")
        log_path_str = active_run.get("log_file")
        out_info: dict[str, Any] = {}
        if not stage or stage in (active_run.get("completed_stages") or []):
            return out_info

        if pid and self._pid_matches_stage(pid, stage):
            self.log(f"[RECOVERY] Re-attaching to still-running stage '{stage}' (PID {pid}).")
            with self._lock:
                self._attached_pid = pid
            try:
                pos = Path(log_path_str).stat().st_size if (log_path_str and Path(log_path_str).is_file()) else 0
                rf = open(log_path_str, "r", encoding="utf-8", errors="replace") if (log_path_str and Path(log_path_str).is_file()) else None
                if rf:
                    rf.seek(pos)
                try:
                    while self._pid_matches_stage(pid, stage):
                        if rf:
                            while True:
                                ln = rf.readline()
                                if not ln:
                                    break
                                s = ln.strip()
                                if s:
                                    self.log(f"[RECOVERY:{stage}] {s[:300]}")
                        if self._stop_event.is_set():
                            self._terminate_pid(pid)
                            raise _StoppedByUser()
                        self._stop_event.wait(0.5)
                    if rf:
                        for ln in rf:
                            s = ln.strip()
                            if s:
                                self.log(f"[RECOVERY:{stage}] {s[:300]}")
                finally:
                    if rf:
                        rf.close()
            finally:
                with self._lock:
                    self._attached_pid = None

        active_run["pid"] = None
        self._save_active_run(active_run)

        if self._stop_event.is_set():
            raise _StoppedByUser()

        # Verify whether the detached/interrupted stage already completed cleanly
        if stage == "process":
            ckpt_str = active_run.get("process_ckpt")
            if ckpt_str and Path(ckpt_str).is_file():
                try:
                    ckpt = json.loads(Path(ckpt_str).read_text(encoding="utf-8"))
                    if ckpt.get("completed") is True:
                        self.log(f"[RECOVERY] Stage 'process' completed cleanly; advancing to next stage.")
                        active_run.setdefault("completed_stages", []).append("process")
                        self._save_active_run(active_run)
                except Exception:
                    pass
        elif stage == "download" and log_path_str and Path(log_path_str).is_file():
            try:
                txt = Path(log_path_str).read_text(encoding="utf-8", errors="replace")
                m = re.search(r"Total Granules Matched:\s*(\d+)", txt)
                done_marker = ("Total Files Ingested:" in txt) or ("Ingestion finished" in txt)
                if m and done_marker and "Traceback" not in txt:
                    out_info["recovered_download_matched"] = int(m.group(1))
                    self.log(f"[RECOVERY] Stage 'download' completed before restart (matched={out_info['recovered_download_matched']}).")
            except Exception:
                pass
        return out_info

    def _run_stage_with_retry(self, stage_name: str, fn: Callable[[], Any], active_run: dict[str, Any]) -> Any:
        attempts = 1 + max(0, int(MAX_STAGE_RETRIES))
        for attempt in range(1, attempts + 1):
            if self._stop_event.is_set():
                raise _StoppedByUser()
            active_run["current_stage"] = stage_name
            self._save_active_run(active_run)
            try:
                res = fn()
                if self._stop_event.is_set():
                    raise _StoppedByUser()
                return res
            except _StoppedByUser:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    raise _StoppedByUser()
                if attempt >= attempts:
                    raise
                active_run.setdefault("stage_retries", {})[stage_name] = attempt
                self._save_active_run(active_run)
                delay = STAGE_RETRY_DELAYS[min(attempt - 1, len(STAGE_RETRY_DELAYS) - 1)]
                self.log(f"[RETRY] Stage '{stage_name}' failed ({exc}); retrying in {delay}s (attempt {attempt}/{MAX_STAGE_RETRIES}).")
                if delay > 0 and self._stop_event.wait(delay):
                    raise _StoppedByUser()
        raise RuntimeError(f"Stage '{stage_name}' exhausted retries")

    def run_daily_cycle(self, target_date: str | None = None, *, resume: bool = False, manual: bool = True) -> dict[str, Any]:
        """Execute the complete daily raw ingestion, processing, and retention check."""
        cfg_snap = self._load_config()
        ar_snap = cfg_snap.get("active_run")
        date_to_run = target_date or (ar_snap.get("date") if resume and ar_snap else None) or default_target_date()

        if manual:
            def _clr_stop(c: dict[str, Any]) -> None:
                ms = c.get("manual_stops")
                if isinstance(ms, dict) and date_to_run in ms:
                    ms.pop(date_to_run, None)
            self._update_config(_clr_stop)
        elif date_to_run in (cfg_snap.get("manual_stops") or {}):
            self.log(f"Skipping night {date_to_run}: manually stopped by user.")
            return {
                "status": "stopped",
                "target_date": date_to_run,
                "message": "Job was manually stopped by user.",
            }

        with self._lock:
            if self.running:
                raise RuntimeError("Auto-pipeline is already currently running.")
            self.running = True
            self._stop_event.clear()

        def _worker():
            try:
                cfg0 = self._load_config()
                existing_ar = cfg0.get("active_run")
                can_resume = (
                    isinstance(existing_ar, dict)
                    and existing_ar.get("date") == date_to_run
                    and existing_ar.get("status") in ("running", "error")
                )
                if can_resume:
                    active_run = dict(existing_ar)
                    active_run["status"] = "running"
                    active_run.pop("failed_at", None)
                    self._save_active_run(active_run)
                    self.log(f"[RECOVERY] Resuming pipeline for {date_to_run} (completed stages: {active_run.get('completed_stages', [])}).")
                    recovery_info = self._reattach_if_needed(active_run)
                else:
                    ckpt_path = self._runs_dir / f"{date_to_run}_process_ckpt.json"
                    try:
                        if ckpt_path.is_file():
                            ckpt_path.unlink()
                    except OSError:
                        pass
                    active_run = {
                        "date": date_to_run,
                        "status": "running",
                        "started_at": now_ist().isoformat(timespec="seconds"),
                        "current_stage": "download",
                        "completed_stages": [],
                        "stage_retries": {},
                        "chain_status": {},
                        "pid": None,
                        "log_file": None,
                        "process_ckpt": str(ckpt_path),
                    }
                    self._save_active_run(active_run)
                    self.log(f"Starting Daily Ingestion Cycle for target date: {date_to_run}")
                    self._mark_attempt(date_to_run)
                    recovery_info = {}

                completed = list(active_run.get("completed_stages") or [])

                def mark_stage_done(stage: str) -> None:
                    if stage not in completed:
                        completed.append(stage)
                    active_run["completed_stages"] = list(completed)
                    self._save_active_run(active_run)

                env = dict(os.environ)
                env["PYTHONUNBUFFERED"] = "1"
                env["DATA_DIR"] = str(DATA_DIR)
                env.update(LOW_ENV)

                # Step 1: Download raw granules to NAS
                if "download" not in completed:
                    self.current_stage = f"DOWNLOADING_RAW: {date_to_run}"
                    self.log(f"Raw Target Storage: {DATA_DIR / 'raw'}")

                    if "cloud_only" in active_run:
                        cloud_only = bool(active_run["cloud_only"])
                    else:
                        h0 = night_health(date_to_run)
                        cloud_only = bool(_nightly_tifs(date_to_run)) and not h0["short_dnb"] and not h0["short_aux"] and not h0["dnb_behind"] and (h0["short_cld"] or bool(_nrt_cloud_files(date_to_run)))
                        active_run["cloud_only"] = cloud_only
                        self._save_active_run(active_run)

                    if "recovered_download_matched" in recovery_info:
                        matched = recovery_info["recovered_download_matched"]
                    else:
                        if cloud_only:
                            self.log(f"[CLOUD-UPDATE] night {date_to_run} is processed; checking NASA for its cloud masks only ({night_health(date_to_run)['n_cld']} of {night_health(date_to_run)['n_dnb']} so far).")
                        cmd_download = [
                            sys.executable,
                            str(PIPELINE_DIR / "download.py"),
                            "--start", date_to_run,
                            "--end", date_to_run,
                            "--all-data",
                            "--products", "cld" if cloud_only else "dnb,cld,img,mod",
                            "--satellites", "NOAA20,NOAA21",
                        ]

                        def _do_download() -> int | None:
                            matched_holder: dict[str, int | None] = {"matched": None}

                            def _on_dl_line(line: str) -> None:
                                m = re.search(r"Total Granules Matched:\s*(\d+)", line)
                                if m:
                                    matched_holder["matched"] = int(m.group(1))

                            dl_log = self._runs_dir / f"{date_to_run}_download.log"
                            if _fotress_store_on():
                                fenv = dict(env)
                                fenv["PYTHONPATH"] = str(PROJECT_ROOT / "service") + (os.pathsep + fenv["PYTHONPATH"] if fenv.get("PYTHONPATH") else "")
                                cmd_fotress = [sys.executable, "-m", "jpss_live.fotress_store.download_cli", *cmd_download[2:]]
                                rc = self._run_subprocess(cmd_fotress, PIPELINE_DIR, fenv, "RAW-DOWNLOAD", dl_log, active_run, on_line=_on_dl_line)
                                self.log(f"Fotress downloader finished with exit code: {rc}")
                                if rc != 0:
                                    self.log("Fotress downloader failed - falling back to the original downloader (download/download.py).")
                                    matched_holder["matched"] = None
                                    rc = self._run_subprocess(cmd_download, PIPELINE_DIR, env, "RAW-DOWNLOAD", dl_log, active_run, on_line=_on_dl_line)
                            else:
                                rc = self._run_subprocess(cmd_download, PIPELINE_DIR, env, "RAW-DOWNLOAD", dl_log, active_run, on_line=_on_dl_line)
                            self.log(f"Raw granule download step finished with exit code: {rc}")
                            if rc != 0:
                                raise RuntimeError(f"Raw granule download exited with code {rc}")
                            return matched_holder["matched"]

                        matched = self._run_stage_with_retry("download", _do_download, active_run)

                    dl_done = now_ist()
                    if matched == 0 and cloud_only:
                        self.log(f"[CLOUD-UPDATE] NASA has no cloud masks for {date_to_run} yet; next check in {RETRY_HOURS} h.")
                        self._mark_done(date_to_run, False)
                        self._save_active_run(None)
                        self.current_stage = "IDLE"
                        return
                    if matched == 0:
                        retry_at = dl_done + timedelta(hours=RETRY_HOURS)

                        def _set_waiting(cfg: dict[str, Any]) -> None:
                            cfg["last_run_at"] = dl_done.isoformat(timespec="seconds")
                            cfg["last_status"] = f"WAITING: NASA has no data for night {date_to_run} yet - retry {retry_at.strftime('%H:%M')} IST"
                            cfg["pending_target_date"] = date_to_run
                            cfg["retry_at_ist"] = retry_at.isoformat(timespec="seconds")
                            cfg.pop("active_run", None)

                        self._update_config(_set_waiting)
                        self.log(f"No granules published on NASA for night {date_to_run} yet. Will retry at {retry_at.strftime('%Y-%m-%d %H:%M')} IST.")
                        self.current_stage = "WAITING_FOR_DATA"
                        return

                    h = night_health(date_to_run)
                    age_days = (now_ist().date() - date.fromisoformat(date_to_run)).days
                    wait_dnb = (h["short_dnb"] or h["short_aux"]) and age_days < PARTIAL_GIVE_UP_DAYS
                    wait_cld = h["short_cld"] and age_days < CLOUD_GRACE_DAYS
                    if wait_dnb or wait_cld:
                        retry_at = dl_done + timedelta(hours=RETRY_HOURS)

                        def _set_partial(cfg: dict[str, Any]) -> None:
                            cfg["last_run_at"] = dl_done.isoformat(timespec="seconds")
                            cfg["last_status"] = (f"PARTIAL: night {date_to_run} has {h['n_dnb']} DNB / {h['n_geo']} geolocation / {h['n_cld']} cloud granules "
                                                  f"- waiting for NASA, retry {retry_at.strftime('%H:%M')} IST")
                            cfg["pending_target_date"] = date_to_run
                            cfg["retry_at_ist"] = retry_at.isoformat(timespec="seconds")
                            cfg.pop("active_run", None)

                        self._update_config(_set_partial)
                        self.log(f"Night {date_to_run} is still incomplete ({h['n_dnb']} DNB, {h['n_geo']} geolocation, {h['n_cld']} cloud granules). "
                                 f"Not processed yet; retry at {retry_at.strftime('%Y-%m-%d %H:%M')} IST.")
                        self.current_stage = "WAITING_FOR_DATA"
                        return
                    if h["short_dnb"] or h["short_aux"]:
                        self.log(f"Night {date_to_run} stays incomplete after {age_days} days ({h['n_dnb']} DNB, {h['n_geo']} geolocation, {h['n_img']} IMG, {h['n_mod']} MOD, {h['n_cld']} cloud): "
                                 "processing what exists; it is re-processed automatically if NASA publishes more.")
                    elif h["short_cld"]:
                        self.log(f"Night {date_to_run}: DNB / geolocation are in, cloud masks {h['n_cld']} of {h['n_dnb']}. Processing WITHOUT waiting for them (cloud pixels are filtered only "
                                 f"where a mask exists); NASA is checked every {RETRY_HOURS} h and the night is updated when its cloud masks arrive.")

                    def _set_dl_done(cfg: dict[str, Any]) -> None:
                        cfg.pop("pending_target_date", None)
                        cfg.pop("retry_at_ist", None)
                        cfg["last_download_at_ist"] = dl_done.isoformat(timespec="seconds")
                        cfg["last_download_date"] = date_to_run
                        hist = cfg.get("download_history", {})
                        hist[date_to_run] = dl_done.isoformat(timespec="seconds")
                        cfg["download_history"] = dict(sorted(hist.items())[-30:])

                    self._update_config(_set_dl_done)
                    self.log(f"Data for night {date_to_run} downloaded at {dl_done.strftime('%Y-%m-%d %H:%M:%S')} IST")

                    state = self._load_config().get("night_state", {}).get(date_to_run, {})
                    need_proc, why_proc = night_needs_processing(date_to_run, state)
                    skip_heavy = not need_proc
                    had_tifs = bool(_nightly_tifs(date_to_run))
                    active_run["skip_heavy"] = skip_heavy
                    active_run["had_tifs"] = had_tifs
                    active_run["why_proc"] = why_proc
                    mark_stage_done("download")
                else:
                    skip_heavy = bool(active_run.get("skip_heavy", False))
                    had_tifs = bool(active_run.get("had_tifs", False))
                    why_proc = str(active_run.get("why_proc") or "resumed")
                    self.log(f"[RECOVERY] Skipping already-completed stage 'download' for {date_to_run}.")

                # Step 2: Processing pipeline for target date
                proc_failed = False
                chain_status: dict[str, str] = dict(active_run.get("chain_status") or {})
                if "process" not in completed:
                    if skip_heavy:
                        self.log(f"[PROCESS] {date_to_run}: nothing new to process ({why_proc}).")
                    elif _full_processing_on():
                        self.log(f"[PROCESS] {date_to_run}: processing needed ({why_proc}).")
                if _full_processing_on() and not skip_heavy and "process" not in completed:
                    self.current_stage = f"PROCESSING_DATA: {date_to_run}"
                    self.log(f"Starting Data Processing & Surface Gridding for {date_to_run}")

                    cmd_process = [
                        sys.executable,
                        str(PROJECT_ROOT / "tools" / "process_new_data.py"),
                        date_to_run,
                        "--allow-no-cloud",
                    ]
                    if had_tifs:
                        cmd_process.append("--force")
                    ckpt_str = active_run.get("process_ckpt")
                    if ckpt_str:
                        cmd_process.extend(["--checkpoint", ckpt_str])

                    def _do_process() -> None:
                        self.log(f"Invoking Processing Engine: {' '.join(low_priority(cmd_process, mem='8G'))}")
                        rc_p = self._run_subprocess(
                            cmd_process,
                            PROJECT_ROOT,
                            env,
                            "PROCESS",
                            self._runs_dir / f"{date_to_run}_process.log",
                            active_run,
                            mem="8G",
                        )
                        self.log(f"Processing pipeline finished with exit code: {rc_p}")
                        if rc_p != 0:
                            raise RuntimeError(f"Processing pipeline exited with code {rc_p}")

                    try:
                        self._run_stage_with_retry("process", _do_process, active_run)
                        mark_stage_done("process")
                    except _StoppedByUser:
                        raise
                    except Exception as proc_exc:
                        proc_failed = True
                        self.log(f"Processing stage failed after retries: {proc_exc}")
                elif not skip_heavy and not _full_processing_on() and "process" not in completed:
                    self.current_stage = f"SKIPPED_HEAVY_PROCESSING: {date_to_run}"
                    self.log(
                        f"[PROCESS] Skipped tools/process_new_data.py for {date_to_run} "
                        "(full processing is switched off: set JPSS_PROCESS_AFTER_DOWNLOAD=1)."
                    )
                    mark_stage_done("process")
                elif "process" in completed:
                    self.log(f"[RECOVERY] Skipping already-completed stage 'process' for {date_to_run}.")

                # Do not run downstream stages or mark date complete if primary processing failed
                if proc_failed:
                    def _set_proc_err(cfg: dict[str, Any]) -> None:
                        now_iso = now_ist().isoformat(timespec="seconds")
                        cfg["last_run_at"] = now_iso
                        cfg["last_status"] = f"ERROR: processing failed for night {date_to_run} - see logs"
                        ar = cfg.get("active_run")
                        if isinstance(ar, dict):
                            ar["status"] = "error"
                            ar["failed_at"] = now_iso

                    self._update_config(_set_proc_err)
                    self.current_stage = "ERROR"
                    self.log(f"Daily pipeline cycle for {date_to_run} FINISHED WITH ERRORS (processing failed).")
                    return

                # Step 3: Copy/mirror processed data to NAS if not already linked
                if "nas_mirror" not in completed:
                    def _do_nas_mirror() -> int:
                        nas_processed_dir = DATA_DIR / "years" / "NOAA21" / "outputs" / "data" / "processed"
                        nas_processed_dir.mkdir(parents=True, exist_ok=True)
                        local_nightly = PROJECT_ROOT / "outputs" / "nightly"
                        copied_count = 0
                        if local_nightly.is_dir():
                            date_clean = date_to_run.replace("-", "")
                            for f in local_nightly.rglob(f"*{date_clean}*"):
                                if f.is_file():
                                    dst = nas_processed_dir / f.name
                                    if not dst.exists() or dst.stat().st_size != f.stat().st_size:
                                        shutil.copy2(f, dst)
                                        copied_count += 1
                        self.log(f"Mirrored {copied_count} processed files to NAS ({nas_processed_dir})")
                        return copied_count

                    self._run_stage_with_retry("nas_mirror", _do_nas_mirror, active_run)
                    mark_stage_done("nas_mirror")

                # Step 3a: the night-light store (Fotress naming convention + database)
                if _fotress_store_on() and "night_store" not in completed:
                    self.current_stage = f"REGISTERING_NIGHTS: {date_to_run}"

                    def _do_night_store() -> None:
                        from .fotress_store import index as _findex, sync as _fsync
                        outputs = PROJECT_ROOT / "outputs"
                        conv = _findex.convention_root()
                        if conv is not None:
                            done = _fsync.apply(outputs, conv, days={date_to_run})
                            self.log(f"[NIGHT-STORE] copied to the convention folder ({conv}): {done['copied'] or 'nothing missing'}" + (f"; errors: {done['errors']}" if done["errors"] else ""))
                        res = _findex.index_outputs(outputs)
                        self.log(f"[NIGHT-STORE] database: {len(res['registered'])} night(s) registered {res['registered'][-4:]}, {res['skipped']} unchanged" + (f"; errors: {res['errors'][:3]}" if res["errors"] else ""))

                    try:
                        self._run_stage_with_retry("night_store", _do_night_store, active_run)
                    except _StoppedByUser:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the daily cycle goes on
                        self.log(f"[NIGHT-STORE] skipped: {type(exc).__name__}: {str(exc)[:160]}")
                    mark_stage_done("night_store")

                # Step 3b & 3c: RGB / map cache rebuild
                if skip_heavy or not _full_processing_on():
                    self.log("[RGB/MAPS] Skipped RGB & map cache rebuild (" + ("nothing new for this night" if skip_heavy else "full processing switched off") + ").")
                else:
                    if "rgb" not in completed:
                        self.current_stage = f"BUILDING_RGB: {date_to_run}"
                        if os.environ.get("JPSS_BUILD_RGB") != "1":
                            self.log("[RGB] Skipped: the RGB page is switched off (set JPSS_BUILD_RGB=1 to build RGB composites).")
                        else:
                            rgb_status = "SKIPPED"
                            cmd_rgb = [
                                sys.executable,
                                str(PROJECT_ROOT / "tools" / "build_rgb_composites.py"),
                                "--raw-root", str(DATA_DIR / "raw"),
                            ]

                            def _do_rgb() -> str:
                                self.log(f"Invoking RGB composite build: {' '.join(cmd_rgb)}")
                                rc_r = self._run_subprocess(
                                    cmd_rgb,
                                    PROJECT_ROOT,
                                    env,
                                    "RGB",
                                    self._runs_dir / f"{date_to_run}_rgb.log",
                                    active_run,
                                    mem="6G",
                                    line_filter=lambda l: l if ("Warning" not in l and not l.startswith("var = ")) else None,
                                )
                                if rc_r != 0:
                                    raise RuntimeError(f"RGB composite build exited with code {rc_r}")
                                return "SUCCESS"

                            try:
                                rgb_status = self._run_stage_with_retry("rgb", _do_rgb, active_run)
                            except _StoppedByUser:
                                raise
                            except Exception as rgb_exc:
                                rgb_status = f"FAILED ({rgb_exc})"
                                self.log(f"RGB composite build error (pipeline continues): {rgb_exc}")
                            self.log(f"RGB composite build finished: {rgb_status}")
                            self._update_config(lambda c: c.update({
                                "last_rgb_status": rgb_status,
                                "last_rgb_at_ist": now_ist().isoformat(timespec="seconds"),
                            }))
                        mark_stage_done("rgb")

                    if "maps" not in completed:
                        self.current_stage = f"PREBUILDING_MAPS: {date_to_run}"
                        cmd_maps = [sys.executable, str(PROJECT_ROOT / "tools" / "precompute_map_cache.py")]

                        def _do_maps() -> int:
                            self.log(f"Invoking map cache pre-build: {' '.join(cmd_maps)}")
                            rc_m = self._run_subprocess(
                                cmd_maps,
                                PROJECT_ROOT,
                                env,
                                "MAPS",
                                self._runs_dir / f"{date_to_run}_maps.log",
                                active_run,
                                mem="6G",
                                line_filter=lambda l: l if "Warning" not in l else None,
                            )
                            if rc_m != 0:
                                raise RuntimeError(f"Map cache pre-build exited with code {rc_m}")
                            return rc_m

                        try:
                            rc_m = self._run_stage_with_retry("maps", _do_maps, active_run)
                            self.log(f"Map cache pre-build finished (exit {rc_m})")
                        except _StoppedByUser:
                            raise
                        except Exception as maps_exc:
                            self.log(f"Map cache pre-build error (pipeline continues): {maps_exc}")
                        mark_stage_done("maps")

                # Step 3d: change-detection chain for the new night
                self.current_stage = f"CHANGE_DETECTION: {date_to_run}"
                if _full_processing_on() and not skip_heavy:
                    py = sys.executable
                    S = str(PROJECT_ROOT / "tools")
                    CP = PROJECT_ROOT / "tools" / "change_pixel"
                    chain_steps = [
                        ("raw-frames", [py, f"{S}/prerender_region_raw.py", date_to_run], PROJECT_ROOT),
                        ("raw-layer", [py, f"{S}/build_raw_dnb_layers.py", "--dates", date_to_run, "--workers", "2"], PROJECT_ROOT),
                        ("night-moon", [py, f"{S}/build_night_moon.py"], PROJECT_ROOT),
                        ("region-quality", [py, f"{S}/region_night_quality.py", "--dates", date_to_run, "--workers", "2", "--force"], PROJECT_ROOT),
                        ("thick-cloud", [py, f"{S}/build_region_thick_cloud.py", "--dates", date_to_run, "--workers", "2", "--force"], PROJECT_ROOT),
                        ("change-alerts", [py, f"{S}/region_change_alerts.py"], PROJECT_ROOT),
                        ("pixel-grid", [py, str(CP / "01_grid.py"), "--nights", date_to_run, "--workers", "2", "--force"], CP),
                        ("pixel-quality", [py, str(CP / "02_quality.py"), "--workers", "2"], CP),
                        ("pixel-masks", [py, str(CP / "03_masks.py"), "--nights", date_to_run, "--workers", "2", "--force"], CP),
                        ("pixel-heat", [py, str(CP / "13_heat.py")], CP),
                    ]
                    chain_env = dict(env)
                    chain_env["PYTHONPATH"] = str(PROJECT_ROOT / "service")
                    for tag, cmd, cwd in chain_steps:
                        stage_key = f"change:{tag}"
                        if stage_key in completed:
                            chain_status.setdefault(tag, "OK")
                            self.log(f"[RECOVERY] Skipping already-completed stage '{stage_key}'.")
                            continue
                        t0 = time.time()

                        def _do_chain(c=cmd, w=cwd, tg=tag, sk=stage_key) -> None:
                            self.log(f"[CHANGE] {tg}: {' '.join(c[1:])}")
                            rc_c = self._run_subprocess(
                                c,
                                w,
                                chain_env,
                                f"CHANGE:{tg}",
                                self._runs_dir / f"{date_to_run}_change_{tg}.log",
                                active_run,
                                mem="6G",
                                line_filter=lambda l: l[:300] if "Warning" not in l else None,
                            )
                            if rc_c != 0:
                                raise RuntimeError(f"exit {rc_c}")

                        try:
                            self._run_stage_with_retry(stage_key, _do_chain, active_run)
                            chain_status[tag] = "OK"
                            active_run["chain_status"] = dict(chain_status)
                            mark_stage_done(stage_key)
                            self.log(f"[CHANGE] {tag} finished: OK in {time.time() - t0:.0f}s")
                        except _StoppedByUser:
                            raise
                        except Exception as ch_exc:
                            chain_status[tag] = f"FAILED ({ch_exc})"
                            active_run["chain_status"] = dict(chain_status)
                            self._save_active_run(active_run)
                            self.log(f"[CHANGE] {tag} error after retries (chain continues): {ch_exc}")
                    self._update_config(lambda c: c.update({
                        "last_change_status": dict(chain_status),
                        "last_change_at_ist": now_ist().isoformat(timespec="seconds"),
                    }))

                # Step 4: Scan 20-Day Retention & Surface Lifecycle Alerts
                if "retention" not in completed:
                    self.current_stage = "CHECKING_RETENTION"
                    self.log("Evaluating NAS storage retention against 20-day threshold...")

                    def _do_retention() -> dict[str, Any]:
                        return nas_retention_manager.scan_dates()

                    retention_result = self._run_stage_with_retry("retention", _do_retention, active_run)
                    pending_count = retention_result.get("pending_count", 0)
                    if pending_count > 0:
                        self.log(f"⚠️ RETENTION ALERT: {pending_count} dates exceed 20 days and require user review in UI.")
                    else:
                        self.log("✓ Retention check passed: All active dates are within the 20-day policy window.")
                    mark_stage_done("retention")

                # Step 5: Verify & finalize completion only when all required stages succeeded
                failed_chain = [t for t, v in chain_status.items() if v != "OK"]
                if failed_chain:
                    def _set_chain_err(cfg: dict[str, Any]) -> None:
                        now_iso = now_ist().isoformat(timespec="seconds")
                        cfg["last_run_at"] = now_iso
                        cfg["last_status"] = f"ERROR: required stages failed for night {date_to_run}: {', '.join(failed_chain)}"
                        ar = cfg.get("active_run")
                        if isinstance(ar, dict):
                            ar["status"] = "error"
                            ar["failed_at"] = now_iso

                    self._update_config(_set_chain_err)
                    self.current_stage = "ERROR"
                    self.log(f"Daily pipeline cycle for {date_to_run} FINISHED WITH ERRORS (failed stages: {', '.join(failed_chain)}).")
                    return

                problems: list[str] = []
                if not skip_heavy:
                    problems = self._verify_night(date_to_run, chain_status)
                    if problems:
                        self.log(f"[VERIFY] {date_to_run}: " + "; ".join(problems))
                    else:
                        self.log(f"[VERIFY] {date_to_run}: all layers are in place and the UI can show them.")

                self._mark_done(date_to_run, processed=not skip_heavy)

                def _finalize_ok(cfg: dict[str, Any]) -> None:
                    cfg["last_run_at"] = now_ist().isoformat(timespec="seconds")
                    cfg["last_date_processed"] = date_to_run
                    cfg.pop("active_run", None)
                    if problems:
                        cfg["last_status"] = f"WARNING: night {date_to_run} processed, but: " + "; ".join(problems)[:300]
                    else:
                        cfg["last_status"] = "SUCCESS"

                self._update_config(_finalize_ok)
                self.current_stage = "IDLE"
                if problems:
                    self.log(f"Daily pipeline cycle for {date_to_run} COMPLETED WITH WARNINGS (see [VERIFY] above).")
                else:
                    self.log(f"Daily pipeline cycle for {date_to_run} COMPLETED successfully.")

            except _StoppedByUser:
                self._save_active_run(None)
                self.log(f"Pipeline cycle for {date_to_run} stopped by user.")
                self.current_stage = "STOPPED"
            except Exception as exc:
                LOGGER.exception("Auto pipeline error: %s", exc)
                self.log(f"ERROR during auto-pipeline execution: {exc}")

                def _set_exc(cfg: dict[str, Any]) -> None:
                    now_iso = now_ist().isoformat(timespec="seconds")
                    cfg["last_run_at"] = now_iso
                    cfg["last_status"] = f"ERROR: {exc}"
                    ar = cfg.get("active_run")
                    if isinstance(ar, dict):
                        ar["status"] = "error"
                        ar["failed_at"] = now_iso

                self._update_config(_set_exc)
                self.current_stage = "ERROR"
            finally:
                with self._lock:
                    self.current_process = None
                    self._attached_pid = None
                    self.running = False

        t = threading.Thread(target=_worker, daemon=True, name="AutoPipelineWorker")
        with self._lock:
            self._worker_thread = t
        t.start()

        return {
            "status": "started",
            "target_date": date_to_run,
            "message": "Automated daily download and processing cycle started in background.",
        }

    def start_scheduler(self) -> None:
        """Start the daily scheduler thread once. Disabled when JPSS_NO_SCHEDULER=1."""
        if os.environ.get("JPSS_NO_SCHEDULER") == "1":
            LOGGER.info("Auto-pipeline scheduler disabled by JPSS_NO_SCHEDULER=1")
            return
        with self._lock:
            if self._scheduler_started:
                return
            self._scheduler_started = True
        self._start_scheduler()

    def _start_scheduler(self) -> None:
        def _schedule_loop():
            # Startup recovery: resume any interrupted run immediately without waiting for RETRY_HOURS
            try:
                cfg0 = self._load_config()
                ar0 = cfg0.get("active_run")
                if (
                    isinstance(ar0, dict)
                    and ar0.get("status") == "running"
                    and ar0.get("date")
                    and ar0.get("date") not in (cfg0.get("manual_stops") or {})
                    and not self.running
                ):
                    self.log(f"[RECOVERY] Startup detected interrupted run for {ar0['date']} at stage '{ar0.get('current_stage')}'; resuming.")
                    self.run_daily_cycle(ar0["date"], resume=True, manual=False)
            except Exception as e:
                self.log(f"Startup recovery failed: {e}")

            last_checked_day = None
            try:
                v = self._load_config().get("last_trigger_day")
                last_checked_day = date.fromisoformat(v) if v else None
            except Exception:
                pass
            while True:
                time.sleep(30)
                cfg = self._load_config()
                if not cfg.get("enabled", True):
                    continue

                now = now_ist()
                sched_hour = int(cfg.get("schedule_hour_ist", 6))
                current_day = now.date()

                # Daily trigger bookkeeping (the night to run is chosen below, so missed nights are caught up too)
                if now.hour >= sched_hour and last_checked_day != current_day:
                    last_checked_day = current_day
                    self._update_config(lambda c: c.__setitem__("last_trigger_day", current_day.isoformat()))
                    self.log("Scheduled auto-ingest trigger activated.")

                # Catch-up / error retry: resume failed run after RETRY_HOURS, or pick oldest due night
                if not self.running:
                    try:
                        ar = cfg.get("active_run")
                        if (
                            isinstance(ar, dict)
                            and ar.get("status") == "error"
                            and ar.get("date")
                            and ar.get("date") not in (cfg.get("manual_stops") or {})
                        ):
                            failed_at = ar.get("failed_at")
                            due_retry = True
                            if failed_at:
                                due_retry = now - datetime.fromisoformat(failed_at) >= timedelta(hours=RETRY_HOURS)
                            if due_retry:
                                self.log(f"[RETRY] Resuming previously failed run for {ar['date']} from stage '{ar.get('current_stage')}'.")
                                self.run_daily_cycle(ar["date"], resume=True, manual=False)
                                continue
                        nxt = self._next_due_night(cfg, now)
                        if nxt:
                            self.log(f"[CATCH-UP] night {nxt[0]} needs a run: {nxt[1]}.")
                            self.run_daily_cycle(nxt[0], manual=False)
                    except Exception as e:
                        self.log(f"Scheduler catch-up failed: {e}")

        t = threading.Thread(target=_schedule_loop, daemon=True, name="AutoPipelineScheduler")
        t.start()


# Global singleton instance
auto_pipeline_manager = AutoPipelineManager()
