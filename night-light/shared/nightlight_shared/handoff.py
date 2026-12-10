"""The hand-off contract between crawler, preprocessing and backend. Standard library only.

The services never call each other. They meet in ONE folder on the NAS (`<DATA_DIR>/_handoff`, or $HANDOFF_DIR) and exchange small JSON files:

  ready/<night>.json       crawler        -> preprocessing   "a download cycle of this night finished"  (counts, and the processing hints the original cycle computes: skip_heavy, had_tifs, why_proc; `cycle` id)
  processed/<night>.json   preprocessing  -> backend         "the rest of the cycle for that `cycle` finished"  (status, the original's last_status text, whether layers were built)
  control/<ts>-<action>.json  backend/UI  -> crawler / preprocessing   "run this night now", "stop", "enable / disable the daily job"
  state/<service>.json     each service   -> backend/UI      heartbeat + what it is doing + log tail (shown in the UI's Data Hub)

Every write is atomic (temp file + rename) so a reader never sees half a file. Nothing here touches the data / outputs / database paths of the application: those stay exactly where
they were (`DATA_DIR`, `<project>/data`, `<project>/outputs`).
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA = 1
IST = timezone(timedelta(hours=5, minutes=30))
NIGHT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SATS = ("NOAA20", "NOAA21")
KINDS = ("dnb", "geo", "cloud", "fire", "img", "mod")      # folder names under <DATA_DIR>/raw/
DEFAULT_DATA_DIR = "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"   # the same default the application already uses
ACTIONS = ("run", "stop", "toggle")
SERVICES = ("crawler", "preprocessing", "backend")


def now_ist() -> datetime:
    return datetime.now(IST)


def iso_now() -> str:
    return now_ist().isoformat(timespec="seconds")


def is_night(value: Any) -> bool:
    return isinstance(value, str) and bool(NIGHT_RE.fullmatch(value))


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or DEFAULT_DATA_DIR)


def handoff_dir() -> Path:
    return Path(os.environ.get("HANDOFF_DIR") or (data_dir() / "_handoff"))


def _sub(name: str) -> Path:
    p = handoff_dir() / name
    p.mkdir(parents=True, exist_ok=True)
    return p


def atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


# ---- raw granule counts: <DATA_DIR>/raw/<kind>/<SAT>/<night>/*.nc  (the layout the downloader writes and the UI reads) -----------------------------------------------------------
def night_counts(night: str, root: Optional[Path] = None) -> dict[str, int]:
    base = (root or data_dir()) / "raw"
    out: dict[str, int] = {}
    for kind in KINDS:
        n = 0
        for sat in SATS:
            d = base / kind / sat / night
            if d.is_dir():
                n += sum(1 for f in d.glob("*.nc") if f.is_file())
        out[kind] = n
    return out


def classify(counts: dict[str, int], min_dnb: int = 60) -> dict[str, Any]:
    """The same completeness rules as the application's `night_health` (auto_pipeline.py): a night is complete when DNB, geolocation, cloud masks and the imagery files are all in."""
    dnb, geo, cld, img, mod = (counts.get(k, 0) for k in ("dnb", "geo", "cloud", "img", "mod"))
    short_dnb = dnb < min_dnb or geo < 0.95 * dnb
    dnb_behind = dnb < 0.98 * geo
    short_cld = cld < 0.9 * dnb
    short_aux = img < 0.9 * dnb or mod < 0.9 * dnb
    return {"short_dnb": short_dnb, "dnb_behind": dnb_behind, "short_cld": short_cld, "short_aux": short_aux,
            "complete": not (short_dnb or dnb_behind or short_cld or short_aux)}


# ---- ready markers (crawler -> preprocessing) -----------------------------------------------------------------------------------------------------------------------------------
# One marker per night, rewritten after every download cycle that reached "download done" in the original cycle (AutoPipelineManager): the point where it decides whether the night needs
# processing (`skip_heavy`, `had_tifs`, `why_proc`). `cycle` is unique per such download cycle: preprocessing runs the rest of the original cycle once per `cycle`.
def ready_path(night: str) -> Path:
    return _sub("ready") / f"{night}.json"


def read_ready(night: str) -> Optional[dict[str, Any]]:
    return read_json(ready_path(night))


def write_ready(night: str, counts: dict[str, int], complete: bool, *, skip_heavy: bool, had_tifs: bool, why_proc: str, cycle: Optional[str] = None) -> dict[str, Any]:
    if not is_night(night):
        raise ValueError(f"not a night: {night!r}")
    rec = {"schema": SCHEMA, "night": night, "cycle": cycle or f"{time.time_ns()}", "complete": bool(complete), "counts": {k: int(v) for k, v in counts.items()},
           "skip_heavy": bool(skip_heavy), "had_tifs": bool(had_tifs), "why_proc": str(why_proc), "data_dir": str(data_dir()), "published_at_ist": iso_now()}
    atomic_write_json(ready_path(night), rec)
    return rec


def list_ready() -> list[dict[str, Any]]:
    out = [r for r in (read_json(p) for p in sorted(_sub("ready").glob("*.json"))) if r and is_night(r.get("night"))]
    return sorted(out, key=lambda r: r["night"])          # oldest first: the original scheduler also takes the oldest due night first


