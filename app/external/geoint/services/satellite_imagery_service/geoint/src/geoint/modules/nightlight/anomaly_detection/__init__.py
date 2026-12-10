"""Outage / surge detection: how far a night's light in a place is from its own recent normal, plus analyst-feedback calibration and accuracy review. Pure functions; the customer decides the thresholds and what to do about it."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Any, Optional, Sequence


@dataclass(frozen=True)
class Baseline:
    value: float
    nights: int


def baseline(history: Sequence[float], minimum_nights: int = 3) -> Optional[Baseline]:
    """Median of earlier observed nights. With fewer than `minimum_nights` there is no normal to compare to, so there is no verdict (no alert storm on the first days)."""
    vals = [float(v) for v in history if v is not None and v == v]
    return Baseline(median(vals), len(vals)) if len(vals) >= minimum_nights else None


def change_percent(current: float, base: float) -> Optional[float]:
    """Percent change against the baseline; None when the baseline is zero (a percentage of nothing says nothing)."""
    return None if base <= 0 else round(100.0 * (current - base) / base, 2)


MIN_CALIBRATION_LABELS = 6


def _would_trigger(row: dict[str, Any], drop_pct: float, surge_pct: float, min_obs_pct: float) -> bool:
    obs = row.get("observed_percent")
    if obs is not None and float(obs) < min_obs_pct:
        return False
    chg = row.get("change_percent")
    if chg is None:
        return False
    c = float(chg)
    if row.get("rule") == "outage":
        return drop_pct > 0 and c <= -drop_pct
    if row.get("rule") == "surge":
        return surge_pct > 0 and c >= surge_pct
    return False


def _score_replay(rows: Sequence[dict[str, Any]], drop_pct: float, surge_pct: float, min_obs_pct: float) -> dict[str, Any]:
    tp = fp = fn = tn = 0
    for r in rows:
        lbl = r.get("label")
        if lbl not in ("confirmed", "rejected"):
            continue
        fired = _would_trigger(r, drop_pct, surge_pct, min_obs_pct)
        if lbl == "confirmed":
            if fired:
                tp += 1
            else:
                fn += 1
        else:
            if fired:
                fp += 1
            else:
                tn += 1
    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
    f1 = round(2 * tp / (2 * tp + fp + fn), 4) if (2 * tp + fp + fn) > 0 else None
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "suppressed_false_alarms": tn,
    }


def _best_rule_threshold(
    rows: Sequence[dict[str, Any]],
    rule: str,
    current_val: float,
    lo: float,
    hi: float,
    step: float,
) -> float:
    sub = [r for r in rows if r.get("rule") == rule and r.get("label") in ("confirmed", "rejected") and r.get("change_percent") is not None]
    if len(sub) < 3:
        return current_val
    confirmed_vals = [abs(float(r["change_percent"])) for r in sub if r["label"] == "confirmed"]
    rejected_vals = [abs(float(r["change_percent"])) for r in sub if r["label"] == "rejected"]
    if not confirmed_vals or not rejected_vals:
        # Only rejected -> nudge threshold stricter; only confirmed -> keep current
        if not confirmed_vals and rejected_vals:
            return round(min(hi, max(current_val, max(rejected_vals) + step * 0.5)), 1)
        return current_val

    candidates = {current_val}
    v = lo
    while v <= hi + 1e-9:
        candidates.add(round(v, 1))
        v += step
    for val in confirmed_vals + rejected_vals:
        if lo <= val <= hi:
            candidates.add(round(val, 1))
        if lo <= val + 1.0 <= hi:
            candidates.add(round(val + 1.0, 1))

    best_thr = current_val
    best_score = (-1.0, -1.0, -1.0)
    for thr in sorted(candidates):
        tp = sum(1 for x in confirmed_vals if x >= thr)
        fp = sum(1 for x in rejected_vals if x >= thr)
        fn = len(confirmed_vals) - tp
        # Weighted F-beta (beta=0.85 slightly favors precision against false alarms while preserving confirmed detections)
        b2 = 0.85 ** 2
        denom = (1 + b2) * tp + b2 * fn + fp
        f_beta = ((1 + b2) * tp / denom) if denom > 0 else 0.0
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        dist_penalty = -abs(thr - current_val) / max(1.0, hi - lo)
        score = (round(f_beta, 6), round(precision, 6), dist_penalty)
        if score > best_score:
            best_score = score
            best_thr = thr
    return round(best_thr, 1)


def _best_min_observed(rows: Sequence[dict[str, Any]], current_obs: float) -> float:
    sub = [r for r in rows if r.get("label") in ("confirmed", "rejected") and r.get("observed_percent") is not None]
    if len(sub) < 4:
        return current_obs
    conf_obs = [float(r["observed_percent"]) for r in sub if r["label"] == "confirmed"]
    rej_obs = [float(r["observed_percent"]) for r in sub if r["label"] == "rejected"]
    if not conf_obs or not rej_obs or min(rej_obs) >= min(conf_obs):
        return current_obs
    best_thr = current_obs
    best_score = (-1.0, -1.0)
    for thr in range(50, 86, 5):
        tp = sum(1 for x in conf_obs if x >= thr)
        fp = sum(1 for x in rej_obs if x >= thr)
        fn = len(conf_obs) - tp
        denom = 2 * tp + fp + fn
        f1 = (2 * tp / denom) if denom > 0 else 0.0
        score = (round(f1, 6), -abs(thr - current_obs))
        if score > best_score:
            best_score = score
            best_thr = float(thr)
    return round(best_thr, 1)


def calibrate_thresholds(labeled_events: Sequence[dict[str, Any]], current_settings: dict[str, Any]) -> dict[str, Any]:
    """Recommend calibrated `drop_percent`, `surge_percent`, and `min_observed_percent` from analyst confirm/reject labels."""
    cur_drop = float(current_settings.get("drop_percent", 40.0))
    cur_surge = float(current_settings.get("surge_percent", 100.0))
    cur_obs = float(current_settings.get("min_observed_percent", 50.0))

    labeled = [r for r in labeled_events if r.get("label") in ("confirmed", "rejected")]
    confirmed = sum(1 for r in labeled if r["label"] == "confirmed")
    rejected = sum(1 for r in labeled if r["label"] == "rejected")

    new_drop = _best_rule_threshold(labeled, "outage", cur_drop, 15.0, 85.0, 5.0) if cur_drop > 0 else cur_drop
    new_surge = _best_rule_threshold(labeled, "surge", cur_surge, 30.0, 500.0, 10.0) if cur_surge > 0 else cur_surge
    new_obs = _best_min_observed(labeled, cur_obs)

    before = _score_replay(labeled, cur_drop, cur_surge, cur_obs)
    after = _score_replay(labeled, new_drop, new_surge, new_obs)

    reasons: list[str] = []
    if new_drop != cur_drop:
        reasons.append(f"Outage drop threshold {cur_drop:g}% → {new_drop:g}%")
    if new_surge != cur_surge:
        reasons.append(f"Surge threshold {cur_surge:g}% → {new_surge:g}%")
    if new_obs != cur_obs:
        reasons.append(f"Minimum seen {cur_obs:g}% → {new_obs:g}%")
    if not reasons:
        reasons.append("Current thresholds already match analyst labels best.")

    return {
        "ready": len(labeled) >= MIN_CALIBRATION_LABELS,
        "sample_count": len(labeled),
        "min_required": MIN_CALIBRATION_LABELS,
        "confirmed_count": confirmed,
        "rejected_count": rejected,
        "current": {"drop_percent": cur_drop, "surge_percent": cur_surge, "min_observed_percent": cur_obs},
        "recommended": {"drop_percent": new_drop, "surge_percent": new_surge, "min_observed_percent": new_obs},
        "changed": (new_drop, new_surge, new_obs) != (cur_drop, cur_surge, cur_obs),
        "before": before,
        "after": after,
        "rationale": reasons,
    }


def accuracy_review(
    all_events: Sequence[dict[str, Any]],
    labeled_events: Sequence[dict[str, Any]],
    current_settings: dict[str, Any],
) -> dict[str, Any]:
    """Compute overall precision, false-alarm rate, rule/level/reason breakdowns, and calibration preview."""
    labeled = [r for r in labeled_events if r.get("label") in ("confirmed", "rejected")]
    confirmed = sum(1 for r in labeled if r["label"] == "confirmed")
    rejected = sum(1 for r in labeled if r["label"] == "rejected")
    total_events = len(all_events)
    unlabeled = max(0, total_events - len(labeled))

    precision = round(100.0 * confirmed / len(labeled), 1) if labeled else None
    false_alarm_rate = round(100.0 * rejected / len(labeled), 1) if labeled else None

    by_rule: dict[str, dict[str, Any]] = {}
    for rule in ("outage", "surge"):
        sub = [r for r in labeled if r.get("rule") == rule]
        c = sum(1 for r in sub if r["label"] == "confirmed")
        rej = sum(1 for r in sub if r["label"] == "rejected")
        by_rule[rule] = {
            "total": len(sub),
            "confirmed": c,
            "rejected": rej,
            "precision": round(100.0 * c / len(sub), 1) if sub else None,
        }

    by_level: list[dict[str, Any]] = []
    for lvl in ("INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD"):
        sub = [r for r in labeled if r.get("level") == lvl]
        if not sub:
            continue
        c = sum(1 for r in sub if r["label"] == "confirmed")
        rej = sum(1 for r in sub if r["label"] == "rejected")
        by_level.append({
            "level": lvl,
            "total": len(sub),
            "confirmed": c,
            "rejected": rej,
            "precision": round(100.0 * c / len(sub), 1),
        })

    reason_counts: dict[str, int] = {}
    for r in labeled:
        if r["label"] == "rejected":
            key = (r.get("reason") or "unspecified").strip() or "unspecified"
            reason_counts[key] = reason_counts.get(key, 0) + 1

    calibration = calibrate_thresholds(labeled, current_settings)

    return {
        "total_events": total_events,
        "total_labeled": len(labeled),
        "unlabeled": unlabeled,
        "confirmed": confirmed,
        "rejected": rejected,
        "precision_percent": precision,
        "false_alarm_rate_percent": false_alarm_rate,
        "by_rule": by_rule,
        "by_level": by_level,
        "rejection_reasons": [{"reason": k, "count": v} for k, v in sorted(reason_counts.items(), key=lambda x: -x[1])],
        "calibration": calibration,
    }
