"""Shared pipeline health calculation.

The status engine remains backward compatible with SATP.  GDELT additionally
uses RUNNING/STOPPED metadata so the UI can explain staleness without claiming
that a remote process is directly observable.
"""
from datetime import datetime, timedelta, timezone
from statistics import mean
from . import config

NOW_TZ_NAIVE = None


def _now():
    return NOW_TZ_NAIVE or datetime.now()


def _hours_since(ts_iso: str) -> float:
    ts = datetime.fromisoformat(ts_iso)
    if ts.tzinfo is None:
        # Log lines without a timezone (SATP) are written in the server's local time, not UTC.
        ts = ts.astimezone()
    now = datetime.now(timezone.utc)
    return (now - ts.astimezone(timezone.utc)).total_seconds() / 3600.0


def _add_hours(ts_iso: str, hours: float) -> str:
    dt = datetime.fromisoformat(ts_iso)
    return (dt + timedelta(hours=hours)).isoformat()


def _last_success(runs):
    for run in reversed(runs):
        if run.get("status") in ("SUCCESS", "PARTIAL") and run.get("finished_at"):
            return run["finished_at"]
    return None


def compute_pipeline_status(pipeline_key: str, runs: list, last_activity_field="finished_at"):
    """Return operator-facing health/staleness state for a pipeline."""
    sla = config.SLA_HOURS.get(pipeline_key, {"cadence": "hourly", "warn": 3, "critical": 6, "not_reporting": 24})
    if not runs:
        return {
            "status": "NOT_REPORTING", "reason": "No activity has ever been recorded for this pipeline.",
            "last_activity": None, "last_success": None, "hours_since_activity": None,
            "inactive_since": None, "stopped_since": None, "next_expected_run": None,
            "chronic_failure": False, "cadence": sla["cadence"], "run_strip": build_run_strip(runs),
            "uptime_percent": None, "clean_percent": None, "rule": "no_runs_recorded",
        }

    last_run = runs[-1]
    last_activity = last_run.get(last_activity_field) or last_run.get("finished_at") or last_run.get("started_at")
    hours_since = _hours_since(last_activity) if last_activity else None
    # URL-level failures of GDELT's daily pipeline (paywalls, blocked or dead links) are routine and are not shown or judged.
    chronic = {"is_chronic": False, "description": ""} if pipeline_key == "gdelt.daily_ingestion" else _detect_chronic_failure(runs)
    in_progress = bool(last_run.get("in_progress"))
    last_success = _last_success(runs)

    status = "HEALTHY"
    rule = "on_schedule"
    reason = "Running on schedule with no issues."
    stopped_since = None

    if in_progress and hours_since is not None and hours_since < sla["critical"]:
        status = "RUNNING"
        reason = "A run is currently in progress and reporting recent activity."
        rule = "run_in_progress"
    elif hours_since is not None and hours_since >= sla["critical"]:
        if pipeline_key.startswith("gdelt."):
            status = "STOPPED" if hours_since < sla["not_reporting"] else "NOT_REPORTING"
            rule = "no_activity_over_critical_limit"
            stopped_since = _add_hours(last_activity, sla["critical"])
            reason = (
                f"No activity since {last_activity}; the pipeline is considered stopped "
                f"after exceeding its {sla['critical']}-hour activity threshold."
            )
        elif hours_since >= sla["not_reporting"]:
            days = hours_since / 24
            status, reason = "NOT_REPORTING", f"No activity recorded in {days:.0f} day(s) — this pipeline has stopped reporting."
            rule = "no_activity_over_not_reporting_limit"
        else:
            rule = "no_activity_over_critical_limit"
            status, reason = "CRITICAL", (
                f"Expected to run every ~{'hour' if sla['cadence']=='hourly' else 'day'}, "
                f"but it's been {hours_since:.1f} hours since the last activity."
            )
    elif last_run.get("status") == "FAILED":
        rule = "most_recent_run_failed"
        _fin = last_run.get("finished_at") or last_run.get("started_at")
        _ls = f" The last successful run was before that, at {last_success}." if last_success else " No successful run exists in the log."
        status, reason = "CRITICAL", (
            f"The most recent run failed during {last_run.get('root_cause_stage') or 'the pipeline'} at {_fin}. "
            f"Critical applies as soon as the latest run fails, even if it was only minutes ago.{_ls}")
    elif chronic.get("severe"):
        rule = "severe_failure"
        status, reason = "CRITICAL", chronic["description"] + " Critical applies when the last 4 runs average 80% or more failed items (25% to 79% is Warning)."
    elif hours_since is not None and hours_since >= sla["warn"]:
        rule = "behind_schedule"
        status, reason = "WARNING", f"Running behind schedule — {hours_since:.1f} hours since the last activity (warning limit is {sla['warn']} h)."
    elif chronic["is_chronic"]:
        rule = "chronic_failure"
        status, reason = "WARNING", chronic["description"] + " Warning applies when the last 4 runs average 25% or more failed items."
    elif last_run.get("status") == "PARTIAL":
        rule = "latest_run_partial"
        status, reason = "HEALTHY_PARTIAL", "Completed, but some items didn't succeed — within normal range."

    next_expected = None
    if last_run.get("started_at"):
        cadence_hours = 1 if sla["cadence"] == "hourly" else 24
        next_expected = _add_hours(last_run["started_at"], cadence_hours)

    return {
        "status": status,
        "reason": reason,
        "rule": rule,
        "thresholds_hours": {"warn": sla["warn"], "critical": sla["critical"], "not_reporting": sla["not_reporting"]},
        "last_activity": last_activity,
        "last_success": last_success,
        "hours_since_activity": round(hours_since, 2) if hours_since is not None else None,
        "inactive_since": last_activity if status in ("STOPPED", "NOT_REPORTING") else None,
        "stopped_since": stopped_since,
        "next_expected_run": next_expected,
        "chronic_failure": chronic["is_chronic"],
        "cadence": sla["cadence"],
        "run_strip": build_run_strip(runs),
        "uptime_percent": compute_uptime_percent(runs),
        "clean_percent": compute_clean_percent(runs),
    }


