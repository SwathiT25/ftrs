"""Read-only health snapshot of the daily pipeline, for the Data Hub "Pipeline health" dashboard.

Cheap parts (scheduler state, per-night table, log scan) are computed on every call. The slow part (the stage checks of
`fotress_store.daily_check`: raw files on the NAS, GeoTIFF reads) takes about 40 s, so it runs in a SEPARATE PROCESS in the
background and its last result is served from memory. The API never waits for it and the server's memory is not touched.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

IST = timezone(timedelta(hours=5, minutes=30))
STALE_AFTER_S = 600          # re-run the stage checks when the last result is older than this
CHECK_TIMEOUT_S = 180
_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "started": None, "night": None}
_checks: "dict[str, dict[str, Any]]" = {}      # night -> {"result", "error", "finished"}


def _root() -> Path:
    from .fotress_store.daily_check import project_root
    return project_root()


def _cfg(root: Path) -> dict[str, Any]:
    try:
        return json.loads((root / "data" / "auto_pipeline_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _run_check(night: str) -> None:
    """Run daily_check in a child process (no network: NASA is asked only by the real downloader) and keep its JSON, per night."""
    try:
        env = {**__import__("os").environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        p = subprocess.run([sys.executable, "-W", "ignore", "-m", "jpss_live.fotress_store.daily_check", "--json", "--no-network", "--night", night],
                           capture_output=True, text=True, timeout=CHECK_TIMEOUT_S, env=env, cwd=str(_root()))
        out = p.stdout[p.stdout.index("{"):] if "{" in p.stdout else ""
        res = json.loads(out)
        with _lock:
            _checks[night] = {"result": res, "error": None, "finished": time.time()}
    except Exception as exc:  # noqa: BLE001
        with _lock:
            _checks[night] = {**_checks.get(night, {}), "error": f"{type(exc).__name__}: {exc}"[:300], "finished": time.time()}
    finally:
        with _lock:
            _state["running"] = False


def _kick(night: str, force: bool = False) -> None:
    """Start the stage checks of one night in the background (one at a time: they read the NAS)."""
    with _lock:
        if _state["running"]:
            return
        c = _checks.get(night)
        if c and c.get("result") and time.time() - c.get("finished", 0) < STALE_AFTER_S and not force:
            return
        if c and c.get("error") and not c.get("result") and time.time() - c.get("finished", 0) < 120 and not force:
            return
        _state.update(running=True, started=time.time(), night=night)
    threading.Thread(target=_run_check, args=(night,), daemon=True, name="pipeline-health-check").start()


_TS = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
_BAD = re.compile(r"\bERROR\b|Traceback|\"failed\": [1-9]|exit code: [1-9]", re.I)
_WARN = re.compile(r"⚠|\bWARN|incomplete|retry|waiting for", re.I)
_NOT_PUBLISHED = re.compile(r"404 Client Error|Not Found for url|listing failed|retry \d+/\d+", re.I)      # NASA has not published that file / folder yet: a wait, not a fault


def _log_scan(root: Path, hours: int = 24) -> dict[str, Any]:
    path = root / "data" / "auto_pipeline.log"
    out = {"hours": hours, "errors": 0, "warnings": 0, "last_error": None, "last_line_at": None, "error_lines": []}
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - 1_500_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return out
    cutoff = datetime.now() - timedelta(hours=hours)
    for ln in lines:
        m = _TS.match(ln)
        if not m:
            continue
        try:
            t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        out["last_line_at"] = m.group(1)
        if t < cutoff:
            continue
        if _NOT_PUBLISHED.search(ln):
            out["warnings"] += 1
        elif _BAD.search(ln):
            out["errors"] += 1
            out["last_error"] = ln[:240]
            out["error_lines"] = (out["error_lines"] + [ln[:400]])[-25:]               # the newest 25, for the dashboard's "show details"
        elif _WARN.search(ln):
            out["warnings"] += 1
    return out


_raw_cache: "dict[str, tuple[float, dict[str, Optional[int]]]]" = {}
_raw_busy = {"on": False}
RAW_TTL_S = 300


def _raw_refresh(raw: Optional[Path], nights: "list[str]") -> None:
    """Fill the file-count cache in the background: the NAS can take seconds per folder, a request must never wait for it."""
    try:
        for n in nights:
            _raw_cache[n] = (time.time(), _raw_counts(raw, n))
    finally:
        _raw_busy["on"] = False


def _raw_cached(raw: Optional[Path], nights: "list[str]") -> "dict[str, dict[str, Optional[int]]]":
    stale = [n for n in nights if n not in _raw_cache or time.time() - _raw_cache[n][0] > RAW_TTL_S]
    if stale and not _raw_busy["on"]:
        _raw_busy["on"] = True
        threading.Thread(target=_raw_refresh, args=(raw, nights), daemon=True, name="pipeline-health-raw").start()
    return {n: _raw_cache[n][1] for n in nights if n in _raw_cache}


def _raw_counts(raw: Optional[Path], night: str) -> dict[str, Optional[int]]:
    """Granules on disk for a night (finished .nc files only), summed over both satellites. One listdir per folder, cheap."""
    out: dict[str, Optional[int]] = {"dnb": None, "geo": None, "cloud": None}
    if not raw:
        return out
    for role in out:
        n, seen = 0, False
        for sat in ("NOAA20", "NOAA21"):
            try:
                names = [x for x in __import__("os").listdir(raw / role / sat / night) if x.endswith(".nc")]
                n += len(names); seen = True
            except OSError:
                pass
        out[role] = n if seen else None
    return out


_tif_cache: "dict[str, tuple[float, set[str]]]" = {}
TIF_TTL_S = 120


def _has_tif(sat: str, d: "date") -> bool:  # noqa: F821
    """Does the radiance GeoTIFF of this night exist? outputs/nightly is on the NAS (about 0.3 s per stat), so list each month folder ONCE and cache it."""
    key = f"{d:%Y}/{d:%m}"
    hit = _tif_cache.get(key)
    if not hit or time.time() - hit[0] > TIF_TTL_S:
        try:
            names = set(__import__("os").listdir(_root() / "outputs" / "nightly" / f"{d:%Y}" / f"{d:%m}"))
        except OSError:
            names = set()
        _tif_cache[key] = hit = (time.time(), names)
    return f"vnl_{sat.lower()}_{d:%Y%m%d}_radiance.tif" in hit[1]


def _night_rows(cfg: dict[str, Any], order: "list[str]") -> list[dict[str, Any]]:
    ns, hist, tries = cfg.get("night_state") or {}, cfg.get("download_history") or {}, cfg.get("partial_tries") or {}
    raw = Path(cfg["target_nas_raw"]) if cfg.get("target_nas_raw") else None
    outputs = _root() / "outputs"
    from .fotress_store.daily_check import _tif_for
    from datetime import date as _d
    rows = []
    cached = _raw_cached(raw, order)
    for d in order:
        s = ns.get(d, {})
        rc = cached.get(d) or {"dnb": None, "geo": None, "cloud": None}
        dnb, geo, cld = (rc["dnb"], rc["geo"], rc["cloud"]) if rc["dnb"] is not None else (s.get("n_dnb"), s.get("n_geo"), s.get("n_cld"))
        proc = {"NOAA20": False, "NOAA21": False}
        try:
            dd = _d.fromisoformat(d)
            proc = {sat.upper(): _has_tif(sat, dd) for sat in ("noaa20", "noaa21")}
        except Exception:  # noqa: BLE001
            pass
        tifs = sum(proc.values())
        complete = bool(dnb) and (geo or 0) >= dnb and (cld or 0) >= 0.9 * dnb
        state = "processed" if (s.get("processed_at") or tifs >= 2) else "ready" if complete else "waiting" if dnb else "pending"
        pct = None if not dnb else round(100 * min(1.0, (geo or 0) / dnb, ((cld or 0) / (0.9 * dnb)) if dnb else 1), 0)
        rows.append({"night": d, "state": state, "dnb": dnb, "geo": geo, "cloud": cld, "complete": complete, "pct": pct,
                     "attempts": s.get("attempts"), "partial_tries": tries.get(d), "downloaded_at": hist.get(d),
                     "processed_at": s.get("processed_at"), "last_attempt": s.get("last_attempt"), "proc": proc,
                     "cloud_status": ("unknown" if cld is None or not dnb else "none" if cld == 0 else "full" if cld >= 0.9 * dnb else "partial")})
    return rows


def _nights(cfg: dict[str, Any], limit: int = 7) -> list[dict[str, Any]]:
    """The last `limit` finished nights, newest first (calendar days, whether or not the scheduler has seen them)."""
    from .fotress_store.daily_check import last_night
    top = last_night()
    return _night_rows(cfg, [(top - timedelta(days=k)).isoformat() for k in range(limit)])


def calendar(month: str) -> dict[str, Any]:
    """Per-day processing state for one month (YYYY-MM), from the radiance files on local disk: fast, no NAS access."""
    from datetime import date as _d
    from .fotress_store.daily_check import _tif_for, last_night
    cfg, outputs, top = _cfg(_root()), _root() / "outputs", last_night()
    y, m = (int(x) for x in month.split("-"))
    ns = cfg.get("night_state") or {}
    days, d = [], _d(y, m, 1)
    while d.month == m:
        iso = d.isoformat()
        if d > top:
            days.append({"date": iso, "state": "future"})
        else:
            t = sum(1 for sat in ("noaa20", "noaa21") if _has_tif(sat, d))
            st = ns.get(iso, {})
            state = "processed" if t >= 2 or st.get("processed_at") else "waiting" if (st and st.get("complete") is not True) or cfg.get("pending_target_date") == iso else "partial" if t == 1 else "none"
            days.append({"date": iso, "state": state, "tifs": t})
        d += timedelta(days=1)
    return {"month": month, "latest": top.isoformat(), "days": days}


def _adjust(report: dict[str, Any], cfg: dict[str, Any], night: str, nights: list[dict[str, Any]]) -> dict[str, Any]:
    """(1) The database stage is answered here, in the server that owns nightlight.duckdb (a child process cannot lock it).
    (2) A night that is still waiting for NASA is not a fault: its downstream stages show WAIT, not FAIL."""
    rep = {**report, "stages": [dict(r) for r in report.get("stages", [])]}
    try:
        from datetime import date as _d
        from .fotress_store.daily_check import check_database
        db = check_database(_d.fromisoformat(night))
        rep["stages"] = [db if r.get("stage") == "database" else r for r in rep["stages"]]
    except Exception:  # noqa: BLE001
        pass
    row = next((n for n in nights if n["night"] == night), None)
    rn = _run_now()
    in_progress = bool(rn["running"]) and night in rn["stage"]          # the scheduler is working on this very night right now: the later stages are not done YET, which is not a failure
    waiting = in_progress or (cfg.get("pending_target_date") == night) or (row is not None and row["state"] in ("waiting", "pending", "ready"))
    if waiting:
        for r in rep["stages"]:
            if r.get("stage") == "scheduler" and r.get("status") == "WARN" and "waiting" in str(r.get("detail", "")).lower():
                r["status"] = "WAIT"
            if r.get("stage") in ("processed", "nas_copy", "database", "continuity") and r.get("status") in ("FAIL", "WARN"):
                r["status"] = "WAIT"
                r["detail"] = ("in progress now: " if in_progress else "waiting: night not processed yet (") + str(r.get("detail", ""))[:100] + ("" if in_progress else ")")
        if not any(r.get("status") == "FAIL" for r in rep["stages"]):
            rep["overall"] = "WARN" if any(r.get("status") in ("WARN", "WAIT") for r in rep["stages"]) else "PASS"
    return rep


def _next_run(cfg: dict[str, Any], nights: "list[dict[str, Any]]") -> dict[str, Any]:
    """When the scheduler acts next: the earliest of (a) the retry of a night still waiting (last try + RETRY_HOURS) and (b) the daily run (schedule hour, IST)."""
    from .auto_pipeline import RETRY_HOURS
    now = datetime.now(IST)
    hour = int(cfg.get("schedule_hour_ist", 6))
    daily = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if daily <= now:
        daily += timedelta(days=1)
    out: dict[str, Any] = {"enabled": bool(cfg.get("enabled", True)), "daily_at": daily.isoformat(timespec="seconds"), "retry_at": None, "retry_night": None,
                           "retry_every_h": RETRY_HOURS, "at": daily.isoformat(timespec="seconds"), "kind": "daily", "night": None}
    try:
        from .auto_pipeline import auto_pipeline_manager as _mgr
    except Exception:  # noqa: BLE001
        _mgr = None
    for n in nights:
        if not n.get("last_attempt"):
            continue
        try:
            t = max(datetime.fromisoformat(n["last_attempt"]) + timedelta(hours=RETRY_HOURS), now)
        except ValueError:
            continue
        # a night is re-checked hourly while it is waiting OR while the scheduler itself still finds it due (missing DNB / cloud masks, near-real-time masks to replace)
        due = n["state"] in ("waiting", "pending")
        if not due and _mgr is not None:
            try:
                due = bool(_mgr._night_due(cfg, n["night"], t)[0])
            except Exception:  # noqa: BLE001
                due = False
        if not due:
            continue
        if out["retry_at"] is None or t < datetime.fromisoformat(out["retry_at"]):
            out["retry_at"], out["retry_night"] = t.isoformat(timespec="seconds"), n["night"]
    if out["retry_at"] and datetime.fromisoformat(out["retry_at"]) < daily:
        out.update(at=out["retry_at"], kind="retry", night=out["retry_night"])
    return out


_next_cache: dict[str, Any] = {"at": 0.0, "val": None, "busy": False}
NEXT_TTL_S = 120


def _next_run_cached(cfg: dict[str, Any], nights: "list[dict[str, Any]]") -> dict[str, Any]:
    """_next_run asks the scheduler whether each night is still due, which scans the NAS (about 10 s). A request must never wait for that:
    serve the last result and refresh it in the background; before the first result exists, show the plain daily time."""
    def refresh() -> None:
        try:
            _next_cache.update(val=_next_run(cfg, nights), at=time.time())
        except Exception:  # noqa: BLE001
            pass
        finally:
            _next_cache["busy"] = False
    if (_next_cache["val"] is None or time.time() - _next_cache["at"] > NEXT_TTL_S) and not _next_cache["busy"]:
        _next_cache["busy"] = True
        threading.Thread(target=refresh, daemon=True, name="pipeline-health-next").start()
    return _next_cache["val"] if _next_cache["val"] is not None else _next_run(cfg, [])


def _run_now() -> dict[str, Any]:
    """Is a daily cycle executing right now (and in which step)? Read from the scheduler object in this server."""
    try:
        from .auto_pipeline import auto_pipeline_manager as m
        return {"running": bool(m.running), "stage": str(m.current_stage or "")}
    except Exception:  # noqa: BLE001
        return {"running": False, "stage": ""}


def snapshot(night: Optional[str] = None, refresh: bool = False) -> dict[str, Any]:
    from .fotress_store.daily_check import last_night
    root = _root()
    cfg = _cfg(root)
    default = last_night().isoformat()
    night = night or default
    _kick(night, force=refresh)
    with _lock:
        c, running = dict(_checks.get(night) or {}), _state["running"]
    chk, err, fin = c.get("result"), c.get("error"), c.get("finished")
    nights = _nights(cfg)
    sel = next((n for n in nights if n["night"] == night), None) or _night_rows(cfg, [night])[0]
    report = _adjust(chk, cfg, night, [sel]) if chk else None
    processed = [n for n in nights if n["state"] == "processed"]
    return {
        "generated_at": datetime.now(IST).isoformat(timespec="seconds"),
        "night": night,
        "default_night": default,
        "selected": sel,
        "scheduler": {k: cfg.get(k) for k in ("enabled", "last_run_at", "last_status", "last_date_processed", "last_download_at_ist", "last_download_date",
                                              "last_rgb_status", "last_rgb_at_ist", "retention_threshold_days")},
        "check": {"state": "running" if (running and _state.get("night") == night) else "error" if err and not chk else "ready" if chk else "queued" if running else "none",
                  "error": err, "report": report,
                  "report_night": chk.get("night") if chk else None, "age_s": round(time.time() - fin) if fin else None},
        "nights": nights,
        "next_run": {**_next_run_cached(cfg, nights), **_run_now()},
        "summary": {"nights_listed": len(nights), "processed": len(processed), "waiting": sum(1 for n in nights if n["state"] == "waiting"),
                    "pending": sum(1 for n in nights if n["state"] in ("pending", "ready"))},
        "logs": _log_scan(root),
    }
