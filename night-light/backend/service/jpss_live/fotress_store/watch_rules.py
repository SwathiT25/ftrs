"""The rules of watching a place: settings, the place's own "normal", outage / surge verdicts, threat level, and how well the rules agree with a reviewer's confirm / reject labels.

Pure functions, no I/O, no database. Ported from Fotress (geoint `anomaly_detection` and fortress `nightlight/domain/rules.py`) and trimmed:
settings and verdicts are the same; the five threat levels are kept; calibration is a recommendation computed on demand (Fotress also stores each applied calibration; not needed here).
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Any, Optional, Sequence

# Brightness classes, nW/cm2/sr: the same everywhere in the ui (Low 0.5 to <5, Average 5 to <30, High >= 30). Under VALID_MIN a cell counts as "no light seen", not as darkness.
VALID_MIN, LOW_MAX, AVERAGE_MAX = 0.5, 5.0, 30.0

DEFAULTS: dict[str, Any] = {
    "enabled": True,                  # master switch (a place is still only judged when it is switched on)
    "drop_percent": 40.0,             # outage: the place's light fell at least this far below its own recent normal (0 = rule off)
    "surge_percent": 100.0,           # surge: it rose at least this far above (0 = rule off)
    "min_observed_percent": 50.0,     # a night where less of the place carried usable light than this is NOT trusted (cloud, moon): no verdict, never an alert
    "baseline_days": 14,              # the normal = median of the place's observed nights in this many earlier days
    "min_baseline_nights": 3,         # fewer earlier nights than this = no normal yet = no verdict (no alert storm on the first days)
    "min_baseline_radiance": 1.0,     # a normal dimmer than this is too dim for a percentage to mean anything
    "alert_recent_days": 3,           # a night older than this is history (a back-fill): its numbers and events are stored, but it raises no alert
}
_BOUNDS = {"drop_percent": (0.0, 100.0), "surge_percent": (0.0, 10000.0), "min_observed_percent": (0.0, 100.0), "baseline_days": (3, 90), "min_baseline_nights": (1, 60),
           "min_baseline_radiance": (0.0, 1000.0), "alert_recent_days": (0, 60)}
_BOOLS = ("enabled",)


class BadSetting(ValueError):
    pass


def clean_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a settings patch: an unknown key or out-of-range value is refused with a sentence and nothing is half-saved."""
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
class Baseline:
    value: float
    nights: int


def baseline(history: Sequence[Optional[float]], minimum_nights: int = 3) -> Optional[Baseline]:
    """Median of the earlier observed nights; with fewer than `minimum_nights` there is no normal to compare to."""
    vals = [float(v) for v in history if v is not None and v == v]
    return Baseline(median(vals), len(vals)) if len(vals) >= minimum_nights else None


def change_percent(current: float, base: float) -> Optional[float]:
    """Percent change against the normal; None when the normal is zero (a percentage of nothing says nothing)."""
    return None if base <= 0 else round(100.0 * (current - base) / base, 2)


def judge(today: Optional[dict[str, Any]], earlier: Sequence[dict[str, Any]], s: dict[str, Any]) -> Optional[dict[str, Any]]:
    """How a night compares with the place's own recent normal. `today` / `earlier` are place-stat rows ({mean, observed_percent}). None = no verdict:
    the night is not trusted (too little of the place was seen), or there is not enough history yet."""
    floor = float(s["min_observed_percent"])
    if not today or today.get("mean") is None or float(today.get("observed_percent") or 0.0) < floor:
        return None
    base = baseline([r["mean"] for r in earlier if r.get("mean") is not None and float(r.get("observed_percent") or 0.0) >= floor], int(s["min_baseline_nights"]))
    if not base:
        return None
    return {"mean": today["mean"], "max": today.get("max"), "baseline": round(base.value, 4), "baseline_nights": base.nights,
            "change_percent": change_percent(float(today["mean"]), base.value), "observed_percent": today.get("observed_percent")}


@dataclass(frozen=True)
class Verdict:
    rule: str               # outage | surge
    text: str


