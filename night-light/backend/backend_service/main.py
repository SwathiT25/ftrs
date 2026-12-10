"""Backend entry point: the unchanged FastAPI application (`jpss_live.api:app`) plus the wiring to the crawler and preprocessing services.

    uvicorn backend_service.main:app --host 0.0.0.0 --port 8099

The backend has NO internet. It therefore never downloads or processes; the application's own daily scheduler is switched off (JPSS_NO_SCHEDULER=1, forced below) and this module does
the three things the scheduler used to do for the UI, by reading / writing the hand-off folder (`<DATA_DIR>/_handoff`, see shared/nightlight_shared/handoff.py):

  1. UI buttons.  `/api/v1/auto-pipeline/run-now`, `/toggle`, `/stop` keep working: they post a request file that the crawler / preprocessing service picks up.
  2. UI status.   `/api/v1/auto-pipeline/status` returns the same fields as before, taken from the two services' state files (running, stage, last result, schedule, log tail),
                  plus a `services` block with their heartbeats.
  3. New nights.  A bridge thread
        - merges the two services' config files (the original manager's own format, written by the crawler and by preprocessing) into data/auto_pipeline_config.json: the file the
          Data Hub / pipeline-health page / cloud-status endpoints already read (`night_state`, `download_history`, last_status, ...), and mirrors their logs into data/auto_pipeline.log;
        - when preprocessing finished a cycle of a night (`_handoff/processed`): registers it in the night-light database (`fotress_store.index.index_outputs`, the original's "night_store"
          step), pre-builds the API map cache (`tools/precompute_map_cache.py`, the original's "maps" step) and runs the original's last check (does the API list the night).
No file of the application is changed: only methods of the `auto_pipeline_manager` object are wrapped here, at start-up.
"""
from __future__ import annotations

import os

os.environ["JPSS_NO_SCHEDULER"] = "1"          # must be set before the application starts: the backend never runs the NASA download / processing cycle itself

import json
import logging
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT") or Path(__file__).resolve().parents[1])
if str(_ROOT / "service") not in sys.path:                       # the images set PYTHONPATH already; this makes a plain `uvicorn backend_service.main:app` work too
    sys.path.insert(0, str(_ROOT / "service"))

from jpss_live.api import app                                    # the application, unchanged
from jpss_live.auto_pipeline import auto_pipeline_manager        # its UI-facing manager object, unchanged
from nightlight_shared import handoff as h
from nightlight_shared.runner import LOW_ENV, run_cmd

LOGGER = logging.getLogger("backend_service")
PROJECT_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT") or Path(__file__).resolve().parents[1])
BRIDGE_POLL_S = float(os.environ.get("BACKEND_BRIDGE_POLL_S", "30"))
STALE_S = float(os.environ.get("BACKEND_SERVICE_STALE_S", "120"))      # a service whose heartbeat is older than this is shown as not responding
PRECOMPUTE_MAPS = os.environ.get("BACKEND_PRECOMPUTE_MAPS", "1").strip() not in ("0", "false", "no")
BRIDGE_STATE = PROJECT_ROOT / "data" / "handoff_bridge.json"           # which processed markers were already registered / pre-built (in data/, with the rest of the app state)

_orig_status = auto_pipeline_manager.get_status
_orig_toggle = auto_pipeline_manager.toggle
_orig_stop = auto_pipeline_manager.stop


# ---- 2. status -------------------------------------------------------------------------------------------------------------------------------------------------------------------
def _alive(st: dict[str, Any]) -> bool:
    age = h.heartbeat_age_s(st)
    return age is not None and age < STALE_S


