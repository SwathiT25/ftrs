"""Settings and alert rules of night-light monitoring. Pure functions, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

DEFAULTS: dict[str, Any] = {
    "enabled": True,                  # master switch (a place is still only watched when it is switched on)
    "alert_enabled": True,
    "drop_percent": 40.0,             # outage: alert when a place's light falls at least this far below its own recent normal (0 = off)
    "surge_percent": 100.0,           # surge: alert when it rises at least this far above (0 = off)
    "min_observed_percent": 50.0,     # a night where less of the place carried usable light than this is not trusted (cloud, moon): no verdict, never an alert
    "baseline_days": 14,              # the normal is the median of the place's observed nights in this many earlier days
    "min_baseline_nights": 3,         # fewer earlier nights than this = no normal yet = no verdict
    "min_baseline_radiance": 1.0,     # a normal under this (nW/cm2/sr) is too dim for a percentage to mean anything
    "alert_recent_days": 3,           # a night older than this is history (a back-fill or late delivery), never an alert
}
_BOUNDS = {"drop_percent": (0.0, 100.0), "surge_percent": (0.0, 10000.0), "min_observed_percent": (0.0, 100.0), "baseline_days": (3, 90), "min_baseline_nights": (1, 60),
           "min_baseline_radiance": (0.0, 1000.0), "alert_recent_days": (0, 60)}
_BOOLS = ("enabled", "alert_enabled")


class BadSetting(ValueError):
    pass


def clean_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a settings patch: unknown keys and out-of-range values are refused with a sentence and nothing is half-saved."""
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in DEFAULTS:
            raise BadSetting(f"Unknown setting: {key}")
        if key in _BOOLS:
            if not isinstance(value, bool):
                raise BadSetting(f"{key} must be true or false")
            out[key] = value
            continue
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise BadSetting(f"{key} must be a number") from exc
        lo, hi = _BOUNDS[key]
        if not lo <= number <= hi:
            raise BadSetting(f"{key} must be between {lo:g} and {hi:g}")
        out[key] = int(number) if isinstance(DEFAULTS[key], int) else number
    return out


def parse_stored(raw: dict[str, str]) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key, text in raw.items():
        if key not in DEFAULTS:
            continue
        try:
            out[key] = (text == "true") if key in _BOOLS else (int(float(text)) if isinstance(DEFAULTS[key], int) else float(text))
        except ValueError:
            pass
    return out


@dataclass(frozen=True)
class Verdict:
    rule: str               # outage | surge
    text: str


def evaluate(judgement: Optional[dict[str, Any]], s: dict[str, Any]) -> list[Verdict]:
    """What a night means for one place. `judgement` is the engine's comparison with the place's own normal; None (not enough history, or an untrustworthy night) = no verdict."""
    if not judgement or judgement.get("change_percent") is None:
        return []
    if float(judgement["baseline"]) < float(s["min_baseline_radiance"]):
        return []
    change = float(judgement["change_percent"])
    out: list[Verdict] = []
    drop, surge = float(s["drop_percent"]), float(s["surge_percent"])
    if drop > 0 and change <= -drop:
        out.append(Verdict("outage", f"light fell {abs(change):.0f}% below normal ({judgement['mean']:.2f} against {judgement['baseline']:.2f} nW/cm2/sr over {judgement['baseline_nights']} earlier nights)"))
    if surge > 0 and change >= surge:
        out.append(Verdict("surge", f"light rose {change:.0f}% above normal ({judgement['mean']:.2f} against {judgement['baseline']:.2f} nW/cm2/sr over {judgement['baseline_nights']} earlier nights)"))
    return out


def title_of(place: str, verdict: Verdict, change: float) -> str:
    return f"Night light · {place} · {'outage' if verdict.rule == 'outage' else 'surge'} {change:+.0f}%"


# ---------------------------------------------------------------------------- Intelligence Hub classification & analytics
THREAT_LEVELS = ("INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD")
_LEVEL_RANK = {"INFO": 1, "AVERAGE": 2, "HIGH": 3, "FLOOD": 4, "BLACKOUT": 5}