def evaluate(j: Optional[dict[str, Any]], s: dict[str, Any]) -> list[Verdict]:
    """What a judged night means for the place: [] (normal / no verdict), an outage, or a surge."""
    if not j or j.get("change_percent") is None or float(j["baseline"]) < float(s["min_baseline_radiance"]):
        return []
    change, out = float(j["change_percent"]), []
    note = f"({j['mean']:.2f} against {j['baseline']:.2f} nW/cm2/sr over {j['baseline_nights']} earlier nights)"
    if float(s["drop_percent"]) > 0 and change <= -float(s["drop_percent"]):
        out.append(Verdict("outage", f"light fell {abs(change):.0f}% below normal {note}"))
    if float(s["surge_percent"]) > 0 and change >= float(s["surge_percent"]):
        out.append(Verdict("surge", f"light rose {change:.0f}% above normal {note}"))
    return out


THREAT_LEVELS = ("INFO", "AVERAGE", "HIGH", "FLOOD", "BLACKOUT")


def classify_level(rule: str, mean: Optional[float], base: Optional[float], peak: Optional[float], change: Optional[float], prior_count: int = 0) -> str:
    """The five threat levels: BLACKOUT (<= -75% or mean <= 1/4 of normal), FLOOD (>= +200% or mean >= 3x), HIGH (peak >= 3x normal or >= 2 earlier alerts),
    AVERAGE (<= -55%, >= +100%, mean >= 1.5x, or one earlier alert), else INFO. `prior_count` = alerts this place already raised on the nights just before."""
    chg = float(change or 0.0)
    b = float(base) if base and base > 0 else None
    mean_ratio = (float(mean) / b) if (b and mean is not None) else None
    peak_ratio = (float(peak) / b) if (b and peak is not None) else None
    if rule == "outage":
        if chg <= -75.0 or (mean_ratio is not None and mean_ratio <= 0.25):
            return "BLACKOUT"
        return "AVERAGE" if (chg <= -55.0 or prior_count >= 1) else "INFO"
    if (mean_ratio is not None and mean_ratio >= 3.0) or chg >= 200.0:
        return "FLOOD"
    if (peak_ratio is not None and peak_ratio >= 3.0) or prior_count >= 2:
        return "HIGH"
    return "AVERAGE" if ((mean_ratio is not None and mean_ratio >= 1.5) or chg >= 100.0 or prior_count >= 1) else "INFO"


# ------------------------------------------------------------------------------------------------ accuracy and calibration from reviewer labels
MIN_CALIBRATION_LABELS = 6


def would_trigger(row: dict[str, Any], drop: float, surge: float, min_obs: float) -> bool:
    obs, chg = row.get("observed_percent"), row.get("change_percent")
    if (obs is not None and float(obs) < min_obs) or chg is None:
        return False
    c = float(chg)
    return (row.get("rule") == "outage" and drop > 0 and c <= -drop) or (row.get("rule") == "surge" and surge > 0 and c >= surge)


def score(rows: Sequence[dict[str, Any]], drop: float, surge: float, min_obs: float) -> dict[str, Any]:
    """Replay the labelled events under a set of thresholds: how many confirmed ones it keeps (tp) / misses (fn), how many rejected ones it still raises (fp) / suppresses (tn)."""
    tp = fp = fn = tn = 0
    for r in rows:
        fired = would_trigger(r, drop, surge, min_obs)
        if r["label"] == "confirmed":
            tp, fn = tp + fired, fn + (not fired)
        else:
            fp, tn = fp + fired, tn + (not fired)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": round(tp / (tp + fp), 4) if tp + fp else None, "recall": round(tp / (tp + fn), 4) if tp + fn else None}


def _best_threshold(rows: Sequence[dict[str, Any]], rule: str, current: float, lo: float, hi: float, step: float) -> float:
    sub = [r for r in rows if r["rule"] == rule and r.get("change_percent") is not None]
    good = [abs(float(r["change_percent"])) for r in sub if r["label"] == "confirmed"]
    bad = [abs(float(r["change_percent"])) for r in sub if r["label"] == "rejected"]
    if len(sub) < 3:
        return current
    if not good:                                                          # only false alarms: be stricter than the strongest of them
        return round(min(hi, max(current, max(bad) + step * 0.5)), 1)
    if not bad:
        return current
    cands = {current} | {round(lo + i * step, 1) for i in range(int((hi - lo) / step) + 1)} | {round(v, 1) for v in good + bad if lo <= v <= hi}
    best, best_key = current, (-1.0, -1.0, -1.0)
    for thr in sorted(cands):
        tp, fp = sum(x >= thr for x in good), sum(x >= thr for x in bad)
        fn, b2 = len(good) - tp, 0.85 ** 2                                # F-beta with beta 0.85: a little more weight on precision (fewer false alarms) than on recall
        denom = (1 + b2) * tp + b2 * fn + fp
        key = (round((1 + b2) * tp / denom, 6) if denom else 0.0, round(tp / (tp + fp), 6) if tp + fp else 0.0, -abs(thr - current) / max(1.0, hi - lo))
        if key > best_key:
            best, best_key = thr, key
    return round(best, 1)


