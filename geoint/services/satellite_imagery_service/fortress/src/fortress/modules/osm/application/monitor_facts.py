"""Gathers the facts the monitor's health is judged on (areas, the collector, its recent runs, stored-data quality) and returns the verdict. Shared by the border-monitor
screen and by the Administration overview's system checks, so both always say the same thing."""
from __future__ import annotations

import time
from datetime import timezone
from typing import Any, Optional

from fortress.modules.imagery.feeds.infrastructure import control_client as cc
from fortress.modules.osm.application import monitor_health as mh
from fortress.modules.osm.application import service
from fortress.modules.osm.infrastructure import store

_cache: dict[str, Any] = {"at": 0.0, "version": -1, "value": None}
CACHE_S = 8.0


def collector_facts() -> dict[str, Any]:
    """What the ingestion container says about the OSM feed: its state, its recent runs, what it could not deliver. Cached a few seconds (the screen asks every 30 s)."""
    if _cache["value"] is not None and _cache["version"] == store.VERSION[0] and time.monotonic() - _cache["at"] < CACHE_S:
        return _cache["value"]
    out: dict[str, Any] = {"collector": None, "error": None, "runs": [], "dead": None}
    if not cc.configured():
        out["error"] = "The ingestion service is not connected (GEOINT_INGEST_CONTROL_URL / GEOINT_INGEST_CONTROL_TOKEN are not set)."
    else:
        try:
            feeds = cc.call("GET", "/feeds", timeout=4.0)["feeds"]
            out["collector"] = next((f for f in feeds if f["feed"] == "osm_sync"), None)
            out["runs"] = cc.call("GET", "/runs", params={"feed": "osm_sync", "limit": 8}, timeout=4.0)["runs"]
            out["dead"] = sum(1 for d in cc.call("GET", "/dead-letters", timeout=4.0)["dead_letters"] if str(d.get("feed", "")).startswith("osm_sync"))
        except (cc.IngestionUnavailable, cc.IngestionRefused) as exc:
            out["error"] = str(getattr(exc, "detail", exc))
        except Exception as exc:  # noqa: BLE001 - a surprise from the collector is a health finding, not a broken page
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    _cache.update(at=time.monotonic(), version=store.VERSION[0], value=out)
    return out


def mail_configured() -> bool:
    try:
        return bool(getattr(service.alerts, "SMTP_HOST", "")) and bool(service.alerts.configured_alert_recipients())
    except Exception:  # noqa: BLE001
        return False


def snapshot(area_ids: Optional[list[str]] = None) -> dict[str, Any]:
    """The verdict for the areas given (None = all): {rows, facts, report}."""
    rows = store.area_health(area_ids)
    facts = collector_facts()
    report = mh.build(areas=rows, collector=facts["collector"], collector_error=facts["error"], runs=facts["runs"], dead_letters=facts["dead"],
                      quality=store.edit_quality(area_ids), mail_configured=mail_configured(), now=store.now().replace(tzinfo=timezone.utc))
    return {"rows": rows, "facts": facts, "report": report}


def overview_checks() -> list[Any]:
    """Two lines for Administration -> Overview -> System checks: the OSM monitor as a whole, and the ingestion service behind it."""
    from geoint.sdk import HealthCheckResult
    try:
        service.sync_managed_areas()
        snap = snapshot()
    except Exception as exc:  # noqa: BLE001
        return [HealthCheckResult("OSM monitor", False, f"could not be checked: {type(exc).__name__}", "error")]
    ov, facts = snap["report"]["overall"], snap["facts"]
    problems = "; ".join(ov["reasons"]) or ov["headline"]
    sev = {"ok": "info", "none": "info", "warn": "warning", "fail": "error"}[ov["status"]]
    out = [HealthCheckResult("OSM monitor", ov["status"] in ("ok", "none"), ov["headline"] if ov["status"] in ("ok", "none") else problems, sev)]
    c = facts["collector"] or {}
    out.append(HealthCheckResult("Ingestion service", facts["error"] is None and bool(c.get("configured")),
                                 "Connected" + (f"; last good OSM check {c['last_success'][:16].replace('T', ' ')} UTC" if c.get("last_success") else "") if facts["error"] is None and c.get("configured")
                                 else (facts["error"] or c.get("reason") or "The OSM feed is not set up."), "error"))
    return out
