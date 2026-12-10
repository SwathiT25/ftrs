"""Crawler service: the download part of the original daily cycle, as its own long-running process.

It runs the ORIGINAL scheduler and cycle code (jpss_live/auto_pipeline.py, unchanged) through `CrawlerManager`, which inherits everything from `AutoPipelineManager`
(the 30 s scheduler loop, the 06:00 IST daily hour, the 7-night look-back, hourly retries, manual stops, startup recovery, stage retries, the exact log / status texts)
and replaces only `run_daily_cycle` by `cycle.CrawlerCycle` (the original text up to "download done", see scripts/generate_cycles.py).
What it adds: the hand-off. When a cycle reaches the point where the original starts processing, it writes `_handoff/ready/<night>.json`; the preprocessing service continues from there.
It also serves the UI's requests (`_handoff/control/`: run / stop / toggle) and keeps `_handoff/state/crawler.json` (heartbeat + log tail) for the UI.
Its persistent state is the original's own file format: `_handoff/state/crawler/auto_pipeline_config.json` (+ auto_pipeline.log, pipeline_runs/).

Needs: internet, write access to the NAS raw folder, read access to the processed rasters (`outputs/nightly`: the original decides "does this night need processing" from them), the NASA credentials.
Run:  python -m crawler_service.main      (PYTHONPATH = <project>/service : shared : <project>; the Dockerfile sets it)
"""
from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path

PROJECT_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT") or Path(__file__).resolve().parents[1])
if str(PROJECT_ROOT / "service") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "service"))

from jpss_live.auto_pipeline import AutoPipelineManager, night_health  # noqa: E402  (the original, unchanged)
from nightlight_shared import handoff as h  # noqa: E402

from crawler_service.cycle import CrawlerCycle  # noqa: E402

SERVICE = "crawler"
ENABLED_DEFAULT = os.environ.get("CRAWLER_ENABLED", "1").strip() not in ("0", "false", "no", "")     # only used when the config file is created; afterwards the UI toggle decides
STATE_PERIOD_S = 5.0


class CrawlerManager(CrawlerCycle, AutoPipelineManager):
    def _ensure_config(self) -> None:
        """Called by AutoPipelineManager.__init__ once config_path / log_path are set: move them next to the other hand-off state and create the file like the original does."""
        base = h.handoff_dir() / "state" / SERVICE
        self.config_path, self.log_path = base / "auto_pipeline_config.json", base / "auto_pipeline.log"
        created = not self.config_path.is_file()
        super()._ensure_config()
        if created:
            self._update_config(lambda c: c.update(enabled=ENABLED_DEFAULT))

    def _load_config(self):
        """The original reads `processed_at` / `processed_n_cld` of a night from the same file it writes. Here the preprocessing service writes them, so they are overlaid from its file."""
        cfg = super()._load_config()
        other = h.read_json(h.handoff_dir() / "state" / "preprocessing" / "auto_pipeline_config.json") or {}
        ns = cfg.setdefault("night_state", {})
        for night, st in (other.get("night_state") or {}).items():
            for k in ("processed_at", "processed_n_cld"):
                if k in st:
                    ns.setdefault(night, {})[k] = st[k]
        return cfg

    def _publish_ready(self, night, active_run, skip_heavy, had_tifs, why_proc) -> None:
        hl = night_health(night)
        counts = {"dnb": hl["n_dnb"], "geo": hl["n_geo"], "cloud": hl["n_cld"], "img": hl["n_img"], "mod": hl["n_mod"]}
        rec = h.write_ready(night, counts, hl["complete"], skip_heavy=skip_heavy, had_tifs=had_tifs, why_proc=why_proc)
        self.log(f"[HANDOFF] night {night}: ready for preprocessing (cycle {rec['cycle']}, needs processing: {not skip_heavy} - {why_proc}).")

    # ---- service plumbing ----------------------------------------------------------------------------------------------------------------------------------------------------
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
                elif act == "run":
                    self.run_daily_cycle(p.get("night"), manual=True)
            except Exception as exc:  # noqa: BLE001 - e.g. "already running": reported, never fatal
                self.log(f"Request '{act}' not executed: {type(exc).__name__}: {exc}")


def main() -> int:
    mgr = CrawlerManager()
    done = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: done.set())
    mgr.log(f"Crawler started (project {PROJECT_ROOT}, data {h.data_dir()}, handoff {h.handoff_dir()}).")
    mgr.start_scheduler()                              # the original scheduler thread (disabled by JPSS_NO_SCHEDULER=1, like the original)
    while not done.is_set():
        try:
            mgr.handle_requests()
            mgr.push_state()
        except Exception as exc:  # noqa: BLE001
            mgr.log(f"service loop error: {type(exc).__name__}: {exc}")
        done.wait(STATE_PERIOD_S)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
