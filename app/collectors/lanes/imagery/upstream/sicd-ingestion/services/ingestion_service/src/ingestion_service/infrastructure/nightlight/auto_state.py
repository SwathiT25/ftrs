"""The crawler's own scheduler state for the night-light pipeline: the same settings and bookkeeping as NightLight_Live's `auto_pipeline_config.json` / `AutoPipelineManager`,
kept in the crawler's own folder (INGEST_NIGHTLIGHT_STATE_DIR) so the crawler works when NightLight_Live is gone. Nothing here reads or writes NightLight_Live's files.

   enabled               ON by default (the pipeline keeps itself healthy); an operator turns it off / on from the control API (and the front end)
   schedule_hour_ist     the daily hour (6): before it the newest finished night is the one before yesterday, after it yesterday's
   night_state           per night: last_attempt, attempts, processed_at, processed_n_cld, n_dnb / n_geo / n_cld / n_img / n_mod, complete, cloud_full, cloud_nrt (last 30 nights)
   manual_stops          nights an operator stopped; the scheduler leaves them alone until resumed
   download_history      night -> when its files were last downloaded
   last_run_* / last_download_*  what the last cycle did
The database (nightlight.duckdb, table `nightlight_nights`, the same DDL as NightLight_Live) is created here on first use, copied from NightLight_Live's file once when that exists.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

IST = timezone(timedelta(hours=5, minutes=30))
CONFIG_NAME = "auto_pipeline_config.json"
DB_NAME = "nightlight.duckdb"
KEEP_NIGHTS = 30
_LOCK = threading.RLock()

NIGHTLIGHT_DDL = """
CREATE TABLE IF NOT EXISTS nightlight_nights (
    night_date DATE NOT NULL, satellite VARCHAR NOT NULL, version VARCHAR NOT NULL, tif_path VARCHAR NOT NULL,
    granules INTEGER NOT NULL DEFAULT 0, valid_cells BIGINT NOT NULL DEFAULT 0, mean_radiance DOUBLE NOT NULL DEFAULT 0,
    west DOUBLE, south DOUBLE, east DOUBLE, north DOUBLE,
    display_png VARCHAR, cloud_png VARCHAR, quality_png VARCHAR, qa_path VARCHAR, registered_at TIMESTAMP NOT NULL,
    PRIMARY KEY (night_date, satellite)
);
CREATE INDEX IF NOT EXISTS idx_nl_nights_date ON nightlight_nights (night_date);
"""


def token_status() -> "dict[str, Any]":
    """When the NASA token (EARTHDATA_TOKEN / NASA_TOKEN) expires, so a lapsing login is seen days before downloads stop. Only the expiry date is shown, never the token."""
    import base64
    tok = (os.environ.get("NASA_TOKEN") or os.environ.get("EARTHDATA_TOKEN") or "").strip()
    if not tok:
        return {"set": False}
    try:
        body = tok.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).get("exp")
        left = None if exp is None else (datetime.fromtimestamp(exp, timezone.utc) - datetime.now(timezone.utc)).days
        return {"set": True, "expires": None if exp is None else datetime.fromtimestamp(exp, timezone.utc).date().isoformat(), "days_left": left, "ok": left is None or left > 0}
    except Exception:                                              # noqa: BLE001 - not a JWT: nothing to say about expiry
        return {"set": True}


def reload_env_from_file() -> bool:
    """INGEST_ENV_FILE names an env file kept outside every folder; the NASA login values are read from it again before each download, so a renewed token is picked up without a restart."""
    f = os.environ.get("INGEST_ENV_FILE")
    if not f or not Path(f).is_file():
        return False
    try:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() in ("EARTHDATA_USERNAME", "EARTHDATA_PASSWORD", "EARTHDATA_TOKEN", "NASA_TOKEN") and v.strip():
                os.environ[k.strip()] = v.strip().strip('"').strip("'")
        return True
    except OSError:
        return False


def now_ist() -> datetime:
    return datetime.now(IST)


NAS_DATA = "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"


def _scheduler_default_on() -> bool:
    """A NEW config file starts with the scheduler OFF: only one Night Light pipeline may write the NAS at a time, so switching this
    one on is a cutover step (UI toggle, or INGEST_NIGHTLIGHT_SCHEDULER_DEFAULT=on). A config file that already exists keeps its saved value."""
    return os.environ.get("INGEST_NIGHTLIGHT_SCHEDULER_DEFAULT", "off").strip().lower() in {"on", "1", "true", "yes"}


def default_config(data_dir: "Optional[str | Path]" = None) -> "dict[str, Any]":
    d = Path(data_dir or os.environ.get("INGEST_NIGHTLIGHT_DATA") or NAS_DATA)
    return {"target_nas_raw": str(d / "raw"), "target_nas_processed": str(d / "years" / "NOAA21" / "outputs" / "data" / "processed"),      # the folders the UI counts granules / rasters in
            "enabled": _scheduler_default_on(), "schedule_hour_ist": 6, "schedule_interval_hours": 24, "retention_threshold_days": 20, "last_run_at": None, "last_status": None,
            "last_date_processed": None, "last_download_at_ist": None, "last_download_date": None, "last_trigger_day": None, "download_history": {}, "night_state": {}, "manual_stops": {}}


class AutoState:
    def __init__(self, folder: "Optional[str | Path]"):
        self.path = Path(folder) / CONFIG_NAME if folder else None

    # ---- file ----
    def load(self) -> "dict[str, Any]":
        cfg = default_config()
        if self.path and self.path.is_file():
            try:
                cfg.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        return cfg

    def save(self, cfg: "dict[str, Any]") -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass                                                  # a read-only folder only means every night is asked again next hour

    def update(self, fn: "Callable[[dict[str, Any]], None]") -> "dict[str, Any]":
        with _LOCK:
            cfg = self.load()
            fn(cfg)
            self.save(cfg)
            return cfg

    # ---- log (the same line format as NightLight_Live's data/auto_pipeline.log, which its UI panel shows) ----
    def log(self, message: str) -> None:
        if not self.path:
            return
        try:
            lp = self.path.with_name("auto_pipeline.log")
            lp.parent.mkdir(parents=True, exist_ok=True)
            with open(lp, "a", encoding="utf-8") as f:
                f.write(f"[{now_ist():%Y-%m-%d %H:%M:%S} IST] {message}\n")
        except OSError:
            pass

    # ---- switch ----
    def enabled(self) -> bool:
        return bool(self.load().get("enabled", False))

    def toggle(self, enable: bool) -> "dict[str, Any]":
        self.update(lambda c: c.__setitem__("enabled", bool(enable)))
        return self.status()

    def configure(self, hour_ist: "Optional[int]" = None, retention_days: "Optional[int]" = None) -> "dict[str, Any]":
        def upd(c: "dict[str, Any]") -> None:
            if hour_ist is not None:
                if not 0 <= int(hour_ist) <= 23:
                    raise ValueError("schedule_hour_ist must be 0..23")
                c["schedule_hour_ist"] = int(hour_ist)
            if retention_days is not None:
                if not 1 <= int(retention_days) <= 3650:
                    raise ValueError("retention_threshold_days must be 1..3650")
                c["retention_threshold_days"] = int(retention_days)
        self.update(upd)
        return self.status()

    # ---- per night ----
    def night_state(self) -> "dict[str, Any]":
        return self.load().get("night_state") or {}

    def set_night_state(self, state: "dict[str, Any]") -> None:
        def upd(c: "dict[str, Any]") -> None:
            merged = {**(c.get("night_state") or {}), **state}
            c["night_state"] = dict(sorted(merged.items())[-KEEP_NIGHTS:])
        self.update(upd)

    def mark_attempts(self, nights: "list[str]", now: "Optional[datetime]" = None) -> None:
        stamp = (now or now_ist()).isoformat(timespec="seconds")

        def upd(c: "dict[str, Any]") -> None:
            ns = c.setdefault("night_state", {})
            for n in nights:
                st = ns.get(n, {})
                st["last_attempt"] = stamp
                st["attempts"] = int(st.get("attempts", 0)) + 1
                ns[n] = st
            c["night_state"] = dict(sorted(ns.items())[-KEEP_NIGHTS:])
        self.update(upd)

    def mark_done(self, night: str, health: "dict[str, Any]", nrt: int, processed: bool) -> None:
        def upd(c: "dict[str, Any]") -> None:
            st = c.setdefault("night_state", {}).get(night, {})
            st.update({k: health[k] for k in ("n_dnb", "n_geo", "n_cld", "n_img", "n_mod", "complete")}, cloud_full=not health["short_cld"],
                      cloud_checked_at=now_ist().isoformat(timespec="seconds"), cloud_nrt=nrt)
            if processed:
                st["processed_at"] = now_ist().isoformat(timespec="seconds")
                st["processed_n_cld"] = health["n_cld"]
            c["night_state"][night] = st
        self.update(upd)

    def stop(self, night: str) -> "dict[str, Any]":
        self.update(lambda c: c.setdefault("manual_stops", {}).__setitem__(night, now_ist().isoformat(timespec="seconds")))
        return self.status()

    def resume(self, night: str) -> "dict[str, Any]":
        self.update(lambda c: (c.get("manual_stops") or {}).pop(night, None))
        return self.status()

    def record_downloads(self, nights: "list[str]") -> None:
        stamp = now_ist().isoformat(timespec="seconds")

        def upd(c: "dict[str, Any]") -> None:
            h = c.setdefault("download_history", {})
            for n in nights:
                h[n] = stamp
            c["download_history"] = dict(sorted(h.items())[-KEEP_NIGHTS:])
            if nights:
                c["last_download_at_ist"], c["last_download_date"] = stamp, max(nights)
        self.update(upd)

    def record_run(self, status: str, processed_nights: "list[str]") -> None:
        def upd(c: "dict[str, Any]") -> None:
            c["last_run_at"] = now_ist().isoformat(timespec="seconds")
            c["last_status"] = status
            if processed_nights:
                c["last_date_processed"] = max(processed_nights)
        self.update(upd)

    # ---- which nights ----
    def candidate_nights(self, lookback: int, now: "Optional[datetime]" = None, include_tonight: bool = False) -> "list[str]":
        """Oldest first, the last `lookback` finished nights: yesterday's night counts only after the daily hour (NightLight_Live's `_next_due_night`)."""
        now = now or now_ist()
        hour = int(self.load().get("schedule_hour_ist", 6))
        newest = now.date() - timedelta(days=1 if now.hour >= hour else 2)
        out = [(newest - timedelta(days=k)).isoformat() for k in range(lookback - 1, -1, -1)]
        if include_tonight:
            out.append((newest + timedelta(days=1)).isoformat())
        return out

    def stopped(self) -> "set[str]":
        return set(self.load().get("manual_stops") or {})

    def status(self) -> "dict[str, Any]":
        c = self.load()
        now = now_ist()
        hour = int(c.get("schedule_hour_ist", 6))
        nxt = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        return {"enabled": bool(c["enabled"]), "token": token_status(), "schedule": f"Daily trigger at {hour:02d}:00 IST, NASA checked every hour", "next_run_at": nxt.isoformat(timespec="seconds") if c["enabled"] else None,
                "last_run_at": c["last_run_at"], "last_status": c["last_status"], "last_date_processed": c["last_date_processed"], "last_download_at_ist": c["last_download_at_ist"],
                "last_download_date": c["last_download_date"], "download_history": c["download_history"], "retention_threshold_days": c["retention_threshold_days"],
                "manual_stops": c["manual_stops"], "night_state": c["night_state"]}


# ---- the crawler's own database ----
def _safe_seed_copy(src: Path, dst: Path) -> bool:
    """Copy NightLight_Live's nightlight.duckdb without ever opening it: Live's writer may be using it, and a plain copy taken mid-write
    can be broken. Skip while Live has uncommitted changes (a .wal file), copy to a temporary file, refuse it if the source changed
    during the copy, open the COPY read-only to prove it is a valid database, then move it into place. False = try again later."""
    wal = Path(str(src) + ".wal")
    if wal.exists():
        return False
    tmp = dst.with_name(dst.name + ".incoming")
    try:
        before = src.stat()
        shutil.copyfile(src, tmp)
        after = src.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or wal.exists():
            raise OSError("source changed during the copy")
        import duckdb
        c = duckdb.connect(str(tmp), read_only=True)
        try:
            c.execute("select count(*) from information_schema.tables").fetchone()
        finally:
            c.close()
        os.replace(tmp, dst)
        return True
    except Exception:                                          # noqa: BLE001 - busy / changed / not a valid database: nothing is kept
        tmp.unlink(missing_ok=True)
        return False


def ensure_db(db_path: str, seed_from: "Optional[str]" = None) -> str:
    """Make sure the crawler's nightlight.duckdb exists with the NightLight table. When it is new and NightLight_Live's file is given, the history is copied once (a one-time read); after that the two never touch."""
    p = Path(db_path)
    if p.is_file() and p.stat().st_size > 0:
        return str(p)                                          # already there: never open it just to check (the UI may hold its lock); the schema was made when it was created
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if seed_from and Path(seed_from).is_file() and Path(seed_from).resolve() != p.resolve():
            if not _safe_seed_copy(Path(seed_from), p):
                return str(p)                                  # Live's file is busy: create nothing, so the next call seeds it (never an empty history)
        import duckdb
        c = duckdb.connect(str(p))
        try:
            c.execute(NIGHTLIGHT_DDL)
        finally:
            c.close()
    except Exception:                                          # noqa: BLE001 - folder not mounted / file busy: the feed still builds, registering says why when it is used
        pass
    return str(p)