def merged_status() -> dict[str, Any]:
    """The original status (computed from the merged config file and the mirrored log, see the bridge below) + what only the live services know: running, stage, heartbeats."""
    s = _orig_status()
    cr, pp = h.read_state("crawler"), h.read_state("preprocessing")
    s["running"] = bool((cr.get("running") and _alive(cr)) or (pp.get("running") and _alive(pp)))
    busy = pp if (pp.get("running") and _alive(pp)) else cr if (cr.get("running") and _alive(cr)) else None
    s["current_stage"] = busy.get("current_stage") if busy else "IDLE"
    notes: list[str] = []
    for name, st in (("crawler", cr), ("preprocessing", pp)):
        if not st:
            notes.append(f"[{h.now_ist().strftime('%Y-%m-%d %H:%M:%S IST')}] [{name}] no state file yet: the {name} service has not started")
        elif not _alive(st):
            notes.append(f"[{h.now_ist().strftime('%Y-%m-%d %H:%M:%S IST')}] [{name}] not responding (last heartbeat {st.get('heartbeat_at_ist')})")
    if notes:
        s["recent_logs"] = (list(s.get("recent_logs") or []) + notes)[-50:]
    s["services"] = {name: {"alive": _alive(st), "heartbeat_age_s": h.heartbeat_age_s(st), "enabled": st.get("enabled"), "running": st.get("running"),
                            "current_stage": st.get("current_stage")}
                     for name, st in (("crawler", cr), ("preprocessing", pp))}
    return s


# ---- 1. buttons -------------------------------------------------------------------------------------------------------------------------------------------------------------------
def run_daily_cycle(target_date: str | None = None, *, resume: bool = False, manual: bool = True) -> dict[str, Any]:
    night = target_date if h.is_night(target_date) else None
    h.post_request("run", "crawler", **({"night": night} if night else {}))       # preprocessing follows by itself when the crawler publishes the night
    auto_pipeline_manager.log(f"Run now requested for night {night or 'yesterday'}: sent to the crawler service.")
    return {**merged_status(), "queued": True, "message": "Request sent to the crawler service; processing follows automatically."}


def toggle(enable: bool) -> dict[str, Any]:
    h.post_request("toggle", "all", enabled=bool(enable))
    return _orig_toggle(enable)                      # also records it in auto_pipeline_config.json, as before


def stop(target_date: str | None = None) -> dict[str, Any]:
    h.post_request("stop", "all", **({"night": target_date} if h.is_night(target_date) else {}))
    return _orig_stop(target_date)


# ---- 3. bridge: the services' state -> auto_pipeline_config.json, auto_pipeline.log, database, map cache -----------------------------------------------------------------------------------
# The original kept everything in ONE file (data/auto_pipeline_config.json) written by one manager. Now two managers (crawler, preprocessing) each keep their own file in the same format;
# the backend merges them back into the one file the Data Hub, the pipeline-health page and the cloud-status endpoints read.
def _svc_cfg(name: str) -> dict[str, Any]:
    return h.read_json(h.handoff_dir() / "state" / name / "auto_pipeline_config.json") or {}


CRAWLER_KEYS = ("enabled", "schedule_hour_ist", "last_trigger_day", "last_download_at_ist", "last_download_date", "download_history", "pending_target_date", "retry_at_ist")
PREPROC_KEYS = ("last_date_processed", "last_rgb_status", "last_rgb_at_ist", "last_change_status", "last_change_at_ist")