# ---- processed markers (preprocessing -> backend) -------------------------------------------------------------------------------------------------------------------------------
def processed_path(night: str) -> Path:
    return _sub("processed") / f"{night}.json"


def read_processed(night: str) -> Optional[dict[str, Any]]:
    return read_json(processed_path(night))


PROCESSED_STATUSES = ("ok", "partial", "error")     # ok = SUCCESS; partial = WARNING (processed, but a check found a problem); error = the cycle failed or was stopped


def write_processed(night: str, status: str, consumed_cycle: str, last_status: str, counts: dict[str, int], processed: bool) -> dict[str, Any]:
    """`processed` = the heavy steps ran (not skip_heavy): only then has the night new layers to register and a map cache to rebuild."""
    if not is_night(night):
        raise ValueError(f"not a night: {night!r}")
    if status not in PROCESSED_STATUSES:
        raise ValueError(f"unknown status {status!r}")
    rec = {"schema": SCHEMA, "night": night, "status": status, "consumed_cycle": str(consumed_cycle), "last_status": str(last_status)[:400], "processed": bool(processed),
           "counts": {k: int(v) for k, v in counts.items()}, "finished_at_ist": iso_now()}
    atomic_write_json(processed_path(night), rec)
    return rec


def list_processed() -> list[dict[str, Any]]:
    out = [r for r in (read_json(p) for p in sorted(_sub("processed").glob("*.json"))) if r and is_night(r.get("night"))]
    return sorted(out, key=lambda r: r["night"], reverse=True)


# ---- control requests (UI / backend -> crawler / preprocessing) ------------------------------------------------------------------------------------------------------------------
def post_request(action: str, target: str = "all", **params: Any) -> Path:
    """Ask the crawler and/or preprocessing to do something. `target` = crawler | preprocessing | all. Actions: run (night=YYYY-MM-DD optional), stop (night optional), toggle (enabled=bool)."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if target not in ("crawler", "preprocessing", "all"):
        raise ValueError(f"unknown target {target!r}")
    night = params.get("night")
    if night is not None and not is_night(night):
        raise ValueError(f"not a night: {night!r}")
    name = f"{time.time_ns()}-{action}.json"
    path = _sub("control") / name
    atomic_write_json(path, {"schema": SCHEMA, "action": action, "target": target, "params": params, "posted_at_ist": iso_now()})
    return path


def take_requests(service: str) -> list[dict[str, Any]]:
    """The pending requests for `service`, oldest first. A request for target `all` is seen by each service, so it is only moved to control/done/ once BOTH have taken it."""
    if service not in ("crawler", "preprocessing"):
        raise ValueError(service)
    ctl = _sub("control")
    done = ctl / "done"
    done.mkdir(parents=True, exist_ok=True)
    out: list[dict[str, Any]] = []
    for p in sorted(ctl.glob("*.json")):
        req = read_json(p)
        if not req or req.get("action") not in ACTIONS:
            try:
                os.replace(p, done / p.name)          # unreadable or unknown: park it, never loop on it
            except OSError:
                pass
            continue
        tgt = req.get("target", "all")
        if tgt not in (service, "all"):
            continue
        taken = set(req.get("taken_by") or [])
        if service in taken:
            continue
        taken.add(service)
        req["taken_by"] = sorted(taken)
        need = {"crawler", "preprocessing"} if tgt == "all" else {tgt}
        if need <= taken:
            try:
                atomic_write_json(done / p.name, req)
                p.unlink()
            except OSError:
                pass
        else:
            atomic_write_json(p, req)
        out.append(req)
    return out


# ---- service state (each service -> UI) ---------------------------------------------------------------------------------------------------------------------------------------
def state_path(service: str) -> Path:
    return _sub("state") / f"{service}.json"


def write_state(service: str, **fields: Any) -> dict[str, Any]:
    cur = read_json(state_path(service)) or {}
    cur.update(fields)
    cur.update({"schema": SCHEMA, "service": service, "pid": os.getpid(), "heartbeat_at_ist": iso_now()})
    atomic_write_json(state_path(service), cur)
    return cur


def read_state(service: str) -> dict[str, Any]:
    return read_json(state_path(service)) or {}


def heartbeat_age_s(state: dict[str, Any]) -> Optional[float]:
    try:
        return (now_ist() - datetime.fromisoformat(state["heartbeat_at_ist"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        return None


class LogTail:
    """Last N log lines, kept in the service state so the UI can show them without file access to the other server."""

    def __init__(self, service: str, keep: int = 200):
        self.service, self.keep = service, keep
        self.lines: list[str] = list(read_state(service).get("recent_logs") or [])[-keep:]

    def add(self, msg: str) -> None:
        line = f"{now_ist().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        self.lines = (self.lines + [line])[-self.keep:]
        print(line, flush=True)

    def push(self, **extra: Any) -> None:
        write_state(self.service, recent_logs=self.lines, **extra)


def days_back(n: int, today: Optional[datetime] = None) -> Iterable[str]:
    """Yesterday (IST) and the n-1 nights before it, newest first: the night that is finished when the daily job runs at 06:00 IST."""
    base = (today or now_ist()).date() - timedelta(days=1)
    return [(base - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]
