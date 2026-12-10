"""
main.py
=======
News Monitoring backend, mounted by unified_api at /api/newsmon (prefix-stripped, so its routes keep the
/api/... paths the ported UI calls: /api/newsmon/api/dashboard, ...).

Serves parsed, translated, status-scored pipeline data for SATP and GDELT
(DB or log files), plus live Trusted Source API monitoring.

Auth: every route needs a platform sign-in (auth.deps.require_user); every POST/PATCH/DELETE also needs the admin role
(auth.deps.require_admin). NEWSMON_DEV_NOAUTH=1 lifts both for local testing only.

Standalone: cd backend && NEWSMON_DEV_NOAUTH=1 uvicorn newsmon_backend.main:app --port 8000
"""
import logging
import os
import statistics
import threading
import time
from datetime import datetime
import requests

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Response

from . import config, status_engine, trusted_source_client, email_alerts
from .trusted_source_client import TrustedSourceAPIError
from . import gdelt_monitor
from . import url_validation
from . import satp_remote
from . import db_source
from . import tracker
from . import narrative
from . import ts_articles
from . import gdelt_articles
from . import satp_content
from . import workspace
from . import sites_store
from . import alerts
from .error_translations import translate, translate_with_flag
from .parsers.satp_parser import load_all_satp_data
from .parsers.gdelt_parser import load_all_gdelt_data

logger = logging.getLogger("backend.newsmon")


def _auth_dependencies():
    """(read gate, write gate). Imported lazily so this module stays importable with no .env (offline tests)."""
    if os.getenv("NEWSMON_DEV_NOAUTH", "").strip() == "1":
        logger.warning("NEWSMON_DEV_NOAUTH=1: News Monitoring routes are NOT authenticated (local testing only)")

        async def _none():
            return {"id": 0, "role": "admin", "username": "dev-noauth"}
        return _none, _none
    from auth.deps import require_admin, require_user
    return require_user, require_admin


_READ, _WRITE = _auth_dependencies()
_ADMIN = [Depends(_WRITE)]

# Same origin as the platform now (no CORS middleware): the UI is served by the platform and calls /api/newsmon/*.
app = FastAPI(title="News Monitoring API", dependencies=[Depends(_READ)])

# ---------------------------------------------------------------------------
# Simple in-memory cache — log files are re-parsed at most every 20 seconds,
# so the UI stays responsive without hammering disk on every request.
# ---------------------------------------------------------------------------
_CACHE = {}
_CACHE_TTL_SECONDS = 20


_CACHE_LOCK = threading.Lock()
_CACHE_REFRESHING = set()


def _cache_refresh(key, loader):
    try:
        value = loader()
        _CACHE[key] = {"at": time.time(), "value": value}
    except Exception:
        pass          # keep serving the older value
    finally:
        with _CACHE_LOCK:
            _CACHE_REFRESHING.discard(key)


def _cached(key, loader):
    """Stale-while-revalidate: after the first call, a request never waits for a refresh. An old value is returned at once
    and refreshed in the background."""
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit["at"] < _CACHE_TTL_SECONDS:
        return hit["value"]
    if hit:
        with _CACHE_LOCK:
            if key not in _CACHE_REFRESHING:
                _CACHE_REFRESHING.add(key)
                threading.Thread(target=_cache_refresh, args=(key, loader), daemon=True).start()
        return hit["value"]
    value = loader()
    _CACHE[key] = {"at": now, "value": value}
    return value


_STALE_MAX_SECONDS = 15 * 60


def _ts_bad(value) -> bool:
    return isinstance(value, dict) and value.get("aggregate_status") == "NOT_REPORTING" and bool(value.get("error"))


def _cached_ts(key, loader):
    """Trusted Source calls can be slow while the scraper is busy crawling. Keep the last good
    answer for up to 15 minutes and serve it (marked stale) instead of flipping the page to
    'Not reporting' for one slow request."""
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit["at"] < _CACHE_TTL_SECONDS and not hit.get("stale"):
        return hit["value"]
    good = _CACHE.get(key + ":good")
    err = None
    try:
        value = loader()
        failed = _ts_bad(value)
    except Exception as exc:
        value, failed, err = None, True, exc
    if failed:
        if good and now - good["at"] < _STALE_MAX_SECONDS:
            stale = dict(good["value"]) if isinstance(good["value"], dict) else good["value"]
            if isinstance(stale, dict):
                stale["stale"] = True
                stale["stale_age_seconds"] = int(now - good["at"])
            _CACHE[key] = {"at": now, "value": stale, "stale": True}
            return stale
        if value is None:
            raise err
        _CACHE[key] = {"at": now, "value": value}
        return value
    _CACHE[key] = {"at": now, "value": value}
    _CACHE[key + ":good"] = {"at": now, "value": value}
    return value


def _load_satp():
    if db_source.enabled("satp"):
        return db_source.load_satp()
    if config.SATP_LOG_URL:
        satp_remote.refresh(config.SATP_LOG_URL, config.SATP_LOG_DIR)
    return load_all_satp_data(config.SATP_LOG_DIR)


@app.get("/api/satp/server-health")
def satp_server_health():
    """Is the SATP server's own /health endpoint reachable, and when did we last read its log?"""
    out = {"log_url": config.SATP_LOG_URL or None, "log": satp_remote.state()}
    out["health"] = satp_remote.health(config.SATP_HEALTH_URL) if config.SATP_HEALTH_URL else None
    return out


def get_satp_runs():
    data = _cached("satp_runs", _load_satp)
    if isinstance(data, tuple):
        return data
    return data, []


def get_gdelt_data():
    if db_source.enabled("gdelt"):
        return _cached("gdelt_data", db_source.load_gdelt)
    return _cached("gdelt_data", lambda: load_all_gdelt_data(config.GDELT_LOG_DIR))


SATP_PIPELINE_KEYS = ["terrorism_updates", "incidents", "second_sight", "assessments", "documents"]
SATP_LABELS = {
    "terrorism_updates": "Terrorism Updates",
    "incidents": "Incidents",
    "second_sight": "Second Sight",
    "assessments": "Assessments",
    "documents": "Documents",
}


def _satp_pipeline_statuses():
    runs, _ = get_satp_runs()
    statuses = {}
    for key in SATP_PIPELINE_KEYS:
        statuses[key] = status_engine.compute_pipeline_status(f"satp.{key}", runs.get(key, []))
    return statuses, runs


def _gdelt_pipeline_statuses():
    """GDELT's own pipeline only. The "trusted articles" pipeline that GDELT's scraper also writes belongs to the Trusted Source
    section (see /api/website-scraper/trusted-articles), so it is left out of every GDELT screen: its runs are emptied here."""
    data = get_gdelt_data()
    statuses = {"daily_ingestion": status_engine.compute_pipeline_status("gdelt.daily_ingestion", data["daily_ingestion"])}
    return statuses, {**data, "trusted_scraping": []}


# ---------------------------------------------------------------------------
# Helpers for translating run detail into plain language
# ---------------------------------------------------------------------------

def _satp_run_summary(run):
    friendly_warnings = [translate(w["raw"].split("\n")[0]) for w in run.get("warnings", [])]
    friendly_errors = [translate(e["raw"].split("\n")[0]) for e in run.get("errors", [])]
    return {
        **run,
        "friendly_warnings": friendly_warnings,
        "friendly_errors": friendly_errors,
        "detail": _satp_run_detail(run),
    }


def _gdelt_run_summary(run):
    friendly_error = None
    if run.get("status") == "FAILED" and run.get("raw_error"):
        friendly_error, recognized = translate_with_flag(run["raw_error"])
    reasons = [translate(r) for r in run.get("blocked_reasons", [])]
    return {
        **run,
        "friendly_error": friendly_error,
        "friendly_blocked_reasons": reasons,
        "detail": _gdelt_run_detail(run, "trusted"),
    }


def _gdelt_daily_run_summary(run):
    friendly_embed_error = None
    if run.get("embed_error"):
        friendly_embed_error, _ = translate_with_flag(run["embed_error"])
    reasons = [translate(r) for r in run.get("blocked_reasons", [])]
    return {
        **run,
        "friendly_embed_error": friendly_embed_error,
        "friendly_blocked_reasons": reasons,
        "detail": _gdelt_run_detail(run, "daily"),
    }



# ---------------------------------------------------------------------------
# Run detail (shown when a log row is clicked). Built ONLY from fields the log
# parsers really extract, so every value can be checked in the raw log file.
# ---------------------------------------------------------------------------

def _secs_between(a, b):
    try:
        return max(0, int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()))
    except Exception:
        return None


def _fmt_secs(n):
    if n is None:
        return "not available"
    m, s = divmod(int(n), 60)
    h, m = divmod(m, 60)
    return (f"{h}h " if h else "") + (f"{m}m " if m or h else "") + f"{s}s"


def _zero_reason_scrape(scr):
    """Explain why a scraping pass inserted 0 rows, using only logged counts."""
    if not scr:
        return "The log has no scraping section for this run."
    unique, already, to_scrape, inserted = (scr.get(k) for k in ("unique_urls", "already_in_db", "to_scrape", "inserted"))
    if inserted:
        return None
    if unique == 0:
        return "No new data: the source returned 0 URLs for this time window."
    if to_scrape == 0 and already:
        return f"Duplicates: all {already} URL(s) were already in the database, so nothing new was inserted."
    counts = scr.get("outcome_counts") or {}
    if counts.get("FAILED"):
        return f"Other: {counts.get('FAILED')} URL(s) failed to scrape, so nothing was inserted (see failure breakdown)."
    return "Inserted count is 0 and the log gives no further reason."