def classify_level(
    rule: str,
    mean: Optional[float],
    baseline: Optional[float],
    peak: Optional[float],
    change_percent: Optional[float],
    prior_count: int = 0,
) -> str:
    """Map an outage/surge event onto the five JPSS Intelligence Hub threat levels.

    BLACKOUT : severe region-wide drop (<= -75% from normal)
    FLOOD    : region-wide surge >= 3x usual (>= +200%)
    HIGH     : peak >= 3x usual or >= 2 prior alerts in the streak
    AVERAGE  : moderate/escalated anomaly (>= 1.5x or <= -55% or 1 prior alert)
    INFO     : initial / mild anomaly
    """
    chg = float(change_percent or 0.0)
    base = float(baseline) if baseline and baseline > 0 else None
    mean_ratio = (float(mean) / base) if (base and mean is not None) else None
    peak_ratio = (float(peak) / base) if (base and peak is not None) else None

    if rule == "outage":
        if chg <= -75.0 or (mean_ratio is not None and mean_ratio <= 0.25):
            return "BLACKOUT"
        if chg <= -55.0 or prior_count >= 1:
            return "AVERAGE"
        return "INFO"

    if (mean_ratio is not None and mean_ratio >= 3.0) or chg >= 200.0:
        return "FLOOD"
    if (peak_ratio is not None and peak_ratio >= 3.0) or prior_count >= 2:
        return "HIGH"
    if (mean_ratio is not None and mean_ratio >= 1.5) or chg >= 100.0 or prior_count >= 1:
        return "AVERAGE"
    return "INFO"


def confidence_for(observed_percent: Optional[float], baseline_nights: int = 0) -> str:
    obs = float(observed_percent or 0.0)
    if obs >= 80.0 and baseline_nights >= 5:
        return "HIGH"
    if obs >= 50.0:
        return "MEDIUM"
    return "LOW"


def cause_for(rule: str, level: str, observed_percent: Optional[float], satellite: Optional[str]) -> str:
    sat = (satellite or "").upper().replace("NOAA", "NOAA-")
    obs = f"{float(observed_percent):.0f}% region seen" if observed_percent is not None else "coverage unknown"
    if level == "BLACKOUT":
        desc = "Severe region-wide drop (≥75% below normal)"
    elif level == "FLOOD":
        desc = "Region-wide surge (≥3× usual brightness)"
    elif level == "HIGH":
        desc = "Critical peak spike (≥3× normal or repeated surge)"
    elif level == "AVERAGE":
        desc = "Escalated outage (≥55% below normal)" if rule == "outage" else "Moderate surge (1.5×–3× normal)"
    else:
        desc = "Initial light drop against baseline" if rule == "outage" else "Initial light surge against baseline"
    return f"{desc} · {obs}" + (f" · {sat}" if sat else "")


