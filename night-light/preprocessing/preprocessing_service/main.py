"""Preprocessing service: the processing part of the original daily cycle, as its own long-running process.

Same approach as the crawler: `PreprocessingManager` inherits `AutoPipelineManager` (unchanged original) and replaces `run_daily_cycle` by `cycle.PreprocessingCycle`
(the original stages from "process" to the final verify / status, see scripts/generate_cycles.py): process_new_data, nas_mirror, night_store (convention folder), RGB, the ten
change-detection steps, retention, verify, and the same SUCCESS / WARNING / ERROR texts.
Left to the backend, because they need the API module and the database: the map cache pre-build ("maps") and the database registration (`index_outputs`).
What replaces the original scheduler's "next due night": the ready markers of the crawler. A night is processed once per crawler `cycle` (a download cycle that reached "download done").
Startup recovery and the retry of a failed run after RETRY_HOURS are the original's (same code path, same rules). Persistent state = the original's own file format:
`_handoff/state/preprocessing/auto_pipeline_config.json` (+ auto_pipeline.log, pipeline_runs/). When a cycle finishes it writes `_handoff/processed/<night>.json` for the backend.

Needs: write access to the NAS (data/, outputs/, raw/), no internet.
Run:  python -m preprocessing_service.main      (PYTHONPATH = <project>/service : shared : <project>; the Dockerfile sets it)
"""
from __future__ import annotations

import os
import signal
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT") or Path(__file__).resolve().parents[1])
if str(PROJECT_ROOT / "service") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "service"))

from jpss_live import auto_pipeline as ap  # noqa: E402  (the original, unchanged)
from jpss_live.auto_pipeline import AutoPipelineManager  # noqa: E402
from nightlight_shared import handoff as h  # noqa: E402

from preprocessing_service.cycle import PreprocessingCycle  # noqa: E402

SERVICE = "preprocessing"
ENABLED_DEFAULT = os.environ.get("PREPROC_ENABLED", "1").strip() not in ("0", "false", "no", "")     # only used when the config file is created
POLL_S = float(os.environ.get("PREPROC_POLL_S", "30"))                                               # the original scheduler polls every 30 s
STATE_PERIOD_S = 5.0