def _gdelt_run_detail(run, kind):
    started, finished = run.get("started_at"), run.get("finished_at")
    rows = [
        ["Run status", run.get("status")],
        ["Started", started],
        ["Finished", finished or "still running / no end line in log"],
        ["Total duration", _fmt_secs(_secs_between(started, finished)) if finished else "not available"],
    ]
    timeline, stopped, zero = [], None, None
    if kind == "daily":
        exits = run.get("exits") or {}
        for label, key in (("GDELT ingestion", "ingest_exit"), ("URL scraping", "scrape_exit"),
                           ("OpenSearch bootstrap", "index_bootstrap_exit"), ("OpenSearch indexing", "opensearch_exit")):
            if key in exits:
                ok = exits[key] == 0
                timeline.append({"stage": label, "result": "OK" if ok else f"FAILED (exit code {exits[key]})"})
                if not ok and stopped is None:
                    stopped = label
        ing = run.get("ingestion") or {}
        if ing:
            rows.append(["GDELT feeds inserted", ", ".join(f"{k}: {v.get('inserted', 0)}" for k, v in ing.items() if isinstance(v, dict))])
        scr = run.get("scraping") or {}
        rows += [["URLs found", scr.get("unique_urls")], ["Already in database", scr.get("already_in_db")],
                 ["Sent to scrape", scr.get("to_scrape")], ["New articles inserted", run.get("total_inserted")]]
        if not run.get("total_inserted") and run.get("status") != "FAILED":
            zero = _zero_reason_scrape(scr)
        if run.get("ingestion_error"):
            rows.append(["Ingestion error", run["ingestion_error"].split("\n")[0]])
    else:
        for label, key in (("URL scraping", "scrape_exit"), ("Publication metadata", "publication_exit"), ("OpenSearch indexing", "opensearch_exit")):
            if run.get(key) is not None:
                ok = run[key] == 0
                timeline.append({"stage": label, "result": "OK" if ok else f"FAILED (exit code {run[key]})"})
                if not ok and stopped is None:
                    stopped = label
        counts = run.get("outcome_counts") or {}
        rows += [["Scrape duration", _fmt_secs(run.get("scrape_duration_s"))],
                 ["URLs done / failed / pending / skipped",
                  f"{counts.get('DONE', 0)} / {counts.get('FAILED', 0)} / {counts.get('PENDING', 0)} / {counts.get('SKIPPED', 0)}"],
                 ["New articles inserted", run.get("inserted")]]
        if not run.get("inserted") and run.get("status") != "FAILED":
            zero = _zero_reason_scrape({"unique_urls": sum(counts.values()) or None, "already_in_db": None,
                                        "to_scrape": None, "inserted": run.get("inserted"), "outcome_counts": counts})
    stopped = stopped or run.get("root_cause_stage")
    if run.get("status") == "FAILED":
        rows.append(["Run stopped at stage", stopped or "not identifiable from log"])
        rows.append(["Time of failure", finished or started])
    return {"rows": rows, "timeline": timeline, "zero_reason": zero,
            "failure_breakdown": run.get("failure_breakdown") or None}


def _satp_run_detail(run):
    started, finished = run.get("started_at"), run.get("finished_at")
    warns = [translate(w["raw"].split("\n")[0]) for w in run.get("warnings", [])]
    errs = [translate(e["raw"].split("\n")[0]) for e in run.get("errors", [])]
    rows = [["Run status", run.get("status")], ["Check started", started], ["Check finished", finished],
            ["Duration", _fmt_secs(_secs_between(started, finished))], ["New items inserted", run.get("rows_new")],
            ["Warnings in this run", len(warns)], ["Errors in this run", len(errs)]]
    zero = None
    if not run.get("rows_new") and not errs:
        zero = (f"No new data: the check from {started} to {finished} found nothing new to insert "
                "(the source had no new items, or they were already stored). The SATP log does not separate these two cases.")
    why = None
    if run.get("status") == "PARTIAL" and warns:
        why = ("Partial because the run logged warning(s), even though " + str(run.get("rows_new") or 0)
               + " new item(s) were saved: " + " | ".join(warns[:3]))
    if errs:
        rows.append(["Error detail", " | ".join(errs[:3])])
    return {"rows": rows, "timeline": [], "zero_reason": zero, "why_partial": why, "failure_breakdown": None}


# ---------------------------------------------------------------------------
# Global dashboard
# ---------------------------------------------------------------------------

def _last_run_card(run, label=None):
    """The small 'last run' block on a dashboard card."""
    if not run:
        return None
    return {"label": label, "status": run.get("status"), "started_at": run.get("started_at"),
            "finished_at": run.get("finished_at"), "duration_seconds": run.get("duration_seconds"), "message": run.get("status_message")}


def _ts_dashboard_extras():
    """Last Trusted Source run + its success/empty/failed/remaining split, from the scraper log table."""
    if not db_source.enabled("ts"):
        return None, None, []
    try:
        runs = _cached("ts_runs_dash", lambda: db_source.ts_fetch_runs(30, None))
        chronic = _cached("ts_chronic", db_source.ts_chronic_sites)
    except Exception:
        return None, None, []
    if not runs:
        return None, None, []
    latest = runs[0]
    breakdown = {"unit": "sites", "success": latest["sites_success"], "empty": latest["sites_empty"], "failed": latest["sites_failed"],
                 "in_progress": latest["sites_in_progress"], "remaining": latest["sites_remaining"], "total": latest["expected_sites"],
                 "run_status": latest["status"]}
    items = []
    if latest["status"] in ("INTERRUPTED", "STALLED", "FAILED"):
        items.append({"source": "Trusted Source", "pipeline": "Website crawl", "severity": "WARNING" if latest["status"] != "FAILED" else "CRITICAL",
                      "message": latest["status_message"], "link": "/website-scraper"})
    if chronic:
        items.append({"source": "Trusted Source", "pipeline": "Website crawl", "severity": "WARNING",
                      "message": f"{len(chronic)} website(s) failed in at least 3 of the last 5 runs (most often: {chronic[0]['reason'] or 'unknown reason'}).",
                      "link": "/website-scraper"})
    return _last_run_card(latest, "Trusted Source crawl"), breakdown, items


from .narrative import gdelt_breakdown as _gdelt_breakdown  # noqa: E402


def _gdelt_dashboard_extras(data):
    runs = data.get("daily_ingestion") or []
    if not runs:
        return None, None, []
    last = runs[-1]
    breakdown = _gdelt_breakdown(last)
    started, finished = last.get("started_at"), last.get("finished_at")
    card = {"label": "Daily ingestion", "status": last.get("status"), "started_at": started, "finished_at": finished,
            "duration_seconds": None, "message": None}
    items = []
    if db_source.enabled("gdelt"):
        try:
            sch = _cached("gdelt_sched", db_source.gdelt_scheduler_state)
        except Exception:
            sch = {}
        if sch.get("available") and sch.get("consecutive_failures", 0) >= 3:
            behind = f", {sch['windows_behind']} hourly windows behind" if sch.get("windows_behind") else ""
            items.append({"source": "GDELT", "pipeline": "Hourly scheduler", "severity": "CRITICAL",
                          "message": f"The hourly GDELT scheduler has failed {sch['consecutive_failures']} runs in a row{behind}. "
                                     f"Last fully successful run: {sch.get('last_success_at') or 'unknown'}.", "link": "/gdelt"})
    return card, breakdown, items


@app.get("/api/dashboard")
def dashboard():
    satp_statuses, satp_runs = _satp_pipeline_statuses()
    gdelt_statuses, gdelt_data = _gdelt_pipeline_statuses()

    satp_agg = status_engine.aggregate_source_status(satp_statuses)
    gdelt_agg = status_engine.aggregate_source_status(gdelt_statuses)
    ts_overview = _cached_ts("ts_overview", trusted_source_client.get_trusted_source_overview)
    ts_monitoring = ts_overview.get("monitoring", {})

    ts_last, ts_breakdown, ts_items = _ts_dashboard_extras()
    gd_last, gd_breakdown, gd_items = _gdelt_dashboard_extras(gdelt_data)
    satp_latest = max((r[-1] for r in satp_runs.values() if r), key=lambda x: x.get("started_at") or "", default=None)

    sources = [
        {
            "key": "satp",
            "name": "SATP",
            "last_run": ({"label": "SATP pipelines", "status": satp_latest.get("status"), "started_at": satp_latest.get("started_at"),
                          "finished_at": satp_latest.get("finished_at"), "duration_seconds": None, "message": None} if satp_latest else None),
            "breakdown": None,
            "status": satp_agg,
            "integrated": True,
            "pipelines_total": len(satp_statuses),
            "pipelines_healthy": sum(1 for p in satp_statuses.values() if p["status"] in ("HEALTHY", "HEALTHY_PARTIAL")),
            "headline": _satp_headline(satp_statuses),
            "sparkline": _satp_sparkline(satp_runs),
        },
        {
            "key": "gdelt",
            "name": "GDELT",
            "last_run": gd_last, "breakdown": gd_breakdown,
            "status": gdelt_agg,
            "integrated": True,
            "pipelines_total": len(gdelt_statuses),
            "pipelines_healthy": sum(1 for p in gdelt_statuses.values() if p["status"] in ("HEALTHY", "HEALTHY_PARTIAL")),
            "headline": _gdelt_headline(gdelt_statuses, gdelt_data),
            "sparkline": _gdelt_sparkline(gdelt_data),
        },
        {
            "key": "website_scraper",
            "name": "Trusted Source",
            "last_run": ts_last, "breakdown": ts_breakdown,
            "status": ts_overview.get("aggregate_status", "NOT_REPORTING"),
            "integrated": True,
            "pipelines_total": ts_monitoring.get("configured") if ts_monitoring.get("configured") is not None else 0,
            "pipelines_healthy": ts_monitoring.get("pipelines_healthy") if ts_monitoring.get("pipelines_healthy") is not None else 0,
            "headline": (
                ts_overview.get("error") or
                (f"{ts_monitoring.get('sources_enabled') if ts_monitoring.get('sources_enabled') is not None else ts_monitoring.get('configured', '—')} configured websites; "
                 f"{ts_monitoring.get('articles_total') if ts_monitoring.get('articles_total') is not None else '—'} articles recorded.")
            ),
            "sparkline": [{"v": r["rows_new"]} for r in ts_overview.get("recent_activity", []) if isinstance(r.get("rows_new"), (int, float))],
        },
    ]

    needs_attention = []
    needs_attention += _satp_attention_items(satp_statuses)
    needs_attention += _gdelt_attention_items(gdelt_statuses, gdelt_data)
    needs_attention += gd_items + ts_items
    if ts_overview.get("aggregate_status") in ("NOT_REPORTING", "CRITICAL", "WARNING"):
        needs_attention.append({
            "source": "Trusted Source",
            "pipeline": "Website Scraper API",
            "severity": ts_overview.get("aggregate_status"),
            "message": ts_overview.get("error") or "Trusted Source reports websites requiring attention.",
            "link": "/website-scraper",
        })

    severity_rank = {"CRITICAL": 0, "NOT_REPORTING": 1, "WARNING": 2}
    needs_attention.sort(key=lambda x: severity_rank.get(x["severity"], 9))

    healthy_count = sum(1 for s in sources if s["status"] in ("HEALTHY", "HEALTHY_PARTIAL"))
    return {
        "generated_at": _iso_now(),
        "summary": f"{healthy_count} of {len([s for s in sources if s['integrated']])} active sources healthy",
        "sources": sources,
        "needs_attention": needs_attention,
    }


