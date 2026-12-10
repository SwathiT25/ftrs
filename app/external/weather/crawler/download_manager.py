import datetime as dt
import json
import threading
from pathlib import Path


class DownloadManager:
    """Thread-safe tracker for GFS cycle download progress and health."""

    def __init__(self, state_file: Path | str = "data/logs/download_state.json"):
        self.state_file = Path(state_file)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._state = self._load_initial()

    def _load_initial(self) -> dict:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text())
            except Exception:
                pass
        return {
            "cycle": None,
            "status": "idle",
            "started_at": None,
            "finished_at": None,
            "total_hours": 0,
            "hours": {},
            "bytes_downloaded": 0,
            "retries": 0,
            "errors": [],
        }

    def _save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=2))
        tmp.replace(self.state_file)

    def start_cycle(self, cycle: str, hours: list[int]):
        with self._lock:
            self._state = {
                "cycle": cycle,
                "status": "downloading",
                "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "finished_at": None,
                "total_hours": len(hours),
                "hours": {f"f{h:03d}": "pending" for h in hours},
                "bytes_downloaded": 0,
                "retries": 0,
                "errors": [],
            }
            self._save()

    def mark_hour(self, fhour: int, status: str, num_bytes: int = 0, error: str | None = None):
        key = f"f{fhour:03d}"
        with self._lock:
            self._state.setdefault("hours", {})[key] = status
            if num_bytes > 0:
                self._state["bytes_downloaded"] = self._state.get("bytes_downloaded", 0) + num_bytes
            if error:
                errs = self._state.setdefault("errors", [])
                errs.append({"hour": key, "error": error, "at": dt.datetime.now(dt.timezone.utc).isoformat()})
                self._state["errors"] = errs[-25:]
            self._save()

    def record_retry(self):
        with self._lock:
            self._state["retries"] = self._state.get("retries", 0) + 1
            self._save()

    def finish_cycle(self, status: str = "completed"):
        with self._lock:
            self._state["status"] = status
            self._state["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            self._save()

    def snapshot(self) -> dict:
        with self._lock:
            hours = self._state.get("hours", {})
            completed = sum(1 for v in hours.values() if v == "completed")
            failed = sum(1 for v in hours.values() if v == "failed")
            in_progress = sum(1 for v in hours.values() if v == "downloading")
            total = self._state.get("total_hours", len(hours)) or 0
            pct = round((completed / total) * 100.0, 1) if total > 0 else 0.0
            return {
                **self._state,
                "completed": completed,
                "failed": failed,
                "in_progress": in_progress,
                "percent": pct,
            }


download_manager = DownloadManager()