class PreprocessingManager(PreprocessingCycle, AutoPipelineManager):
    def __init__(self) -> None:
        self._forced: list[str] = []
        self._shutdown = threading.Event()
        super().__init__()

    def _ensure_config(self) -> None:
        base = h.handoff_dir() / "state" / SERVICE
        self.config_path, self.log_path = base / "auto_pipeline_config.json", base / "auto_pipeline.log"
        created = not self.config_path.is_file()
        super()._ensure_config()
        if created:
            self._update_config(lambda c: c.update(enabled=ENABLED_DEFAULT))

    # ---- the crawler's hand-off ---------------------------------------------------------------------------------------------------------------------------------------------
    def _ready_marker(self, night: str) -> dict[str, Any]:
        m = dict(h.read_ready(night) or {})
        if night in self._forced:                                     # an explicit "re-process this night" request: run the heavy steps, whatever the download cycle decided
            self._forced.remove(night)
            m.update(skip_heavy=False, had_tifs=bool(ap._nightly_tifs(night)), why_proc="manual re-process request")
        return m

    def next_cycle(self, cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Oldest night whose latest download cycle has not been processed yet (the original takes the oldest due night first)."""
        ar = cfg.get("active_run") or {}
        failed_night = ar.get("date") if ar.get("status") == "error" else None          # waits for the RETRY_HOURS rule below, like the original
        stops = cfg.get("manual_stops") or {}
        for r in h.list_ready():
            night = r["night"]
            if night == failed_night:
                continue
            if night in stops:
                if r.get("published_at_ist", "") > stops[night]:                         # a new download cycle after the stop = the user pressed "Run now" again
                    self._update_config(lambda c, n=night: (c.get("manual_stops") or {}).pop(n, None))
                else:
                    continue
            p = h.read_processed(night)
            if p is None or p.get("consumed_cycle") != r["cycle"]:
                return r
        return None

    def _finish(self, night: str, cycle: str) -> None:
        """After a cycle ended without error (active_run cleared): tell the backend. The text is the original's own last_status."""
        cfg = self._load_config()
        if cfg.get("active_run") or self.current_stage != "IDLE":
            return                                                                      # failed or stopped by the user: nothing is consumed (a failed run is retried by the loop)
        last = str(cfg.get("last_status") or "")
        status = "ok" if last.startswith("SUCCESS") else "partial" if last.startswith("WARNING") else "error"
        ready = h.read_ready(night) or {}
        h.write_processed(night, status, cycle, last, ready.get("counts") or {}, processed=not ready.get("skip_heavy", True) and status != "error")
        self.log(f"[HANDOFF] night {night}: processed marker written ({status}).")

    def _run_and_finish(self, night: str, cycle: str, **kw: Any) -> None:
        self.run_daily_cycle(night, manual=False, **kw)
        w = self._worker_thread
        if w is not None:
            w.join()
        self._finish(night, cycle)

    # ---- the scheduler: the original's recovery / retry rules, with the ready markers as the "due night" ----------------------------------------------------------------------
    def _start_scheduler(self) -> None:
        def _loop() -> None:
            try:                                           # startup recovery (original lines 1298-1312)
                cfg0 = self._load_config()
                ar0 = cfg0.get("active_run")
                if isinstance(ar0, dict) and ar0.get("status") == "running" and ar0.get("date") and ar0.get("date") not in (cfg0.get("manual_stops") or {}) and not self.running:
                    self.log(f"[RECOVERY] Startup detected interrupted run for {ar0['date']} at stage '{ar0.get('current_stage')}'; resuming.")
                    self._run_and_finish(ar0["date"], str(ar0.get("cycle") or ""), resume=True)
            except Exception as e:  # noqa: BLE001
                self.log(f"Startup recovery failed: {e}")
            while not self._shutdown.is_set():
                time.sleep(POLL_S)
                cfg = self._load_config()
                if not cfg.get("enabled", True) or self.running:
                    continue
                now = ap.now_ist()
                try:
                    ar = cfg.get("active_run")
                    if isinstance(ar, dict) and ar.get("status") == "error" and ar.get("date") and ar.get("date") not in (cfg.get("manual_stops") or {}):
                        failed_at = ar.get("failed_at")
                        if not failed_at or now - datetime.fromisoformat(failed_at) >= timedelta(hours=ap.RETRY_HOURS):          # original lines 1346-1353
                            self.log(f"[RETRY] Resuming previously failed run for {ar['date']} from stage '{ar.get('current_stage')}'.")
                            self._run_and_finish(ar["date"], str(ar.get("cycle") or ""), resume=True)
                            continue
                    if self._forced:
                        night = self._forced[0]
                        self.log(f"[MANUAL] night {night}: re-process requested.")
                        self._run_and_finish(night, str((h.read_ready(night) or {}).get("cycle") or ""))
                        continue
                    nxt = self.next_cycle(cfg)
                    if nxt:
                        self.log(f"[CATCH-UP] night {nxt['night']} needs a run: {'processing needed - ' + nxt.get('why_proc', '') if not nxt.get('skip_heavy') else 'nothing new to process'}.")
                        self._run_and_finish(nxt["night"], nxt["cycle"])
                except Exception as e:  # noqa: BLE001
                    self.log(f"Scheduler catch-up failed: {e}")

        threading.Thread(target=_loop, daemon=True, name="PreprocessingScheduler").start()

    # ---- service plumbing ---------------------------------------------------------------------------------------------------------------------------------------------------
    def push_state(self) -> None:
        cfg = self._load_config()
        h.write_state(SERVICE, enabled=bool(cfg.get("enabled", True)), running=self.running, current_stage=self.current_stage, recent_logs=self.logs[-200:])

    def handle_requests(self) -> None:
        for req in h.take_requests(SERVICE):
            p, act = req.get("params") or {}, req["action"]
            try:
                if act == "toggle":
                    self.toggle(bool(p.get("enabled")))
                elif act == "stop":
                    self.stop(p.get("night"))
                elif act == "run" and p.get("night") and h.read_ready(p["night"]):     # only an explicit request to THIS service (target=preprocessing) re-processes a night
                    self._forced.append(p["night"])
            except Exception as exc:  # noqa: BLE001
                self.log(f"Request '{act}' not executed: {type(exc).__name__}: {exc}")


def main() -> int:
    mgr = PreprocessingManager()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: mgr._shutdown.set())
    mgr.log(f"Preprocessing started (project {PROJECT_ROOT}, data {h.data_dir()}, handoff {h.handoff_dir()}).")
    mgr.start_scheduler()
    while not mgr._shutdown.is_set():
        try:
            mgr.handle_requests()
            mgr.push_state()
        except Exception as exc:  # noqa: BLE001
            mgr.log(f"service loop error: {type(exc).__name__}: {exc}")
        mgr._shutdown.wait(STATE_PERIOD_S)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