# ---------------------------------------------------------------------------
# Unified pipeline-health board (SATP + GDELT + Trusted Source)
# ---------------------------------------------------------------------------

def _row(source_key, source_name, key, label, st, total_runs=None, issue=None):
    st = st or {}
    return {
        "source_key": source_key, "source_name": source_name, "key": key, "label": label,
        "status": st.get("status", "NOT_REPORTING"), "reason": st.get("reason"),
        "last_activity": st.get("last_activity"), "last_success": st.get("last_success"),
        "stopped_since": st.get("stopped_since") or st.get("inactive_since"),
        "hours_since_activity": st.get("hours_since_activity"),
        "next_expected_run": st.get("next_expected_run"),
        "uptime_percent": st.get("uptime_percent"), "clean_percent": st.get("clean_percent"), "run_strip": st.get("run_strip") or [],
        "total_runs": total_runs, "latest_issue": issue,
    }


def _first(items):
    return items[0] if items else None


@app.get("/api/health-board")
def health_board():
    rows = []
    satp_statuses, satp_runs = _satp_pipeline_statuses()
    for key in SATP_PIPELINE_KEYS:
        runs = satp_runs.get(key, [])
        last = _satp_run_summary(runs[-1]) if runs else None
        issue = None
        if last:
            issue = _first(last.get("friendly_errors")) or _first(last.get("friendly_warnings"))
        rows.append(_row("satp", "SATP", key, SATP_LABELS[key], satp_statuses[key], len(runs), issue))

    gdelt_statuses, gdata = _gdelt_pipeline_statuses()
    for key, runs, summ in (("daily_ingestion", gdata["daily_ingestion"], _gdelt_daily_run_summary),):
        last = summ(runs[-1]) if runs else None
        issue = None
        if last:
            issue = last.get("friendly_error") or last.get("friendly_embed_error") or _first(last.get("friendly_blocked_reasons"))
        rows.append(_row("gdelt", "GDELT", key, GDELT_LABELS[key], gdelt_statuses[key], len(runs), issue))

    ta_runs = get_gdelt_data()["trusted_scraping"]       # the trusted-articles pipeline is listed under Trusted Source
    if ta_runs:
        ta_last = _gdelt_run_summary(ta_runs[-1])
        rows.append(_row("website-scraper", "Trusted Source", "trusted_articles", "Trusted articles", status_engine.compute_pipeline_status("gdelt.trusted_scraping", ta_runs), len(ta_runs),
                         ta_last.get("friendly_error") or _first(ta_last.get("friendly_blocked_reasons"))))
    ts = _cached_ts("ts_overview", trusted_source_client.get_trusted_source_overview)
    ts_error = ts.get("error")
    for p in ts.get("pipelines", []):
        issue = None
        for r in ts.get("recent_activity", []):
            if r.get("pipeline") == p.get("label") and r.get("status") in ("FAILED", "PARTIAL"):
                issue = r.get("summary")
                break
        rows.append(_row("website-scraper", "Trusted Source", p.get("key"), p.get("label"), p.get("status"), p.get("total_runs"), issue or (ts_error if p.get("status", {}).get("status") == "NOT_REPORTING" else None)))

    def bucket(s):
        if s in ("HEALTHY", "HEALTHY_PARTIAL", "RUNNING"):
            return "healthy"
        if s == "WARNING":
            return "degraded"
        if s in ("CRITICAL", "STOPPED"):
            return "down"
        return "not_reporting"

    summary = {"healthy": 0, "degraded": 0, "down": 0, "not_reporting": 0}
    for r in rows:
        summary[bucket(r["status"])] += 1

    mon = ts.get("monitoring", {})
    ts_last, ts_breakdown, ts_items = _ts_dashboard_extras()
    gd_last, gd_breakdown, gd_items = _gdelt_dashboard_extras(gdata)
    satp_latest = max((r[-1] for r in satp_runs.values() if r), key=lambda x: x.get("started_at") or "", default=None)
    satp_last = ({"label": "SATP pipelines", "status": satp_latest.get("status"), "started_at": satp_latest.get("started_at"),
                  "finished_at": satp_latest.get("finished_at"), "duration_seconds": None, "message": None} if satp_latest else None)
    sources = [
        {"key": "satp", "name": "SATP", "status": status_engine.aggregate_source_status(satp_statuses), "last_run": satp_last, "breakdown": None},
        {"key": "gdelt", "name": "GDELT", "status": status_engine.aggregate_source_status(gdelt_statuses), "last_run": gd_last, "breakdown": gd_breakdown},
        {"key": "website-scraper", "name": "Trusted Source", "status": ts.get("aggregate_status", "NOT_REPORTING"), "last_run": ts_last, "breakdown": ts_breakdown,
         "note": ts_error or (f"{mon.get('configured')} websites configured; {mon.get('pipelines_failed') or 0} failing" if mon.get("configured") is not None else None)},
    ]
    attention = gd_items + ts_items
    return {"generated_at": _iso_now(), "summary": summary, "sources": sources, "pipelines": rows, "attention": attention}


def _warm_loop():
    """Keep the heavy caches full so no page waits for them: the first request after a restart used to take ~15 s, and then one
    request a minute paid for a refresh. Every 30 s this asks for what the screens ask for; stale pieces refresh in the background."""
    time.sleep(1)
    while True:
        today = datetime.now(db_source._tz()).date() if db_source.enabled("ts") else None
        calls = [lambda: tracker.build_today(), lambda: tracker.list_issues("open")]
        if today:
            ds, mo = str(today), today.strftime("%Y-%m")
            calls += [lambda: website_scraper_day(ds), lambda: website_scraper_month(mo), lambda: website_scraper_trusted_articles(ds),
                      lambda: workspace_day("gdelt", ds), lambda: workspace_day("satp", ds), lambda: workspace_month("gdelt", mo),
                      lambda: workspace_month("satp", mo), lambda: website_scraper_content_sources(), lambda: website_scraper_chronic_sites(5, 3),
                      lambda: health_board(), lambda: dashboard()]
        for call in calls:
            try:
                call()
            except Exception:
                pass
        time.sleep(30)


def _configured() -> bool:
    """True when there is something to monitor: a database source, or an existing log folder. An unconfigured deployment (and the
    offline test suite) must not run a background loop that can only fail."""
    if os.getenv("NEWSMON_ENABLED", "1").strip() == "0":
        return False
    if os.getenv("NEWS_DB_URL", "").strip() and (os.getenv("DB_SOURCES", "").strip()):
        return True
    return any(p.exists() for p in (config.SATP_LOG_DIR, config.GDELT_LOG_DIR)) or bool(os.getenv("WEBSITE_SCRAPER_API", "").strip()) or bool(os.getenv("TS_CONTROL_DSN", "").strip())


@app.on_event("startup")
def _start_cache_warmer():
    if not _configured():
        logger.info("newsmon: no data source configured (NEWS_DB_URL+DB_SOURCES, log dirs or WEBSITE_SCRAPER_API); cache warmer not started")
        return
    threading.Thread(target=_warm_loop, daemon=True, name="cache-warmer").start()


@app.on_event("startup")
def _start_alert_checker():
    """Start the email-alert checker (does nothing unless ALERT_EMAIL_ENABLED=1)."""
    alerts.start(lambda: health_board()["pipelines"])


@app.get("/api/alerts/status")
def alerts_status():
    return alerts.status()


@app.post("/api/alerts/test", dependencies=_ADMIN)
def alerts_test():
    return alerts.send_test()


@app.post("/api/alerts/check-now", dependencies=_ADMIN)
def alerts_check_now(send: bool = Query(True)):
    return alerts.check_once(lambda: health_board()["pipelines"], send=send)


@app.get("/api/health-issues")
def health_issues(limit: int = Query(25, ge=1, le=100)):
    """Latest errors/warnings across all three sources (kept separate so the board loads fast)."""
    issues, notes = [], []
    try:
        for e in satp_logs(pipeline=None, severity=None, search=None, limit=1000)["entries"]:
            if e["level"] in ("ERROR", "WARNING"):
                issues.append({**e, "source": "SATP", "link": "/satp/logs"})
    except Exception as exc:
        notes.append(f"SATP: {exc}")
    try:
        for e in gdelt_logs(severity=None, search=None, limit=1000, start_date=None, end_date=None)["entries"]:
            if e["level"] in ("ERROR", "WARNING"):
                issues.append({**e, "source": "GDELT", "link": "/gdelt/logs"})
    except Exception as exc:
        notes.append(f"GDELT: {exc}")
    try:
        ts = _cached("ts_issues", lambda: trusted_source_client.get_logs(None, None, 300))
        for e in ts["entries"]:
            if e["level"] in ("ERROR", "WARNING"):
                issues.append({**e, "source": "Trusted Source", "link": "/website-scraper/logs"})
    except Exception as exc:
        notes.append(f"Trusted Source: {exc}")
    issues.sort(key=lambda e: str(e.get("ts") or ""), reverse=True)
    return {"total": len(issues), "issues": issues[:limit], "notes": notes}


def _satp_headline(statuses):
    not_reporting = [k for k, v in statuses.items() if v["status"] == "NOT_REPORTING"]
    if len(not_reporting) == len(statuses):
        hrs = statuses["incidents"]["hours_since_activity"]
        days = (hrs or 0) / 24
        return f"Not reporting — no activity in about {days:.0f} days."
    critical = [k for k, v in statuses.items() if v["status"] == "CRITICAL"]
    if critical:
        return f"{len(critical)} pipeline(s) in a critical state."
    return "Reporting normally."


def _gdelt_headline(statuses, data):
    daily_runs = data.get("daily_ingestion") or []
    if daily_runs:
        last = daily_runs[-1]
        if last["status"] == "PARTIAL" and last.get("embed_error_type"):
            return f"GDELT ingestion & scraping healthy, but indexing/embedding is failing ({last['embed_error_type']})."
        if last["status"] == "FAILED":
            return "Daily GDELT ingestion pipeline failed on its most recent run."

    runs = data["trusted_scraping"]
    if runs:
        last = runs[-1]
        counts = last.get("outcome_counts") or {}
        total = sum(counts.values())
        if total:
            failed_pct = counts.get("FAILED", 0) / total * 100
            if failed_pct >= 25:
                return f"{failed_pct:.0f}% of articles failing to scrape right now."
    return "Reporting normally."


def _satp_sparkline(runs, points=20):
    """Combined recent activity volume across SATP's hourly pipelines, for a small trend chart."""
    combined = []
    for key in ("terrorism_updates", "incidents"):
        combined.extend(runs.get(key, []))
    combined.sort(key=lambda r: r["finished_at"])
    recent = combined[-points:]
    return [{"v": r["rows_new"]} for r in recent]