def merge_service_configs(base: dict[str, Any], cr: dict[str, Any], pp: dict[str, Any]) -> dict[str, Any]:
    """What the single original manager would have in its config file, from the two services' files. The rules: each key comes from the service that owns it in the original cycle
    (download bookkeeping: crawler; processing results: preprocessing); `night_state` is the union per night; the newest last_run_at / last_status wins; manual stops are united."""
    out = dict(base)
    for k in CRAWLER_KEYS:
        if k in cr:
            out[k] = cr[k]
        elif k in ("pending_target_date", "retry_at_ist"):
            out.pop(k, None)                                        # the original pops these when the night is downloaded
    for k in PREPROC_KEYS:
        if k in pp:
            out[k] = pp[k]
    ns: dict[str, Any] = {}
    for night in sorted(set(cr.get("night_state") or {}) | set(pp.get("night_state") or {}))[-30:]:
        d = dict((cr.get("night_state") or {}).get(night, {}))
        d.update((pp.get("night_state") or {}).get(night, {}))      # the processing side wins for n_* / processed_*; attempts / last_attempt only exist on the crawler side
        ns[night] = d
    out["night_state"] = ns
    last = max((c for c in (cr, pp) if c.get("last_run_at")), key=lambda c: c["last_run_at"], default=None)
    if last:
        out["last_run_at"], out["last_status"] = last["last_run_at"], last.get("last_status", out.get("last_status"))
    ar = pp.get("active_run") or cr.get("active_run")
    if ar:
        out["active_run"] = ar
    else:
        out.pop("active_run", None)
    stops = {**(cr.get("manual_stops") or {}), **(pp.get("manual_stops") or {})}
    if stops:
        out["manual_stops"] = dict(sorted(stops.items())[-30:])
    else:
        out.pop("manual_stops", None)
    return out


def _sync_config() -> None:
    cr, pp = _svc_cfg("crawler"), _svc_cfg("preprocessing")
    if not cr and not pp:
        return
    before = json.dumps(auto_pipeline_manager._load_config(), sort_keys=True, default=str)
    merged = merge_service_configs(json.loads(before), cr, pp)
    if json.dumps(merged, sort_keys=True, default=str) != before:             # write only on a change: this runs every poll
        auto_pipeline_manager._update_config(lambda cfg: (cfg.clear(), cfg.update(merged)))


def _load_bridge() -> dict[str, Any]:
    try:
        return json.loads(BRIDGE_STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"done": {}, "log_offsets": {}}


def _sync_logs() -> None:
    """pipeline_health.py and /auto-pipeline/logs read the manager's log (data/auto_pipeline.log, manager.logs): append the services' new lines, unchanged, in the original format."""
    bs = _load_bridge()
    offs: dict[str, int] = bs.setdefault("log_offsets", {})
    fresh: list[str] = []
    for name in ("crawler", "preprocessing"):
        f = h.handoff_dir() / "state" / name / "auto_pipeline.log"
        try:
            size = f.stat().st_size
        except OSError:
            continue
        start = offs.get(name)
        if start is None or start > size:
            offs[name] = size                                              # first sight: history is not imported
            continue
        if size > start:
            with f.open("rb") as fp:
                fp.seek(start)
                fresh += fp.read(size - start).decode("utf-8", "replace").splitlines()
            offs[name] = size
    if fresh:
        with auto_pipeline_manager._lock:
            auto_pipeline_manager.logs.extend(fresh)
            del auto_pipeline_manager.logs[:-auto_pipeline_manager.max_logs]
        try:
            auto_pipeline_manager.log_path.parent.mkdir(parents=True, exist_ok=True)
            with auto_pipeline_manager.log_path.open("a", encoding="utf-8") as fp:
                fp.write("\n".join(fresh) + "\n")
        except OSError:
            pass
    bs["log_offsets"] = offs
    BRIDGE_STATE.parent.mkdir(parents=True, exist_ok=True)
    h.atomic_write_json(BRIDGE_STATE, bs)


def _stamp(p: dict[str, Any]) -> str:
    """Identifies one finished cycle of a night."""
    return f"{p.get('finished_at_ist')}#{p.get('consumed_cycle')}"


def _api_lists(night: str) -> Optional[bool]:
    """The original's last check (`_verify_night`): does the running API offer the night to the UI? None = not reachable."""
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{os.environ.get('UI_PORT', '8099')}/api/v1/intensity/dates", timeout=30) as r:
            return night in {d.get("date") for d in json.loads(r.read().decode("utf-8")).get("available_dates", [])}
    except Exception:  # noqa: BLE001
        return None