def _median(vals: list[float]) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    m = len(s) // 2
    return s[m] if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def build_change_hub(
    regions: list[dict[str, Any]],
    events: list[dict[str, Any]],
    stats: list[dict[str, Any]],
    nights: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    include_resolved: bool = True,
    level_filter: Optional[str] = None,
    region_id_filter: Optional[int] = None,
    search: Optional[str] = None,
    feedback_by_event: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Assemble the complete Intelligence Hub payload from regions, events, stored stats and settings."""
    min_obs = float(settings.get("min_observed_percent", DEFAULTS["min_observed_percent"]))
    min_base_n = int(settings.get("min_baseline_nights", DEFAULTS["min_baseline_nights"]))
    min_base_rad = float(settings.get("min_baseline_radiance", DEFAULTS["min_baseline_radiance"]))
    drop_pct = float(settings.get("drop_percent", DEFAULTS["drop_percent"]))
    surge_pct = float(settings.get("surge_percent", DEFAULTS["surge_percent"]))

    region_by_id = {int(r["region_id"]): r for r in regions}
    stats_by_region: dict[int, dict[str, dict[str, Any]]] = {}
    for row in stats:
        rid = int(row["location_id"])
        if rid not in region_by_id:
            continue
        by_day = stats_by_region.setdefault(rid, {})
        prev = by_day.get(row["date"])
        # Keep the observation with more observed cells (tie-break: noaa21)
        if prev is None or (row["observed_cells"], row["satellite"] == "noaa21") > (prev["observed_cells"], prev["satellite"] == "noaa21"):
            by_day[row["date"]] = row

    ordered_stats: dict[int, list[dict[str, Any]]] = {
        rid: [by_day[d] for d in sorted(by_day)] for rid, by_day in stats_by_region.items()
    }

    # Index events chronologically per region so we can determine NEW / ESCALATED / PERSISTENT / RESOLVED
    events_chron = sorted(
        [e for e in events if int(e["location_id"]) in region_by_id],
        key=lambda e: (e["date"], int(e["location_id"]), e["rule"]),
    )
    prior_by_region: dict[int, list[dict[str, Any]]] = {}
    enriched_events: list[dict[str, Any]] = []

    for ev in events_chron:
        rid = int(ev["location_id"])
        reg = region_by_id[rid]
        day = ev["date"]
        st = stats_by_region.get(rid, {}).get(day)
        peak = float(st["max"]) if st and st.get("max") is not None else ev.get("mean")
        mean = ev.get("mean") if ev.get("mean") is not None else (st.get("mean") if st else None)
        base = ev.get("baseline")
        prior = prior_by_region.get(rid, [])
        level = classify_level(ev["rule"], mean, base, peak, ev.get("change_percent"), len(prior))
        prev_rank = _LEVEL_RANK.get(prior[-1]["level"], 0) if prior else 0
        if not prior:
            status = "NEW"
        elif _LEVEL_RANK.get(level, 0) > prev_rank:
            status = "ESCALATED"
        else:
            status = "PERSISTENT"

        # Check if subsequent trusted observed nights on this region returned to normal
        later_trusted = [
            s for s in ordered_stats.get(rid, [])
            if s["date"] > day and float(s.get("observed_percent") or 0.0) >= min_obs and s.get("mean") is not None
        ]
        resolved_row = None
        if later_trusted and base and base >= min_base_rad:
            for ls in later_trusted:
                chg_now = 100.0 * (float(ls["mean"]) - float(base)) / float(base)
                in_outage = drop_pct > 0 and chg_now <= -drop_pct
                in_surge = surge_pct > 0 and chg_now >= surge_pct
                if not in_outage and not in_surge:
                    resolved_row = ls
                    break

        is_resolved = resolved_row is not None
        mult = round(float(peak) / float(base), 2) if (peak is not None and base and base > 0) else (
            round(float(mean) / float(base), 2) if (mean is not None and base and base > 0) else None
        )
        base_nights_count = sum(
            1 for s in ordered_stats.get(rid, [])
            if s["date"] < day and float(s.get("observed_percent") or 0.0) >= min_obs and s.get("mean") is not None
        )
        sat = st.get("satellite") if st else None
        obs_pct = ev.get("observed_percent") if ev.get("observed_percent") is not None else (st.get("observed_percent") if st else None)
        row_obj = {
            "event_id": ev["event_id"],
            "region_id": rid,
            "region": reg["name"],
            "date": day,
            "rule": ev["rule"],
            "level": level,
            "status": "RESOLVED" if is_resolved else status,
            "raw_status": status,
            "resolved": is_resolved,
            "resolved_date": resolved_row["date"] if resolved_row else None,
            "resolved_mean_nw": round(float(resolved_row["mean"]), 3) if resolved_row and resolved_row.get("mean") is not None else None,
            "observed_peak_nw": round(float(peak), 3) if peak is not None else None,
            "observed_mean_nw": round(float(mean), 3) if mean is not None else None,
            "normal_baseline_nw": round(float(base), 3) if base is not None else None,
            "multiplier": mult,
            "change_percent": round(float(ev["change_percent"]), 2) if ev.get("change_percent") is not None else None,
            "observed_percent": round(float(obs_pct), 1) if obs_pct is not None else None,
            "total_cells": int(st["total_cells"]) if st else 0,
            "observed_cells": int(st["observed_cells"]) if st else 0,
            "satellite": sat,
            "confidence": confidence_for(obs_pct, base_nights_count),
            "cause": cause_for(ev["rule"], level, obs_pct, sat),
            "lat": reg["lat"],
            "lon": reg["lon"],
            "alert_id": ev.get("alert_id"),
            "feedback": (feedback_by_event or {}).get(ev["event_id"]),
        }
        prior_by_region.setdefault(rid, []).append(row_obj)
        enriched_events.append(row_obj)

    active_all = [e for e in enriched_events if not e["resolved"]]
    resolved_all = [e for e in enriched_events if e["resolved"]]

    # KPIs reflect all active/resolved events visible to the caller before UI table search/chip narrowing
    kpi_counts = {lvl.lower(): sum(1 for e in active_all if e["level"] == lvl) for lvl in THREAT_LEVELS}
    latest_night = nights[0]["date"] if nights else None

    # Apply dashboard filters (level, region_id, search)
    q = (search or "").strip().lower()
    lvl_want = level_filter.upper() if level_filter and level_filter.upper() in THREAT_LEVELS else None

    def matches(e: dict[str, Any]) -> bool:
        if lvl_want and e["level"] != lvl_want:
            return False
        if region_id_filter is not None and e["region_id"] != region_id_filter:
            return False
        if q and q not in e["region"].lower() and q not in e["level"].lower() and q not in e["date"].lower() and q not in e["cause"].lower():
            return False
        return True

    active_filtered = sorted([e for e in active_all if matches(e)], key=lambda e: (e["date"], _LEVEL_RANK.get(e["level"], 0)), reverse=True)
    resolved_filtered = sorted([e for e in resolved_all if matches(e)], key=lambda e: (e["date"], _LEVEL_RANK.get(e["level"], 0)), reverse=True)

    # Scatter plot (Usual vs Peak): every measured region so the scatter plot is rich even with 0 events,
    # while highlighting regions with active alerts in their highest active threat level.
    active_by_region: dict[int, list[dict[str, Any]]] = {}
    for e in active_all:
        active_by_region.setdefault(e["region_id"], []).append(e)

    scatter: list[dict[str, Any]] = []
    for r in regions:
        rid = int(r["region_id"])
        pts = ordered_stats.get(rid, [])
        if not pts:
            continue
        trusted_means = [float(p["mean"]) for p in pts if p.get("mean") is not None and float(p.get("observed_percent") or 0.0) >= min_obs]
        all_means = [float(p["mean"]) for p in pts if p.get("mean") is not None]
        usual = _median(trusted_means[:-1] if len(trusted_means) > min_base_n else trusted_means) or _median(all_means)
        latest_pt = pts[-1]
        peaks = [float(p["max"]) for p in pts if p.get("max") is not None]
        peak_val = float(latest_pt["max"]) if latest_pt.get("max") is not None else (max(peaks) if peaks else None)
        reg_alerts = active_by_region.get(rid, [])
        worst_level = max((a["level"] for a in reg_alerts), key=lambda lv: _LEVEL_RANK.get(lv, 0), default="NORMAL")
        latest_mean = float(latest_pt["mean"]) if latest_pt.get("mean") is not None else None
        chg = round(100.0 * (latest_mean - usual) / usual, 2) if (latest_mean is not None and usual and usual > 0) else None
        if region_id_filter is not None and rid != region_id_filter:
            continue
        if q and q not in r["name"].lower() and q not in worst_level.lower():
            continue
        if usual is None or peak_val is None or usual <= 0 or peak_val <= 0:
            continue
        scatter.append({
            "region_id": rid,
            "name": r["name"],
            "kind": r["kind"],
            "watched": bool(r["watched"]),
            "lat": r["lat"],
            "lon": r["lon"],
            "usual_nw": round(usual, 3),
            "peak_nw": round(peak_val, 3),
            "latest_mean_nw": round(latest_mean, 3) if latest_mean is not None else None,
            "latest_date": latest_pt["date"],
            "observed_percent": latest_pt.get("observed_percent"),
            "change_percent": chg,
            "level": worst_level,
            "active_alerts": len(reg_alerts),
        })

    # Region ranking: stacked by level
    ranking_pool = active_all + (resolved_all if include_resolved else [])
    rank_map: dict[int, dict[str, Any]] = {}
    for e in ranking_pool:
        if lvl_want and e["level"] != lvl_want:
            continue
        if q and q not in e["region"].lower() and q not in e["level"].lower():
            continue
        rid = e["region_id"]
        entry = rank_map.setdefault(rid, {
            "region_id": rid,
            "name": e["region"],
            "watched": bool(region_by_id[rid]["watched"]),
            "total": 0,
            "info": 0,
            "average": 0,
            "high": 0,
            "blackout": 0,
            "flood": 0,
            "max_abs_change": 0.0,
            "worst_level": "INFO",
        })
        entry["total"] += 1
        entry[e["level"].lower()] += 1
        entry["max_abs_change"] = max(entry["max_abs_change"], abs(float(e["change_percent"] or 0.0)))
        if _LEVEL_RANK.get(e["level"], 0) > _LEVEL_RANK.get(entry["worst_level"], 0):
            entry["worst_level"] = e["level"]

    ranking = sorted(
        rank_map.values(),
        key=lambda x: (_LEVEL_RANK.get(x["worst_level"], 0), x["total"], x["max_abs_change"]),
        reverse=True,
    )

    # Per-night activity chart: new / escalated / faded
    night_dates = sorted({n["date"] for n in nights} | {e["date"] for e in enriched_events} | {e["resolved_date"] for e in resolved_all if e["resolved_date"]})
    act_map: dict[str, dict[str, Any]] = {
        d: {"date": d, "new": 0, "escalated": 0, "faded": 0, "blackout": 0, "flood": 0, "total": 0}
        for d in night_dates
    }
    for e in enriched_events:
        if region_id_filter is not None and e["region_id"] != region_id_filter:
            continue
        if lvl_want and e["level"] != lvl_want:
            continue
        row = act_map.setdefault(e["date"], {"date": e["date"], "new": 0, "escalated": 0, "faded": 0, "blackout": 0, "flood": 0, "total": 0})
        if e["raw_status"] == "NEW":
            row["new"] += 1
        else:
            row["escalated"] += 1
        if e["level"] == "BLACKOUT":
            row["blackout"] += 1
        elif e["level"] == "FLOOD":
            row["flood"] += 1
        row["total"] += 1
        if e["resolved"] and e["resolved_date"]:
            faded_row = act_map.setdefault(e["resolved_date"], {"date": e["resolved_date"], "new": 0, "escalated": 0, "faded": 0, "blackout": 0, "flood": 0, "total": 0})
            faded_row["faded"] += 1
    activity = [act_map[d] for d in sorted(act_map)]

    radar = build_spike_radar(regions, active_all, resolved_all, ordered_stats, latest_night)

    return {
        "kpis": {
            "active_total": len(active_all),
            **kpi_counts,
            "resolved": len(resolved_all),
            "watched_regions": sum(1 for r in regions if r.get("watched")),
            "measured_regions": len(ordered_stats),
            "latest_night": latest_night,
        },
        "scatter": scatter,
        "ranking": ranking,
        "activity": activity,
        "active_alerts": active_filtered,
        "resolved_alerts": resolved_filtered,
        "spike_radar": radar,
    }


def build_spike_radar(
    regions: list[dict[str, Any]],
    active_alerts: list[dict[str, Any]],
    resolved_alerts: list[dict[str, Any]],
    ordered_stats: dict[int, list[dict[str, Any]]],
    latest_night: Optional[str],
    region_id: Optional[int] = None,
) -> dict[str, Any]:
    """Summarize active threat telemetry for the Spike-Radar banner (workspace-wide or single region)."""
    pool = [a for a in active_alerts if region_id is None or a["region_id"] == region_id]
    res_pool = [a for a in resolved_alerts if region_id is None or a["region_id"] == region_id]
    moderate = sum(1 for a in pool if a["level"] in ("INFO", "AVERAGE"))
    critical_surge = sum(1 for a in pool if a["level"] in ("HIGH", "FLOOD"))
    blackout = sum(1 for a in pool if a["level"] == "BLACKOUT")
    if blackout > 0:
        status = "BLACKOUT"
    elif critical_surge > 0:
        status = "CRITICAL"
    elif moderate > 0:
        status = "ELEVATED"
    else:
        status = "CLEAR"
    top_alerts = sorted(pool, key=lambda a: (_LEVEL_RANK.get(a["level"], 0), abs(float(a["change_percent"] or 0.0))), reverse=True)[:5]
    return {
        "status": status,
        "latest_night": latest_night,
        "counts": {
            "active": len(pool),
            "moderate": moderate,
            "critical_surge": critical_surge,
            "blackout": blackout,
            "resolved": len(res_pool),
        },
        "regions_scanned": len(ordered_stats) if region_id is None else (1 if region_id in ordered_stats else 0),
        "watched_regions": sum(1 for r in regions if r.get("watched")) if region_id is None else (1 if any(int(r["region_id"]) == region_id and r.get("watched") for r in regions) else 0),
        "top_alerts": [
            {
                "region_id": a["region_id"],
                "region": a["region"],
                "date": a["date"],
                "level": a["level"],
                "status": a["status"],
                "change_percent": a["change_percent"],
                "observed_peak_nw": a["observed_peak_nw"],
                "normal_baseline_nw": a["normal_baseline_nw"],
            }
            for a in top_alerts
        ],
    }