def _gdelt_sparkline(data, points=20):
    """Share of URLs still failed after the retry pass, for the last runs of GDELT's daily pipeline."""
    out = []
    for r in (data.get("daily_ingestion") or [])[-points:]:
        b = _gdelt_breakdown(r)
        out.append({"v": round(b["failed"] / b["total"] * 100, 1) if b and b["total"] else 0})
    return out


def _satp_attention_items(statuses):
    items = []
    for key, s in statuses.items():
        if s["status"] in ("CRITICAL", "WARNING", "NOT_REPORTING"):
            items.append({
                "source": "SATP",
                "pipeline": SATP_LABELS[key],
                "severity": s["status"],
                "message": s["reason"],
                "link": f"/satp/pipelines/{key}",
            })
    return items


def _gdelt_scheduler_safe():
    if not db_source.enabled("gdelt"):
        return None
    try:
        return _cached("gdelt_sched", db_source.gdelt_scheduler_state)
    except Exception:
        return None


def _gdelt_attention_items(statuses, data):
    items = []
    labels = {"trusted_scraping": "Article Scraping", "daily_ingestion": "Daily Ingestion"}
    for key, s in statuses.items():
        if s["status"] in ("CRITICAL", "WARNING", "NOT_REPORTING"):
            items.append({
                "source": "GDELT",
                "pipeline": labels[key],
                "severity": s["status"],
                "message": s["reason"],
                "link": f"/gdelt/pipelines/{key}",
            })
    return items


def _iso_now():
    from datetime import datetime
    return datetime.now().isoformat()


# ---------------------------------------------------------------------------
# SATP endpoints
# ---------------------------------------------------------------------------

@app.get("/api/satp/overview")
def satp_overview():
    statuses, runs = _satp_pipeline_statuses()
    _, scheduler_failures = get_satp_runs()
    pipelines = []
    for key in SATP_PIPELINE_KEYS:
        run_list = runs.get(key, [])
        last_run = run_list[-1] if run_list else None
        pipelines.append({
            "key": key,
            "label": SATP_LABELS[key],
            "status": statuses[key],
            "total_runs": len(run_list),
            "last_run": _satp_run_summary(last_run) if last_run else None,
        })
    recent_activity = []
    for key in SATP_PIPELINE_KEYS:
        for run in runs.get(key, [])[-5:]:
            recent_activity.append({"pipeline": SATP_LABELS[key], **_satp_run_summary(run)})
    recent_activity.sort(key=lambda r: r["finished_at"], reverse=True)

    latest_pipeline_activity = None
    for pipeline_runs in runs.values():
        for run in pipeline_runs:
            finished_at = run.get("finished_at")
            if run.get("status") not in ("SUCCESS", "PARTIAL"):
                continue  # 'Last successful pipeline activity' must not count FAILED runs
            if finished_at and (latest_pipeline_activity is None or finished_at > latest_pipeline_activity):
                latest_pipeline_activity = finished_at

    last_scheduler_failure = scheduler_failures[-1] if scheduler_failures else None
    scheduler_status = "HEALTHY"
    if last_scheduler_failure:
        failure_ts = last_scheduler_failure.get("ts")
        if not latest_pipeline_activity or failure_ts > latest_pipeline_activity:
            scheduler_status = "WARNING"

    return {
        "source": "SATP",
        "aggregate_status": status_engine.aggregate_source_status(statuses),
        "scheduler": {
            "status": scheduler_status,
            "failure_count": len(scheduler_failures),
            "last_failure": last_scheduler_failure,
            "last_success": latest_pipeline_activity,
        },
        "pipelines": pipelines,
        "recent_activity": recent_activity[:10],
    }


@app.get("/api/satp/pipelines")
def satp_pipelines():
    statuses, runs = _satp_pipeline_statuses()
    out = []
    for key in SATP_PIPELINE_KEYS:
        run_list = runs.get(key, [])
        last10 = run_list[-10:]
        success = sum(1 for r in last10 if r["status"] == "SUCCESS")
        rate = (success / len(last10) * 100) if last10 else None
        durations = []
        for r in run_list[-20:]:
            try:
                start = r["started_at"]
                end = r["finished_at"]
                from datetime import datetime as dt
                secs = (dt.fromisoformat(end) - dt.fromisoformat(start)).total_seconds()
                if secs >= 0:
                    durations.append(secs)
            except Exception:
                pass
        avg_duration = sum(durations) / len(durations) if durations else None
        out.append({
            "key": key,
            "label": SATP_LABELS[key],
            "status": statuses[key],
            "total_runs": len(run_list),
            "success_rate_last_10": round(rate, 0) if rate is not None else None,
            "avg_duration_seconds": round(avg_duration, 1) if avg_duration else None,
        })
    return {"source": "SATP", "pipelines": out}


@app.get("/api/satp/pipelines/{key}/runs")
def satp_pipeline_runs(key: str, limit: int = Query(50, le=500)):
    if key not in SATP_PIPELINE_KEYS:
        raise HTTPException(404, "Unknown SATP pipeline")
    _, runs = _satp_pipeline_statuses()
    run_list = runs.get(key, [])[-limit:]
    return {
        "source": "SATP",
        "pipeline": SATP_LABELS[key],
        "runs": [_satp_run_summary(r) for r in reversed(run_list)],
    }


@app.get("/api/satp/pipelines/{key}")
def satp_pipeline_detail(key: str):
    if key not in SATP_PIPELINE_KEYS:
        raise HTTPException(404, "Unknown SATP pipeline")
    statuses, runs = _satp_pipeline_statuses()
    run_list = runs.get(key, [])
    return {
        "source": "SATP",
        "key": key,
        "label": SATP_LABELS[key],
        "status": statuses[key],
        "total_runs": len(run_list),
        "recent_runs": [_satp_run_summary(r) for r in reversed(run_list[-15:])],
    }


@app.get("/api/satp/logs")
def satp_logs(
    pipeline: str = Query(None),
    severity: str = Query(None),
    search: str = Query(None),
    limit: int = Query(200, le=1000),
):
    _, runs = _satp_pipeline_statuses()
    entries = []
    for key in SATP_PIPELINE_KEYS:
        if pipeline and pipeline != key:
            continue
        for run in runs.get(key, []):
            for w in run.get("warnings", []):
                entries.append({
                    "ts": w["ts"], "pipeline": SATP_LABELS[key], "level": "WARNING",
                    "raw": w["raw"].split("\n")[0], "message": translate(w["raw"].split("\n")[0]),
                })
            for e in run.get("errors", []):
                entries.append({
                    "ts": e["ts"], "pipeline": SATP_LABELS[key], "level": "ERROR",
                    "raw": e["raw"].split("\n")[0], "message": translate(e["raw"].split("\n")[0]),
                })
            entries.append({
                "ts": run["finished_at"], "pipeline": SATP_LABELS[key],
                "level": "ERROR" if run["status"] == "FAILED" else ("WARNING" if run["status"] == "PARTIAL" else "INFO"),
                "raw": f"{SATP_LABELS[key]} run finished — status {run['status']}, {run['rows_new']} new row(s)",
                "message": f"{SATP_LABELS[key]} finished — {run['rows_new']} new item(s) found."
                           if run["status"] != "FAILED" else f"{SATP_LABELS[key]} run failed.",
                "detail": _satp_run_detail(run),
            })

    if severity:
        entries = [e for e in entries if e["level"] == severity.upper()]
    if search:
        s = search.lower()
        entries = [e for e in entries if s in e["message"].lower() or s in e["raw"].lower()]

    entries.sort(key=lambda e: e["ts"], reverse=True)
    return {"source": "SATP", "total": len(entries), "entries": entries[:limit]}


@app.get("/api/satp/trends")
def satp_trends():
    _, runs = _satp_pipeline_statuses()
    out = {}
    for key in SATP_PIPELINE_KEYS:
        points = []
        for r in runs.get(key, []):
            points.append({
                "ts": r["finished_at"],
                "rows_new": r["rows_new"],
                "status": r["status"],
                "warning_count": len(r.get("warnings", [])),
            })
        out[key] = {"label": SATP_LABELS[key], "points": points}
    return {"source": "SATP", "trends": out}


# ---------------------------------------------------------------------------
# GDELT endpoints
# ---------------------------------------------------------------------------

GDELT_LABELS = {"trusted_scraping": "Article Scraping", "daily_ingestion": "Daily Ingestion (Events/Mentions/GKG)"}


@app.get("/api/gdelt/overview")
def gdelt_overview():
    statuses, data = _gdelt_pipeline_statuses()
    daily_runs = data["daily_ingestion"]
    last_daily = daily_runs[-1] if daily_runs else None

    pipelines = [
        {
            "key": "daily_ingestion",
            "label": GDELT_LABELS["daily_ingestion"],
            "status": statuses["daily_ingestion"],
            "total_runs": len(daily_runs),
            "last_run": _gdelt_daily_run_summary(last_daily) if last_daily else None,
        },
    ]

    recent_activity = [
        {"pipeline": GDELT_LABELS["daily_ingestion"], **_gdelt_daily_run_summary(r)}
        for r in reversed(daily_runs[-10:])
    ]
    for item in recent_activity:
        item["breakdown"] = _gdelt_breakdown(item)
        item["pipeline_key"] = "daily_ingestion"
        item["summary"] = item.get("friendly_error") or item.get("friendly_embed_error") or (item.get("friendly_blocked_reasons") or [None])[0]

    return {
        "source": "GDELT",
        "aggregate_status": status_engine.aggregate_source_status(statuses),
        "pipelines": pipelines,
        "monitoring": gdelt_monitor.build_monitoring(data),
        "recent_activity": recent_activity[:10],
        "checkpoint_windows": data["checkpoints"],
        "scheduler": _gdelt_scheduler_safe(),
    }


@app.get("/api/gdelt/pipelines")
def gdelt_pipelines():
    statuses, data = _gdelt_pipeline_statuses()
    daily_runs = data["daily_ingestion"]

    def _success_rate(runs):
        last10 = runs[-10:]
        if not last10:
            return None
        success = sum(1 for r in last10 if r["status"] == "SUCCESS")
        return round(success / len(last10) * 100, 0)

    return {
        "source": "GDELT",
        "pipelines": [
            {
                "key": "daily_ingestion",
                "label": GDELT_LABELS["daily_ingestion"],
                "status": statuses["daily_ingestion"],
                "total_runs": len(daily_runs),
                "success_rate_last_10": _success_rate(daily_runs),
            },
        ],
    }