def _best_min_observed(rows: Sequence[dict[str, Any]], current: float) -> float:
    sub = [r for r in rows if r.get("observed_percent") is not None]
    good, bad = [float(r["observed_percent"]) for r in sub if r["label"] == "confirmed"], [float(r["observed_percent"]) for r in sub if r["label"] == "rejected"]
    if len(sub) < 4 or not good or not bad or min(bad) >= min(good):
        return current
    best, best_key = current, (-1.0, -1.0)
    for thr in range(50, 86, 5):
        tp, fp = sum(x >= thr for x in good), sum(x >= thr for x in bad)
        fn = len(good) - tp
        key = ((2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) else 0.0, -abs(thr - current))
        if key > best_key:
            best, best_key = float(thr), key
    return round(best, 1)


def accuracy_review(events: Sequence[dict[str, Any]], labelled: Sequence[dict[str, Any]], s: dict[str, Any]) -> dict[str, Any]:
    """Precision / false-alarm rate of what was raised, by rule and level, why alarms were rejected, and a threshold recommendation (ready once MIN_CALIBRATION_LABELS are labelled)."""
    lab = [r for r in labelled if r.get("label") in ("confirmed", "rejected")]
    conf, rej = sum(r["label"] == "confirmed" for r in lab), sum(r["label"] == "rejected" for r in lab)

    def group(key: str, values: Sequence[str]) -> list[dict[str, Any]]:
        out = []
        for v in values:
            sub = [r for r in lab if r.get(key) == v]
            if sub:
                c = sum(r["label"] == "confirmed" for r in sub)
                out.append({key: v, "total": len(sub), "confirmed": c, "rejected": len(sub) - c, "precision_percent": round(100.0 * c / len(sub), 1)})
        return out

    reasons: dict[str, int] = {}
    for r in lab:
        if r["label"] == "rejected":
            k = (r.get("reason") or "").strip() or "unspecified"
            reasons[k] = reasons.get(k, 0) + 1
    drop, surge, obs = float(s["drop_percent"]), float(s["surge_percent"]), float(s["min_observed_percent"])
    new_drop = _best_threshold(lab, "outage", drop, 15.0, 85.0, 5.0) if drop > 0 else drop
    new_surge = _best_threshold(lab, "surge", surge, 30.0, 500.0, 10.0) if surge > 0 else surge
    new_obs = _best_min_observed(lab, obs)
    return {"total_events": len(events), "total_labelled": len(lab), "unlabelled": max(0, len(events) - len(lab)), "confirmed": conf, "rejected": rej,
            "precision_percent": round(100.0 * conf / len(lab), 1) if lab else None, "false_alarm_rate_percent": round(100.0 * rej / len(lab), 1) if lab else None,
            "by_rule": group("rule", ("outage", "surge")), "by_level": group("level", THREAT_LEVELS),
            "rejection_reasons": [{"reason": k, "count": v} for k, v in sorted(reasons.items(), key=lambda x: -x[1])],
            "calibration": {"ready": len(lab) >= MIN_CALIBRATION_LABELS, "min_required": MIN_CALIBRATION_LABELS,
                            "current": {"drop_percent": drop, "surge_percent": surge, "min_observed_percent": obs},
                            "recommended": {"drop_percent": new_drop, "surge_percent": new_surge, "min_observed_percent": new_obs},
                            "changed": (new_drop, new_surge, new_obs) != (drop, surge, obs),
                            "before": score(lab, drop, surge, obs), "after": score(lab, new_drop, new_surge, new_obs)}}
