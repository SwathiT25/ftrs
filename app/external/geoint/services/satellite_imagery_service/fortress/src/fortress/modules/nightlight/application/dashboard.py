"""Intelligence Hub dashboard and spike-radar telemetry for night-light change detection.

Aggregates stored region statistics (`nightlight_place_stats`), outage/surge events (`monitoring_nightlight_events`),
night metadata, and alert rules into the dashboard views (KPIs, usual-vs-peak scatter, region ranking, per-night activity,
active anomaly register, resolved baseline log, spike-radar summary, and CSV export), scoped to the caller's visible regions.
"""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import Any, Optional

from geoint.sdk import scope
from geoint.sdk.core import nightlight as engine

from fortress.modules.nightlight.domain import rules
from fortress.modules.nightlight.infrastructure import region_access, regions, store

FEEDBACK_REASONS = ("true_outage", "true_surge", "cloud_artifact", "moonlight_glare", "festival_lights", "sensor_noise", "other")


def _load_hub_inputs(days: int = 90) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    visible_regs = region_access.filter_regions(regions.all_regions())
    allowed_ids = {int(r["region_id"]) for r in visible_regs}
    all_events, _ = store.events(limit=5000, offset=0)
    visible_events = [e for e in all_events if int(e["location_id"]) in allowed_ids]
    nights = engine.dates()
    since: Optional[date] = None
    if days > 0 and nights:
        newest = date.fromisoformat(nights[0]["date"])
        since = newest - timedelta(days=days - 1)
    stats = [s for s in engine.all_stats(since=since) if int(s["location_id"]) in allowed_ids]
    settings = store.get_settings()
    return visible_regs, visible_events, stats, nights, settings


def change_hub(
    *,
    include_resolved: bool = True,
    level: Optional[str] = None,
    region_id: Optional[int] = None,
    search: Optional[str] = None,
    days: int = 90,
) -> dict[str, Any]:
    """Return the full Intelligence Hub payload scoped to the caller's visible regions."""
    visible_regs, visible_events, stats, nights, settings = _load_hub_inputs(days=days)
    if region_id is not None and not region_access.region_visible(region_id):
        raise LookupError("Area not found")
    fb = store.feedback_map()
    return rules.build_change_hub(
        visible_regs,
        visible_events,
        stats,
        nights,
        settings,
        include_resolved=include_resolved,
        level_filter=level,
        region_id_filter=region_id,
        search=search,
        feedback_by_event=fb,
    )


def spike_radar(region_id: Optional[int] = None, days: int = 90) -> dict[str, Any]:
    """Return Spike-Radar telemetry across all visible regions or for a single region."""
    if region_id is not None and not region_access.region_visible(region_id):
        raise LookupError("Area not found")
    hub = change_hub(include_resolved=True, region_id=region_id, days=days)
    if region_id is None:
        return hub["spike_radar"]
    # Recompute single-region radar cleanly from the region-scoped active/resolved rows
    visible_regs, visible_events, stats, nights, settings = _load_hub_inputs(days=days)
    ordered = {region_id: [s for s in stats if int(s["location_id"]) == region_id]}
    latest_night = nights[0]["date"] if nights else None
    return rules.build_spike_radar(
        visible_regs,
        hub["active_alerts"],
        hub["resolved_alerts"],
        ordered if ordered[region_id] else {},
        latest_night,
        region_id=region_id,
    )


def export_csv(
    *,
    tab: str = "active",
    level: Optional[str] = None,
    region_id: Optional[int] = None,
    search: Optional[str] = None,
    days: int = 90,
) -> bytes:
    """Serialize the Active Anomaly Register or Resolved Baseline Log as UTF-8 CSV."""
    hub = change_hub(include_resolved=True, level=level, region_id=region_id, search=search, days=days)
    rows = hub["resolved_alerts"] if tab == "resolved" else hub["active_alerts"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Date", "Region", "Threat Level", "Status", "Rule",
        "Observed Peak (nW/cm2/sr)", "Observed Mean (nW/cm2/sr)", "Normal Baseline (nW/cm2/sr)",
        "Multiplier", "Change (%)", "Seen (%)", "Satellite", "Confidence", "Cause",
        "Resolved Date", "Resolved Mean (nW/cm2/sr)",
    ])
    for r in rows:
        writer.writerow([
            r["date"], r["region"], r["level"], r["status"], r["rule"],
            r["observed_peak_nw"], r["observed_mean_nw"], r["normal_baseline_nw"],
            r["multiplier"], r["change_percent"], r["observed_percent"],
            r["satellite"] or "", r["confidence"], r["cause"],
            r["resolved_date"] or "", r["resolved_mean_nw"] if r["resolved_mean_nw"] is not None else "",
        ])
    return buf.getvalue().encode("utf-8")


def submit_feedback(event_id: str, label: str, reason: Optional[str] = None, note: str = "") -> dict[str, Any]:
    """Record or clear an analyst's confirm/reject label on a detected night-light event."""
    if label not in ("confirmed", "rejected", ""):
        raise ValueError("label must be confirmed, rejected, or empty")
    if reason and reason not in FEEDBACK_REASONS:
        raise ValueError(f"Unknown feedback reason: {reason}")
    hub = change_hub(include_resolved=True, days=0)
    match = next((r for r in hub["active_alerts"] + hub["resolved_alerts"] if r["event_id"] == event_id), None)
    if not match:
        raise LookupError("Alert event not found")
    actor = scope.current_actor("api") or "api"
    saved = store.set_feedback(
        event_id,
        int(match["region_id"]),
        date.fromisoformat(match["date"]),
        match["rule"],
        match["level"],
        label,
        reason,
        note,
        change_percent=match.get("change_percent"),
        mean=match.get("observed_mean_nw"),
        baseline=match.get("normal_baseline_nw"),
        observed_percent=match.get("observed_percent"),
        actor=actor,
    )
    return {"event_id": event_id, "feedback": saved}


def calibration_overview(days: int = 365) -> dict[str, Any]:
    """Return accuracy review metrics, recommended threshold calibration, calibration history, and recent feedback log."""
    hub = change_hub(include_resolved=True, days=days)
    all_events = hub["active_alerts"] + hub["resolved_alerts"]
    visible_ids = {int(r["region_id"]) for r in region_access.filter_regions(regions.all_regions())}
    fb_rows = [f for f in store.list_feedback(limit=500) if int(f["region_id"]) in visible_ids]
    settings = store.get_settings()
    review = engine.accuracy_review(all_events, fb_rows, settings)
    return {
        **review,
        "settings": settings,
        "reasons": list(FEEDBACK_REASONS),
        "feedback_log": fb_rows[:100],
        "history": store.recent_calibrations(20),
    }


def apply_calibration(
    *,
    drop_percent: float,
    surge_percent: float,
    min_observed_percent: float,
    notes: str = "",
) -> dict[str, Any]:
    """Validate and apply calibrated thresholds, recording an audit snapshot with before/after precision."""
    old_settings = store.get_settings()
    overview = calibration_overview()
    cal = overview["calibration"]
    new_settings = store.set_settings({
        "drop_percent": drop_percent,
        "surge_percent": surge_percent,
        "min_observed_percent": min_observed_percent,
    })
    store.record_calibration(
        actor=scope.current_actor("api") or "api",
        sample_count=int(cal["sample_count"]),
        confirmed_count=int(cal["confirmed_count"]),
        rejected_count=int(cal["rejected_count"]),
        precision_before=cal["before"]["precision"],
        precision_after=cal["after"]["precision"],
        old_settings=old_settings,
        new_settings=new_settings,
        applied=True,
        notes=notes,
    )
    return calibration_overview()