@app.get("/api/gdelt/pipelines/{key}/runs")
def gdelt_pipeline_runs(key: str, limit: int = Query(50, le=500)):
    if key != "daily_ingestion":
        raise HTTPException(404, "Unknown GDELT pipeline")
    _, data = _gdelt_pipeline_statuses()
    runs = data["daily_ingestion"][-limit:]
    return {
        "source": "GDELT",
        "pipeline": GDELT_LABELS[key],
        "runs": [_gdelt_daily_run_summary(r) for r in reversed(runs)],
    }


@app.get("/api/gdelt/pipelines/{key}")
def gdelt_pipeline_detail(key: str):
    if key != "daily_ingestion":
        raise HTTPException(404, "Unknown GDELT pipeline")
    statuses, data = _gdelt_pipeline_statuses()
    runs = data["daily_ingestion"]
    recent_runs = [_gdelt_daily_run_summary(r) for r in reversed(runs[-15:])]
    return {
        "source": "GDELT",
        "key": key,
        "label": GDELT_LABELS[key],
        "status": statuses[key],
        "total_runs": len(runs),
        "recent_runs": recent_runs,
    }


@app.get("/api/gdelt/logs")
def gdelt_logs(
    severity: str = Query(None), search: str = Query(None), limit: int = Query(200, le=1000),
    start_date: str = Query(None, description="ISO date, e.g. 2026-08-29 — inclusive lower bound"),
    end_date: str = Query(None, description="ISO date, e.g. 2026-08-30 — inclusive upper bound"),
):
    _, data = _gdelt_pipeline_statuses()
    entries = []
    for run in data["trusted_scraping"]:
        level = "ERROR" if run["status"] == "FAILED" else ("WARNING" if run["status"] == "PARTIAL" else "INFO")
        counts = run.get("outcome_counts") or {}
        summary = f"Run finished — {counts.get('FAILED', 0)} failed, {counts.get('PENDING', 0)} pending, " \
                  f"{counts.get('SKIPPED', 0)} skipped of {sum(counts.values()) if counts else 0} URLs"
        message = summary
        if run["status"] == "FAILED":
            friendly, _ = translate_with_flag(run.get("raw_error") or "")
            message = friendly or "This run failed."
        entries.append({
            "ts": run["finished_at"] or run["started_at"], "pipeline": GDELT_LABELS["trusted_scraping"],
            "level": level, "raw": summary, "message": message,
            "detail": _gdelt_run_detail(run, "trusted"),
        })
        for reason in run.get("blocked_reasons", []):
            entries.append({
                "ts": run["finished_at"] or run["started_at"], "pipeline": GDELT_LABELS["trusted_scraping"],
                "level": "WARNING", "raw": reason, "message": translate(reason),
            })

    for run in data["daily_ingestion"]:
        level = "ERROR" if run["status"] == "FAILED" else ("WARNING" if run["status"] == "PARTIAL" else "INFO")
        ing = run.get("ingestion") or {}
        gdelt_inserted = sum(t.get("inserted", 0) for t in ing.values()) if ing else 0
        summary = (
            f"Daily run finished — {gdelt_inserted} GDELT record(s) ingested, "
            f"{run.get('total_inserted', 0)} article(s) scraped, "
            f"failed_stages={run.get('failed_stages', [])}"
        )
        message = summary
        if run["status"] == "FAILED" and run.get("ingestion_error"):
            message = translate(run["ingestion_error"])
        elif run["status"] == "PARTIAL" and run.get("embed_error"):
            friendly, _ = translate_with_flag(run["embed_error"])
            message = friendly or "Indexing/embedding step failed this run."
        elif run["status"] == "SKIPPED_NO_WINDOW":
            message = "No new time window to process yet (cron ran slightly early) — not an error."
        entries.append({
            "ts": run["finished_at"] or run["started_at"], "pipeline": GDELT_LABELS["daily_ingestion"],
            "level": level, "raw": summary, "message": message,
            "detail": _gdelt_run_detail(run, "daily"),
        })
        for reason in run.get("blocked_reasons", []):
            entries.append({
                "ts": run["finished_at"] or run["started_at"], "pipeline": GDELT_LABELS["daily_ingestion"],
                "level": "WARNING", "raw": reason, "message": translate(reason),
            })

    if severity:
        entries = [e for e in entries if e["level"] == severity.upper()]
    if search:
        s = search.lower()
        entries = [e for e in entries if s in e["message"].lower() or s in e["raw"].lower()]
    if start_date:
        entries = [e for e in entries if e["ts"] and e["ts"][:10] >= start_date]
    if end_date:
        entries = [e for e in entries if e["ts"] and e["ts"][:10] <= end_date]

    entries.sort(key=lambda e: e["ts"], reverse=True)
    return {"source": "GDELT", "total": len(entries), "entries": entries[:limit]}


@app.get("/api/gdelt/backlog")
def gdelt_backlog():
    """Queue/backlog monitoring (doc §10) — the two backlogs we actually
    have real numbers for. Two more (translation queue, chatbot queue)
    don't exist in any log and are intentionally omitted rather than
    guessed at. 'Oldest item age' per queue is also not derivable — the
    logs give us aggregate counts per run, not individual item identity
    tracked over time, so we report consecutive-runs-with-backlog as the
    closest honest substitute for how long a backlog situation has persisted."""
    _, data = _gdelt_pipeline_statuses()
    daily_runs = data["daily_ingestion"]

    scraping_backlog = None
    scraping_backlog_runs_persisting = 0
    if daily_runs:
        last = daily_runs[-1]
        counts = last.get("outcome_counts") or {}
        scraping_backlog = counts.get("PENDING", 0) + counts.get("FAILED", 0)
        for r in reversed(daily_runs):
            c = r.get("outcome_counts") or {}
            if (c.get("PENDING", 0) + c.get("FAILED", 0)) > 0:
                scraping_backlog_runs_persisting += 1
            else:
                break

    checkpoints = data["checkpoints"]
    indexing_backlog = None
    if checkpoints:
        latest = checkpoints[0]  # parser returns newest window first
        processed = latest.get("processed_articles") or 0
        indexed = latest.get("indexed_articles") or 0
        indexing_backlog = max(processed - indexed, 0)

    return {
        "source": "GDELT",
        "queues": [
            {
                "name": "URL Scraping backlog",
                "count": scraping_backlog,
                "consecutive_runs_persisting": scraping_backlog_runs_persisting,
                "unit": "URLs pending or failed, from the most recent run",
            },
            {
                "name": "Embedding/Indexing backlog",
                "count": indexing_backlog,
                "unit": "articles processed but not yet indexed, from the latest checkpoint window",
            },
        ],
        "not_available": ["Translation queue", "Chatbot-availability queue"],
        "note": "Per-item 'oldest age' is not derivable from these logs — only aggregate counts per run are logged, not individual item timestamps.",
    }


@app.get("/api/gdelt/throughput")
def gdelt_throughput(bucket_minutes: int = Query(15, ge=1, le=1440)):
    """URLs scraped and GDELT records ingested, bucketed into fixed time
    windows (default 15 min). Bucketing by actual run timestamp -- rather
    than assuming one run per bucket -- keeps this correct even if the
    real pipeline cadence is hourly (as currently confirmed) rather than
    every 15 minutes; buckets with no run in them simply show zero."""
    _, data = _gdelt_pipeline_statuses()
    buckets = {}

    def bucket_key(ts_str):
        dt = datetime.fromisoformat(ts_str)
        floored_minute = (dt.minute // bucket_minutes) * bucket_minutes
        bucket_dt = dt.replace(minute=floored_minute, second=0, microsecond=0)
        return bucket_dt.isoformat()

    for r in data["daily_ingestion"]:
        ts = r.get("finished_at") or r.get("started_at")
        if not ts:
            continue
        key = bucket_key(ts)
        b = buckets.setdefault(key, {
            "bucket_start": key, "urls_scraped": 0, "urls_attempted": 0,
            "gdelt_records_ingested": 0, "runs_in_bucket": 0,
        })
        counts = r.get("outcome_counts") or {}
        ing = r.get("ingestion") or {}
        b["urls_scraped"] += counts.get("DONE", 0)
        b["urls_attempted"] += sum(counts.values())
        b["gdelt_records_ingested"] += sum(t.get("inserted", 0) for t in ing.values()) if ing else 0
        b["runs_in_bucket"] += 1

    series = sorted(buckets.values(), key=lambda b: b["bucket_start"])
    return {
        "source": "GDELT",
        "bucket_minutes": bucket_minutes,
        "buckets": series,
        "note": "Each bucket sums all runs whose completion time falls in that window. "
                "runs_in_bucket other than 1 indicates a missed or extra run for that window.",
    }


@app.get("/api/gdelt/trends")
def gdelt_trends():
    _, data = _gdelt_pipeline_statuses()
    points = []
    for r in data["trusted_scraping"]:
        counts = r.get("outcome_counts") or {}
        total = sum(counts.values())
        crashed_no_data = r.get("status") == "FAILED" and not counts
        points.append({
            "ts": r["finished_at"] or r["started_at"],
            "status": r["status"],
            "failed": counts.get("FAILED", 0),
            "pending": counts.get("PENDING", 0),
            "skipped": counts.get("SKIPPED", 0),
            "done": counts.get("DONE", 0),
            "total": total,
            "failure_rate": 100 if crashed_no_data else (round(counts.get("FAILED", 0) / total * 100, 1) if total else None),
            "inserted": r.get("inserted"),
            "duration_seconds": r.get("scrape_duration_s"),
        })
    daily_points = []
    for r in data["daily_ingestion"]:
        # Final result of the run: what the retry pass recovered counts as done (same numbers as the run card and the tiles).
        f = narrative.final_outcomes((r.get("scraping") or {}).get("outcome_counts"), (r.get("retry_scraping") or {}).get("outcome_counts")) \
            if ((r.get("scraping") or {}).get("outcome_counts") or (r.get("retry_scraping") or {}).get("outcome_counts")) else \
            narrative.final_outcomes(r.get("outcome_counts"), None)
        ing = r.get("ingestion") or {}
        scraping_stage = r.get("scraping") or {}
        daily_points.append({
            "ts": r["finished_at"] or r["started_at"],
            "status": r["status"],
            "failed": f["failed"],
            "pending": f["pending"],
            "skipped": f["skipped"],
            "done": f["done"],
            "recovered_by_retry": f["recovered_by_retry"],
            "total": f["done"] + f["skipped"] + f["pending"],       # the URLs the screens count; failed ones are not part of it
            "failure_rate": f["failure_rate"],
            "articles_inserted": r.get("total_inserted"),
            "gdelt_records_inserted": sum(t.get("inserted", 0) for t in ing.values()) if ing else None,
            "duration_seconds": scraping_stage.get("duration_s"),
        })

    # Latency dashboard summary — same real, log-backed numbers as
    # /api/gdelt/latency, reshaped into what the Statistics page expects.
    # We only have real timestamps for the acquisition (GDELT->Scraper) leg;
    # scraping/post-scrape-processing legs aren't separately timestamped in
    # these logs, so they're reported as unavailable rather than guessed at.
    latency_values = sorted(
        r["gdelt_to_scraper_latency_s"] for r in data["daily_ingestion"]
        if r.get("gdelt_to_scraper_latency_s") is not None
    )
    acquisition_stats = None
    if latency_values:
        acquisition_stats = {
            "p50": _percentile(latency_values, 50),
            "p95": _percentile(latency_values, 95),
            "max": round(latency_values[-1], 1),
        }
    monitoring = {
        "latency": {
            "acquisition": acquisition_stats,
            "scraping": None,
            "post_scrape_processing": None,
            "note": "Acquisition (GDELT->Scraper) latency is computed from real run timestamps. "
                    "Scraping and post-scrape-processing legs aren't separately timestamped in the "
                    "current logs, so they're not shown rather than estimated.",
        }
    }

    return {
        "source": "GDELT",
        "trends": {
            "daily_ingestion": {"label": GDELT_LABELS["daily_ingestion"], "points": daily_points},
        },
        "checkpoint_windows": data["checkpoints"],
        "monitoring": monitoring,
    }


def _percentile(sorted_vals, pct):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * (pct / 100)
    f, c = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    if f == c:
        return round(sorted_vals[f], 1)
    return round(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f), 1)