def build_run_strip(runs, num_bars=30):
    recent = runs[-num_bars:]
    bars = [{"status": "NO_DATA", "ts": None} for _ in range(num_bars - len(recent))]
    status_map = {"SUCCESS": "HEALTHY", "PARTIAL": "WARNING", "FAILED": "CRITICAL", "RUNNING": "RUNNING", "INTERRUPTED": "WARNING", "STALLED": "CRITICAL"}
    for r in recent:
        bars.append({"status": status_map.get(r.get("status"), "NO_DATA"), "ts": r.get("finished_at") or r.get("last_activity") or r.get("started_at")})
    return bars


def compute_uptime_percent(runs, window=30):
    recent = runs[-window:]
    if not recent: return None
    up = sum(1 for r in recent if r.get("status") in ("SUCCESS", "PARTIAL"))
    return round(up / len(recent) * 100, 1)


def compute_clean_percent(runs, window=30):
    """Share of the last 30 runs that were fully SUCCESS (Partial and Failed do not count)."""
    recent = runs[-window:]
    if not recent: return None
    return round(sum(1 for r in recent if r.get("status") == "SUCCESS") / len(recent) * 100, 1)


def _detect_chronic_failure(runs: list):
    recent = runs[-config.CHRONIC_FAILURE_MIN_RUNS:]
    if len(recent) < config.CHRONIC_FAILURE_MIN_RUNS:
        return {"is_chronic": False, "description": ""}
    rates = []
    for run in recent:
        counts = run.get("outcome_counts") or run.get("scrape", {}).get("outcomes") or {}
        if counts:
            total = sum(counts.values()); failed = counts.get("FAILED", 0)
            if total: rates.append(failed / total)
    if not rates: return {"is_chronic": False, "description": ""}
    avg_rate = mean(rates)
    if avg_rate >= 0.80:
        return {"is_chronic": True, "severe": True, "description": f"About {avg_rate*100:.0f}% of items have failed on average over the last {len(recent)} runs — more than 80% is treated as Critical."}
    if avg_rate >= config.CHRONIC_FAILURE_RATE_THRESHOLD:
        return {"is_chronic": True, "description": f"About {avg_rate*100:.0f}% of items have failed on average over the last {len(recent)} runs — this looks like a sustained issue, not a one-off."}
    return {"is_chronic": False, "description": ""}


def aggregate_source_status(pipeline_statuses: dict):
    order = ["CRITICAL", "STOPPED", "NOT_REPORTING", "WARNING", "HEALTHY_PARTIAL", "RUNNING", "HEALTHY"]
    statuses = [p["status"] for p in pipeline_statuses.values()]
    if not statuses: return "NOT_INTEGRATED"
    for level in order:
        if level in statuses: return level
    return "HEALTHY"
