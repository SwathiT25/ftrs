"""GeoInt-managed Auto-Sync scheduler for osm_liveserver_nas vector-tile replication.

Persists schedule settings in ``monitoring_osm_state`` under ``tilesync_autosync`` with
``enabled = False`` by default. Saving a schedule never triggers a pipeline run; only
``tick_once`` (called by the opt-in background loop when ``FORTRESS_OSM_TILESYNC_URL`` is set)
dispatches ``POST /api/pipeline/start`` when all safety interlocks pass.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..infrastructure import store, tilesync_client

log = logging.getLogger(__name__)

STATE_KEY = "tilesync_autosync"
IST = ZoneInfo("Asia/Kolkata")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "cadence": "daily",
    "time_ist": "22:00",
    "day_of_week": 0,  # 0=Sunday .. 6=Saturday (matches standard cron DOW)
    "region": "all",
    "last_triggered_at": None,
    "last_status": None,
}

_scheduler_lock = threading.Lock()
_scheduler_started = False


def _load_config() -> dict[str, Any]:
    raw = store.state_get(STATE_KEY)
    cfg = dict(DEFAULT_CONFIG)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for key in DEFAULT_CONFIG:
                    if key in parsed and parsed[key] is not None:
                        cfg[key] = parsed[key]
        except json.JSONDecodeError:
            log.warning("Invalid JSON in %s; falling back to defaults", STATE_KEY)
    return cfg


def _save_config(cfg: dict[str, Any]) -> None:
    store.state_set(STATE_KEY, json.dumps(cfg))


def validate_config(
    *,
    enabled: bool,
    cadence: str,
    time_ist: str,
    day_of_week: int,
    region: str,
) -> dict[str, Any]:
    """Validate and normalize auto-sync configuration fields."""
    norm_cadence = (cadence or "").strip().lower()
    if norm_cadence not in ("daily", "weekly"):
        raise ValueError("cadence must be 'daily' or 'weekly'")

    norm_time = (time_ist or "").strip()
    if not _TIME_RE.match(norm_time):
        raise ValueError("time_ist must be in 24-hour HH:MM format (00:00-23:59)")

    if not isinstance(day_of_week, int) or isinstance(day_of_week, bool) or not (0 <= day_of_week <= 6):
        raise ValueError("day_of_week must be an integer between 0 (Sunday) and 6 (Saturday)")

    norm_region = (region or "").strip().lower()
    if norm_region != "all" and norm_region not in tilesync_client.VALID_REGION_IDS:
        raise ValueError(f"Unsupported tilesync region: {region!r}")

    return {
        "enabled": bool(enabled),
        "cadence": norm_cadence,
        "time_ist": norm_time,
        "day_of_week": day_of_week,
        "region": norm_region,
    }


def cron_expression(cfg: dict[str, Any]) -> str:
    """Return a standard 5-field cron expression for the configured IST schedule."""
    hour_s, minute_s = str(cfg.get("time_ist") or "22:00").split(":", 1)
    minute = int(minute_s)
    hour = int(hour_s)
    if cfg.get("cadence") == "weekly":
        dow = int(cfg.get("day_of_week", 0))
        return f"{minute} {hour} * * {dow}"
    return f"{minute} {hour} * * *"


def _matches_cron_dow(dt_ist: datetime, cron_dow: int) -> bool:
    # Python weekday(): Monday=0..Sunday=6 -> cron DOW: Sunday=0, Monday=1..Saturday=6
    py_cron_dow = (dt_ist.weekday() + 1) % 7
    return py_cron_dow == cron_dow


def next_run_ist(cfg: dict[str, Any], now_ist: datetime | None = None) -> str | None:
    """Compute the next scheduled IST timestamp in ISO-8601 format, or None if paused."""
    if not cfg.get("enabled"):
        return None
    now = now_ist.astimezone(IST) if now_ist is not None else datetime.now(IST)
    hour_s, minute_s = str(cfg.get("time_ist") or "22:00").split(":", 1)
    hour, minute = int(hour_s), int(minute_s)
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    if cfg.get("cadence") == "weekly":
        target_dow = int(cfg.get("day_of_week", 0))
        while not _matches_cron_dow(candidate, target_dow):
            candidate += timedelta(days=1)
    return candidate.isoformat()


def _host_cron_snapshot() -> tuple[bool, str | None]:
    if not tilesync_client.base_url():
        return False, None
    try:
        st = tilesync_client.get_status()
        return bool(st.get("cron_enabled")), st.get("cron_status")
    except Exception:  # noqa: BLE001
        return False, None


def _build_view(cfg: dict[str, Any], host_cron_enabled: bool, host_cron_status: str | None) -> dict[str, Any]:
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "cadence": cfg.get("cadence", "daily"),
        "time_ist": cfg.get("time_ist", "22:00"),
        "day_of_week": int(cfg.get("day_of_week", 0)),
        "region": cfg.get("region", "all"),
        "cron_expression": cron_expression(cfg),
        "next_run_ist": next_run_ist(cfg),
        "host_cron_enabled": host_cron_enabled,
        "host_cron_status": host_cron_status,
        "host_conflict": bool(cfg.get("enabled")) and host_cron_enabled,
        "last_triggered_at": cfg.get("last_triggered_at"),
        "last_status": cfg.get("last_status"),
    }


def get_autosync_view() -> dict[str, Any]:
    """Return the persisted auto-sync schedule merged with upstream host cron status."""
    cfg = _load_config()
    host_enabled, host_status = _host_cron_snapshot()
    return _build_view(cfg, host_enabled, host_status)


def save_autosync(
    *,
    enabled: bool,
    cadence: str,
    time_ist: str,
    day_of_week: int,
    region: str,
) -> dict[str, Any]:
    """Validate and persist auto-sync settings without starting any pipeline run."""
    validated = validate_config(
        enabled=enabled,
        cadence=cadence,
        time_ist=time_ist,
        day_of_week=day_of_week,
        region=region,
    )
    cfg = _load_config()
    cfg.update(validated)
    _save_config(cfg)
    host_enabled, host_status = _host_cron_snapshot()
    return _build_view(cfg, host_enabled, host_status)


def _same_ist_minute(last_triggered_at: str | None, now_ist: datetime) -> bool:
    if not last_triggered_at:
        return False
    try:
        prev = datetime.fromisoformat(last_triggered_at)
        if prev.tzinfo is None:
            prev = prev.replace(tzinfo=timezone.utc)
        prev_ist = prev.astimezone(IST)
        return prev_ist.strftime("%Y-%m-%d %H:%M") == now_ist.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return False


def tick_once(now_utc: datetime | None = None) -> dict[str, Any]:
    """Evaluate safety interlocks and trigger at most one pipeline run for the current IST minute."""
    cfg = _load_config()
    if not cfg.get("enabled"):
        return {"action": "skipped", "reason": "disabled"}

    if not tilesync_client.base_url():
        return {"action": "skipped", "reason": "tilesync_url_unconfigured"}

    now = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    hhmm = now.strftime("%H:%M")
    if hhmm != cfg.get("time_ist"):
        return {"action": "skipped", "reason": "not_scheduled_minute"}

    if cfg.get("cadence") == "weekly" and not _matches_cron_dow(now, int(cfg.get("day_of_week", 0))):
        return {"action": "skipped", "reason": "not_scheduled_weekday"}

    if _same_ist_minute(cfg.get("last_triggered_at"), now):
        return {"action": "skipped", "reason": "already_triggered_in_slot"}

    try:
        st = tilesync_client.get_status()
    except Exception as exc:  # noqa: BLE001
        cfg["last_status"] = f"skipped:status_error:{exc}"
        _save_config(cfg)
        return {"action": "skipped", "reason": "upstream_unreachable"}

    if st.get("pipeline_running") or st.get("is_locked"):
        cfg["last_triggered_at"] = now.isoformat()
        cfg["last_status"] = "skipped:busy"
        _save_config(cfg)
        return {"action": "skipped", "reason": "pipeline_busy"}

    region = str(cfg.get("region") or "all")
    try:
        res = tilesync_client.start_pipeline(region)
        cfg["last_triggered_at"] = now.isoformat()
        cfg["last_status"] = "triggered" if res.get("success", True) else f"failed:{res.get('message', 'unknown')}"
        _save_config(cfg)
        return {"action": "triggered", "region": region, "response": res}
    except Exception as exc:  # noqa: BLE001
        cfg["last_triggered_at"] = now.isoformat()
        cfg["last_status"] = f"error:{exc}"
        _save_config(cfg)
        return {"action": "error", "reason": str(exc)}


def _scheduler_loop(stop_event: threading.Event) -> None:
    while not stop_event.wait(30.0):
        try:
            tick_once()
        except Exception:  # noqa: BLE001
            log.exception("tilesync_scheduler tick failed")


def ensure_started() -> bool:
    """Start the lightweight 30s background scheduler thread if FORTRESS_OSM_TILESYNC_URL is set."""
    global _scheduler_started
    if not os.environ.get("FORTRESS_OSM_TILESYNC_URL", "").strip():
        return False
    with _scheduler_lock:
        if _scheduler_started:
            return False
        stop_event = threading.Event()
        thread = threading.Thread(
            target=_scheduler_loop,
            args=(stop_event,),
            name="fortress-osm-tilesync-scheduler",
            daemon=True,
        )
        thread.start()
        _scheduler_started = True
        return True