@app.get("/api/gdelt/latency")
def gdelt_latency():
    """GDELT-to-Scraper latency stats (P50/P90/P95/P99/avg/max), computed
    from real run-start-to-scrape-completion timestamps in the daily
    pipeline logs. This is the acquisition-delay leg of the doc's
    end-to-end latency requirement — the only leg we have real timestamps
    for; translation/embedding/chatbot legs aren't logged anywhere yet."""
    _, data = _gdelt_pipeline_statuses()
    values = sorted(
        r["gdelt_to_scraper_latency_s"] for r in data["daily_ingestion"]
        if r.get("gdelt_to_scraper_latency_s") is not None
    )
    if not values:
        return {
            "source": "GDELT",
            "metric": "gdelt_to_scraper_latency_seconds",
            "sample_size": 0,
            "stats": None,
            "note": "No runs with a completed scraping pass yet to measure latency from.",
        }
    return {
        "source": "GDELT",
        "metric": "gdelt_to_scraper_latency_seconds",
        "description": "Time from a daily run starting (GDELT ingestion begins) to that run's "
                        "first scraping pass finishing. Real, log-backed acquisition-delay proxy — "
                        "not a true per-event publish-to-scrape latency, since individual GDELT event "
                        "publish timestamps aren't in these logs.",
        "sample_size": len(values),
        "stats": {
            "min": round(values[0], 1),
            "p50": _percentile(values, 50),
            "avg": round(statistics.mean(values), 1),
            "p90": _percentile(values, 90),
            "p95": _percentile(values, 95),
            "p99": _percentile(values, 99),
            "max": round(values[-1], 1),
        },
    }


def _gdelt_db_or_503(what: str):
    if not db_source.enabled("gdelt"):
        raise HTTPException(503, f"{what} needs NEWS_DB_URL and DB_SOURCES to include gdelt.")


def _gdelt_articles_call(fn, *args):
    try:
        return fn(*args)
    except gdelt_articles.ArticleSearchError as exc:
        raise HTTPException(422, str(exc)) from exc
    except db_source.DbSourceError as exc:
        if "statement timeout" in str(exc):
            raise HTTPException(504, "That search covers too much of the 12 million GDELT articles. Choose fewer days, or add a website.") from exc
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/gdelt/articles")
def gdelt_articles_search(
    q: str = Query("", max_length=200), source: str = Query("", max_length=3000, description="One website, or several separated by commas"),
    url: str = Query("", max_length=300), date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
    page: int = Query(1, ge=1, le=100000), page_size: int = Query(50, ge=1, le=gdelt_articles.MAX_PAGE_SIZE),
):
    """GDELT articles, newest first. A keyword matches the title and the full text."""
    _gdelt_db_or_503("Browsing GDELT articles")
    return _gdelt_articles_call(gdelt_articles.search_articles, q, source, url, date_from, date_to, page, page_size)