def _register_new_nights() -> None:
    """The two steps of the original cycle that need the API module / the database, run after the preprocessing service finished a cycle of a night:
    "night_store" (database registration: fotress_store.index.index_outputs; the convention-folder copy was done by preprocessing) and "maps" (tools/precompute_map_cache.py, only when
    the heavy steps ran)."""
    bs = _load_bridge()
    done: dict[str, str] = bs.setdefault("done", {})
    fresh = [p for p in reversed(h.list_processed()) if p.get("status") in ("ok", "partial") and done.get(p["night"]) != _stamp(p)]
    if not fresh:
        return
    outputs = PROJECT_ROOT / "outputs"
    try:
        from jpss_live import fotress_store
        if fotress_store.enabled():
            from jpss_live.fotress_store import index as findex
            res = findex.index_outputs(outputs)
            auto_pipeline_manager.log(f"[NIGHT-STORE] database: {len(res['registered'])} night(s) registered {res['registered'][-4:]}, {res['skipped']} unchanged"
                                      + (f"; errors: {res['errors'][:3]}" if res["errors"] else ""))
    except Exception as exc:  # noqa: BLE001 - the UI keeps working; the next poll tries again
        auto_pipeline_manager.log(f"[NIGHT-STORE] skipped: {type(exc).__name__}: {str(exc)[:160]}")
        return
    for p in fresh:
        night = p["night"]
        if PRECOMPUTE_MAPS and p.get("processed"):
            env = dict(os.environ, PYTHONUNBUFFERED="1", DATA_DIR=str(h.data_dir()), **LOW_ENV)
            cmd = [sys.executable, str(PROJECT_ROOT / "tools" / "precompute_map_cache.py")]
            auto_pipeline_manager.log(f"Invoking map cache pre-build: {' '.join(cmd)}")
            rc = run_cmd(cmd, PROJECT_ROOT, env, h.handoff_dir() / "state" / "logs" / "backend" / f"{night}_maps.log", low=True, mem="6G")
            auto_pipeline_manager.log(f"Map cache pre-build finished (exit {rc})" if rc == 0 else f"Map cache pre-build error (pipeline continues): exit {rc}")
        if p.get("processed"):
            listed = _api_lists(night)
            if listed is not None:
                auto_pipeline_manager.log(f"[VERIFY] {night}: " + ("the UI can show the night." if listed else "the API does not list the night yet (cache refreshes within minutes)"))
        done[night] = _stamp(p)
    BRIDGE_STATE.parent.mkdir(parents=True, exist_ok=True)
    h.atomic_write_json(BRIDGE_STATE, bs)
    h.write_state("backend", last_registered_at_ist=h.iso_now(), last_registered_nights=[p["night"] for p in fresh][-10:])


_bridge_stop = threading.Event()


def _bridge_loop() -> None:
    while not _bridge_stop.is_set():
        for step in (_sync_config, _sync_logs, _register_new_nights):
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - never let the bridge die
                LOGGER.warning("bridge %s: %s: %s", step.__name__, type(exc).__name__, str(exc)[:200])
        try:
            h.write_state("backend", role="api")
        except OSError:
            pass
        _bridge_stop.wait(BRIDGE_POLL_S)


def _start_bridge() -> None:
    auto_pipeline_manager.get_status = merged_status          # instance attributes: the application's routes call `auto_pipeline_manager.<method>(...)` at request time
    auto_pipeline_manager.run_daily_cycle = run_daily_cycle
    auto_pipeline_manager.toggle = toggle
    auto_pipeline_manager.stop = stop
    threading.Thread(target=_bridge_loop, name="handoff-bridge", daemon=True).start()
    LOGGER.info("hand-off bridge started (handoff %s, poll %ss)", h.handoff_dir(), BRIDGE_POLL_S)


def _stop_bridge() -> None:
    _bridge_stop.set()


app.on_event("startup")(_start_bridge)           # same mechanism the application itself uses for its start-up hook
app.on_event("shutdown")(_stop_bridge)
