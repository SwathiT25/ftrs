"""Read-only adapter for the Trusted Source / Website Scraper API.

All metrics come from the scraper API. No demo values or fabricated fallback
counts are returned. Configure WEBSITE_SCRAPER_API and either TS_API_TOKEN or
TS_API_EMAIL + TS_API_PASSWORD in the Monitoring UI environment.
"""
from __future__ import annotations

import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import requests

from . import control_transport, db_source

WEBSITE_SCRAPER_API = os.getenv("WEBSITE_SCRAPER_API", "http://127.0.0.1:8020").rstrip("/")
REQUEST_TIMEOUT = (1.0, float(os.getenv("TS_API_READ_TIMEOUT", "15")))
LOG_READ_TIMEOUT = float(os.getenv("TS_API_LOG_TIMEOUT", "15"))
_TOKEN_CACHE: dict[str, Any] = {"token": None, "refresh_token": None, "expires_at": 0.0}
_TOKEN_LOCK = threading.Lock()


class TrustedSourceAPIError(RuntimeError):
    """A remote API or authentication failure suitable for a 503 response."""


def _token() -> str:
    with _TOKEN_LOCK:
        return _token_locked()


def _token_locked() -> str:
    static_token = os.getenv("TS_API_TOKEN", "").strip()
    if static_token:
        return static_token

    email = os.getenv("TS_API_EMAIL", "").strip()
    password = os.getenv("TS_API_PASSWORD", "")
    if not email or not password:
        # Some internal deployments expose read-only monitoring endpoints without auth.
        # In that case, _get sends an unauthenticated request. If the endpoint is
        # protected, its 401/403 response is surfaced clearly rather than faking data.
        return ""

    now = time.time()
    if _TOKEN_CACHE["token"] and now < _TOKEN_CACHE["expires_at"] - 60:
        return str(_TOKEN_CACHE["token"])

    # Prefer the documented refresh flow; if the refresh token has expired,
    # fall back to login. Credentials are sent only to the local API endpoint.
    refresh_token = _TOKEN_CACHE.get("refresh_token")
    if refresh_token:
        try:
            response = requests.post(
                f"{WEBSITE_SCRAPER_API}/api/auth/refresh",
                json={"refresh_token": refresh_token},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("access_token"):
                _TOKEN_CACHE.update(
                    token=payload["access_token"],
                    refresh_token=payload.get("refresh_token", refresh_token),
                    expires_at=now + 20 * 60,
                )
                return str(_TOKEN_CACHE["token"])
        except (requests.RequestException, ValueError):
            # Re-login below; do not log credentials or token values.
            pass

    try:
        response = requests.post(
            f"{WEBSITE_SCRAPER_API}/api/auth/login",
            json={"email": email, "password": password},
            headers={"Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code in (401, 403):
            raise TrustedSourceAPIError(
                "Trusted Source login was rejected (HTTP 401/403). Confirm the service account credentials."
            )
        response.raise_for_status()
        payload = response.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise TrustedSourceAPIError("Trusted Source login response did not include access_token.")
        _TOKEN_CACHE.update(
            token=access_token,
            refresh_token=payload.get("refresh_token"),
            expires_at=now + 20 * 60,
        )
        return str(access_token)
    except TrustedSourceAPIError:
        raise
    except requests.Timeout as exc:
        raise TrustedSourceAPIError("Trusted Source authentication endpoint timed out.") from exc
    except requests.RequestException as exc:
        raise TrustedSourceAPIError(f"Trusted Source login request failed: {exc}") from exc
    except ValueError as exc:
        raise TrustedSourceAPIError("Trusted Source login returned invalid JSON.") from exc


def _request_via_control(method: str, path: str, params: dict | None, body: Any, read_timeout: float | None) -> Any:
    """V.2: same contract as the HTTP path below, carried as a control.requests row (see control_transport)."""
    try:
        status, payload = control_transport.call(method, path, params, body, read_timeout or REQUEST_TIMEOUT[1])
    except control_transport.ControlError as exc:
        raise TrustedSourceAPIError(f"Trusted Source API via control channel at {path}: {exc}") from exc
    if status in (401, 403):
        raise TrustedSourceAPIError(f"Trusted Source rejected the crawler-side relay's account (HTTP {status}).")
    if status >= 400:
        detail = str(payload.get("detail") or payload)[:300] if isinstance(payload, dict) else str(payload)[:300]
        raise TrustedSourceAPIError(f"Trusted Source API returned HTTP {status} at {path}: {detail}")
    if isinstance(payload, str):
        raise TrustedSourceAPIError(f"Trusted Source returned invalid JSON at {path}.")
    return payload if payload is not None else {}


def _request(method: str, path: str, params: dict | None = None, body: Any = None, read_timeout: float | None = None) -> Any:
    if control_transport.enabled():
        return _request_via_control(method, path, params, body, read_timeout)
    url = f"{WEBSITE_SCRAPER_API}{path}"
    timeout = (REQUEST_TIMEOUT[0], read_timeout or REQUEST_TIMEOUT[1])
    try:
        token = _token()
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = requests.request(method, url, params=params, json=body, headers=headers, timeout=timeout)
        if response.status_code in (401, 403):
            raise TrustedSourceAPIError(
                f"Trusted Source rejected authentication (HTTP {response.status_code}). "
                "Confirm the API token or service account with the scraper owner."
            )
        if response.status_code >= 400:
            detail = ""
            try:
                detail = str(response.json().get("detail") or response.json())[:300]
            except Exception:
                detail = response.text[:300]
            raise TrustedSourceAPIError(f"Trusted Source API returned HTTP {response.status_code} at {path}: {detail}")
        if not response.content:
            return {}
        return response.json()
    except TrustedSourceAPIError:
        raise
    except requests.Timeout as exc:
        raise TrustedSourceAPIError(f"Trusted Source API timed out at {path}.") from exc
    except requests.RequestException as exc:
        raise TrustedSourceAPIError(f"Trusted Source API request failed at {path}: {exc}") from exc
    except ValueError as exc:
        raise TrustedSourceAPIError(f"Trusted Source returned invalid JSON at {path}.") from exc


def _get(path: str, params: dict | None = None, read_timeout: float | None = None) -> Any:
    return _request("GET", path, params=params, read_timeout=read_timeout)


def _list(payload: Any, *keys: str) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in (*keys, "items", "results", "records", "runs", "sources", "sites", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
            if isinstance(value, dict):
                for nested in ("items", "results", "records", "runs", "sources", "sites"):
                    if isinstance(value.get(nested), list):
                        return [x for x in value[nested] if isinstance(x, dict)]
    return []


def _status(value: Any) -> str:
    raw = str(value or "UNKNOWN").upper()
    if raw in {"SUCCESS", "COMPLETED", "DONE", "HEALTHY"}:
        return "SUCCESS"
    if raw in {"PARTIAL", "PARTIAL_SUCCESS", "WARNING", "EMPTY"}:
        return "PARTIAL"
    if raw in {"RUNNING", "IN_PROGRESS", "STARTED"}:
        return "RUNNING"
    if raw in {"FAILED", "ERROR", "FAILURE"}:
        return "FAILED"
    return "UNKNOWN"


def _normalise_run(run: dict) -> dict:
    started = run.get("started_at") or run.get("created_at") or run.get("start_time")
    finished = run.get("finished_at") or run.get("completed_at") or run.get("end_time")
    count = next((run[k] for k in ("articles_scraped", "articles_count", "articles_found", "total_urls_matched", "matched_count", "records_processed") if isinstance(run.get(k), (int, float))), None)
    duration = run.get("duration_seconds") or run.get("duration_s")
    if duration is None and started and finished:
        try:
            duration = (datetime.fromisoformat(str(finished).replace("Z", "+00:00")) - datetime.fromisoformat(str(started).replace("Z", "+00:00"))).total_seconds()
        except (ValueError, TypeError):
            duration = None
    result = {
        **run,
        "id": str(run.get("id") or run.get("run_id") or ""),
        "pipeline": str(run.get("pipeline_name") or run.get("pipeline") or run.get("name") or "Trusted Source pipeline"),
        "pipeline_name": str(run.get("pipeline_name") or run.get("pipeline") or run.get("name") or "Trusted Source pipeline"),
        "status": _status(run.get("status") or run.get("outcome")),
        "started_at": started,
        "finished_at": finished,
        "in_progress": _status(run.get("status") or run.get("outcome")) == "RUNNING",
    }
    if count is not None:
        result["rows_new"] = count
    if isinstance(duration, (int, float)):
        result["duration_seconds"] = float(duration)
    return result


def fetch_health() -> dict:
    data = _get("/api/ts/pipelines/health")
    if not isinstance(data, dict):
        raise TrustedSourceAPIError("Trusted Source health endpoint returned an unexpected response.")
    return data


def fetch_stats() -> dict:
    data = _get("/api/ts/stats/overview")
    if not isinstance(data, dict):
        raise TrustedSourceAPIError("Trusted Source statistics endpoint returned an unexpected response.")
    return data


def fetch_summary() -> list[dict]:
    return _list(_get("/api/ts/pipelines/summary"), "pipelines", "summary")


def fetch_runs(limit: int = 20, page: int = 1, pipeline_name: str | None = None) -> list[dict]:
    if db_source.enabled('ts'):
        return db_source.ts_fetch_runs(limit, pipeline_name)
    params: dict[str, Any] = {"limit": max(1, min(int(limit), 100)), "page": max(1, int(page))}
    if pipeline_name:
        params["pipeline_name"] = pipeline_name
    payload = _get("/api/ts/pipelines/runs", params)
    return [_normalise_run(run) for run in _list(payload, "runs", "items")]


def fetch_health_sites() -> list[dict]:
    return _list(_get("/api/ts/pipelines/health/sites"), "sites")


def fetch_run_log(run_id: str, level: str | None = None, search: str | None = None, limit: int = 200) -> list[dict]:
    if db_source.enabled('ts'):
        return db_source.ts_fetch_run_log(run_id, level, search, limit)
    params: dict[str, Any] = {"limit": max(1, min(int(limit), 500))}
    if level:
        params["level"] = level
    if search:
        params["search"] = search
    payload = _get(f"/api/ts/pipelines/runs/{run_id}/log", params, read_timeout=LOG_READ_TIMEOUT)
    return _list(payload, "entries", "logs", "items", "data")


def fetch_timeseries(date_range: str = "7d", group_by: str = "day") -> Any:
    return _get("/api/ts/stats/timeseries", {"date_range": date_range, "group_by": group_by})


def _aggregate_status(health: dict) -> str:
    required = ("healthy", "partial", "failed", "running", "uncrawled", "configured")
    if any(not isinstance(health.get(key), (int, float)) for key in required):
        return "NOT_REPORTING"
    configured = health["configured"]
    if configured == 0:
        return "NOT_REPORTING"
    healthy = health["healthy"]
    failed = health["failed"]
    partial = health["partial"]
    running = health["running"]
    uncrawled = health["uncrawled"]
    if failed and not healthy and not partial and not running:
        return "CRITICAL"
    if failed or partial or uncrawled:
        return "HEALTHY_PARTIAL" if healthy or running else "WARNING"
    if running:
        return "RUNNING"
    return "HEALTHY"


def _pipeline_status(runs: list[dict]) -> dict:
    if not runs:
        return {"status": "NOT_REPORTING", "reason": "No run history was returned by the API.", "last_activity": None, "last_success": None, "hours_since_activity": None, "stopped_since": None, "next_expected_run": None, "chronic_failure": False, "cadence": "scheduled", "run_strip": [], "uptime_percent": None}
    ordered = sorted(runs, key=lambda r: str(r.get("started_at") or ""))
    latest = ordered[-1]
    last_activity = latest.get("finished_at") or latest.get("started_at")
    run_strip = [{"status": {"SUCCESS": "HEALTHY", "PARTIAL": "WARNING", "FAILED": "CRITICAL", "RUNNING": "RUNNING", "INTERRUPTED": "WARNING", "STALLED": "CRITICAL"}.get(r.get("status"), "NO_DATA"), "ts": r.get("finished_at") or r.get("started_at"), "run_status": r.get("status")} for r in ordered[-30:]]
    completed = [r for r in ordered if r.get("status") in ("SUCCESS", "PARTIAL", "FAILED", "INTERRUPTED", "STALLED")]

    def _up(r):  # a run that was cut short still counts as up when it reached nearly every website (>= 90% of those expected)
        if r.get("status") in ("SUCCESS", "PARTIAL"):
            return True
        exp = r.get("expected_sites") or 0
        return r.get("status") in ("INTERRUPTED", "STALLED") and exp > 0 and (r.get("sites_total") or 0) >= 0.9 * exp
    successes = sum(1 for r in completed if _up(r))
    latest_status = latest.get("status")
    status = {"SUCCESS": "HEALTHY", "PARTIAL": "HEALTHY_PARTIAL", "FAILED": "CRITICAL", "RUNNING": "RUNNING", "INTERRUPTED": "WARNING", "STALLED": "WARNING"}.get(latest_status, "NOT_REPORTING")
    reason = {"SUCCESS": "Latest recorded pipeline run succeeded.", "PARTIAL": "Latest run completed with partial results.", "FAILED": "Latest recorded pipeline run failed.", "RUNNING": "A pipeline run is currently in progress.", "INTERRUPTED": "Latest run was stopped before it finished.", "STALLED": "Latest run stopped logging without a finish record."}.get(latest_status, "Latest run status is unavailable.")
    if latest.get("status_message") and latest_status in ("INTERRUPTED", "STALLED", "FAILED", "RUNNING", "PARTIAL"):
        reason = latest["status_message"]
    return {"status": status, "reason": reason, "last_activity": last_activity, "last_success": next((r.get("finished_at") for r in reversed(ordered) if r.get("status") in ("SUCCESS", "PARTIAL")), None), "latest_run": {k: latest.get(k) for k in ("run_id", "status", "started_at", "finished_at", "sites_total", "sites_success", "sites_empty", "sites_failed", "sites_in_progress", "sites_remaining", "expected_sites")}, "hours_since_activity": None, "stopped_since": None, "next_expected_run": None, "chronic_failure": False, "cadence": "scheduled", "run_strip": run_strip, "uptime_percent": round(successes / len(completed) * 100, 1) if completed else None}


def _unavailable_overview(exc: Exception) -> dict:
    message = str(exc) or "Trusted Source API unavailable."
    pipeline = {"key": "trusted_source", "label": "Trusted Source Scraper", "status": {"status": "NOT_REPORTING", "reason": message, "last_activity": None, "last_success": None, "hours_since_activity": None, "stopped_since": None, "next_expected_run": None, "chronic_failure": False, "cadence": "scheduled", "run_strip": [], "uptime_percent": None}, "total_runs": None, "avg_duration_seconds": None, "note": "Live API data unavailable; counts are not inferred."}
    return {"source": "Trusted Source", "integrated": True, "aggregate_status": "NOT_REPORTING", "error": message, "pipelines": [pipeline], "monitoring": {"articles_total": None, "articles_window": None, "sources_enabled": None, "sources_total": None, "keywords_enabled": None, "pipelines_healthy": None, "pipelines_failed": None, "pipelines_running": None, "configured": None}, "recent_activity": [], "trends": {}}


def _hidden_pipelines() -> set:
    """Scraper test jobs that are not real pipelines (override with TS_HIDE_PIPELINES=a,b,c)."""
    raw = os.getenv("TS_HIDE_PIPELINES", "test_lifecycle,unittest,verify_site,test_run")
    return {x.strip() for x in raw.split(",") if x.strip()}


TS_SLA_HOURS = {"warn": float(os.getenv("TS_SLA_WARN_HOURS", "7")), "critical": float(os.getenv("TS_SLA_CRITICAL_HOURS", "13")),
                "not_reporting": float(os.getenv("TS_SLA_NOT_REPORTING_HOURS", "24"))}  # the crawl is scheduled every 6 hours


def _db_overview() -> dict:
    """Overview built from the scraper's log table (run history only)."""
    try:
        runs = db_source.ts_fetch_runs(30, None)
    except Exception as exc:
        return _unavailable_overview(exc)
    hidden = _hidden_pipelines()
    names = [n for n in dict.fromkeys(r["pipeline_name"] for r in runs) if n not in hidden]
    rank = {"HEALTHY": 0, "RUNNING": 0, "HEALTHY_PARTIAL": 1, "WARNING": 2, "CRITICAL": 3, "NOT_REPORTING": 4}
    pipelines = []
    for i, name in enumerate(names):
        pipeline_runs = [r for r in runs if r["pipeline_name"] == name]
        status = _pipeline_status(pipeline_runs)
        newest = max(pipeline_runs, key=lambda r: r.get("started_at") or "")
        if newest.get("status") == "RUNNING" and newest.get("last_log_at"):
            status["last_activity"] = newest["last_log_at"]  # a running crawl is active as of its latest log line
        try:
            last = datetime.fromisoformat(str(status.get("last_activity")))
            hours = (datetime.now(last.tzinfo) - last).total_seconds() / 3600
            status["hours_since_activity"] = round(hours, 1)
            sla = TS_SLA_HOURS
            if hours > sla["not_reporting"]:
                status.update(status="NOT_REPORTING", reason=f"No run recorded for {hours:.0f} hours.")
            elif hours > sla["critical"] and status["status"] not in ("CRITICAL", "RUNNING"):
                status.update(status="CRITICAL", reason=f"No run recorded for {hours:.0f} hours (runs are expected every ~6 hours).")
            elif hours > sla["warn"] and status["status"] in ("HEALTHY", "HEALTHY_PARTIAL"):
                status.update(status="WARNING", reason=f"No run recorded for {hours:.0f} hours (runs are expected every ~6 hours).")
        except (TypeError, ValueError):
            pass
        durations = [r["duration_seconds"] for r in pipeline_runs if r.get("duration_seconds")]
        pipelines.append({"key": f"ts-{i+1}", "pipeline_name": name, "label": name, "status": status, "total_runs": len(pipeline_runs), "avg_duration_seconds": round(sum(durations) / len(durations), 2) if durations else None, "note": None})
    if not pipelines:
        return _unavailable_overview(TrustedSourceAPIError("No Trusted Source runs found in the scraper log table."))
    aggregate = max((p["status"]["status"] for p in pipelines), key=lambda x: rank.get(x, 4))
    recent = [{"pipeline": r["pipeline_name"], "status": r["status"], "started_at": r["started_at"], "finished_at": r["finished_at"], "rows_new": None, "summary": r.get("status_message"),
               "run_id": r.get("run_id"), "pipeline_key": "ts-1",
               "breakdown": {"unit": "sites", "success": r["sites_success"], "empty": r["sites_empty"], "failed": r["sites_failed"], "in_progress": r["sites_in_progress"],
                             "remaining": r["sites_remaining"], "total": r["expected_sites"] or r["sites_total"], "run_status": r["status"]}} for r in runs if r["pipeline_name"] not in hidden][:10]
    latest_run = max((r for r in runs if r["pipeline_name"] not in hidden), key=lambda r: r.get("started_at") or "", default=None)
    tiles = None
    if latest_run:
        try:
            nxt = (datetime.fromisoformat(latest_run["started_at"]) + timedelta(hours=6)).isoformat()
        except (TypeError, ValueError):
            nxt = None
        tiles = {k: latest_run.get(k) for k in ("run_id", "status", "started_at", "finished_at", "expected_sites", "sites_success", "sites_empty", "sites_failed",
                                                   "sites_in_progress", "sites_remaining", "sites_total")}
        tiles["next_expected_run"] = nxt
    return {
        "source": "Trusted Source", "integrated": True, "aggregate_status": aggregate, "error": None, "tiles": tiles,
        "warning": "Run history comes from the scraper log table. Website list, keywords and article totals need the scraper API, which this server cannot reach yet.",
        "pipelines": pipelines,
        "monitoring": {"articles_total": None, "articles_window": None, "sources_enabled": None, "sources_total": None, "keywords_enabled": None, "pipelines_healthy": None, "pipelines_failed": None, "pipelines_running": None, "configured": None},
        "recent_activity": recent, "trends": {},
    }


def get_trusted_source_overview() -> dict:
    if db_source.enabled('ts'):
        return _db_overview()
    # Parallel requests avoid multiplying page latency when one API call is slow.
    partial_errors: list[str] = []
    runs_available = True
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_health = pool.submit(fetch_health)
            f_stats = pool.submit(fetch_stats)
            f_runs = pool.submit(fetch_runs, 10, 1, None)
            health = f_health.result()
            try:
                stats = f_stats.result()
            except Exception as exc:
                stats = {}
                partial_errors.append(f"Statistics unavailable: {exc}")
            try:
                runs = f_runs.result()
            except Exception as exc:
                runs = []
                runs_available = False
                partial_errors.append(f"Run history unavailable: {exc}")
        try:
            summary = fetch_summary()
        except Exception as exc:
            summary = []
            partial_errors.append(f"Pipeline summary unavailable: {exc}")
    except Exception as exc:
        return _unavailable_overview(exc)

    configured = health.get("configured")
    pipeline_names = []
    for item in summary:
        name = item.get("pipeline_name") or item.get("name")
        if name and str(name) not in pipeline_names:
            pipeline_names.append(str(name))
    if not pipeline_names:
        pipeline_names = list(dict.fromkeys(r.get("pipeline_name", "Trusted Source pipeline") for r in runs))
    hidden = _hidden_pipelines()
    pipeline_names = [n for n in pipeline_names if n not in hidden]
    pipelines = []
    for i, name in enumerate(pipeline_names):
        pipeline_runs = [r for r in runs if r.get("pipeline_name") == name]
        latest_summary = next((s for s in summary if (s.get("pipeline_name") or s.get("name")) == name), {})
        if latest_summary and not pipeline_runs:
            pipeline_runs = [_normalise_run(latest_summary)]
        status_runs = pipeline_runs or ([_normalise_run(latest_summary)] if latest_summary else [])
        status = _pipeline_status(status_runs)
        durations = [r.get("duration_seconds") for r in pipeline_runs if isinstance(r.get("duration_seconds"), (int, float))]
        total_runs = len(pipeline_runs) if runs_available else None
        if not pipeline_runs and latest_summary:
            total_runs = None  # summary contains latest status, not a historical run count
        pipelines.append({"key": f"ts-{i+1}", "pipeline_name": name, "label": name, "status": status, "total_runs": total_runs, "avg_duration_seconds": round(sum(durations)/len(durations), 2) if durations else None, "note": "Historical run count unavailable." if total_runs is None else None})
    if not pipelines:
        pipelines = [{"key": "trusted_source", "label": "Trusted Source Scraper", "status": {"status": _aggregate_status(health), "reason": "Status is based on the latest per-website execution returned by Trusted Source.", "last_activity": None, "last_success": None, "hours_since_activity": None, "stopped_since": None, "next_expected_run": None, "chronic_failure": False, "cadence": "scheduled", "run_strip": [], "uptime_percent": None}, "total_runs": None, "avg_duration_seconds": None, "note": "Pipeline run summary not available."}]

    recent = []
    for run in runs:
        if run.get("pipeline_name") in hidden:
            continue
        recent.append({"pipeline": run.get("pipeline_name"), "status": run.get("status", "UNKNOWN"), "started_at": run.get("started_at"), "finished_at": run.get("finished_at"), "rows_new": run.get("rows_new"), "summary": run.get("error_message") or run.get("status_message") or run.get("pipeline_name")})
    return {
        "source": "Trusted Source", "integrated": True, "aggregate_status": _aggregate_status(health), "error": None,
        "warning": "; ".join(partial_errors) if partial_errors else None,
        "pipelines": pipelines,
        "monitoring": {
            "articles_total": stats.get("articles_total"), "articles_window": stats.get("articles_window"),
            "sources_enabled": stats.get("sources_enabled"), "sources_total": stats.get("sources_total"),
            "keywords_enabled": stats.get("keywords_enabled"), "pipelines_healthy": health.get("healthy"),
            "pipelines_failed": health.get("failed"), "pipelines_running": health.get("running"),
            "configured": configured, "partial": health.get("partial"), "uncrawled": health.get("uncrawled"),
        },
        "recent_activity": recent, "trends": {},
    }


def get_pipelines() -> dict:
    overview = get_trusted_source_overview()
    return {"source": "Trusted Source", "pipelines": overview["pipelines"], "error": overview.get("error")}


def get_pipeline_detail(pipeline_key: str) -> dict:
    summary = [] if db_source.enabled('ts') else fetch_summary()
    runs = fetch_runs(100, 1, None)
    names = []
    for item in summary:
        name = item.get("pipeline_name") or item.get("name")
        if name and str(name) not in names:
            names.append(str(name))
    if not names:
        names = list(dict.fromkeys(r.get("pipeline_name", "Trusted Source pipeline") for r in runs))
    if pipeline_key.startswith("ts-") and pipeline_key[3:].isdigit():
        index = int(pipeline_key[3:]) - 1
        name = names[index] if 0 <= index < len(names) else None
    else:
        name = pipeline_key
    if not name or name not in names:
        raise TrustedSourceAPIError(f"Pipeline '{pipeline_key}' was not returned by Trusted Source.")
    matching = [r for r in runs if r.get("pipeline_name") == name]
    latest_summary = next((item for item in summary if (item.get("pipeline_name") or item.get("name")) == name), {})
    status_runs = matching or ([_normalise_run(latest_summary)] if latest_summary else [])
    durations = [r.get("duration_seconds") for r in matching if isinstance(r.get("duration_seconds"), (int, float))]
    return {
        "key": pipeline_key,
        "pipeline_name": name,
        "label": name,
        "status": _pipeline_status(status_runs),
        "total_runs": len(matching) if matching else None,
        "avg_duration_seconds": round(sum(durations) / len(durations), 2) if durations else None,
        "recent_runs": matching,
        "summary": latest_summary,
    }


def _log_entries(items: list[dict], run: dict) -> list[dict]:
    out = []
    for item in items:
        msg = item.get("message") or item.get("msg") or item.get("event") or item.get("detail") or item.get("text")
        out.append({
            "ts": item.get("ts") or item.get("timestamp") or item.get("time") or item.get("created_at") or run.get("started_at"),
            "level": str(item.get("level") or item.get("severity") or item.get("log_level") or "INFO").upper(),
            "pipeline": run.get("pipeline_name"),
            "site": item.get("site") or item.get("site_name") or item.get("source") or item.get("domain"),
            "message": msg or "Log entry",
            "raw": item.get("raw") or msg or str(item),
        })
    return out


def _run_fallback_entry(run: dict) -> dict:
    """If a run has no log lines, still show the run itself so logs are never silently empty."""
    status = run.get("status", "UNKNOWN")
    level = {"FAILED": "ERROR", "PARTIAL": "WARNING"}.get(status, "INFO")
    msg = run.get("error_message") or run.get("status_message") or f"Run {status.lower()}"
    return {"ts": run.get("finished_at") or run.get("started_at"), "level": level, "pipeline": run.get("pipeline_name"), "site": None, "message": msg, "raw": str(run)}



# ---------------------------------------------------------------------------
# File-based logs: set TS_LOG_DIR to the scraper's "logs" folder (containing
# YYYY/MM/TrustedSources.log) or TS_LOG_FILE to one file. Tolerant parser.
# ---------------------------------------------------------------------------
import re as _re
from pathlib import Path as _Path

_LOG_RE = _re.compile(
    r"^\[?(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\]?\s*[-|:]?\s*"
    r"(?:\[?(?P<lvl>DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL)\]?)?\s*[-|:]?\s*(?P<msg>.*)$", _re.I)
_LEVEL_IN_MSG = _re.compile(r"\b(ERROR|CRITICAL|FATAL|WARN(?:ING)?|INFO|DEBUG)\b", _re.I)
_SITE_RE = _re.compile(r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})", _re.I)


_STRUCT_RE = _re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s*\|\s*(?P<lvl>[A-Za-z]+)\s*\|\s*(?:\[(?P<run>[^\]]+)\]\s*)?(?P<stage>[\w-]+)\s*\|\s*(?P<msg>.*)$")
_SITE_RESULT_RE = _re.compile(r"^SITE\s+(?P<site>\S+)\s*\|\s*status=(?P<status>\w+)(?P<kv>[^|]*)\|\s*(?P<dur>[\d.]+)s(?:\s*\|\s*(?P<note>.*))?$")
_SITE_START_RE = _re.compile(r"^SITE\s+START\s+\S+\s*$")


def _iso_ts(ts: str | None) -> str | None:
    """'2026-10-15 10:43:00,104' -> '2026-10-15T10:43:00.104' (browser-parseable)."""
    if not ts:
        return None
    return ts.strip().replace(",", ".").replace(" ", "T", 1)


def _kv(text: str) -> dict:
    return dict(_re.findall(r"(\w+)=(\S+)", text or ""))


def _parse_structured(line: str):
    """Parse 'ts | LEVEL | [run] stage | message'. Returns entry dict, or None to skip, or False if not this format."""
    m = _STRUCT_RE.match(line)
    if not m:
        return False
    msg = m.group("msg").strip()
    lvl = m.group("lvl").upper()
    lvl = "WARNING" if lvl == "WARN" else "ERROR" if lvl in ("CRITICAL", "FATAL") else lvl
    site = None
    if _SITE_START_RE.match(msg):
        return None                                           # noise: one START line per website
    r = _SITE_RESULT_RE.match(msg)
    if r:
        site = r.group("site")
        status = r.group("status").upper()
        kv = _kv(r.group("kv"))
        text = f"{site}: {status.capitalize()} — {kv.get('crawled', '0')} crawled, {kv.get('matched', '0')} matched, {kv.get('failed', '0')} failed ({r.group('dur')}s)"
        if r.group("note"):
            text += f" — {r.group('note').strip()}"
        if status == "FAILED":
            lvl = "ERROR"
        elif status in ("PARTIAL", "EMPTY") and lvl == "INFO":
            lvl = "WARNING" if status == "PARTIAL" else "INFO"
        msg = text
    else:
        sm = _SITE_RE.search(msg)
        site = sm.group(1) if sm else None
    return {"ts": _iso_ts(m.group("ts")), "level": lvl, "pipeline": f"{m.group('stage').capitalize()} · run {m.group('run')}" if m.group("run") else "Trusted Sources Scraper",
            "site": site, "message": msg, "raw": line}


def _log_files() -> list:
    f = os.getenv("TS_LOG_FILE", "").strip()
    if f:
        return [_Path(f)]
    d = os.getenv("TS_LOG_DIR", "").strip()
    if not d:
        return []
    root = _Path(d)
    found = {}
    for pattern in ("**/TrustedSources*.log", "**/trusted_sources*.log", "**/*rusted*ource*.log"):
        try:
            for f in root.glob(pattern):
                found[str(f)] = f
        except OSError:
            break
    files = sorted(found.values(), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:2]


def file_logs_enabled() -> bool:
    return bool(os.getenv("TS_LOG_FILE") or os.getenv("TS_LOG_DIR"))


def get_file_logs(level: str | None, search: str | None, limit: int) -> dict:
    files = _log_files()
    if not files:
        raise TrustedSourceAPIError(f"TS_LOG_DIR/TS_LOG_FILE is set ({os.getenv('TS_LOG_FILE') or os.getenv('TS_LOG_DIR')}) but no TrustedSources*.log file was found there.")
    entries: list[dict] = []
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-5000:]
        except OSError as exc:
            raise TrustedSourceAPIError(f"Cannot read {path}: {exc}") from exc
        for line in lines:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            parsed = _parse_structured(line)
            if parsed is None:
                continue
            if parsed:
                entries.append(parsed)
                continue
            m = _LOG_RE.match(line)
            if m:
                ts, lvl, msg = _iso_ts(m.group("ts")), m.group("lvl"), m.group("msg") or line
            else:
                if entries and line[:1] in " \t":      # continuation (stack trace)
                    entries[-1]["raw"] += "\n" + line
                    continue
                ts, lvl, msg = None, None, line
            if not lvl:
                lm = _LEVEL_IN_MSG.search(msg)
                lvl = lm.group(1) if lm else "INFO"
            lvl = lvl.upper()
            lvl = "WARNING" if lvl == "WARN" else "ERROR" if lvl in ("CRITICAL", "FATAL") else lvl
            sm = _SITE_RE.search(msg)
            entries.append({"ts": ts, "level": lvl, "pipeline": "Trusted Sources Scraper", "site": sm.group(1) if sm else None, "message": msg.strip(), "raw": line})
    if level:
        entries = [e for e in entries if e["level"] == level.upper()]
    if search:
        q = search.lower()
        entries = [e for e in entries if q in e["raw"].lower()]
    entries.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
    return {"total": len(entries), "entries": entries[:max(1, min(int(limit), 500))], "warnings": [], "origin": "file"}



def _discover_log_paths() -> list[str]:
    """Find GET routes containing 'log' (no path params) from the scraper's openapi.json."""
    try:
        spec = _get("/openapi.json", read_timeout=10)
    except Exception:
        return []
    out = []
    for path, methods in spec.get("paths", {}).items():
        if "log" in path.lower() and "{" not in path and "get" in methods and path not in out:
            out.append(path)
    return sorted(out, key=lambda x: ("/ts/" not in x, len(x)))


def _get_logs_from_discovered(level, search, limit):
    last = None
    for path in _discover_log_paths():
        try:
            params = {"limit": 200}
            payload = _get(path, params, read_timeout=LOG_READ_TIMEOUT)
            items = _list(payload, "entries", "logs", "items", "data", "lines")
            if not items and isinstance(payload, dict) and isinstance(payload.get("lines"), list):
                items = [{"message": str(x)} for x in payload["lines"]]
            if items:
                entries = _log_entries(items, {"pipeline_name": "Trusted Sources Scraper"})
                if level:
                    entries = [e for e in entries if e["level"] == level.upper()]
                if search:
                    q = search.lower()
                    entries = [e for e in entries if q in str(e["raw"]).lower()]
                entries.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
                return {"total": len(entries), "entries": entries[:max(1, min(int(limit), 500))], "warnings": [], "origin": path}
        except Exception as exc:
            last = exc
    return None


def _is_no_log(exc: Exception) -> bool:
    m = str(exc).lower()
    return "http 404" in m and ("no log" in m or "not found" in m)


def _run_summary_entry(run: dict) -> dict:
    """One line per run so the page is useful even when a run has no log file."""
    status = run.get("status", "UNKNOWN")
    level = {"FAILED": "ERROR", "PARTIAL": "WARNING"}.get(status, "INFO")
    parts = [f"Run {run.get('id')} ({run.get('pipeline_name')}) finished: {status.lower()}"]
    if run.get("rows_new") is not None:
        parts.append(f"{run['rows_new']} article(s)")
    if run.get("error_message") or run.get("status_message"):
        parts.append(str(run.get("error_message") or run.get("status_message")))
    msg = " — ".join(parts)
    return {"ts": run.get("finished_at") or run.get("started_at"), "level": level, "pipeline": run.get("pipeline_name"), "site": None, "message": msg, "raw": f"{msg} (no detailed log file was recorded for this run)"}


def get_logs(level: str | None = None, search: str | None = None, limit: int = 50) -> dict:
    if db_source.enabled('ts'):
        return db_source.ts_get_logs(level, search, limit)
    file_note = None
    if file_logs_enabled():
        try:
            return get_file_logs(level, search, limit)
        except TrustedSourceAPIError as exc:
            file_note = f"{exc} Showing run summaries from the scraper API instead."
    result = _get_logs_from_api(level, search, limit)
    if file_note:
        result["warnings"] = [file_note, *result.get("warnings", [])]
    return result


def _get_logs_from_api(level: str | None, search: str | None, limit: int) -> dict:
    runs = [r for r in fetch_runs(20, 1, None) if r.get("id")]
    if not runs:
        return {"total": 0, "entries": [], "warnings": []}
    entries: list[dict] = []
    warnings: list[str] = []
    reachable = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [(pool.submit(fetch_run_log, r["id"], None, None, 200), r) for r in runs]
        for future, run in futures:
            try:
                items = future.result()
                reachable += 1
                entries.extend(_log_entries(items, run) or [_run_summary_entry(run)])
            except Exception as exc:
                if _is_no_log(exc):
                    reachable += 1                      # endpoint works; this run just has no log file
                    entries.append(_run_summary_entry(run))
                else:
                    warnings.append(f"Run {run['id']}: {exc}")
                    entries.append(_run_summary_entry(run))
    if reachable == 0:
        found = _get_logs_from_discovered(level, search, limit)
        if found:
            return found
        raise TrustedSourceAPIError("Trusted Source run logs could not be retrieved. First error: " + (warnings[0] if warnings else "unknown error"))
    if level:
        entries = [e for e in entries if e["level"] == level.upper() or (level.upper() == "WARNING" and e["level"] == "WARN")]
    if search:
        q = search.lower()
        entries = [e for e in entries if q in str(e["message"]).lower() or q in str(e["raw"]).lower() or q in str(e.get("site") or "").lower()]
    entries.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
    return {"total": len(entries), "entries": entries[:max(1, min(int(limit), 500))], "warnings": warnings[:5], "origin": "runs"}


# ---------------------------------------------------------------------------
# Manage: add URL (website) / add keyword.  Endpoint paths and payload field
# names are env-configurable because they must match the scraper's API.
# Use GET /api/website-scraper/diagnostics to see the scraper's real routes.
# ---------------------------------------------------------------------------
TS_SOURCES_PATH = os.getenv("TS_SOURCES_PATH", "/api/ts/sources")
TS_KEYWORDS_PATH = os.getenv("TS_KEYWORDS_PATH", "/api/ts/keywords")
TS_SOURCE_URL_FIELD = os.getenv("TS_SOURCE_URL_FIELD", "url")
TS_SOURCE_NAME_FIELD = os.getenv("TS_SOURCE_NAME_FIELD", "name")
TS_KEYWORD_FIELD = os.getenv("TS_KEYWORD_FIELD", "keyword")


def _ident(item: dict, kind: str) -> str:
    return str(item.get("id") or item.get("_id") or (item.get("url") if kind == "sources" else item.get("keyword")) or "")


def _norm_source(i: dict) -> dict:
    return {**i, "id": _ident(i, "sources"), "url": i.get("url") or i.get("base_url") or "", "label": i.get("label") or i.get("name") or i.get("site_name") or "",
            "group": i.get("group") or i.get("group_name") or "", "type": i.get("type") or i.get("source_type") or "", "language": i.get("language") or i.get("lang") or "",
            "enabled": bool(i.get("enabled", i.get("is_enabled", True)))}


def _norm_keyword(i: dict) -> dict:
    return {**i, "id": _ident({**i, "keyword": i.get("keyword") or i.get("term") or i.get("name") or ""}, "keywords"),
            "keyword": i.get("keyword") or i.get("term") or i.get("name") or i.get("text") or "", "group": i.get("group") or i.get("group_name") or "",
            "match_type": i.get("match_type") or i.get("match") or "phrase", "targets": i.get("targets") or i.get("target_sources") or "All sources",
            "efficacy": i.get("efficacy"), "enabled": bool(i.get("enabled", i.get("is_enabled", True)))}


_RESOLVED: dict[str, str] = {}


def _candidates(kind: str) -> list[str]:
    base = [TS_SOURCES_PATH, "/api/ts/sources/urls", "/api/ts/urls", "/api/ts/sources"] if kind == "sources" \
        else [TS_KEYWORDS_PATH, "/api/ts/sources/keywords", "/api/ts/keywords"]
    return list(dict.fromkeys(base))


def _items(payload: Any, kind: str) -> list[dict]:
    """Extract records from a list payload; also handles {group: [records]} dicts."""
    keys = ("sources", "urls") if kind == "sources" else ("keywords", "terms")
    items = _list(payload, *keys)
    if items:
        return items
    if isinstance(payload, dict):
        flat = []
        for k, v in payload.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                flat.extend({**x, "group": x.get("group") or k} for x in v)
        return flat
    return []


def _resolve(kind: str) -> tuple[str, list[dict]]:
    """Find which route actually returns the records; remember it for add/edit/delete."""
    known = _RESOLVED.get(kind)
    if known:
        return known, _items(_get(known), kind)
    first_ok, last_exc = None, None
    for path in _candidates(kind):
        try:
            items = _items(_get(path), kind)
        except Exception as exc:
            last_exc = exc
            continue
        if first_ok is None:
            first_ok = path
        if items:
            _RESOLVED[kind] = path
            return path, items
    if first_ok:
        return first_ok, []
    raise last_exc or TrustedSourceAPIError(f"No {kind} endpoint responded.")


def fetch_sources(limit: int = 1000) -> list[dict]:
    return [_norm_source(i) for i in _resolve("sources")[1][:limit]]


def fetch_keywords(limit: int = 1000) -> list[dict]:
    return [_norm_keyword(i) for i in _resolve("keywords")[1][:limit]]


def _path(kind: str) -> str:
    return _RESOLVED.get(kind) or _candidates(kind)[0]



# ---------------------------------------------------------------------------
# Crawl now: start the scraper's crawl for specific URL(s). The route and body
# are discovered from the scraper's openapi.json (look for a POST route with
# "crawl" in its path), so no route names need to be guessed.
# ---------------------------------------------------------------------------
def _deref(spec: dict, node: Any, depth: int = 0) -> Any:
    if isinstance(node, dict) and "$ref" in node and depth < 6:
        target: Any = spec
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            target = target.get(part, {}) if isinstance(target, dict) else {}
        return _deref(spec, target, depth + 1)
    return node


def _find_crawl_route(spec: dict) -> tuple[str, dict] | None:
    best = None
    for path, methods in spec.get("paths", {}).items():
        low = path.lower()
        if "crawl" not in low or "post" not in methods or "{" in path or "history" in low:
            continue
        rank = (0 if "/ts/" in low else 1, 0 if low.rstrip("/").endswith("crawl") else 1, len(path))
        if best is None or rank < best[0]:
            best = (rank, path, methods["post"])
    if not best:
        return None
    op = best[2]
    body = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema") or {}
    return best[1], _deref(spec, body)


_CRAWL_JOBS: dict[str, dict] = {}
_CRAWL_LOCK = threading.Lock()
URL_CRAWL_PATHS = ("/api/ts/multi-article/collect", "/api/multi-article/collect")


def _first_enum(prop: dict):
    for v in prop.get("enum") or []:
        if v != "custom":
            return v
    return None


def _build_collect_body(spec: dict, path: str, url: str) -> dict:
    """Build the body for the scraper's single-website collect route from ITS OWN schema."""
    op = spec["paths"][path]["post"]
    schema = _deref(spec, (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema") or {})
    props = {k: _deref(spec, v) for k, v in (schema.get("properties") or {}).items()}
    body: dict[str, Any] = {}
    if "url" in props:
        body["url"] = url
    if "domain" in props:
        body["domain"] = _domain(url)
    if "max_articles" in props:
        body["max_articles"] = int(os.getenv("TS_CRAWL_MAX_ARTICLES", "20"))
    if "persist" in props:
        body["persist"] = True
    if "date_range" in props:
        dr = props["date_range"]
        choice = os.getenv("TS_CRAWL_DATE_RANGE") or dr.get("default") or _first_enum(dr)
        if choice is None:
            for alt in dr.get("anyOf") or []:
                choice = _first_enum(_deref(spec, alt)) or choice
        if choice is not None:
            body["date_range"] = choice
    missing = [r for r in (schema.get("required") or []) if r not in body]
    if missing:
        raise TrustedSourceAPIError(f"{path} also needs {missing}; set TS_CRAWL_DATE_RANGE or send me this message.")
    return body


def _run_job(job_id: str, path: str, body: dict, done: threading.Event) -> None:
    job = _CRAWL_JOBS[job_id]
    try:
        result = _request("POST", path, body=body, read_timeout=float(os.getenv("TS_CRAWL_TIMEOUT", "900")))
        job.update(status="finished", response=str(result)[:300])
    except Exception as exc:
        job.update(status="failed", error=str(exc))
    finally:
        job["finished_at"] = datetime.utcnow().isoformat() + "Z"
        done.set()


def crawl_jobs() -> list[dict]:
    with _CRAWL_LOCK:
        return sorted(_CRAWL_JOBS.values(), key=lambda j: j["started_at"], reverse=True)[:20]


def _start_url_crawl(spec: dict, url: str) -> dict:
    path = next((p for p in URL_CRAWL_PATHS if p in spec.get("paths", {}) and "post" in spec["paths"][p]), None)
    if not path:
        raise TrustedSourceAPIError("The scraper has no single-website collect route, so this website is crawled in the scraper's next scheduled run.")
    body = _build_collect_body(spec, path, url)
    job_id = f"{int(time.time()*1000)}-{abs(hash(url)) % 10000}"
    done = threading.Event()
    with _CRAWL_LOCK:
        _CRAWL_JOBS[job_id] = {"id": job_id, "kind": "url", "target": url, "endpoint": path, "sent": body,
                               "status": "running", "started_at": datetime.utcnow().isoformat() + "Z"}
        for old in sorted(_CRAWL_JOBS)[:-50]:
            _CRAWL_JOBS.pop(old, None)
    threading.Thread(target=_run_job, args=(job_id, path, body, done), daemon=True).start()
    done.wait(4)                                           # quick failures (422, 401...) come back at once
    job = _CRAWL_JOBS[job_id]
    if job["status"] == "failed":
        raise TrustedSourceAPIError(job["error"])
    return {"job_id": job_id, "endpoint": path, "sent": body, "status": job["status"]}


def trigger_crawl(urls: list[str] | None = None, keywords: list[str] | None = None) -> dict:
    """Start a crawl for newly added websites. Keywords are applied by the scraper's schedule unless
    TS_KEYWORD_SEARCH_NOW=1 (a keyword search can touch every website, so it is off by default)."""
    urls = [u.strip() for u in (urls or []) if u and u.strip()]
    keywords = [k.strip() for k in (keywords or []) if k and k.strip()]
    if not urls and not keywords:
        raise ValueError("Give at least one URL or keyword to crawl.")
    spec = _get("/openapi.json", read_timeout=10)
    out: dict[str, Any] = {"jobs": [], "scheduled": [], "endpoint": None}
    for u in urls:
        job = _start_url_crawl(spec, u)
        out["jobs"].append(job)
        out["endpoint"] = job["endpoint"]
    for k in keywords:
        if os.getenv("TS_KEYWORD_SEARCH_NOW") == "1" and "post" in spec.get("paths", {}).get("/api/search", {}):
            result = _request("POST", "/api/search", body={"keyword": k, "match_type": "phrase"}, read_timeout=20)
            out["jobs"].append({"endpoint": "/api/search", "target": k, "status": "started", "response": str(result)[:200]})
            out["endpoint"] = "/api/search"
        else:
            out["scheduled"].append(k)
    out["response"] = out["jobs"][-1] if out["jobs"] else None
    return out


def _clean(kind: str, data: dict) -> dict:
    from urllib.parse import urlparse
    out = {k: (v.strip() if isinstance(v, str) else v) for k, v in data.items() if v is not None and v != ""}
    if kind == "sources":
        if "url" in out:
            u = urlparse(str(out["url"]))
            if u.scheme not in ("http", "https") or not u.netloc:
                raise ValueError("Enter a full website URL starting with http:// or https://")
    elif "keyword" in out:
        out["keyword"] = " ".join(str(out["keyword"]).split())
        if not out["keyword"] or len(out["keyword"]) > 200:
            raise ValueError("Keyword must be 1-200 characters.")
    return out


def create_item(kind: str, data: dict) -> dict:
    body = _clean(kind, data)
    if not body.get("url" if kind == "sources" else "keyword"):
        raise ValueError("A URL is required." if kind == "sources" else "A keyword is required.")
    body.setdefault("enabled", True)
    return _request("POST", _path(kind), body=body, read_timeout=15) or {"ok": True}


def update_item(kind: str, item_id: str, data: dict) -> dict:
    from urllib.parse import quote
    path = f"{_path(kind)}/{quote(item_id, safe='')}"
    body = _clean(kind, data)
    try:
        return _request("PATCH", path, body=body, read_timeout=15) or {"ok": True}
    except TrustedSourceAPIError as exc:
        if "HTTP 405" not in str(exc) and "HTTP 404" not in str(exc):
            raise
        return _request("PUT", path, body=body, read_timeout=15) or {"ok": True}


def delete_item(kind: str, item_id: str) -> dict:
    from urllib.parse import quote
    return _request("DELETE", f"{_path(kind)}/{quote(item_id, safe='')}", read_timeout=15) or {"ok": True}



def _site_status(raw: Any) -> str:
    v = str(raw or "").strip().upper().replace(" ", "_")
    if v in ("FAILED", "ERROR", "FAILURE", "DOWN", "CRITICAL"):
        return "FAILED"
    if v in ("HEALTHY", "SUCCESS", "OK", "COMPLETED", "DONE", "UP"):
        return "HEALTHY"
    if v in ("PARTIAL", "WARNING", "PARTIAL_SUCCESS", "EMPTY"):
        return "PARTIAL"
    if v in ("RUNNING", "IN_PROGRESS", "STARTED"):
        return "RUNNING"
    if v in ("UNCRAWLED", "NEVER", "NEVER_CRAWLED", "PENDING", "NOT_CRAWLED", "NONE", ""):
        return "UNCRAWLED"
    return "UNKNOWN"


def _pick(d: dict, *keys: str) -> Any:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.replace(",", "").strip())
        except ValueError:
            return None
    return None


def _pick_num(d: dict, *keys: str) -> float | None:
    for k in keys:
        n = _num(d.get(k))
        if n is not None:
            return n
    return None


def _domain(u: Any) -> str:
    from urllib.parse import urlparse
    raw = str(u or "").strip().lower()
    if not raw:
        return ""
    host = urlparse(raw if "//" in raw else f"//{raw}").netloc or raw
    return host[4:] if host.startswith("www.") else host


def _ts_epoch(v: Any) -> float:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _article_counts() -> dict[str, float]:
    """Articles per domain from /api/ts/stats/sources (the scraper's own per-source totals)."""
    payload = None
    for params in ({"limit": 5000}, {"top": 5000}, {"top_n": 5000}, None):
        try:
            payload = _get("/api/ts/stats/sources", params=params)
        except Exception:
            continue
        rows = _list(payload, "sources")
        if rows:
            out: dict[str, float] = {}
            for r in rows:
                d = _domain(_pick(r, "domain", "source", "site", "name", "url"))
                n = _pick_num(r, "articles", "count", "article_count", "total")
                if d and n is not None:
                    out[d] = out.get(d, 0) + n
            if len(rows) > 15 or params is None:
                return out
            best = out
    return best if "best" in locals() else {}


def _match_articles(counts: dict[str, float], domain: str):
    if not domain:
        return None
    if domain in counts:
        return counts[domain]
    for d, n in counts.items():                      # news.example.com <-> example.com
        if domain.endswith("." + d) or d.endswith("." + domain):
            return n
    return None


_SIZE_MEMO: dict = {"mtime": None, "path": None, "data": {}}


def _size_cache() -> dict:
    """Per-website data sizes written by tools/ts_size_cache.py (read-only DB aggregate, refreshed on a schedule).
    The monitoring backend itself never queries the scraper's databases."""
    path = os.getenv("TS_SIZE_CACHE") or str(_Path(__file__).resolve().parent.parent / "data" / "ts_size_cache.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _SIZE_MEMO["path"] == path and _SIZE_MEMO["mtime"] == mtime:
        return _SIZE_MEMO["data"]
    try:
        import json as _json
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
    except Exception:
        data = {}
    _SIZE_MEMO.update(path=path, mtime=mtime, data=data if isinstance(data, dict) else {})
    return _SIZE_MEMO["data"]


def get_website_health() -> dict:
    """One row per configured website: articles, size, last scraped, status. Joins the scraper's
    per-site health records with its sources list so any field either one provides is used."""
    health = fetch_health_sites()
    try:
        sources = _resolve("sources")[1]
    except Exception:
        sources = []
    by_domain: dict[str, dict] = {}
    for src in sources:
        by_domain[_domain(_pick(src, "url", "base_url", "site_url", "domain"))] = src
    seen = set()
    merged = []
    for h in health:
        d = _domain(_pick(h, "url", "base_url", "site_url", "domain", "site", "site_name", "name"))
        seen.add(d)
        merged.append({**by_domain.get(d, {}), **{k: v for k, v in h.items() if v is not None}})
    for d, src in by_domain.items():                         # configured but not in health list yet
        if d not in seen:
            merged.append(src)

    counts_by_domain = _article_counts()
    for i in merged:
        if _pick_num(i, "articles_count", "articles_scraped", "articles", "total_articles", "article_count") is None:
            n = _match_articles(counts_by_domain, _domain(_pick(i, "url", "base_url", "site_url", "domain")))
            if n is not None:
                i["articles"] = n

    size_cache = _size_cache()
    size_map = {d: v.get("bytes") for d, v in (size_cache.get("by_domain") or {}).items() if isinstance(v, dict)}
    for i in merged:
        if _pick_num(i, "size_bytes", "data_size_bytes", "total_bytes", "bytes", "content_bytes", "total_size_bytes", "storage_bytes") is None:
            n = _match_articles(size_map, _domain(_pick(i, "url", "base_url", "site_url", "domain")))
            if n is not None:
                i["size_bytes"] = n
    art_map = {d: v.get("articles") for d, v in (size_cache.get("by_domain") or {}).items() if isinstance(v, dict)}
    for i in merged:                                      # scraper stats skip some sites; the database has them
        if _pick_num(i, "articles_count", "articles_scraped", "articles", "total_articles", "article_count") is None:
            n = _match_articles(art_map, _domain(_pick(i, "url", "base_url", "site_url", "domain")))
            if n is not None:
                i["articles"] = n
    if size_map:                                          # database data is loaded: no match = nothing stored (0), not unknown
        for i in merged:
            if _pick_num(i, "articles_count", "articles_scraped", "articles", "total_articles", "article_count") is None and _pick_num(i, "size_bytes", "data_size_bytes", "total_bytes", "bytes", "content_bytes") is None:
                i["articles"] = 0
                i["size_bytes"] = 0
    sites = []
    for i in merged:
        status = _site_status(_pick(i, "status", "health", "state", "last_status", "last_run_status", "outcome"))
        enabled = i.get("enabled", i.get("is_enabled", True))
        http = _pick_num(i, "http_status", "status_code", "last_http_status", "http_code")
        parsed = _pick_num(i, "parsed_pct", "parsed_percent", "parse_rate", "parse_success_rate", "parsed_percentage")
        if parsed is not None and 0 < parsed <= 1:
            parsed *= 100
        error = _pick(i, "last_error", "error", "error_message", "message", "reason")
        state = {"HEALTHY": "OK", "PARTIAL": "WARNING", "FAILED": "ERROR", "RUNNING": "RUNNING"}.get(status, "NOT_CRAWLED")
        detail_bits = []
        if http is not None:
            detail_bits.append(f"HTTP {int(http)}")
        detail_bits.append("Active" if enabled else "Disabled")
        sites.append({
            "name": _pick(i, "label", "site_name", "name", "domain") or _domain(_pick(i, "url", "base_url")) or "—",
            "url": _pick(i, "url", "base_url", "site_url") or "",
            "domain": _domain(_pick(i, "url", "base_url", "site_url", "domain")),
            "group": _pick(i, "group", "group_name", "category", "topic") or "",
            "type": _pick(i, "type", "source_type") or "",
            "enabled": bool(enabled),
            "status": status, "state": state,
            "detail": " · ".join(detail_bits) if state != "ERROR" or not error else f"{' · '.join(detail_bits)} · {str(error)[:90]}",
            "http_status": int(http) if http is not None else None,
            "last_crawl": _pick(i, "last_crawled_at", "last_crawl_at", "last_scraped_at", "last_run_at", "last_crawl", "last_run", "finished_at", "updated_at"),
            "last_success": _pick(i, "last_success_at", "last_successful_at", "last_success", "last_ok_at"),
            "duration_s": _pick_num(i, "duration_seconds", "last_duration_s", "duration_s", "elapsed_seconds", "last_duration"),
            "articles": _pick_num(i, "articles_count", "articles_scraped", "articles", "total_articles", "last_articles", "articles_found", "article_count"),
            "buffer": _pick_num(i, "in_buffer", "buffer_count", "buffered", "buffer", "pending_count"),
            "parsed_pct": round(parsed, 1) if parsed is not None else None,
            "size_bytes": _pick_num(i, "size_bytes", "data_size_bytes", "total_bytes", "bytes", "content_bytes", "total_size_bytes", "storage_bytes", "data_size", "size"),
            "error": error,
        })

    counts = {"HEALTHY": 0, "PARTIAL": 0, "FAILED": 0, "RUNNING": 0, "UNCRAWLED": 0, "UNKNOWN": 0}
    for st in sites:
        counts[st["status"]] += 1
    order = {"FAILED": 0, "PARTIAL": 1, "UNKNOWN": 2, "UNCRAWLED": 3, "RUNNING": 4, "HEALTHY": 5}
    sites.sort(key=lambda x: (order[x["status"]], -_ts_epoch(x["last_crawl"]), str(x["name"]).lower()))

    def total(key):
        vals = [x[key] for x in sites if x[key] is not None]
        return sum(vals) if vals else None

    latest = max((x["last_crawl"] for x in sites if x["last_crawl"]), key=_ts_epoch, default=None)
    missing = [label for key, label in (("articles", "articles scraped"), ("size_bytes", "size of data"), ("last_crawl", "last time scraped"), ("buffer", "buffer count"), ("parsed_pct", "parsed %"), ("http_status", "HTTP status")) if all(x[key] is None for x in sites)]
    return {
        "total": len(sites), "counts": counts, "sites": sites, "fields_missing": [],
        "size_info": ({"label": size_cache.get("label"), "updated_at": size_cache.get("updated_at"),
                       "covered": sum(1 for x in sites if x["size_bytes"])} if size_cache else None),
        "totals": {"endpoints": len(sites), "articles": total("articles"), "size_bytes": total("size_bytes"), "latest": latest,
                   "ok": sum(1 for x in sites if x["state"] == "OK"), "error": sum(1 for x in sites if x["state"] == "ERROR"),
                   "warning": sum(1 for x in sites if x["state"] == "WARNING")},
    }


def diagnostics() -> dict:
    """Check connectivity/auth and list the scraper's real routes (from openapi.json)."""
    result: dict[str, Any] = {"api": "control channel (landing_news control.requests)" if control_transport.enabled() else WEBSITE_SCRAPER_API, "auth_configured": control_transport.enabled() or bool(os.getenv("TS_API_TOKEN") or (os.getenv("TS_API_EMAIL") and os.getenv("TS_API_PASSWORD")))}
    checks = {}
    for name, path in (("health", "/api/ts/pipelines/health"), ("runs", "/api/ts/pipelines/runs"), ("sources", TS_SOURCES_PATH), ("keywords", TS_KEYWORDS_PATH)):
        try:
            _get(path, {"limit": 1} if name == "runs" else None)
            checks[name] = "ok"
        except Exception as exc:
            checks[name] = str(exc)
    try:
        runs = fetch_runs(1, 1, None)
        if runs and runs[0].get("id"):
            try:
                fetch_run_log(runs[0]["id"])
                checks["run_log"] = "ok"
            except Exception as exc:
                checks["run_log"] = str(exc)
        else:
            checks["run_log"] = "no runs returned"
    except Exception as exc:
        checks["run_log"] = str(exc)
    try:
        sample = fetch_health_sites()[:1]
        result["sites_sample_fields"] = sorted(sample[0].keys()) if sample else []
        result["sites_sample_record"] = sample[0] if sample else None
    except Exception as exc:
        result["sites_sample_fields"] = str(exc)
    probes = {}
    for kind in ("sources", "keywords"):
        for path in _candidates(kind):
            try:
                payload = _get(path)
                shape = f"list[{len(payload)}]" if isinstance(payload, list) else f"dict keys={list(payload)[:8]}" if isinstance(payload, dict) else type(payload).__name__
                probes[f"{kind}: {path}"] = f"{len(_items(payload, kind))} records ({shape})"
            except Exception as exc:
                probes[f"{kind}: {path}"] = str(exc)[:160]
    result["list_probes"] = probes
    result["resolved_paths"] = dict(_RESOLVED)
    try:
        cr = _find_crawl_route(_get("/openapi.json", read_timeout=10))
        result["crawl_route"] = {"path": cr[0], "body_fields": list((cr[1].get("properties") or {}).keys()), "required": cr[1].get("required")} if cr else None
    except Exception as exc:
        result["crawl_route"] = str(exc)
    result["checks"] = checks
    result["log_routes_found"] = _discover_log_paths()
    try:
        spec = _get("/openapi.json", read_timeout=10)
        result["routes"] = sorted(f"{m.upper()} {p}" for p, ms in spec.get("paths", {}).items() if "/ts/" in p or "source" in p or "keyword" in p or "log" in p for m in ms)
    except Exception as exc:
        result["routes_error"] = str(exc)
    return result


def get_trends() -> dict:
    payload = fetch_timeseries()
    points = _list(payload, "points", "timeseries", "items", "data", "series")
    flattened = []
    for item in points:
        nested = item.get("points") or item.get("data") or item.get("values")
        if isinstance(nested, list):
            for point in nested:
                if isinstance(point, dict):
                    flattened.append({"series_name": item.get("name") or item.get("label"), **point})
        else:
            flattened.append(item)
    converted = []
    for p in flattened:
        ts = p.get("date") or p.get("day") or p.get("timestamp") or p.get("ts") or p.get("bucket")
        rows = next((p[k] for k in ("articles", "articles_total", "count", "total", "articles_count", "scraped") if isinstance(p.get(k), (int, float))), None)
        failed = next((p[k] for k in ("failed", "failures", "failed_count") if isinstance(p.get(k), (int, float))), 0)
        if ts:
            converted.append({"ts": ts, "rows_new": rows, "warning_count": failed, "duration_seconds": p.get("duration_seconds") or p.get("duration_s")})
    return {"source": "Trusted Source", "trends": {"articles": {"label": "Articles over time", "points": converted}, "failures": {"label": "Failures over time", "points": [{**p, "rows_new": p["warning_count"]} for p in converted]}}, "checkpoint_windows": []}