@app.get("/api/gdelt/articles.csv")
def gdelt_articles_csv(
    q: str = Query("", max_length=200), source: str = Query("", max_length=3000), url: str = Query("", max_length=300),
    date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
):
    _gdelt_db_or_503("Exporting GDELT articles")
    text, more = _gdelt_articles_call(gdelt_articles.export_csv, q, source, url, date_from, date_to)
    return Response(text, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="gdelt-articles.csv"', "X-Has-More": "1" if more else "0"})


@app.get("/api/gdelt/articles/{article_id}")
def gdelt_article(article_id: int):
    _gdelt_db_or_503("Browsing GDELT articles")
    row = _gdelt_articles_call(gdelt_articles.get_article, article_id)
    if not row:
        raise HTTPException(404, "Article not found.")
    return row


@app.get("/api/workspace/{source}/day")
def workspace_day(source: str, date: str = Query(...)):
    """One calendar day (IST) of GDELT or SATP: runs, tiles, progress, an hourly chart and what went wrong."""
    if source not in workspace.SOURCES:
        raise HTTPException(404, "Unknown source")
    _db_tracker_or_503()
    day = _parse_day(date)
    ttl = 30 if day >= datetime.now(db_source._tz()).date() else 300
    try:
        return tracker._cached(f"ws_day:{source}:{day}", ttl, lambda: workspace.day(source, day))
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/workspace/{source}/month")
def workspace_month(source: str, month: str = Query(..., description="YYYY-MM")):
    if source not in workspace.SOURCES:
        raise HTTPException(404, "Unknown source")
    _db_tracker_or_503()
    try:
        parsed = datetime.strptime(month, "%Y-%m")
    except ValueError as exc:
        raise HTTPException(422, "month must look like 2026-11.") from exc
    try:
        return tracker._cached(f"ws_month:{source}:{month}", 60, lambda: workspace.month(source, parsed.year, parsed.month))
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/workspace/{source}/day-log")
def workspace_day_log(source: str, date: str = Query(...), level: str = Query(""), search: str = Query(""), limit: int = Query(200, ge=1, le=500)):
    if source not in workspace.SOURCES:
        raise HTTPException(404, "Unknown source")
    _db_tracker_or_503()
    try:
        return {"date": date, "entries": workspace.day_log(source, _parse_day(date), level or None, search or None, limit)}
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


def _db_tracker_or_503():
    if not (db_source.enabled("gdelt") and db_source.enabled("satp")):
        raise HTTPException(503, "These screens read from the database. Set NEWS_DB_URL and DB_SOURCES=ts,satp,gdelt.")


def _satp_content_call(fn, *args):
    try:
        return fn(*args)
    except satp_content.ContentError as exc:
        raise HTTPException(422, str(exc)) from exc
    except db_source.DbSourceError as exc:
        raise HTTPException(504 if "statement timeout" in str(exc) else 503, "That search is too wide. Choose fewer days." if "statement timeout" in str(exc) else str(exc)) from exc


@app.get("/api/satp/content")
def satp_content_search(
    kind: str = Query("incidents"), q: str = Query("", max_length=200), source: str = Query("", max_length=3000, description="One value, or several separated by |"), url: str = Query("", max_length=300),
    date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
    page: int = Query(1, ge=1, le=100000), page_size: int = Query(50, ge=1, le=satp_content.MAX_PAGE_SIZE),
):
    """What SATP has stored, by kind. A keyword matches the title and the text; "source" is the country (or volume)."""
    if not db_source.enabled("satp"):
        raise HTTPException(503, "Browsing SATP content needs NEWS_DB_URL and DB_SOURCES to include satp.")
    return _satp_content_call(satp_content.search, kind, q, source, url, date_from, date_to, page, page_size)


@app.get("/api/satp/content.csv")
def satp_content_csv(kind: str = Query("incidents"), q: str = Query(""), source: str = Query(""), url: str = Query(""),
                     date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to")):
    if not db_source.enabled("satp"):
        raise HTTPException(503, "Exporting SATP content needs DB_SOURCES to include satp.")
    text, more = _satp_content_call(satp_content.export_csv, kind, q, source, url, date_from, date_to)
    return Response(text, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="satp-content.csv"', "X-Has-More": "1" if more else "0"})


@app.get("/api/satp/content-facets")
def satp_content_facets(kind: str = Query("incidents")):
    if not db_source.enabled("satp"):
        raise HTTPException(503, "Browsing SATP content needs DB_SOURCES to include satp.")
    return {"values": tracker._cached(f"satp_facets:{kind}", 600, lambda: _satp_content_call(satp_content.facets, kind))}


@app.get("/api/satp/content/{kind}/{item_id}")
def satp_content_item(kind: str, item_id: int):
    if not db_source.enabled("satp"):
        raise HTTPException(503, "Browsing SATP content needs DB_SOURCES to include satp.")
    row = _satp_content_call(satp_content.get_item, kind, item_id)
    if not row:
        raise HTTPException(404, "Not found.")
    return row


@app.get("/api/gdelt/article-trace")
def gdelt_article_trace(query: str = Query(..., min_length=1)):
    """Wires up gdelt_monitor.article_trace() -- this function already
    existed but was never connected to an endpoint, even though the
    frontend's SourceOverview page has a live search box calling it. Without
    this route, typing into that box produces a raw 404 during the demo."""
    data = get_gdelt_data()
    return gdelt_monitor.article_trace(data, query)


@app.get("/api/gdelt/analytics")
def gdelt_analytics():
    """Chart-ready series for the GDELT pages (URL outcomes per run, stage matrix, funnel, scheduler lag)."""
    if not db_source.enabled("gdelt"):
        raise HTTPException(503, "Charts need DB_SOURCES to include gdelt.")
    try:
        return _cached("gdelt_analytics", db_source.gdelt_analytics)
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/gdelt/scheduler")
def gdelt_scheduler():
    """Hourly scheduler health: consecutive failures and how many hourly windows are waiting."""
    if not db_source.enabled("gdelt"):
        return {"available": False, "message": "Needs DB_SOURCES to include gdelt."}
    try:
        return db_source.gdelt_scheduler_state()
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/gdelt/runs/{run_id}/steps")
def gdelt_run_steps(run_id: str):
    """Stage-by-stage timeline of one GDELT run; for the hourly scheduler it also lists the child runs."""
    if not db_source.enabled("gdelt"):
        raise HTTPException(503, "Stage detail needs DB_SOURCES to include gdelt.")
    try:
        out = db_source.gdelt_run_steps(run_id)
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not out["run"]:
        raise HTTPException(404, "Unknown GDELT run")
    return out


# ---------------------------------------------------------------------------
# Not-yet-built sources — honest placeholders, same shape as real sources
# ---------------------------------------------------------------------------

def _not_integrated_response(name):
    return {
        "source": name,
        "integrated": False,
        "message": f"{name} monitoring hasn't been built yet. This screen will populate automatically "
                   f"once its pipeline is connected.",
        "pipelines": [],
    }


@app.get("/api/website-scraper/overview")
def website_scraper_overview():
    data = _cached_ts("ts_overview", trusted_source_client.get_trusted_source_overview)
    try:
        mon = (data or {}).get("monitoring") or {}
        if mon.get("articles_total") is None:       # scraper stats give no total: use the table's total
            sites = _cached_ts("ts_sites", trusted_source_client.get_website_health)
            total = ((sites or {}).get("totals") or {}).get("articles")
            if total is not None:
                data = {**data, "monitoring": {**mon, "articles_total": int(total)}}
    except Exception:
        pass
    return data


@app.get("/api/website-scraper/pipelines")
def website_scraper_pipelines():
    return _cached_ts("ts_pipelines", trusted_source_client.get_pipelines)


@app.get("/api/website-scraper/pipelines/{pipeline_key}")
def website_scraper_pipeline_detail(pipeline_key: str):
    try:
        return trusted_source_client.get_pipeline_detail(pipeline_key)
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/website-scraper/pipelines/{pipeline_key}/runs")
def website_scraper_pipeline_runs(pipeline_key: str, limit: int = Query(20, ge=1, le=100)):
    try:
        detail = trusted_source_client.get_pipeline_detail(pipeline_key)
        return {"pipeline": pipeline_key, "runs": detail.get("recent_runs", [])[:limit]}
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _db_sites_with_health() -> list[dict]:
    """The stored websites, each with its article counts and its newest result from the run log."""
    sites = sites_store.list_sites()
    counts = {r["source"]: r for r in tracker._cached("ts_content_sources", 300, ts_articles.sources_summary)} if db_source.enabled("ts") else {}
    latest = tracker._cached("ts_latest_site_results", 60, db_source.ts_latest_site_results) if db_source.enabled("ts") else {}
    for site in sites:
        c = counts.get(site["domain"]) or {}
        site["articles_total"] = c.get("total", 0)
        site["articles_24h"] = c.get("last_24h", 0)
        site["last_scraped_at"] = c.get("last_scraped_at")
        site["last_result"] = latest.get(site["domain"])
    return sites


def _db_sites_call(fn, *args):
    """Run a sites_store call; a mistake the user can fix becomes a readable 4xx, a database problem a 503."""
    try:
        return fn(*args)
    except sites_store.SiteError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except Exception as exc:
        if exc.__class__.__module__.startswith("psycopg2"):
            raise HTTPException(503, f"The website list could not be saved: {exc}") from exc
        raise


@app.get("/api/website-scraper/store")
def website_scraper_store():
    """Where the website list lives: 'db' (this dashboard saves it in the database and the scraper reads it) or 'api' (the scraper's own API)."""
    return {"store": "db" if sites_store.enabled() else "api", "stalled_after_minutes": sites_store.PENDING_WARN_MINUTES,
            "types": list(sites_store.TYPES)}


@app.get("/api/website-scraper/groups")
def website_scraper_groups():
    if not sites_store.enabled():
        return {"groups": []}
    return {"groups": _db_sites_call(sites_store.list_groups)}


@app.post("/api/website-scraper/sources/{item_id}/crawl", dependencies=_ADMIN)
def website_scraper_crawl_one(item_id: int):
    if not sites_store.enabled():
        raise HTTPException(404, "Crawl-now for a single website needs TS_SITES_STORE=db.")
    done = _db_sites_call(sites_store.request_crawl, [item_id])
    if not done:
        raise HTTPException(404, "That website doesn't exist or is switched off.")
    return {"ok": True, "source": done[0]}


@app.get("/api/website-scraper/sources/{item_id}/details")
def website_scraper_source_details(item_id: int):
    """One added website: its settings and crawl request, article stats, newest articles and every scrape result from the run log."""
    if not sites_store.enabled():
        raise HTTPException(404, "Website details need TS_SITES_STORE=db.")
    site = _db_sites_call(sites_store.get_site, item_id)
    if not site:
        raise HTTPException(404, "That website doesn't exist (it may have been deleted).")
    try:
        articles = ts_articles.site_overview(site["domain"])
        history = db_source.ts_site_history(site["domain"]) if db_source.enabled("ts") else []
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc
    last = history[0] if history else None
    return {"site": site, "articles": articles, "history": history,
            "summary": {"runs_seen": len(history), "ok": sum(1 for h in history if h["status"] == "SUCCESS"), "empty": sum(1 for h in history if h["status"] == "EMPTY"),
                        "failed": sum(1 for h in history if h["status"] == "FAILED"), "last_result": last}}


@app.get("/api/website-scraper/sources")
def website_scraper_sources():
    if sites_store.enabled():
        sites = _db_sites_call(_db_sites_with_health)
        return {"source": "Trusted Source", "store": "db", "sources": sites, "total": len(sites)}
    try:
        sources = trusted_source_client.fetch_sources()
        return {"source": "Trusted Source", "sources": sources, "total": len(sources)}
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _ts_write(fn, *args):
    try:
        result = fn(*args)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    for k in ("ts_overview", "ts_pipelines", "ts_sites", "ts_issues"):
        _CACHE.pop(k, None)
    return {"ok": True, "result": result}


def _auto_crawl(urls=None, keywords=None):
    """After a new URL/keyword is saved, start the scraper for it. Never fails the add itself."""
    if os.getenv("TS_AUTO_CRAWL", "1") == "0":
        return {"started": False, "skipped": True, "message": "Auto-crawl is switched off on the server (TS_AUTO_CRAWL=0). The scraper's next scheduled run will pick it up."}
    try:
        r = trusted_source_client.trigger_crawl(urls, keywords)
    except Exception as exc:
        return {"started": False, "error": str(exc)}
    if r["jobs"]:
        return {"started": True, "endpoint": r["endpoint"], "job_ids": [j.get("job_id") for j in r["jobs"]],
                "message": "The scraper is collecting this website in the background."}
    return {"started": False, "scheduled": True,
            "message": "Saved. The scraper will use this keyword in its next scheduled run."}


@app.get("/api/website-scraper/crawl-jobs")
def website_scraper_crawl_jobs():
    return {"jobs": trusted_source_client.crawl_jobs()}


def _check_new_url(url: str) -> dict:
    """Only a URL the scraper reports as valid may be saved. Otherwise the user sees 'Invalid URL: <reason>'."""
    try:
        return url_validation.check(url)
    except url_validation.InvalidUrl as exc:
        raise HTTPException(status_code=422, detail=f"Invalid URL: {exc}") from exc
    except url_validation.ValidationUnavailable as exc:
        raise HTTPException(
            status_code=502,
            detail=f"The URL could not be checked right now ({exc}). Nothing was saved; try again in a minute.",
        ) from exc


@app.post("/api/website-scraper/validate-url", dependencies=_ADMIN)
def website_scraper_validate_url(body: dict = Body(...), probe: bool = Query(False)):
    """Check a URL without saving it."""
    if sites_store.enabled():
        try:
            url, domain = sites_store.normalize_url(str(body.get("url", "")))
        except sites_store.SiteError as exc:
            return {"valid": False, "reason": str(exc)}
        existing = next((s for s in _db_sites_call(sites_store.list_sites) if s["domain"] == domain), None)
        out = {"valid": existing is None, "reason": None if existing is None else f"{domain} is already in the list as “{existing['label'] or domain}”.",
               "url": url, "domain": domain, "existing": existing}
        if probe and existing is None:      # only a hint: this server's network is not the scraper's
            try:
                r = requests.get(url, timeout=6, headers={"User-Agent": "Mozilla/5.0 (monitoring check)"}, allow_redirects=True, stream=True)
                out["reachable"], out["http_status"] = r.status_code < 400, r.status_code
                r.close()
            except requests.RequestException as exc:
                out["reachable"], out["probe_error"] = False, str(exc)[:200]
        return out
    try:
        return {"valid": True, "reason": None, "validation": _check_new_url(str(body.get("url", "")))}
    except HTTPException as exc:
        return {"valid": False, "reason": exc.detail}


@app.post("/api/website-scraper/sources", dependencies=_ADMIN)
def website_scraper_add_source(body: dict = Body(...)):
    if sites_store.enabled():
        site = _db_sites_call(sites_store.add_site, body)
        _CACHE.pop("ts_sites", None)
        tracker._CACHE.pop("ts_content_sources", None)
        return {"ok": True, "source": site, "crawl": {"requested": site["crawl_state"] == "requested",
                "message": "Saved. The scraper picks up new websites within about a minute and starts crawling." if site["enabled"]
                else "Saved, but it is switched off, so it will not be crawled."}}
    validation = _check_new_url(str(body.get("url", "")))
    out = _ts_write(trusted_source_client.create_item, "sources", body)
    out["validation"] = validation
    out["crawl"] = _auto_crawl(urls=[str(body.get("url", ""))])
    return out


def _site_id(item_id: str) -> int:
    try:
        return int(item_id)
    except ValueError as exc:
        raise HTTPException(422, "A website id is a number.") from exc


@app.patch("/api/website-scraper/sources/{item_id:path}", dependencies=_ADMIN)
def website_scraper_update_source(item_id: str, body: dict = Body(...)):
    if sites_store.enabled():
        site = _db_sites_call(sites_store.update_site, _site_id(item_id), body)
        if site is None:
            raise HTTPException(404, "That website doesn't exist (it may have been deleted).")
        return {"ok": True, "source": site}
    return _ts_write(trusted_source_client.update_item, "sources", item_id, body)


@app.delete("/api/website-scraper/sources/{item_id:path}", dependencies=_ADMIN)
def website_scraper_delete_source(item_id: str):
    if sites_store.enabled():
        if not _db_sites_call(sites_store.delete_site, _site_id(item_id)):
            raise HTTPException(404, "That website doesn't exist (it may already have been deleted).")
        return {"ok": True}
    return _ts_write(trusted_source_client.delete_item, "sources", item_id)


@app.get("/api/website-scraper/keywords")
def website_scraper_keywords():
    try:
        kws = trusted_source_client.fetch_keywords()
        return {"keywords": kws, "total": len(kws)}
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/website-scraper/keywords", dependencies=_ADMIN)
def website_scraper_add_keyword(body: dict = Body(...)):
    out = _ts_write(trusted_source_client.create_item, "keywords", body)
    out["crawl"] = _auto_crawl(keywords=[str(body.get("keyword", ""))])
    return out


@app.patch("/api/website-scraper/keywords/{item_id:path}", dependencies=_ADMIN)
def website_scraper_update_keyword(item_id: str, body: dict = Body(...)):
    return _ts_write(trusted_source_client.update_item, "keywords", item_id, body)


@app.delete("/api/website-scraper/keywords/{item_id:path}", dependencies=_ADMIN)
def website_scraper_delete_keyword(item_id: str):
    return _ts_write(trusted_source_client.delete_item, "keywords", item_id)


@app.post("/api/website-scraper/crawl", dependencies=_ADMIN)
def website_scraper_crawl(body: dict = Body(...)):
    if sites_store.enabled():
        wanted = {sites_store.bare_domain(str(u)) for u in (body.get("urls") or [])}
        ids = [int(i) for i in (body.get("ids") or [])] + [s["id"] for s in _db_sites_call(sites_store.list_sites) if s["domain"] in wanted]
        done = _db_sites_call(sites_store.request_crawl, ids)
        return {"ok": True, "requested": len(done)}
    urls = body.get("urls") or ([body["url"]] if body.get("url") else [])
    return _ts_write(trusted_source_client.trigger_crawl, urls, body.get("keywords") or [])


@app.get("/api/website-scraper/diagnostics", dependencies=_ADMIN)
def website_scraper_diagnostics():
    return trusted_source_client.diagnostics()


@app.get("/api/website-scraper/sites")
def website_scraper_sites():
    try:
        return _cached_ts("ts_sites", trusted_source_client.get_website_health)
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/website-scraper/runs/{run_id}/sites")
def website_scraper_run_sites(run_id: str):
    """Per-website outcome of one run: succeeded / empty / failed / in progress / not yet reached."""
    if not db_source.enabled("ts"):
        raise HTTPException(503, "Per-site detail needs DB_SOURCES to include ts.")
    try:
        return db_source.ts_fetch_run_sites(run_id)
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/analytics")
def website_scraper_analytics():
    """Chart-ready series for the Trusted Source pages (run outcomes, site x run heatmap, failure reasons)."""
    if not db_source.enabled("ts"):
        raise HTTPException(503, "Charts need DB_SOURCES to include ts.")
    try:
        return _cached("ts_analytics", db_source.ts_analytics)
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/chronic-sites")
def website_scraper_chronic_sites(last_runs: int = Query(5, ge=2, le=20), min_failed: int = Query(3, ge=1, le=20)):
    """Websites that failed in at least `min_failed` of the last `last_runs` runs."""
    if not db_source.enabled("ts"):
        return {"sites": [], "available": False}
    try:
        return {"available": True, "last_runs": last_runs, "min_failed": min_failed, "sites": db_source.ts_chronic_sites(last_runs, min_failed)}
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


def _ts_db_or_503(what: str):
    if not db_source.enabled("ts"):
        raise HTTPException(503, f"{what} needs NEWS_DB_URL and DB_SOURCES to include ts.")


def _parse_day(value: str, name: str = "date"):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(422, f"{name} must look like 2026-11-29.") from exc


@app.get("/api/website-scraper/day")
def website_scraper_day(date: str = Query(..., description="Calendar day in IST, YYYY-MM-DD")):
    """The runs that began on one calendar day, with new articles per run, per hour and for the last 14 days."""
    _ts_db_or_503("The daily view")
    day = _parse_day(date)
    try:
        # today changes while runs are in progress, so it is cached for less time than past days
        ttl = 30 if day >= datetime.now(db_source._tz()).date() else 600
        return tracker._cached(f"ts_day:{day}", ttl, lambda: db_source.ts_day(day))
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/month")
def website_scraper_month(month: str = Query(..., description="YYYY-MM")):
    """One cell per day of the month: runs, worst result, new articles and failed websites."""
    _ts_db_or_503("The calendar")
    try:
        parsed = datetime.strptime(month, "%Y-%m")
    except ValueError as exc:
        raise HTTPException(422, "month must look like 2026-11.") from exc
    try:
        return tracker._cached(f"ts_month:{month}", 60, lambda: db_source.ts_month(parsed.year, parsed.month))
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/day-log")
def website_scraper_day_log(date: str = Query(...), level: str = Query(""), search: str = Query(""), limit: int = Query(200, ge=1, le=500)):
    """Log lines of one calendar day (IST), newest first."""
    _ts_db_or_503("The day log")
    day = _parse_day(date)
    start, end = db_source.ist_day_bounds(day)
    try:
        return {"date": str(day), "entries": db_source.ts_day_log(start, end, level or None, search or None, limit)}
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/runs/{run_id}/log")
def website_scraper_run_log(run_id: str, level: str = Query(""), search: str = Query(""), limit: int = Query(200, ge=1, le=500)):
    """Log lines of one run (database only)."""
    _ts_db_or_503("The run log")
    try:
        return {"run_id": run_id, "entries": db_source.ts_fetch_run_log(run_id, level or None, search or None, limit)}
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/articles")
def website_scraper_articles(
    q: str = Query("", max_length=200), source: str = Query("", max_length=3000, description="One website, or several separated by commas"), url: str = Query("", max_length=300),
    date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
    page: int = Query(1, ge=1, le=100000), page_size: int = Query(50, ge=1, le=ts_articles.MAX_PAGE_SIZE),
):
    """Scraped articles, newest first. Keyword matches the title and summary; counts by source and day are for the same filters."""
    _ts_db_or_503("Browsing content")
    try:
        return ts_articles.search_articles(q, source, url, date_from, date_to, page, page_size)
    except ts_articles.ArticleSearchError as exc:
        raise HTTPException(422, str(exc)) from exc
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/articles.csv")
def website_scraper_articles_csv(
    q: str = Query("", max_length=200), source: str = Query("", max_length=3000, description="One website, or several separated by commas"), url: str = Query("", max_length=300),
    date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
):
    _ts_db_or_503("Exporting content")
    try:
        text, more = ts_articles.export_csv(q, source, url, date_from, date_to)
    except ts_articles.ArticleSearchError as exc:
        raise HTTPException(422, str(exc)) from exc
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc
    return Response(text, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": 'attachment; filename="trusted-source-articles.csv"', "X-Has-More": "1" if more else "0"})


@app.get("/api/website-scraper/articles/{article_id}")
def website_scraper_article(article_id: int):
    _ts_db_or_503("Browsing content")
    try:
        row = ts_articles.get_article(article_id)
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not row:
        raise HTTPException(404, "Article not found.")
    return row


@app.get("/api/website-scraper/content-sources")
def website_scraper_content_sources():
    """Every website with stored articles: total, last 24 hours, and when last scraped."""
    _ts_db_or_503("Browsing content")
    try:
        return {"sources": tracker._cached("ts_content_sources", 300, ts_articles.sources_summary)}
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/website-scraper/logs")
def website_scraper_logs(
    severity: str = Query(""), search: str = Query(""), limit: int = Query(50, ge=1, le=500)
):
    try:
        return trusted_source_client.get_logs(severity or None, search or None, limit)
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/website-scraper/trusted-articles")
def website_scraper_trusted_articles(date: str = Query("", description="Only runs that started on this IST day, YYYY-MM-DD")):
    """The "trusted articles" pipeline (scrapes the trusted-source URLs and indexes them). It used to be listed under GDELT."""
    try:
        runs = get_gdelt_data()["trusted_scraping"]
    except db_source.DbSourceError as exc:
        raise HTTPException(503, str(exc)) from exc
    if date:
        start, end = db_source.ist_day_bounds(_parse_day(date))
        runs = [r for r in runs if r.get("started_at") and start <= datetime.fromisoformat(r["started_at"]) < end]
    recent = []
    for r in reversed(runs[-15:]):
        item = _gdelt_run_summary(r)
        item["breakdown"] = _gdelt_breakdown(item)
        item["result"], item["failed_step"] = narrative.gdelt_result(r)
        item["result_label"] = narrative.result_label(item["result"], item["failed_step"])
        recent.append(item)
    trend = []
    for r in runs[-60:]:
        f = narrative.final_outcomes(r.get("outcome_counts"), None)
        trend.append({"ts": r.get("finished_at") or r.get("started_at"), "status": r.get("status"), "done": f["done"], "failed": f["failed"], "pending": f["pending"],
                      "skipped": f["skipped"], "total": f["total"], "failure_rate": f["failure_rate"], "duration_seconds": r.get("scrape_duration_s")})
    return {"label": "Trusted articles", "status": status_engine.compute_pipeline_status("gdelt.trusted_scraping", runs),
            "total_runs": len(runs), "runs": recent, "trend": trend}


@app.get("/api/website-scraper/trends")
def website_scraper_trends():
    try:
        return trusted_source_client.get_trends()
    except TrustedSourceAPIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/health")
def health():
    return {"ok": True}


# ---------------------------------------------------------------------------
# Run Tracker (the plain-language screens: Today, Runs, Run, Issues)
# ---------------------------------------------------------------------------

def _tracker(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except tracker.TrackerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except db_source.DbSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/today")
def api_today():
    """One card per source: is it working, since when, what the last run did, and whether new data arrived."""
    return _tracker(tracker.build_today)


@app.get("/api/runs")
def api_runs(source: str = Query(None), result: str = Query(None), days: int = Query(7, ge=1, le=14), limit: int = Query(200, ge=1, le=500)):
    return _tracker(tracker.list_runs, source or None, result or None, days, limit)


@app.get("/api/runs/{source}/{run_id}")
def api_run(source: str, run_id: str):
    out = _tracker(tracker.build_run, source, run_id)
    if not out:
        raise HTTPException(404, "Unknown run")
    return out


@app.get("/api/issues")
def api_issues(state: str = Query("all")):
    return _tracker(tracker.list_issues, state)


@app.get("/api/issues/{issue_id}")
def api_issue(issue_id: str):
    out = _tracker(tracker.get_issue, issue_id)
    if not out:
        raise HTTPException(404, "Unknown issue")
    return out
