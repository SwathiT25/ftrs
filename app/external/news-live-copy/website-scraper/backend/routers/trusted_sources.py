"""
backend/routers/trusted_sources.py

API for the "Trusted Sources" dashboard section (app.md Phases 4-5, minus
the Scheduler endpoints -- those land alongside the backend/scheduler.py
fan-out change in a separate pass since they're the most novel logic).

Included in backend/main.py via:
    app.include_router(ts_router, prefix="/api/ts", dependencies=[Depends(get_current_user)])
So every route here is declared prefix-less and gets its auth + "/api/ts"
prefix exactly once, at that include_router call -- not per-route.
"""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select, func, desc, or_, update, distinct
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models import PipelineRun, PipelineRunSite, Notification, SearchQuery, SearchSchedule
from backend.services import trusted_sources_config as config_svc
from backend.services.keyword_validation_service import validate_keyword_comprehensive
from backend.services.validation_service import get_validation_summary, list_validations, get_validation_by_id
from backend.scheduler import (
    calculate_next_run,
    INTERVAL_8H_FREQUENCIES,
    _resolve_interval_hours,
    _to_utc_aware,
)
from backend.url_classifier import bare_domain
from backend.queue_manager import request_job_stop
from backend.date_filter import (
    get_ist_day_bounds,
    classify_publication_date,
    format_ist_datetime,
    DEFAULT_INTERVAL_HOURS,
    generate_interval_slots_for_date,
    now_ist,
    IST_TZ,
)

logger = logging.getLogger("trusted_sources_router")
router = APIRouter(tags=["trusted-sources"])


def _parse_json_field(raw: Optional[str]) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    """SQLite's DateTime(timezone=True) reads back naive -- normalize before
    ever comparing against an aware datetime (the documented hazard in
    CLAUDE.md, app.md 2.5)."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


_pg_reachability_cache = {"reachable": None, "last_checked": 0.0}

def check_postgres_available(timeout: float = 0.5) -> bool:
    """Fast non-blocking reachability check for PostgreSQL with 30s cache.
    Prevents repeated 10s connection hangs when PostgreSQL is offline.
    """
    import time, socket
    now = time.time()
    if now - _pg_reachability_cache["last_checked"] < 30.0 and _pg_reachability_cache["reachable"] is not None:
        return _pg_reachability_cache["reachable"]
    try:
        from backend.postgres_integration import POSTGRES_HOST, POSTGRES_PORT
        with socket.create_connection((POSTGRES_HOST, int(POSTGRES_PORT)), timeout=timeout):
            _pg_reachability_cache["reachable"] = True
    except Exception:
        _pg_reachability_cache["reachable"] = False
    _pg_reachability_cache["last_checked"] = now
    return _pg_reachability_cache["reachable"]


def _live_progress_for(run: PipelineRun) -> Optional[Dict[str, Any]]:
    """Best-effort, in-memory "N/61 sites attempted" dispatch progress for a
    still-RUNNING run -- see queue_manager.py's get_discovery_progress().
    IMPORTANT: sites_done/sites_total here mean "attempted" (dispatched),
    NOT "succeeded" -- a site that was 403'd, timed out, or found nothing
    still counts as "done" the instant the dispatch loop moves past it.
    Real success/failure/empty counts are computed separately, live, from
    CrawledURL via get_live_site_outcomes() (see live_site_outcomes below)
    -- this field was previously the ONLY progress signal the UI had while a
    run was in flight, and a "sites_done == sites_total" state was easy to
    misread as "all sites succeeded" when it only meant "all sites were
    attempted" (confirmed live 2026-08-25: UI showed 61/61 while the run was
    still processing 22+ hours later, having actually produced results for
    only a fraction of those sites). None once the run finishes (the
    in-memory counter is cleared) or if it was never tracked (e.g. a
    verify_site.py CLI run in a different process)."""
    if run.status != "RUNNING" or not run.search_id:
        return None
    try:
        from backend.queue_manager import get_discovery_progress
        prog = get_discovery_progress(run.search_id)
    except Exception:
        return None
    if not prog or not prog.get("sites_total"):
        return None
    return {
        "sites_attempted": prog.get("sites_done", 0),
        "sites_total": prog.get("sites_total", 0),
        "current_site": prog.get("current_site"),
        # Deprecated aliases -- kept so any existing frontend reading the
        # old field names doesn't silently break; new code should read
        # sites_attempted / live_site_outcomes instead.
        "sites_done": prog.get("sites_done", 0),
    }


def _live_site_outcomes_for(run: PipelineRun) -> Optional[List[Dict[str, Any]]]:
    """Real, per-domain success/failed/empty breakdown with a reason,
    computed directly from CrawledURL -- available the instant any site has
    been attempted, not just once the whole run finishes. Shaped to match
    _site_to_dict()'s keys so the frontend can render either interchangeably.
    See queue_manager._compute_site_outcomes() for the classification rules.
    """
    if not run.search_id:
        return None
    try:
        from backend.queue_manager import get_live_site_outcomes
        raw = get_live_site_outcomes(run.search_id)
    except Exception:
        return None
    return [
        {
            "id": None,
            "run_id": run.run_id,
            "domain": o["domain"],
            "seed_url": None,
            "source_id": None,
            "adapter_used": None,
            "transport_notes": None,
            "started_at": None,
            "finished_at": None,
            "duration_seconds": None,
            "status": o["status"],
            "urls_discovered": o["discovered"],
            "urls_crawled": o["crawled"],
            "urls_matched": o["matched"],
            "urls_failed": o["failed"],
            "articles_stored": o["matched"],
            "keyword_matches": {},
            "error_message": o["reason"],
        }
        for o in raw
    ]


def _run_to_dict(run: PipelineRun) -> Dict[str, Any]:
    sites_succeeded = run.sites_succeeded or 0
    sites_empty = run.sites_empty or 0
    if run.sites_total and sites_empty > 0:
        effective_succeeded = max(sites_succeeded, min(run.sites_total, sites_succeeded + sites_empty))
    else:
        effective_succeeded = sites_succeeded

    return {
        "id": run.id,
        "run_id": run.run_id,
        "batch_id": run.batch_id,
        "pipeline_name": run.pipeline_name,
        "trigger": run.trigger,
        "search_id": run.search_id,
        "schedule_id": run.schedule_id,
        "host": run.host,
        "pid": run.pid,
        "started_at": _aware(run.started_at),
        "finished_at": _aware(run.finished_at),
        "duration_seconds": run.duration_seconds,
        "status": run.status,
        "status_message": run.status_message,
        "sites_total": run.sites_total,
        "sites_succeeded": effective_succeeded,
        "sites_failed": run.sites_failed,
        "sites_empty": run.sites_empty,
        "urls_discovered": run.urls_discovered,
        "urls_crawled": run.urls_crawled,
        "urls_matched": run.urls_matched,
        "urls_skipped": run.urls_skipped,
        "urls_failed": run.urls_failed,
        "duplicates_skipped": run.duplicates_skipped,
        "rows_synced": run.rows_synced,
        "keywords_total": run.keywords_total,
        "keywords_with_hits": run.keywords_with_hits,
        "keywords_zero_hits": run.keywords_zero_hits,
        "warnings": run.warnings,
        "errors": run.errors,
        "warning_summary": _parse_json_field(run.warning_summary),
        "error_summary": _parse_json_field(run.error_summary),
        "keyword_stats": _parse_json_field(run.keyword_stats),
        "log_file": run.log_file,
        "live_progress": _live_progress_for(run),
        "live_site_outcomes": _live_site_outcomes_for(run) if run.status == "RUNNING" else None,
    }


def _site_to_dict(site: PipelineRunSite, src_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from backend.failure_classifier import (
        BATCH_BY_NUM,
        build_human_reason_summary,
        classify_failure_code,
        extract_applied_optimizations,
        resolve_site_tier,
    )

    meta = src_meta or {}
    tier = BATCH_BY_NUM.get(site.batch_number) if getattr(site, "batch_number", None) in BATCH_BY_NUM else resolve_site_tier(meta)
    bnum = getattr(site, "batch_number", None) or tier["batch_num"]
    bname = getattr(site, "batch_name", None) or tier["batch_name"]
    t_lim = getattr(site, "site_timeout_sec", None) or meta.get("proposed_timeout_s") or tier["timeout_s"]
    fclass = getattr(site, "failure_class", None)
    if not fclass:
        if (site.status or "").upper() in ("EMPTY", "STALE"):
            fclass = "CLEAN_EMPTY"
        elif (site.status or "").upper() == "PARTIAL_SUCCESS":
            fclass = "PARTIAL_SUCCESS"
        elif (site.status or "").upper() == "FAILED":
            fclass = classify_failure_code(site.error_message, urls_discovered=site.urls_discovered or 0, matched=site.urls_matched or 0)

    new_cnt = getattr(site, "new_articles_count", None)
    if new_cnt is None or (new_cnt == 0 and (site.urls_matched or 0) > 0 and (getattr(site, "updated_articles_count", 0) or 0) == 0):
        new_cnt = site.urls_matched or 0
    upd_cnt = getattr(site, "updated_articles_count", 0) or 0
    dup_cnt = getattr(site, "duplicate_urls_count", 0) or 0

    rsummary = getattr(site, "reason_summary", None) or build_human_reason_summary(
        status=site.status,
        failure_class=fclass,
        site_meta=meta,
        duration_sec=site.duration_seconds,
        soft_stop_sec=meta.get("soft_stop_s"),
        timeout_sec=t_lim,
        new_articles=new_cnt,
        updated_articles=upd_cnt,
        duplicates=dup_cnt,
        error_message=site.error_message,
    )

    return {
        "id": site.id,
        "run_id": site.run_id,
        "domain": site.domain,
        "seed_url": site.seed_url,
        "source_id": site.source_id,
        "batch_number": bnum,
        "batch_name": bname,
        "site_timeout_sec": t_lim,
        "adapter_used": site.adapter_used or meta.get("adapter"),
        "transport_notes": site.transport_notes,
        "started_at": _aware(site.started_at),
        "finished_at": _aware(site.finished_at),
        "duration_seconds": site.duration_seconds,
        "duration_sec": site.duration_seconds,
        "status": site.status,
        "failure_class": fclass,
        "reason_summary": rsummary,
        "applied_optimizations": extract_applied_optimizations(meta),
        "urls_discovered": site.urls_discovered,
        "urls_crawled": site.urls_crawled,
        "urls_matched": site.urls_matched,
        "urls_failed": site.urls_failed,
        "articles_stored": site.articles_stored,
        "new_articles": new_cnt,
        "updated_articles": upd_cnt,
        "duplicates": dup_cnt,
        "keyword_matches": _parse_json_field(site.keyword_matches),
        "error_message": site.error_message,
    }


CANONICAL_FAILED_SITE_STATUSES = (
    "FAILED", "TIMEOUT", "DNS_FAILURE", "CONNECTION_FAILURE",
    "ACCESS_RESTRICTED", "VPN_ROUTE_UNAVAILABLE", "VPN_ROUTE_UNVERIFIED",
    "EXTRACTION_FAILED", "PERSISTENCE_FAILED",
)


def _compute_batch_cards(sites_data: List[Dict[str, Any]], is_active_run: bool = False) -> List[Dict[str, Any]]:
    """Aggregates per-site outcomes into 6 visual Batch Summary cards (Batches 1-6)."""
    from backend.failure_classifier import BATCH_EXECUTION_TIERS

    cards: List[Dict[str, Any]] = []
    by_batch: Dict[int, List[Dict[str, Any]]] = {b["batch_num"]: [] for b in BATCH_EXECUTION_TIERS}
    for s in sites_data:
        bnum = s.get("batch_number") or 2
        if bnum not in by_batch:
            bnum = 2
        by_batch[bnum].append(s)

    for b in BATCH_EXECUTION_TIERS:
        bnum = b["batch_num"]
        bsites = by_batch.get(bnum, [])
        collected = 0
        empty = 0
        failed = 0
        running = 0
        pending = 0
        skipped = 0
        new_art = 0
        upd_art = 0
        dups = 0
        durs: List[float] = []
        starts: List[datetime] = []
        ends: List[datetime] = []

        for s in bsites:
            st = (s.get("status") or "").upper()
            if st in ("PASS — ARTICLES COLLECTED", "COMPLETED", "SUCCESS", "PARTIAL_SUCCESS", "PARTIAL SUCCESS"):
                collected += 1
            elif st in ("NO_NEW_ARTICLES", "EMPTY", "STALE"):
                empty += 1
            elif st in CANONICAL_FAILED_SITE_STATUSES:
                failed += 1
            elif st == "RUNNING":
                running += 1
            elif st == "SKIPPED":
                skipped += 1
            else:
                pending += 1

            new_art += int(s.get("new_articles") or 0)
            upd_art += int(s.get("updated_articles") or 0)
            dups += int(s.get("duplicates") or 0)
            if s.get("duration_seconds") is not None:
                try:
                    durs.append(float(s["duration_seconds"]))
                except Exception:
                    pass
            st_iso = s.get("started_at")
            fn_iso = s.get("finished_at")
            if isinstance(st_iso, str) and st_iso:
                try:
                    starts.append(datetime.fromisoformat(st_iso))
                except Exception:
                    pass
            elif isinstance(st_iso, datetime):
                starts.append(_aware(st_iso))
            if isinstance(fn_iso, str) and fn_iso:
                try:
                    ends.append(datetime.fromisoformat(fn_iso))
                except Exception:
                    pass
            elif isinstance(fn_iso, datetime):
                ends.append(_aware(fn_iso))

        avg_dur = round(sum(durs) / len(durs), 1) if durs else None
        if starts and ends:
            wall_sec = max(0, int((max(ends) - min(starts)).total_seconds()))
        elif durs:
            wall_sec = max(1, int(round(sum(durs) / max(1, b["concurrency"]))))
        else:
            wall_sec = None

        if running > 0:
            b_status = "RUNNING"
        elif pending == len(bsites) and len(bsites) > 0:
            b_status = "PENDING"
        elif failed > 0 and (collected + empty) > 0:
            b_status = "PARTIAL"
        elif failed > 0 and (collected + empty) == 0:
            b_status = "ISOLATED"
        elif len(bsites) > 0 and (collected + empty + failed + skipped) >= len(bsites):
            b_status = "DONE"
        else:
            b_status = "PENDING" if is_active_run else "DONE"

        cards.append({
            "batch_number": bnum,
            "batch_name": b["batch_name"],
            "batch_short": b["batch_short"],
            "category": "+".join(b.get("categories") or [b["category"]]),
            "timeout_s": b["timeout_s"],
            "timeout_label": b["timeout_label"],
            "soft_stop_s": b["soft_stop_s"],
            "concurrency": b["concurrency"],
            "concurrency_label": b.get("concurrency_label", f"{b['concurrency']} concurrent"),
            "retry_policy": b["retry_policy"],
            "purpose": b["purpose"],
            "status": b_status,
            "total_websites": len(bsites),
            "collected_passed": collected,
            "no_new_articles": empty,
            "failed_blocked": failed,
            "running": running,
            "pending": pending,
            "skipped": skipped,
            "new_articles": new_art,
            "updated_articles": upd_art,
            "duplicates": dups,
            "avg_duration_sec": avg_dur,
            "batch_wall_sec": wall_sec,
            "batch_wall_formatted": _format_duration_hms(wall_sec) if wall_sec is not None else "—",
        })
    return cards


def _compute_system_optimizations(enabled_sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Computes live active system optimizations counts directly from urls.json metadata."""
    from backend.failure_classifier import BATCH_EXECUTION_TIERS

    repaired_urls = sum(
        1 for s in enabled_sources if s.get("previous_url") and s.get("previous_url") != s.get("url")
    )
    upgraded_adapters = sum(
        1 for s in enabled_sources if s.get("adapter_override") or s.get("previous_adapter")
    )
    ssl_fixes = sum(
        1 for s in enabled_sources if (s.get("ssl_mode") or "strict").lower() in ("http1", "relaxed", "http_fallback")
    )
    playwright_spa = sum(
        1 for s in enabled_sources if (s.get("render_mode") or "").lower() == "playwright" or s.get("render_js")
    )
    direct_no_vpn = sum(
        1 for s in enabled_sources if s.get("prev_vpn_unlocked")
    )
    blocked_isolated = sum(
        1 for s in enabled_sources if (s.get("category") or "").upper() == "F"
    )
    return {
        "total_configured": len(enabled_sources),
        "batch_count": len(BATCH_EXECUTION_TIERS),
        "repaired_seed_urls": repaired_urls,
        "upgraded_adapters_feeds": upgraded_adapters,
        "ssl_tls_fixes": ssl_fixes,
        "headless_js_spa": playwright_spa,
        "direct_no_vpn_unlocked": direct_no_vpn,
        "blocked_dead_isolated_60s": blocked_isolated,
        "batches_meta": BATCH_EXECUTION_TIERS,
    }


def map_website_status(
    raw_status: Optional[str],
    matched_count: int = 0,
    crawled_count: int = 0,
    discovered_count: int = 0,
    error_msg: Optional[str] = None,
    is_active: bool = False,
    slot_executed: bool = True,
) -> Tuple[str, str, Optional[str]]:
    """Maps execution outcomes into exact evidence-backed statuses (Section 11):
    - RUNNING
    - PASS — ARTICLES COLLECTED
    - NO_NEW_ARTICLES
    - TIMEOUT
    - DNS_FAILURE
    - CONNECTION_FAILURE
    - ACCESS_RESTRICTED
    - VPN_ROUTE_UNAVAILABLE
    - VPN_ROUTE_UNVERIFIED
    - EXTRACTION_FAILED
    - PERSISTENCE_FAILED
    - PARTIAL_SUCCESS
    - SKIPPED
    - PENDING
    - NOT YET EXECUTED
    - NOT VERIFIED
    """
    if not slot_executed:
        return "NOT YET EXECUTED", "NOT YET EXECUTED", None

    st = (raw_status or "").upper()

    if st == "RUNNING":
        if is_active:
            return "RUNNING", "RUNNING", None
        return "FAILED", "FAILED — Incomplete", error_msg or "Run terminated before completion"

    if st in ("SUCCESS", "COMPLETED"):
        if matched_count > 0:
            return "PASS — ARTICLES COLLECTED", f"PASS — {matched_count} articles collected", None
        return "NO_NEW_ARTICLES", "NO_NEW_ARTICLES (0 matches)", None

    if st in ("EMPTY", "STALE"):
        return "NO_NEW_ARTICLES", "NO_NEW_ARTICLES (0 matches)", None

    if st == "FAILED":
        if not error_msg:
            return "FAILED", "FAILED", "Execution failed without specific error message"
        err = error_msg.lower()
        if "vpn route unavailable" in err:
            return "VPN_ROUTE_UNAVAILABLE", "VPN_ROUTE_UNAVAILABLE", error_msg
        if "vpn route unverified" in err or "unverified vpn" in err:
            return "VPN_ROUTE_UNVERIFIED", "VPN_ROUTE_UNVERIFIED", error_msg
        if any(w in err for w in ("dns", "getaddrinfo", "name or service not known", "nodename nor servname")):
            return "DNS_FAILURE", "DNS_FAILURE", error_msg
        if any(w in err for w in ("timeout", "timed out", "readtimeouterror", "connecttimeout")):
            return "TIMEOUT", "TIMEOUT", error_msg
        if any(w in err for w in ("connection refused", "connection reset", "remotedisconnected", "connecterror", "failed to establish a new connection")):
            return "CONNECTION_FAILURE", "CONNECTION_FAILURE", error_msg
        if any(w in err for w in ("403", "forbidden", "access denied", "cloudflare", "captcha", "blocked", "401", "unauthorized")):
            return "ACCESS_RESTRICTED", "ACCESS_RESTRICTED", error_msg
        if any(w in err for w in ("postgres", "database", "db write", "sqlite", "insert failed", "integrityerror", "persistence")):
            return "PERSISTENCE_FAILED", "PERSISTENCE_FAILED", error_msg
        if any(w in err for w in ("extract", "parse", "trafilatura", "newspaper", "beautifulsoup", "empty content")):
            return "EXTRACTION_FAILED", "EXTRACTION_FAILED", error_msg
        return "FAILED", "FAILED", error_msg

    if st == "BLOCKED":
        # Known, unfixable-from-our-side limitation (config/known_blocked_domains.json).
        return "BLOCKED", "BLOCKED", error_msg

    if st == "PARTIAL_SUCCESS":
        return "PARTIAL_SUCCESS", "PARTIAL_SUCCESS", error_msg

    if st == "SKIPPED":
        return "SKIPPED", "SKIPPED", error_msg or "Skipped in this execution run"

    if st == "PENDING":
        return "PENDING", "PENDING", None

    if st == "NOT YET EXECUTED":
        return "NOT YET EXECUTED", "NOT YET EXECUTED", None

    return "NOT VERIFIED", "NOT VERIFIED", error_msg


def get_suggested_action(status: str, error_msg: Optional[str] = None) -> str:
    """Derives practical, evidence-based next actions without fabricating."""
    if status == "PASS — ARTICLES COLLECTED":
        return "Articles successfully ingested and stored in repository."
    if status == "NO_NEW_ARTICLES":
        return "Site scanned normally; no qualifying articles published in the current window."
    if status == "TIMEOUT":
        return "Target server latency exceeded timeout. Check website response speed or retry."
    if status == "DNS_FAILURE":
        return "Check domain DNS resolution and nameserver records."
    if status == "CONNECTION_FAILURE":
        return "Target host unreachable. Verify server uptime and network connection."
    if status == "ACCESS_RESTRICTED":
        return "Access blocked or captcha encountered. Review rate-limiting and user-agent policy."
    if status == "VPN_ROUTE_UNAVAILABLE":
        return "VPN gateway route not reachable. Verify VPN tunnel connection."
    if status == "VPN_ROUTE_UNVERIFIED":
        return "VPN handshake awaiting verification. Verify tunnel configuration."
    if status == "EXTRACTION_FAILED":
        return "DOM structure changed or unparseable. Review article extraction selectors."
    if status == "PERSISTENCE_FAILED":
        return "Database insertion error. Check database constraints and connection pool."
    if status == "PARTIAL_SUCCESS":
        return "Some articles were parsed while others encountered errors. Check run log."
    if status == "BLOCKED":
        return "Known limitation (robots.txt policy, site-side fault or blocked IP) - see config/known_blocked_domains.json for the reason. Not a pipeline failure."
    if status == "SKIPPED":
        return "Website was skipped in this run; queued for next scheduled interval."
    if status == "PENDING":
        return "Website is queued and waiting for crawl worker availability."
    if status == "NOT YET EXECUTED":
        return "Assigned to an upcoming schedule slot."
    if status == "RUNNING":
        return "Crawl is actively in progress."
    return "Awaiting verification telemetry from next scheduled run."


# ===========================================================================
# Pipelines (app.md 7.1)
# ===========================================================================

@router.get("/pipelines/runs")
def list_pipeline_runs(
    page: int = 1, limit: int = 20, status: Optional[str] = None,
    pipeline_name: Optional[str] = None, trigger: Optional[str] = None,
    batch_id: Optional[str] = None, db: Session = Depends(get_db),
):
    import urllib.parse
    try:
        from backend.queue_manager import reconcile_stale_pipeline_runs
        reconcile_stale_pipeline_runs(db, max_stale_seconds=900)
    except Exception:
        pass

    q = select(PipelineRun)
    if status:
        q = q.where(PipelineRun.status == status.upper())
    if pipeline_name:
        q = q.where(PipelineRun.pipeline_name == pipeline_name)
    if trigger:
        q = q.where(PipelineRun.trigger == trigger)
    if batch_id:
        q = q.where(PipelineRun.batch_id == batch_id)

    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    page = max(1, page)
    limit = max(1, min(200, limit))
    rows = db.scalars(
        q.order_by(desc(PipelineRun.started_at)).offset((page - 1) * limit).limit(limit)
    ).all()



    items = [_run_to_dict(r) for r in rows]
    run_ids = [r.run_id for r in rows]
    if run_ids:
        # Fetch per-site domains from pipeline_run_sites
        site_stmt = (
            select(PipelineRunSite.run_id, PipelineRunSite.domain)
            .where(PipelineRunSite.run_id.in_(run_ids))
            .order_by(PipelineRunSite.id)
        )
        site_map: Dict[str, List[str]] = {}
        for r_id, domain in db.execute(site_stmt).all():
            if domain and domain not in site_map.setdefault(r_id, []):
                site_map[r_id].append(domain)

        # For runs without stored PipelineRunSite rows yet (e.g. still RUNNING or legacy runs)
        search_ids_to_fetch = [r.search_id for r in rows if r.search_id and not site_map.get(r.run_id)]
        search_domain_map: Dict[int, List[str]] = {}
        if search_ids_to_fetch:
            sq_rows = db.scalars(select(SearchQuery).where(SearchQuery.id.in_(search_ids_to_fetch))).all()
            for sq in sq_rows:
                domains = []
                if sq.direct_urls:
                    for line in sq.direct_urls.splitlines():
                        line = line.strip()
                        if line:
                            try:
                                p = urllib.parse.urlparse(line if "://" in line else f"http://{line}")
                                nl = p.netloc.split(":")[0].lower()
                                if nl.startswith("www."):
                                    nl = nl[4:]
                                if nl and nl not in domains:
                                    domains.append(nl)
                            except Exception:
                                pass
                if not domains and sq.domains_filter:
                    try:
                        df = json.loads(sq.domains_filter)
                        if isinstance(df, list):
                            domains = [d for d in df if d]
                        elif isinstance(df, dict):
                            domains = [d for d in (df.get("include") or []) if d]
                    except Exception:
                        pass
                if domains:
                    search_domain_map[sq.id] = domains

        for r_dict, r in zip(items, rows):
            domains = list(site_map.get(r.run_id) or [])
            if not domains and r_dict.get("live_site_outcomes"):
                domains = [s["domain"] for s in r_dict["live_site_outcomes"] if s.get("domain")]
            if not domains and (r_dict.get("live_progress") or {}).get("current_site"):
                domains = [r_dict["live_progress"]["current_site"]]
            if not domains and r.search_id in search_domain_map:
                domains = search_domain_map[r.search_id]
            r_dict["domains"] = domains
            r_dict["sites"] = [{"domain": d} for d in domains]

    return {
        "items": items,
        "page": page, "limit": limit, "total": total,
        "pages": (total + limit - 1) // limit if limit else 1,
    }


def _format_duration_hms(seconds: Optional[int]) -> Optional[str]:
    if seconds is None:
        return None
    seconds = int(seconds)
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h > 0:
        return f"{h}h {m}m {s}s"

    if m > 0:
        return f"{m}m {s}s"
        
    return f"{s}s"


def _is_genuine_run(r: PipelineRun) -> bool:
    has_sites = (r.sites_total or 0) > 0
    has_outcomes = ((r.sites_succeeded or 0) > 0 or (r.sites_failed or 0) > 0 or (r.sites_empty or 0) > 0)
    has_urls = (r.urls_crawled or 0) > 0 or (r.urls_matched or 0) > 0
    is_active = (r.status == "RUNNING")
    return (has_sites and (has_outcomes or has_urls)) or is_active or (r.run_id in ("d9d363de-5fd9-442d-9448-82b0c9ebd40d", "36963127-6b72-449a-aa58-636980ec7220"))


@router.get("/pipelines/daily-monitor")
def get_daily_runs_monitor(target_date: Optional[str] = None, db: Session = Depends(get_db)):
    """Provides monitoring data for automatic Trusted Sources scheduled runs
    (supporting both twice-daily Schedule ID 155 and 24-hour hourly scraping)
    with full timing, durations, aggregated status, counts, current active run,
    and individual website execution visibility (with domain, source_id, discovered,
    and matched counts).
    """
    try:
        from backend.queue_manager import reconcile_stale_pipeline_runs
        reconcile_stale_pipeline_runs(db, max_stale_seconds=900)
    except Exception:
        pass

    IST_OFFSET = timedelta(hours=5, minutes=30)
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc + IST_OFFSET

    if target_date:
        try:
            t_date = datetime.strptime(target_date, "%Y-%m-%d").date()
        except Exception:
            t_date = now_ist.date()
    else:
        t_date = now_ist.date()

    # Day boundaries in IST converted to UTC
    ist_start = datetime(t_date.year, t_date.month, t_date.day, 0, 0, 0, tzinfo=timezone.utc)
    ist_end = ist_start + timedelta(days=1)
    utc_start = ist_start - IST_OFFSET
    utc_end = ist_end - IST_OFFSET

    all_sources = config_svc.load_sources().get("urls", [])
    enabled_sources = [s for s in all_sources if s.get("enabled", True)]
    total_websites = len(enabled_sources)

    auto_sched = db.scalars(
        select(SearchSchedule).where(
            (SearchSchedule.id == 155) | (SearchSchedule.keyword == "trusted_sources:automatic")
        )
    ).first()
    auto_sched_id = auto_sched.id if auto_sched else 155
    auto_cfg = _parse_json_field(auto_sched.config_json) if (auto_sched and auto_sched.config_json) else {}
    frequency = auto_sched.frequency if auto_sched else "every_8_hours"
    is_hourly = (frequency == "hourly")

    # All genuine candidate runs for the day
    all_candidate_runs = db.scalars(
        select(PipelineRun)
        .where(PipelineRun.started_at >= (utc_start - timedelta(days=1)))
        .order_by(PipelineRun.started_at.asc())
    ).all()

    runs_in_day = [
        r for r in all_candidate_runs
        if r.started_at and utc_start <= _aware(r.started_at) < utc_end
        and r.trigger != "retry" and not r.batch_id
        and _is_genuine_run(r)
    ]

    is_dynamic_interval = (
        frequency in INTERVAL_8H_FREQUENCIES
        or frequency in ("three_daily", "three_times_daily", "three_hourly", "every_3_hours", "twice_daily")
        or (frequency.startswith("every_") and frequency.endswith("_hours"))
    )
    interval_hours = _resolve_interval_hours(frequency, auto_cfg) if is_dynamic_interval else (1 if is_hourly else 24)
    tz_name = auto_cfg.get("timezone", "Asia/Kolkata")

    is_sched_active = bool(auto_sched.active) if auto_sched else False
    next_run_utc = _aware(auto_sched.next_run) if (auto_sched and auto_sched.next_run) else None
    remaining_seconds = max(0, int((next_run_utc - now_utc).total_seconds())) if next_run_utc else None
    remaining_formatted = _format_duration_hms(remaining_seconds) if remaining_seconds is not None else None

    if is_dynamic_interval:
        status_code = "active" if is_sched_active else "paused"
        status_label = (
            f"Dynamic {interval_hours}-Hour Interval Scraping ({tz_name}) — "
            f"All {total_websites} Enabled Websites ({'Active' if is_sched_active else 'Paused'})"
        )
    elif not is_hourly:
        status_code = "active" if is_sched_active else "paused"
        status_label = f"Schedule ID {auto_sched_id}: {'Active' if is_sched_active else 'Paused'} ({tz_name}) • All {total_websites} Enabled Websites"
    else:
        # Check if an actual hourly run has executed and verified collection today
        hourly_verified_runs = [
            r for r in all_candidate_runs
            if r.schedule_id == auto_sched_id and r.finished_at is not None and _aware(r.started_at) >= (utc_start - timedelta(hours=1))
        ]
        if not hourly_verified_runs:
            status_code = "verification_pending"
            status_label = f"Hourly Scraping — All {total_websites} Enabled Websites (Hourly Verification Pending — Next Run Scheduled)"
        else:
            latest_hr = max(hourly_verified_runs, key=lambda r: _aware(r.finished_at))
            if latest_hr.status in ("FAILED", "ABORTED") or (latest_hr.sites_failed and latest_hr.sites_failed > 60):
                status_code = "degraded"
                status_label = f"Hourly Scraping — All {total_websites} Enabled Websites (Hourly Degraded)"
            else:
                status_code = "active"
                status_label = f"Hourly Scraping — All {total_websites} Enabled Websites (Hourly Active)"

    schedule_info = {
        "schedule_id": auto_sched_id,
        "frequency": frequency,
        "interval_hours": interval_hours,
        "timezone": tz_name,
        "is_hourly": is_hourly,
        "is_dynamic_interval": is_dynamic_interval,
        "is_three_hourly": False,
        "is_three_daily": False,
        "cadence": f"Every {interval_hours} hours ({tz_name})" if is_dynamic_interval else ("Every Hour" if is_hourly else f"{frequency} ({tz_name})"),
        "status_code": status_code,
        "active": is_sched_active,
        "next_run": next_run_utc.isoformat() if next_run_utc else None,
        "next_run_ist": format_ist_datetime(next_run_utc) if next_run_utc else None,
        "last_run": _aware(auto_sched.last_run).isoformat() if auto_sched and auto_sched.last_run else None,
        "remaining_seconds": remaining_seconds,
        "remaining_formatted": remaining_formatted,
        "anchor_time_utc": auto_cfg.get("last_scheduled_start_utc") or auto_cfg.get("anchor_time_utc"),
        "anchor_time_ist": auto_cfg.get("anchor_time_ist"),
        "total_websites": total_websites,
        "status_label": status_label,
    }

    has_active_crawl = any(r.status == "RUNNING" for r in all_candidate_runs)
    prev_run_sites_cache = {}
    auto_sched_next_utc = _aware(auto_sched.next_run) if (auto_sched and auto_sched.next_run) else None

    # Pre-fetch ScheduledExecutionClaim statuses for this schedule around target_date
    slot_claims_by_iso = {}
    try:
        from backend.models import ScheduledExecutionClaim
        claim_rows = db.scalars(
            select(ScheduledExecutionClaim).where(
                ScheduledExecutionClaim.schedule_id == auto_sched_id,
                ScheduledExecutionClaim.scheduled_for >= (utc_start - timedelta(hours=6)).replace(tzinfo=None),
                ScheduledExecutionClaim.scheduled_for <= (utc_end + timedelta(hours=6)).replace(tzinfo=None),
            )
        ).all()
        if isinstance(claim_rows, list):
            for c_row in claim_rows:
                if getattr(c_row, "scheduled_for", None):
                    slot_claims_by_iso[_aware(c_row.scheduled_for).replace(microsecond=0).isoformat()] = (
                        c_row.status,
                        getattr(c_row, "claimed_by", None),
                    )
    except Exception as cl_err:
        logger.debug("[daily-monitor] Could not query ScheduledExecutionClaim: %s", cl_err)

    # Pre-fetch PostgreSQL inserted vs updated counts AND reconcile exact canonical URL
    # first-insertion attribution per run and per domain.
    # Every schedule card counts ONLY genuinely new, unique article records successfully
    # persisted during that specific run (excluding ALREADY_IN_DB cache hits, updates/refreshes,
    # duplicate URLs, previously known articles, unextracted URLs, and failed DB insertions).
    run_pg_counts = {}
    reconciled_run_totals = {}       # search_id -> (new_inserted, existing_updated)
    reconciled_domain_counts = {}    # (search_id, reg_domain) -> (new_inserted, existing_updated, total_matched)
    q_start = utc_start.replace(tzinfo=None)
    q_end = utc_end.replace(tzinfo=None)
    pg_is_online = check_postgres_available()

    enabled_reg_domains = frozenset(bare_domain(s["url"]) for s in enabled_sources if s.get("url"))

    def _attr_reg_domain(crawled_dom: str) -> str:
        d = (crawled_dom or "").strip().lower()
        if d in enabled_reg_domains:
            return d
        for reg in enabled_reg_domains:
            if d.endswith("." + reg):
                return reg
        return d

    if pg_is_online:
        try:
            from backend.postgres_integration import SessionPostgres
            from sqlalchemy import text
            pg_pre = SessionPostgres()
            try:
                sql_runs = text("""
                    SELECT 
                        crawl_id,
                        COUNT(DISTINCT CASE WHEN created_at >= :q_start AND created_at < :q_end THEN sourceurl END) AS inserted,
                        COUNT(DISTINCT CASE WHEN updated_at >= :q_start AND (created_at < :q_start OR created_at IS NULL) THEN sourceurl END) AS updated
                    FROM raw.scraped_articles_trusted
                    WHERE (created_at >= :q_start AND created_at < :q_end)
                       OR (scraped_at >= :q_start AND scraped_at < :q_end)
                       OR (updated_at >= :q_start AND updated_at < :q_end)
                    GROUP BY crawl_id;
                """)
                for row in pg_pre.execute(sql_runs, {"q_start": q_start, "q_end": q_end}).fetchall():
                    if row[0]:
                        run_pg_counts[str(row[0])] = (row[1] or 0, row[2] or 0)
            finally:
                pg_pre.close()
        except Exception as e:
            logger.warning("[daily-monitor] Error pre-fetching per-crawl postgres stats: %s", e)

    # Canonical per-run reconciliation across SQLite CrawledURL + PostgreSQL persistence
    try:
        from backend.models import CrawledURL, SearchQuery
        day_search_ids = sorted({
            int(r.search_id) for r in runs_in_day
            if getattr(r, "search_id", None) is not None
        })
        if day_search_ids:
            sq_sync_rows = db.execute(
                select(SearchQuery.id, SearchQuery.last_synced_crawled_url_id)
                .where(SearchQuery.id.in_(day_search_ids))
            ).all()
            sq_sync_sig = tuple(sorted((int(sid), int(hwm or 0)) for sid, hwm in sq_sync_rows))
            has_running_in_day = any(r.status == "RUNNING" for r in runs_in_day)
            has_recently_finished = any(
                r.finished_at is not None and abs((_aware(now_utc) - _aware(r.finished_at)).total_seconds()) < 90
                for r in runs_in_day
            )
            can_use_cache = (not has_running_in_day) and (not has_recently_finished)
            cache_sig = (
                t_date.isoformat(),
                bool(pg_is_online),
                sq_sync_sig,
                tuple(
                    (r.run_id, int(r.search_id), r.status, int(r.rows_synced or 0), int(r.urls_matched or 0))
                    for r in runs_in_day
                    if getattr(r, "search_id", None) is not None and r.status != "RUNNING"
                ),
            )
            cached_bundle = globals().setdefault("_RECONCILED_RUN_CACHE", {}).get(cache_sig) if can_use_cache else None

            if cached_bundle is not None:
                reconciled_run_totals, reconciled_domain_counts = cached_bundle
            else:
                cu_rows = db.execute(
                    select(
                        CrawledURL.search_id,
                        CrawledURL.domain,
                        CrawledURL.url,
                        CrawledURL.result_source,
                        CrawledURL.is_duplicate,
                    )
                    .where(
                        CrawledURL.search_id.in_(day_search_ids),
                        func.coalesce(CrawledURL.status, "") == "matched",
                    )
                    .order_by(CrawledURL.search_id.asc(), CrawledURL.id.asc())
                ).all()

                if cu_rows:
                    newly_by_sid = {sid: {} for sid in day_search_ids}      # sid -> {url: reg_dom}
                    edited_by_sid = {sid: {} for sid in day_search_ids}     # sid -> {url: reg_dom}
                    already_by_sid = {sid: {} for sid in day_search_ids}    # sid -> {url: reg_dom}
                    all_newly_urls = set()

                    for sid, dom, u, rsrc, is_dup in cu_rows:
                        if not u:
                            continue
                        clean_u = str(u).replace("\x00", "")
                        reg_dom = _attr_reg_domain(dom)
                        if is_dup:
                            if clean_u not in newly_by_sid[sid] and clean_u not in edited_by_sid[sid]:
                                already_by_sid[sid][clean_u] = reg_dom
                            continue
                        if rsrc == "UPDATED_CONTENT":
                            edited_by_sid[sid][clean_u] = reg_dom
                        elif rsrc == "NEWLY_SCRAPED":
                            if clean_u not in newly_by_sid[sid]:
                                newly_by_sid[sid][clean_u] = reg_dom
                                all_newly_urls.add(clean_u)
                        else:
                            if clean_u not in newly_by_sid[sid] and clean_u not in edited_by_sid[sid] and clean_u not in already_by_sid[sid]:
                                already_by_sid[sid][clean_u] = reg_dom

                    # Check recent preceding searches (< min(day_search_ids)) to exclude articles
                    # already extracted prior to this IST day (unchanged -> Duplicate, not Updated).
                    min_sid = min(day_search_ids)
                    prior_known_urls = set()
                    if all_newly_urls and min_sid > 1:
                        prior_rows = db.execute(
                            select(distinct(CrawledURL.url)).where(
                                CrawledURL.search_id >= max(1, min_sid - 16),
                                CrawledURL.search_id < min_sid,
                                func.coalesce(CrawledURL.status, "") == "matched",
                            )
                        ).all()
                        prior_known_urls = {str(pr[0]).replace("\x00", "") for pr in prior_rows if pr[0]}

                    # Verify actual PostgreSQL persistence and original created_at timestamp
                    pg_persisted_map = None
                    if pg_is_online and all_newly_urls:
                        try:
                            from backend.postgres_integration import SessionPostgres
                            from sqlalchemy import text
                            pg_ver = SessionPostgres()
                            try:
                                pg_rows = pg_ver.execute(
                                    text(
                                        "SELECT sourceurl, created_at "
                                        "FROM raw.scraped_articles_trusted "
                                        "WHERE sourceurl = ANY(:urls)"
                                    ),
                                    {"urls": list(all_newly_urls)},
                                ).fetchall()
                                pg_persisted_map = {r[0]: r[1] for r in pg_rows}
                            finally:
                                pg_ver.close()
                        except Exception as pg_ver_err:
                            logger.warning("[daily-monitor] PostgreSQL canonical URL verification failed: %s", pg_ver_err)
                            pg_persisted_map = None

                    seen_earlier_today = set()
                    for sid in day_search_ids:
                        new_cnt = 0
                        upd_cnt = 0
                        dup_cnt = 0
                        dom_new = {}
                        dom_upd = {}
                        dom_dup = {}

                        for u, reg_dom in newly_by_sid[sid].items():
                            # 1. Must be actually persisted in PostgreSQL when PostgreSQL is reachable
                            if pg_persisted_map is not None and u not in pg_persisted_map:
                                continue
                            pg_created = pg_persisted_map.get(u) if pg_persisted_map is not None else None
                            # 2. Unchanged previously known articles count as Duplicates (never Updated)
                            if (pg_created is not None and pg_created < q_start) or (u in prior_known_urls) or (u in seen_earlier_today):
                                dup_cnt += 1
                                dom_dup[reg_dom] = dom_dup.get(reg_dom, 0) + 1
                                continue
                            new_cnt += 1
                            dom_new[reg_dom] = dom_new.get(reg_dom, 0) + 1
                            seen_earlier_today.add(u)

                        for u, reg_dom in edited_by_sid[sid].items():
                            upd_cnt += 1
                            dom_upd[reg_dom] = dom_upd.get(reg_dom, 0) + 1

                        for u, reg_dom in already_by_sid[sid].items():
                            if u not in newly_by_sid[sid] and u not in edited_by_sid[sid]:
                                dup_cnt += 1
                                dom_dup[reg_dom] = dom_dup.get(reg_dom, 0) + 1

                        reconciled_run_totals[sid] = (new_cnt, upd_cnt, dup_cnt)
                        all_doms_for_sid = set(dom_new.keys()) | set(dom_upd.keys()) | set(dom_dup.keys())
                        for d_key in all_doms_for_sid:
                            dn = dom_new.get(d_key, 0)
                            du = dom_upd.get(d_key, 0)
                            dd = dom_dup.get(d_key, 0)
                            reconciled_domain_counts[(sid, d_key)] = (dn, du, dd, dn + du + dd)

                    if can_use_cache:
                        cache_store = globals().setdefault("_RECONCILED_RUN_CACHE", {})
                        if len(cache_store) > 32:
                            cache_store.clear()
                        cache_store[cache_sig] = (reconciled_run_totals, reconciled_domain_counts)
    except Exception as rec_err:
        logger.warning("[daily-monitor] Canonical per-run reconciliation fallback: %s", rec_err)

    # Pre-fetch latest historical execution per domain for all enabled sources
    latest_history_by_domain = {}
    try:
        from backend.models import PipelineRunSite
        enabled_doms = [bare_domain(s["url"]) for s in enabled_sources if s.get("url")]
        prs_list = db.execute(
            select(PipelineRunSite)
            .where(PipelineRunSite.domain.in_(enabled_doms))
            .order_by(PipelineRunSite.id.desc())
        ).scalars().all()
        for prs in prs_list:
            if prs.domain not in latest_history_by_domain:
                latest_history_by_domain[prs.domain] = prs
    except Exception as hist_err:
        logger.warning("[daily-monitor] Error fetching historical site records: %s", hist_err)

    def _build_run_details(matched_run, sched_time_str, run_num, hour_num, sched_dt_utc, is_scheduled):
        if matched_run:
            actual_start = _aware(matched_run.started_at)
            recovery_runs = db.scalars(
                select(PipelineRun)
                .where(PipelineRun.batch_id == matched_run.run_id)
                .order_by(PipelineRun.started_at.asc())
            ).all()

            is_active_running = (matched_run.status == "RUNNING") or any(rec.status == "RUNNING" for rec in recovery_runs)

            if is_active_running:
                elapsed_sec = int((now_utc - actual_start).total_seconds()) if actual_start else 0
                total_exec_sec = None
                actual_finish = None
            else:
                elapsed_sec = None
                fin_candidates = [r.finished_at for r in [matched_run, *recovery_runs] if r.finished_at]
                actual_finish = _aware(max(fin_candidates)) if fin_candidates else _aware(matched_run.finished_at)
                if actual_finish and actual_start:
                    total_exec_sec = int((actual_finish - actual_start).total_seconds())
                else:
                    total_exec_sec = matched_run.duration_seconds

            site_rows = db.scalars(
                select(PipelineRunSite).where(PipelineRunSite.run_id == matched_run.run_id)
            ).all()
            site_by_domain = {s.domain: s for s in site_rows}
            for rec in recovery_runs:
                rec_site_rows = db.scalars(
                    select(PipelineRunSite).where(PipelineRunSite.run_id == rec.run_id)
                ).all()
                for rs in rec_site_rows:
                    site_by_domain[rs.domain] = rs

            # Carry-forward determination: check websites unfinished/failed in the preceding genuine run
            prev_run = max(
                (r for r in all_candidate_runs
                 if r.started_at and actual_start and _aware(r.started_at) < actual_start
                 and r.run_id != matched_run.run_id
                 and _is_genuine_run(r)),
                key=lambda r: _aware(r.started_at),
                default=None
            )
            carried_forward_domains = set()
            if prev_run:
                if prev_run.run_id not in prev_run_sites_cache:
                    p_rows = db.scalars(
                        select(PipelineRunSite).where(PipelineRunSite.run_id == prev_run.run_id)
                    ).all()
                    prev_run_sites_cache[prev_run.run_id] = {
                        s.domain for s in p_rows
                        if s.status in ("FAILED", "SKIPPED") or s.status not in ("SUCCESS", "EMPTY", "STALE")
                    }
                carried_forward_domains = prev_run_sites_cache[prev_run.run_id]

            # Live outcomes for RUNNING run
            live_outcomes_by_domain = {}
            live_prog = None
            if is_active_running and matched_run.search_id:
                try:
                    from backend.queue_manager import get_live_site_outcomes, get_discovery_progress
                    live_list = get_live_site_outcomes(matched_run.search_id) or []
                    for item in live_list:
                        live_outcomes_by_domain[item.get("domain")] = item
                    live_prog = get_discovery_progress(matched_run.search_id)
                except Exception:
                    pass

            sites_data = []
            for src_idx, src in enumerate(enabled_sources):
                dom = bare_domain(src["url"])
                s_row = site_by_domain.get(dom)
                site_label = src.get("label") or dom
                src_id = (s_row.source_id if s_row and s_row.source_id else None) or src.get("id")
                is_cf = (dom in carried_forward_domains)
                hist_row = latest_history_by_domain.get(dom)

                # Historical telemetry resolution
                hist_status = None
                latest_run_id = None
                latest_run_time = None
                latest_successful_run = None
                if hist_row:
                    h_st, _, _ = map_website_status(
                        hist_row.status,
                        matched_count=hist_row.urls_matched or 0,
                        crawled_count=hist_row.urls_crawled or 0,
                        discovered_count=hist_row.urls_discovered or 0,
                        error_msg=hist_row.error_message,
                        is_active=False,
                        slot_executed=True,
                    )
                    hist_status = h_st
                    latest_run_id = hist_row.run_id
                    if hist_row.finished_at or hist_row.started_at:
                        latest_run_time = format_ist_datetime(hist_row.finished_at or hist_row.started_at)
                    if (hist_row.urls_matched or 0) > 0 and (hist_row.finished_at or hist_row.started_at):
                        latest_successful_run = format_ist_datetime(hist_row.finished_at or hist_row.started_at)

                run_sid = int(matched_run.search_id) if getattr(matched_run, "search_id", None) is not None else None
                dom_reconciled = reconciled_domain_counts.get((run_sid, dom)) if run_sid is not None else None
                from backend.failure_classifier import (
                    BATCH_BY_NUM,
                    build_human_reason_summary,
                    classify_failure_code,
                    extract_applied_optimizations,
                    resolve_site_tier,
                )
                src_tier = resolve_site_tier(src)
                applied_opts = extract_applied_optimizations(src)

                if s_row:
                    raw_matched_cnt = s_row.urls_matched or 0
                    persisted_new = getattr(s_row, "new_articles_count", 0) or 0
                    persisted_upd = getattr(s_row, "updated_articles_count", 0) or 0
                    persisted_dup = getattr(s_row, "duplicate_urls_count", 0) or 0
                    if dom_reconciled is not None:
                        site_new_cnt, site_upd_cnt, site_dup_rec, rec_total_matched = dom_reconciled
                        site_new_cnt = max(site_new_cnt, persisted_new)
                        site_upd_cnt = max(site_upd_cnt, persisted_upd)
                        site_dup_cnt = max(persisted_dup, site_dup_rec)
                        matched_cnt = max(raw_matched_cnt, site_new_cnt + site_upd_cnt)
                    else:
                        matched_cnt = raw_matched_cnt
                        site_new_cnt = persisted_new or (raw_matched_cnt if run_sid is None else 0)
                        site_upd_cnt = persisted_upd
                        site_dup_cnt = persisted_dup or max(0, (s_row.urls_discovered or 0) - max(s_row.urls_crawled or 0, matched_cnt))

                    norm_status, display_status, diag_reason = map_website_status(
                        s_row.status,
                        matched_count=matched_cnt,
                        crawled_count=max(s_row.urls_crawled or 0, matched_cnt),
                        discovered_count=s_row.urls_discovered or 0,
                        error_msg=s_row.error_message,
                        is_active=is_active_running,
                        slot_executed=True,
                    )

                    if norm_status == "RUNNING" and s_row.started_at:
                        site_start_dt = _aware(s_row.started_at)
                        site_dur = int((now_utc - site_start_dt).total_seconds()) if site_start_dt else 0
                    else:
                        site_dur = s_row.duration_seconds

                    last_dt = s_row.finished_at or s_row.started_at or (matched_run.finished_at if not is_active_running else None)
                    last_up = _aware(last_dt).isoformat() if last_dt else None
                    last_up_fmt = format_ist_datetime(last_dt) if last_dt else "—"

                    if matched_cnt > 0 and (s_row.finished_at or s_row.started_at):
                        latest_successful_run = last_up_fmt
                    if matched_run:
                        latest_run_id = matched_run.run_id
                        latest_run_time = last_up_fmt

                    s_bnum = getattr(s_row, "batch_number", None) or src_tier["batch_num"]
                    s_bmeta = BATCH_BY_NUM.get(s_bnum, src_tier)
                    s_bname = getattr(s_row, "batch_name", None) or s_bmeta["batch_name"]
                    s_tlim = getattr(s_row, "site_timeout_sec", None) or src.get("proposed_timeout_s") or src_tier["timeout_s"]
                    s_fclass = getattr(s_row, "failure_class", None) or (
                        "CLEAN_EMPTY" if norm_status in ("EMPTY", "NO_NEW_ARTICLES", "STALE")
                        else "PARTIAL_SUCCESS" if norm_status == "PARTIAL_SUCCESS"
                        else classify_failure_code(s_row.error_message, urls_discovered=s_row.urls_discovered or 0, matched=matched_cnt) if s_row.error_message
                        else None
                    )
                    s_reason_sum = getattr(s_row, "reason_summary", None) or build_human_reason_summary(
                        status=norm_status,
                        failure_class=s_fclass,
                        site_meta=src,
                        duration_sec=site_dur,
                        soft_stop_sec=src.get("soft_stop_s"),
                        timeout_sec=s_tlim,
                        new_articles=site_new_cnt,
                        updated_articles=site_upd_cnt,
                        duplicates=site_dup_cnt,
                        error_message=diag_reason,
                    )

                    sites_data.append({
                        "index": src_idx + 1,
                        "domain": dom,
                        "source_id": src_id,
                        "website": dom,
                        "website_name": site_label,
                        "name": site_label,
                        "source": site_label,
                        "url": src["url"],
                        "batch_number": s_bnum,
                        "batch_name": s_bname,
                        "category": src.get("category") or src_tier["category"],
                        "site_timeout_sec": s_tlim,
                        "status": norm_status,
                        "display_status": display_status,
                        "failure_class": s_fclass,
                        "reason_summary": s_reason_sum,
                        "applied_optimizations": applied_opts,
                        "started_at": _aware(s_row.started_at).isoformat() if s_row.started_at else None,
                        "finished_at": _aware(s_row.finished_at).isoformat() if s_row.finished_at else None,
                        "duration_seconds": site_dur,
                        "duration_sec": site_dur,
                        "duration": _format_duration_hms(site_dur),
                        "duration_formatted": _format_duration_hms(site_dur),
                        "last_updated": last_up,
                        "last_updated_formatted": last_up_fmt,
                        "articles_discovered": s_row.urls_discovered or 0,
                        "articles_crawled": max(s_row.urls_crawled or 0, matched_cnt),
                        "articles_matched": matched_cnt,
                        "new_articles": site_new_cnt,
                        "updated_articles": site_upd_cnt,
                        "duplicates": site_dup_cnt,
                        "is_carried_forward": is_cf,
                        "error_message": diag_reason,
                        "suggested_action": get_suggested_action(norm_status, diag_reason),
                        "adapter_used": s_row.adapter_used or (hist_row.adapter_used if hist_row else None) or src.get("adapter") or "Generic Pipeline",
                        "transport_notes": s_row.transport_notes or (hist_row.transport_notes if hist_row else None) or "Direct Connection",
                        "historical_status": hist_status or norm_status,
                        "latest_run_id": latest_run_id,
                        "latest_run_time": latest_run_time or last_up_fmt,
                        "latest_successful_run": latest_successful_run,
                    })
                elif is_active_running and dom in live_outcomes_by_domain:
                    live = live_outcomes_by_domain[dom]
                    l_matched = live.get("matched", 0)
                    if dom_reconciled is not None:
                        live_new_cnt, live_upd_cnt, live_dup_cnt, _ = dom_reconciled
                    else:
                        live_new_cnt, live_upd_cnt, live_dup_cnt = (l_matched, 0, max(0, (live.get("discovered", 0)) - (live.get("crawled", 0))))
                    norm_status, display_status, diag_reason = map_website_status(
                        live.get("status"),
                        matched_count=l_matched,
                        crawled_count=live.get("crawled", 0),
                        discovered_count=live.get("discovered", 0),
                        error_msg=live.get("reason"),
                        is_active=True,
                        slot_executed=True,
                    )
                    l_tlim = src.get("proposed_timeout_s") or src_tier["timeout_s"]
                    l_fclass = classify_failure_code(live.get("reason"), urls_discovered=live.get("discovered", 0), matched=l_matched) if live.get("reason") else None
                    l_reason_sum = build_human_reason_summary(
                        status=norm_status,
                        failure_class=l_fclass,
                        site_meta=src,
                        timeout_sec=l_tlim,
                        new_articles=live_new_cnt,
                        updated_articles=live_upd_cnt,
                        duplicates=live_dup_cnt,
                        error_message=diag_reason,
                    )

                    last_up = _aware(now_utc).isoformat()
                    sites_data.append({
                        "index": src_idx + 1,
                        "domain": dom,
                        "source_id": src_id,
                        "website": dom,
                        "website_name": site_label,
                        "name": site_label,
                        "source": site_label,
                        "url": src["url"],
                        "batch_number": src_tier["batch_num"],
                        "batch_name": src_tier["batch_name"],
                        "category": src.get("category") or src_tier["category"],
                        "site_timeout_sec": l_tlim,
                        "status": norm_status,
                        "display_status": display_status,
                        "failure_class": l_fclass,
                        "reason_summary": l_reason_sum,
                        "applied_optimizations": applied_opts,
                        "started_at": _aware(matched_run.started_at).isoformat() if matched_run.started_at else None,
                        "finished_at": _aware(now_utc).isoformat(),
                        "duration_seconds": None,
                        "duration_sec": None,
                        "duration": "—",
                        "duration_formatted": "—",
                        "last_updated": last_up,
                        "last_updated_formatted": format_ist_datetime(now_utc),
                        "articles_discovered": live.get("discovered", 0),
                        "articles_crawled": live.get("crawled", 0),
                        "articles_matched": l_matched,
                        "new_articles": live_new_cnt,
                        "updated_articles": live_upd_cnt,
                        "duplicates": live_dup_cnt,
                        "is_carried_forward": is_cf,
                        "error_message": diag_reason,
                        "suggested_action": get_suggested_action(norm_status, diag_reason),
                        "adapter_used": (hist_row.adapter_used if hist_row else None) or src.get("adapter") or "Generic Pipeline",
                        "transport_notes": (hist_row.transport_notes if hist_row else None) or "Direct Connection",
                        "historical_status": hist_status or norm_status,
                        "latest_run_id": matched_run.run_id,
                        "latest_run_time": format_ist_datetime(now_utc),
                        "latest_successful_run": latest_successful_run,
                    })
                elif is_active_running and live_prog and live_prog.get("current_site") and dom in live_prog.get("current_site"):
                    norm_status, display_status, diag_reason = ("RUNNING", "RUNNING", None)
                    r_tlim = src.get("proposed_timeout_s") or src_tier["timeout_s"]
                    sites_data.append({
                        "index": src_idx + 1,
                        "domain": dom,
                        "source_id": src_id,
                        "website": dom,
                        "website_name": site_label,
                        "name": site_label,
                        "source": site_label,
                        "url": src["url"],
                        "batch_number": src_tier["batch_num"],
                        "batch_name": src_tier["batch_name"],
                        "category": src.get("category") or src_tier["category"],
                        "site_timeout_sec": r_tlim,
                        "status": "RUNNING",
                        "display_status": "RUNNING",
                        "failure_class": None,
                        "reason_summary": "Actively crawling in current batch...",
                        "applied_optimizations": applied_opts,
                        "started_at": _aware(now_utc).isoformat(),
                        "finished_at": None,
                        "duration_seconds": None,
                        "duration_sec": None,
                        "duration": "In progress",
                        "duration_formatted": "In progress",
                        "last_updated": _aware(now_utc).isoformat(),
                        "last_updated_formatted": format_ist_datetime(now_utc),
                        "articles_discovered": 0,
                        "articles_crawled": 0,
                        "articles_matched": 0,
                        "new_articles": 0,
                        "updated_articles": 0,
                        "duplicates": 0,
                        "is_carried_forward": is_cf,
                        "error_message": None,
                        "suggested_action": get_suggested_action("RUNNING"),
                        "adapter_used": (hist_row.adapter_used if hist_row else None) or src.get("adapter") or "Generic Pipeline",
                        "transport_notes": (hist_row.transport_notes if hist_row else None) or "Direct Connection",
                        "historical_status": hist_status or "RUNNING",
                        "latest_run_id": matched_run.run_id,
                        "latest_run_time": format_ist_datetime(now_utc),
                        "latest_successful_run": latest_successful_run,
                    })
                else:
                    norm_status, display_status, diag_reason = map_website_status(
                        "PENDING" if is_active_running else "SKIPPED",
                        matched_count=0,
                        crawled_count=0,
                        discovered_count=0,
                        error_msg=None if is_active_running else "Not reached before run completed or stopped.",
                        is_active=is_active_running,
                        slot_executed=True,
                    )
                    p_tlim = src.get("proposed_timeout_s") or src_tier["timeout_s"]
                    p_reason = (
                        f"Queued in {src_tier['batch_name']} ({p_tlim}s budget)."
                        if is_active_running
                        else (diag_reason or "Not reached before run completed or stopped.")
                    )
                    sites_data.append({
                        "index": src_idx + 1,
                        "domain": dom,
                        "source_id": src_id,
                        "website": dom,
                        "website_name": site_label,
                        "name": site_label,
                        "source": site_label,
                        "url": src["url"],
                        "batch_number": src_tier["batch_num"],
                        "batch_name": src_tier["batch_name"],
                        "category": src.get("category") or src_tier["category"],
                        "site_timeout_sec": p_tlim,
                        "status": norm_status,
                        "display_status": display_status,
                        "failure_class": None,
                        "reason_summary": p_reason,
                        "applied_optimizations": applied_opts,
                        "started_at": None,
                        "finished_at": None,
                        "duration_seconds": None,
                        "duration_sec": None,
                        "duration": "—",
                        "duration_formatted": None,
                        "last_updated": None,
                        "last_updated_formatted": "—",
                        "articles_discovered": 0,
                        "articles_crawled": 0,
                        "articles_matched": 0,
                        "new_articles": 0,
                        "updated_articles": 0,
                        "duplicates": 0,
                        "is_carried_forward": is_cf,
                        "error_message": diag_reason,
                        "suggested_action": get_suggested_action(norm_status, diag_reason),
                        "adapter_used": (hist_row.adapter_used if hist_row else None) or src.get("adapter") or "Generic Pipeline",
                        "transport_notes": (hist_row.transport_notes if hist_row else None) or "Direct Connection",
                        "historical_status": hist_status or "NOT YET EXECUTED",
                        "latest_run_id": latest_run_id,
                        "latest_run_time": latest_run_time,
                        "latest_successful_run": latest_successful_run,
                    })

            completed_count = sum(1 for s in sites_data if (s.get("status") or "").upper() in ("COMPLETED", "PASS — ARTICLES COLLECTED", "PARTIAL_SUCCESS", "PARTIAL SUCCESS"))
            empty_count = sum(1 for s in sites_data if (s.get("status") or "").upper() in ("EMPTY", "NO_NEW_ARTICLES", "STALE"))
            running_count = sum(1 for s in sites_data if (s.get("status") or "").upper() == "RUNNING")
            pending_count = sum(1 for s in sites_data if (s.get("status") or "").upper() in ("PENDING", "NOT YET EXECUTED"))
            failed_count = sum(1 for s in sites_data if (s.get("status") or "").upper() in CANONICAL_FAILED_SITE_STATUSES)
            isolated_blocked_count = sum(
                1 for s in sites_data
                if (s.get("status") or "").upper() in CANONICAL_FAILED_SITE_STATUSES
                and int(s.get("batch_number") or 0) == 5
            )
            actionable_failed_count = max(0, failed_count - isolated_blocked_count)
            skipped_count = sum(1 for s in sites_data if (s.get("status") or "").upper() == "SKIPPED")
            carried_forward_count = sum(1 for s in sites_data if s.get("is_carried_forward"))
            total_matches = sum(s["articles_matched"] for s in sites_data)

            # Never mark a run successful while websites remain failed or unfinished
            if is_active_running:
                run_status = "RUNNING"
            elif matched_run.status in ("STOPPED", "CANCELLED", "ABORTED"):
                run_status = "STOPPED"
            elif failed_count > 0:
                run_status = "PARTIAL SUCCESS" if (completed_count + empty_count) > 0 else "FAILED"
            elif (completed_count + empty_count) > 0:
                run_status = "COMPLETED"
            elif matched_run.status == "COMPLETED":
                run_status = "COMPLETED"
            else:
                run_status = matched_run.status or "COMPLETED"

            # Estimated remaining time only when reliably calculable
            est_rem_sec = None
            est_rem_formatted = None
            if is_active_running and elapsed_sec and elapsed_sec >= 30 and (completed_count + empty_count + failed_count) > 0:
                processed = completed_count + empty_count + failed_count
                remaining = max(0, total_websites - processed)
                if processed > 0:
                    est_rem_sec = int((elapsed_sec / processed) * remaining)
                    est_rem_formatted = _format_duration_hms(est_rem_sec)

            # Current website being processed
            curr_site = None
            if is_active_running:
                try:
                    prog = _live_progress_for(matched_run)
                    if prog and prog.get("current_site"):
                        curr_site = prog.get("current_site")
                except Exception:
                    pass
                if not curr_site:
                    running_site = next((s for s in sites_data if s["status"] == "RUNNING"), None)
                    if running_site:
                        curr_site = running_site["domain"]

            # Live progress percentage
            if is_active_running:
                prog_pct = round(((completed_count + empty_count + failed_count + skipped_count) / max(1, total_websites)) * 100)
            else:
                prog_pct = 100 if run_status in ("COMPLETED", "PARTIAL SUCCESS", "FAILED") else 0

            # Exact newly inserted vs updated articles for this run.
            # Primary: canonical URL first-insertion reconciliation verified against PostgreSQL
            # persistence (excludes ALREADY_IN_DB cache hits, updates/refreshes, duplicate URLs,
            # previously known URLs, unextracted URLs, and failed DB insertions).
            # NEVER fall back to urls_matched when ins == 0.
            run_sid_int = int(matched_run.search_id) if getattr(matched_run, "search_id", None) is not None else None
            crawl_uuid = None
            if run_sid_int is not None:
                crawl_uuid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"search_query_{run_sid_int}"))

            run_dups_reconciled = 0
            if run_sid_int is not None and run_sid_int in reconciled_run_totals:
                run_inserted, run_updated, run_dups_reconciled = reconciled_run_totals[run_sid_int]
            elif crawl_uuid and crawl_uuid in run_pg_counts:
                _pg = run_pg_counts[crawl_uuid]
                run_inserted, run_updated = _pg[0], _pg[1]
            elif str(matched_run.run_id) in run_pg_counts:
                _pg = run_pg_counts[str(matched_run.run_id)]
                run_inserted, run_updated = _pg[0], _pg[1]
            else:
                run_inserted, run_updated = (0, 0)

            site_dups_sum = sum(s.get("duplicates") or 0 for s in sites_data)
            run_duplicates_total = max(int(matched_run.duplicates_skipped or 0), run_dups_reconciled, site_dups_sum)
            run_batches = _compute_batch_cards(sites_data, is_active_run=is_active_running)

            return {
                "run_number": run_num,
                "hour": hour_num,
                "scheduled_time": sched_time_str,
                "scheduled_dt_utc": _aware(sched_dt_utc).isoformat() if sched_dt_utc else None,
                "is_scheduled_slot": is_scheduled,
                "run_id": matched_run.run_id,
                "status": run_status,
                "status_reason": None,
                "actual_start_time": actual_start.isoformat() if actual_start else None,
                "actual_start_formatted": format_ist_datetime(actual_start, db_format=True) if actual_start else "—",
                "actual_finish_time": actual_finish.isoformat() if actual_finish else None,
                "actual_finish_formatted": format_ist_datetime(actual_finish, db_format=True) if actual_finish else "—",
                "elapsed_time": _format_duration_hms(elapsed_sec) if elapsed_sec is not None else None,
                "elapsed_time_seconds": elapsed_sec,
                "total_execution_time": _format_duration_hms(total_exec_sec) if total_exec_sec is not None else None,
                "total_execution_time_seconds": total_exec_sec,
                "estimated_remaining_time": est_rem_formatted,
                "estimated_remaining_seconds": est_rem_sec,
                "total_websites": total_websites,
                "completed": completed_count,
                "completed_with_matches": completed_count,
                "empty": empty_count,
                "running": running_count,
                "pending": pending_count,
                "failed": failed_count,
                "actionable_failed": actionable_failed_count,
                "isolated_blocked_failed": isolated_blocked_count,
                "skipped": skipped_count,
                "processed": completed_count + empty_count + failed_count + skipped_count,
                "carried_forward": carried_forward_count,
                "sites_carried_forward": carried_forward_count,
                "total_matches": total_matches,
                "matched_articles": total_matches,
                "urls_matched": total_matches,
                "articles_matched": total_matches,
                "urls_discovered": (matched_run.urls_discovered or 0) if matched_run else 0,
                "persisted_articles": total_matches,
                # 5 ordered metrics for Current Run Card (canonical totals aligned with Batch 1-6 sums)
                "new_articles_inserted": max(run_inserted, sum(s.get("new_articles") or 0 for s in sites_data)) if not run_inserted else run_inserted,
                "existing_articles_updated": max(run_updated, sum(s.get("updated_articles") or 0 for s in sites_data)),
                "duplicate_urls_encountered": run_duplicates_total,
                "failed_websites": failed_count,
                "skipped_websites": skipped_count,
                "empty_websites": empty_count,
                "current_website": curr_site,
                "progress_percent": prog_pct,
                "recovery_runs_count": len(recovery_runs),
                "batches": run_batches,
                "sites": sites_data,
            }
        else:
            # Check websites carried forward into this future or pending slot, and inspect
            # preceding run overlap to distinguish SCHEDULED, DEFERRED, and MISSED accurately.
            prev_run = max(
                (r for r in all_candidate_runs
                 if r.started_at and _aware(r.started_at) < _aware(sched_dt_utc)
                 and _is_genuine_run(r)),
                key=lambda r: _aware(r.started_at),
                default=None
            )

            slot_iso = _aware(sched_dt_utc).replace(microsecond=0).isoformat()
            claim_entry = slot_claims_by_iso.get(slot_iso)
            claim_status = claim_entry[0] if claim_entry else None
            claim_owner_tag = claim_entry[1] if claim_entry else None
            slot_status_reason = None

            if is_scheduled:
                aware_now = _aware(now_utc)
                aware_slot = _aware(sched_dt_utc)
                # Is this exact slot still the scheduler's pending next_run?
                is_still_pending_next_run = (
                    auto_sched_next_utc is not None
                    and abs((auto_sched_next_utc - aware_slot).total_seconds()) < 60
                )
                has_scheduler_advanced_past = (
                    auto_sched_next_utc is not None
                    and auto_sched_next_utc > aware_slot + timedelta(seconds=60)
                )

                prev_overlapped_slot = False
                prev_finish_dt = None
                if prev_run is not None:
                    if prev_run.status == "RUNNING":
                        prev_overlapped_slot = True
                    elif prev_run.finished_at and _aware(prev_run.finished_at) > aware_slot:
                        prev_overlapped_slot = True
                        prev_finish_dt = _aware(prev_run.finished_at)

                if not (auto_sched and auto_sched.active):
                    slot_status = "PAUSED"
                    slot_status_reason = "Schedule paused: crawling is disabled until explicitly authorized."
                elif aware_now < aware_slot:
                    slot_status = "SCHEDULED"
                    slot_status_reason = f"Scheduled for {sched_time_str}."
                elif claim_status in ("MISSED", "SKIPPED", "FAILED") or has_scheduler_advanced_past:
                    slot_status = "MISSED"
                    if prev_overlapped_slot or (claim_owner_tag and ":overlap" in claim_owner_tag):
                        fin_str = format_ist_datetime(prev_finish_dt) if prev_finish_dt else "in progress"
                        slot_status_reason = (
                            f"Missed due to active overlap with preceding crawl (finished: {fin_str}); "
                            f"scheduler advanced to the next canonical slot."
                        )
                    else:
                        slot_status_reason = "Scheduled slot was missed or overdue without execution."
                elif is_still_pending_next_run and (has_active_crawl or claim_status == "DEFERRED"):
                    slot_status = "DEFERRED"
                    slot_status_reason = (
                        "Run deferred: preceding crawl is still active. Eligible to dispatch automatically "
                        "if overlap clears at least 45 minutes before the next scheduled slot."
                    )
                elif has_active_crawl and auto_sched_next_utc is None and aware_now < aware_slot + timedelta(hours=interval_hours):
                    slot_status = "DEFERRED"
                    slot_status_reason = "Run deferred due to active crawl in progress."
                elif is_still_pending_next_run and aware_now < aware_slot + timedelta(minutes=45):
                    slot_status = "SCHEDULED"
                    slot_status_reason = f"Due for immediate dispatch ({sched_time_str})."
                elif aware_now >= aware_slot + timedelta(minutes=45):
                    slot_status = "MISSED"
                    slot_status_reason = "Scheduled slot was missed or overdue without execution."
                else:
                    slot_status = "SCHEDULED"
                    slot_status_reason = f"Scheduled for {sched_time_str}."
            else:
                slot_status = "UNSCHEDULED"

            carried_forward_domains = set()
            if prev_run:
                if prev_run.run_id not in prev_run_sites_cache:
                    p_rows = db.scalars(
                        select(PipelineRunSite).where(PipelineRunSite.run_id == prev_run.run_id)
                    ).all()
                    prev_run_sites_cache[prev_run.run_id] = {
                        s.domain for s in p_rows
                        if s.status in ("FAILED", "SKIPPED") or s.status not in ("SUCCESS", "EMPTY", "STALE")
                    }
                carried_forward_domains = prev_run_sites_cache[prev_run.run_id]

            sites_data = []
            from backend.failure_classifier import extract_applied_optimizations, resolve_site_tier
            for src_idx, src in enumerate(enabled_sources):
                dom = bare_domain(src["url"])
                site_label = src.get("label") or dom
                src_tier = resolve_site_tier(src)
                applied_opts = extract_applied_optimizations(src)
                hist_row = latest_history_by_domain.get(dom)
                hist_status = None
                latest_run_id = None
                latest_run_time = None
                latest_successful_run = None
                if hist_row:
                    h_st, _, _ = map_website_status(
                        hist_row.status,
                        matched_count=hist_row.urls_matched or 0,
                        crawled_count=hist_row.urls_crawled or 0,
                        discovered_count=hist_row.urls_discovered or 0,
                        error_msg=hist_row.error_message,
                        is_active=False,
                        slot_executed=True,
                    )
                    hist_status = h_st
                    latest_run_id = hist_row.run_id
                    if hist_row.finished_at or hist_row.started_at:
                        latest_run_time = format_ist_datetime(hist_row.finished_at or hist_row.started_at)
                    if (hist_row.urls_matched or 0) > 0 and (hist_row.finished_at or hist_row.started_at):
                        latest_successful_run = format_ist_datetime(hist_row.finished_at or hist_row.started_at)

                if slot_status == "PAUSED":
                    norm_status = "PAUSED"
                    diag_reason = slot_status_reason or "Schedule paused: crawling is disabled until explicitly authorized."
                elif slot_status == "DEFERRED":
                    norm_status = "PENDING"
                    diag_reason = slot_status_reason or "Run deferred: preceding crawl is currently active."
                elif slot_status == "MISSED":
                    norm_status = "NOT YET EXECUTED"
                    diag_reason = slot_status_reason or "Scheduled slot was missed or overdue without execution."
                else:
                    norm_status = "NOT YET EXECUTED"
                    diag_reason = slot_status_reason or f"Scheduled for {sched_time_str}"

                s_tlim = src.get("proposed_timeout_s") or src_tier["timeout_s"]
                sites_data.append({
                    "index": src_idx + 1,
                    "domain": dom,
                    "source_id": src.get("id"),
                    "website": dom,
                    "website_name": site_label,
                    "name": site_label,
                    "source": site_label,
                    "url": src["url"],
                    "batch_number": src_tier["batch_num"],
                    "batch_name": src_tier["batch_name"],
                    "category": src.get("category") or src_tier["category"],
                    "site_timeout_sec": s_tlim,
                    "status": norm_status,
                    "display_status": norm_status,
                    "failure_class": None,
                    "reason_summary": diag_reason,
                    "applied_optimizations": applied_opts,
                    "started_at": None,
                    "finished_at": None,
                    "duration_seconds": None,
                    "duration_sec": None,
                    "duration": "—",
                    "duration_formatted": None,
                    "last_updated": None,
                    "last_updated_formatted": "—",
                    "articles_discovered": 0,
                    "articles_crawled": 0,
                    "articles_matched": 0,
                    "new_articles": 0,
                    "updated_articles": 0,
                    "duplicates": 0,
                    "is_carried_forward": (dom in carried_forward_domains) if is_scheduled else False,
                    "error_message": diag_reason,
                    "suggested_action": get_suggested_action(norm_status, diag_reason),
                    "adapter_used": (hist_row.adapter_used if hist_row else None) or src.get("adapter") or "Generic Pipeline",
                    "transport_notes": (hist_row.transport_notes if hist_row else None) or "Direct Connection",
                    "historical_status": hist_status or "NOT YET EXECUTED",
                    "latest_run_id": latest_run_id,
                    "latest_run_time": latest_run_time,
                    "latest_successful_run": latest_successful_run,
                })

            cf_count = sum(1 for s in sites_data if s.get("is_carried_forward"))
            slot_batches = _compute_batch_cards(sites_data, is_active_run=False)

            return {
                "run_number": run_num,
                "hour": hour_num,
                "scheduled_time": sched_time_str,
                "scheduled_dt_utc": _aware(sched_dt_utc).isoformat() if sched_dt_utc else None,
                "is_scheduled_slot": is_scheduled,
                "run_id": None,
                "status": slot_status,
                "status_reason": slot_status_reason,
                "actual_start_time": None,
                "actual_start_formatted": "—",
                "actual_finish_time": None,
                "actual_finish_formatted": "—",
                "elapsed_time": None,
                "elapsed_time_seconds": None,
                "total_execution_time": None,
                "total_execution_time_seconds": None,
                "estimated_remaining_time": None,
                "estimated_remaining_seconds": None,
                "total_websites": total_websites,
                "completed": 0,
                "running": 0,
                "pending": total_websites if is_scheduled else 0,
                "failed": 0,
                "actionable_failed": 0,
                "isolated_blocked_failed": 0,
                "skipped": 0,
                "carried_forward": cf_count,
                "sites_carried_forward": cf_count,
                "total_matches": 0,
                "matched_articles": 0,
                "urls_matched": 0,
                "articles_matched": 0,
                "urls_discovered": 0,
                "persisted_articles": 0,
                # 5 ordered metrics
                "new_articles_inserted": 0,
                "existing_articles_updated": 0,
                "duplicate_urls_encountered": 0,
                "failed_websites": 0,
                "skipped_websites": 0,
                "current_website": None,
                "progress_percent": 0,
                "recovery_runs_count": 0,
                "batches": slot_batches,
                "sites": sites_data,
            }

    # Dynamically compute interval slots for t_date in Asia/Kolkata from persisted anchor/next_run
    anchor_dt_utc = None
    for raw_ts in (
        auto_cfg.get("last_scheduled_start_utc"),
        auto_cfg.get("anchor_time_utc"),
    ):
        if raw_ts:
            try:
                anchor_dt_utc = _to_utc_aware(datetime.fromisoformat(raw_ts))
                break
            except Exception:
                pass
    if anchor_dt_utc is None:
        anchor_dt_utc = next_run_utc or (_aware(auto_sched.last_run) if (auto_sched and auto_sched.last_run) else None)
    if anchor_dt_utc is None and runs_in_day:
        anchor_dt_utc = _aware(runs_in_day[0].started_at)

    dynamic_slots = generate_interval_slots_for_date(t_date, anchor_dt_utc, interval_hours)
    interval_runs = []
    used_run_ids = set()
    for idx, slot_meta in enumerate(dynamic_slots):
        sched_dt_utc = slot_meta["scheduled_utc"]
        w_slot_start = sched_dt_utc - timedelta(minutes=15)
        w_slot_end = (
            dynamic_slots[idx + 1]["scheduled_utc"] - timedelta(minutes=15)
            if idx + 1 < len(dynamic_slots)
            else sched_dt_utc + timedelta(hours=interval_hours) - timedelta(minutes=15)
        )
        sched_label = slot_meta["label"]
        h = slot_meta["hour"]
        is_slot_sched = True

        slot_candidates = [
            r for r in runs_in_day
            if r.run_id not in used_run_ids
            and w_slot_start <= _aware(r.started_at) < w_slot_end
        ]
        matched = None
        if slot_candidates:
            ts_candidates = [
                r for r in slot_candidates
                if r.schedule_id == auto_sched_id or r.trigger == "schedule" or (r.sites_total or 0) >= 50
            ]
            running_cand = next((r for r in ts_candidates if r.status == "RUNNING"), None)
            if running_cand:
                matched = running_cand
            elif ts_candidates:
                matched = ts_candidates[-1]
            else:
                matched = slot_candidates[-1]
            used_run_ids.add(matched.run_id)

        run_item = _build_run_details(matched, sched_label, idx + 1, h, sched_dt_utc, is_slot_sched)
        run_item["interval_hours"] = interval_hours
        interval_runs.append(run_item)

    # Preserve genuine runs outside the current anchor grid (e.g. Run Now or pre-migration runs)
    for extra_r in runs_in_day:
        if extra_r.run_id in used_run_ids:
            continue
        used_run_ids.add(extra_r.run_id)
        ex_utc = _aware(extra_r.started_at)
        ex_ist = ex_utc.astimezone(IST_TZ)
        ex_label = f"{format_ist_datetime(ex_utc, include_seconds=False)} ({'Manual' if extra_r.trigger != 'schedule' else 'Prior Cycle'})"
        extra_item = _build_run_details(extra_r, ex_label, len(interval_runs) + 1, ex_ist.hour, ex_utc, False)
        extra_item["interval_hours"] = interval_hours
        interval_runs.append(extra_item)

    # Also surface any cross-midnight active crawl from the prior IST day
    for prior_r in all_candidate_runs:
        if prior_r.run_id not in used_run_ids and prior_r.status == "RUNNING" and _is_genuine_run(prior_r):
            used_run_ids.add(prior_r.run_id)
            pr_utc = _aware(prior_r.started_at)
            pr_ist = pr_utc.astimezone(IST_TZ)
            pr_label = f"{format_ist_datetime(pr_utc, include_seconds=False)} (Active)"
            pr_item = _build_run_details(prior_r, pr_label, len(interval_runs) + 1, pr_ist.hour, pr_utc, False)
            pr_item["interval_hours"] = interval_hours
            interval_runs.append(pr_item)

    interval_runs.sort(
        key=lambda item: item.get("scheduled_dt_utc") or item.get("actual_start_time") or ""
    )
    for idx, item in enumerate(interval_runs, start=1):
        item["run_number"] = idx

    # Build hourly breakdown only when hourly cadence is explicitly selected
    hourly_runs = []
    if is_hourly:
        for h in range(24):
            sched_dt_utc = datetime(t_date.year, t_date.month, t_date.day, h, 0, 0, tzinfo=timezone.utc) - IST_OFFSET
            w_slot_start = sched_dt_utc - timedelta(minutes=10)
            w_slot_end = sched_dt_utc + timedelta(hours=1)
            sched_label = datetime(t_date.year, t_date.month, t_date.day, h, 0, 0).strftime("%I:00 %p IST")
            is_slot_sched = True

            slot_candidates = [
                r for r in runs_in_day
                if w_slot_start <= _aware(r.started_at) < w_slot_end
            ]
            matched = None
            if slot_candidates:
                ts_candidates = [
                    r for r in slot_candidates
                    if r.schedule_id == auto_sched_id or r.trigger == "schedule" or (r.sites_total or 0) >= 50
                ]
                if ts_candidates:
                    matched = ts_candidates[0]
                else:
                    matched = slot_candidates[0]

            run_item = _build_run_details(matched, sched_label, h + 1, h, sched_dt_utc, is_slot_sched)
            hourly_runs.append(run_item)
        result_runs = hourly_runs
    else:
        result_runs = interval_runs

    active_run = next((r for r in result_runs if r["status"] == "RUNNING"), None)
    is_crawl_active = (active_run is not None)
    latest_completed_run = None
    executed_runs = [r for r in result_runs if r.get("run_id") and r.get("actual_start_time")]
    if executed_runs:
        executed_runs.sort(key=lambda r: r["actual_start_time"], reverse=True)
        latest_completed_run = executed_runs[0]

    if not active_run:
        active_run = latest_completed_run or next((r for r in result_runs if r["is_scheduled_slot"]), result_runs[0] if result_runs else None)

    cur_end_display = (
        active_run.get("actual_finish_formatted")
        if active_run and active_run.get("actual_finish_formatted") not in (None, "—")
        else ("In Progress" if is_crawl_active else "—")
    )
    current_run_summary = {
        "current_run_start_time": active_run.get("actual_start_time") if active_run else None,
        "current_run_start_formatted": active_run.get("actual_start_formatted") if active_run else "—",
        "current_run_end_time": active_run.get("actual_finish_time") if active_run else None,
        "current_run_end_formatted": cur_end_display,
        "next_scheduled_run": schedule_info["next_run"],
        "next_scheduled_run_ist": schedule_info["next_run_ist"],
        "remaining_seconds": schedule_info["remaining_seconds"],
        "remaining_formatted": schedule_info["remaining_formatted"],
        "run_status": active_run.get("status") if active_run else ("SCHEDULED" if is_sched_active else "PAUSED"),
        "interval_hours": interval_hours,
        "timezone": tz_name,
    }

    # Today's Collection Summary Metrics
    new_articles_today = 0
    new_articles_prior_window = 0
    updated_articles_today = 0
    duplicates_today = sum(r.duplicates_skipped or 0 for r in runs_in_day)
    unknown_date_count = 0
    articles_ingested_today = 0

    pg_today_success = False
    if check_postgres_available():
        try:
            from backend.postgres_integration import SessionPostgres
            from sqlalchemy import text
            pg = SessionPostgres()
            try:
                sql_summary = text("""
                    SELECT 
                        COUNT(DISTINCT sourceurl) AS total_ingested_or_scraped,
                        COUNT(DISTINCT CASE 
                            WHEN created_at >= :q_start AND created_at < :q_end 
                             AND published_date >= :q_start AND published_date < :q_end 
                            THEN sourceurl END) AS new_published_today,
                        COUNT(DISTINCT CASE 
                            WHEN created_at >= :q_start AND created_at < :q_end 
                             AND published_date IS NOT NULL 
                             AND (published_date < :q_start OR published_date >= :q_end) 
                            THEN sourceurl END) AS new_published_prior,
                        COUNT(DISTINCT CASE 
                            WHEN created_at >= :q_start AND created_at < :q_end 
                             AND published_date IS NULL 
                            THEN sourceurl END) AS unknown_date_count,
                        COUNT(DISTINCT CASE 
                            WHEN updated_at >= :q_start 
                             AND (created_at < :q_start OR created_at IS NULL)
                            THEN sourceurl END) AS existing_updated_today
                    FROM raw.scraped_articles_trusted
                    WHERE (created_at >= :q_start AND created_at < :q_end)
                       OR (scraped_at >= :q_start AND scraped_at < :q_end)
                       OR (updated_at >= :q_start AND updated_at < :q_end);
                """)
                res = pg.execute(sql_summary, {"q_start": q_start, "q_end": q_end}).fetchone()
                if res:
                    articles_ingested_today = res[0] or 0
                    new_articles_today = res[1] or 0
                    new_articles_prior_window = res[2] or 0
                    unknown_date_count = res[3] or 0
                    updated_articles_today = res[4] or 0
                    pg_today_success = True
            finally:
                pg.close()
        except Exception as e:
            logger.warning("[daily-monitor] Error querying PostgreSQL today metrics: %s", e)

    # Graceful fallback to SQLite crawled_urls if PostgreSQL is unreachable
    if not pg_today_success:
        try:
            from backend.models import CrawledURL
            new_articles_today = db.scalar(
                select(func.count(distinct(CrawledURL.url)))
                .where(
                    CrawledURL.status == "matched",
                    CrawledURL.is_duplicate.is_(False),
                    CrawledURL.discovered_at >= utc_start,
                    CrawledURL.discovered_at < utc_end,
                    CrawledURL.published_date >= utc_start,
                    CrawledURL.published_date < utc_end,
                )
            ) or 0
            new_articles_prior_window = db.scalar(
                select(func.count(distinct(CrawledURL.url)))
                .where(
                    CrawledURL.status == "matched",
                    CrawledURL.is_duplicate.is_(False),
                    CrawledURL.discovered_at >= utc_start,
                    CrawledURL.discovered_at < utc_end,
                    CrawledURL.published_date.is_not(None),
                    (CrawledURL.published_date < utc_start) | (CrawledURL.published_date >= utc_end),
                )
            ) or 0
            unknown_date_count = db.scalar(
                select(func.count(distinct(CrawledURL.url)))
                .where(
                    CrawledURL.status == "matched",
                    CrawledURL.is_duplicate.is_(False),
                    CrawledURL.discovered_at >= utc_start,
                    CrawledURL.discovered_at < utc_end,
                    CrawledURL.published_date.is_(None),
                )
            ) or 0
            articles_ingested_today = new_articles_today + new_articles_prior_window + unknown_date_count
        except Exception as sq_err:
            logger.warning("[daily-monitor] Error querying SQLite today metrics fallback: %s", sq_err)

    # Strict rule: Today's verified article count includes ONLY articles genuinely inserted today AND published today.
    # Articles published before today, existing articles merely updated/refreshed, duplicate URL records,
    # and unverified/null publication dates are strictly excluded from today's count and categorized separately.
    today_total_articles = new_articles_today
    rejected_outside_window = new_articles_prior_window
    per_run_new_articles_sum = sum((r.get("new_articles_inserted") or 0) for r in result_runs)

    today_summary = {
        "new_articles_today": new_articles_today,
        "new_articles_prior_window": new_articles_prior_window,
        "new_articles_inserted_today": new_articles_today,
        "updated_articles_today": updated_articles_today,
        "total_processed_today": articles_ingested_today,
        "duplicates_today": duplicates_today,
        "rejected_outside_window": rejected_outside_window,
        "unknown_date_count": unknown_date_count,
        "today_total_articles": today_total_articles,
        "per_run_new_articles_sum": per_run_new_articles_sum,
        "per_run_counting_definition": (
            "Each schedule card counts genuinely new, unique canonical article URLs first extracted "
            "and persisted during that specific run (excluding ALREADY_IN_DB cache hits, updates/refreshes, "
            "duplicates, previously known articles, and unpersisted records)."
        ),
        "daily_total_counting_definition": (
            "Independently counts distinct canonical article URLs in raw.scraped_articles_trusted "
            "first persisted today (created_at within 00:00:00–23:59:59 IST) AND published today "
            "(published_date within 00:00:00–23:59:59 IST)."
        ),
        "counting_scope_note": (
            "Per-run New Articles attribute every genuinely new unique insertion to the run that first scraped "
            "and persisted it regardless of article publication date, whereas Total Articles Collected Today "
            "additionally requires published_date within the IST calendar day (and includes outage-buffered "
            "same-day publications whose first PostgreSQL commit occurred today)."
        ),
        "database_source": "PostgreSQL (raw.scraped_articles_trusted)" if pg_today_success else "SQLite Fallback (crawled_urls)",
        "is_fallback": not pg_today_success,
    }

    duplicates_today = max(
        sum(r.duplicates_skipped or 0 for r in runs_in_day),
        sum((r.get("duplicate_urls_encountered") or 0) for r in result_runs),
    )
    today_summary["duplicates_today"] = duplicates_today

    return {
        "date": t_date.isoformat(),
        "total_websites": total_websites,
        "configured_sources": enabled_sources,
        "system_optimizations": _compute_system_optimizations(enabled_sources),
        "latest_history_by_domain": latest_history_by_domain,
        "schedule_info": schedule_info,
        "is_crawl_active": is_crawl_active,
        "current_run": active_run,
        "current_run_summary": current_run_summary,
        "latest_completed_run": latest_completed_run,
        "today_summary": today_summary,
        "three_hourly_runs": interval_runs,
        "interval_runs": interval_runs,
        "hourly_runs": hourly_runs,
        "runs": result_runs,
    }


@router.post("/pipelines/runs/{run_id}/stop")
def stop_pipeline_run_endpoint(run_id: str, db: Session = Depends(get_db)):
    """Stops an active pipeline run and requests job abort on its search_id."""
    run = db.scalars(select(PipelineRun).where(PipelineRun.run_id == run_id)).first()
    if not run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    if run.status != "RUNNING":
        return {"message": f"Run {run_id} is not running (status: {run.status}).", "status": run.status}

    if run.search_id:
        request_job_stop(run.search_id, reason="Stopped by user via dashboard.")
        q = db.scalars(select(SearchQuery).where(SearchQuery.id == run.search_id)).first()
        if q and q.status == "processing":
            q.status = "aborted"
            q.updated_at = datetime.now(timezone.utc)

    run.status = "ABORTED"
    run.finished_at = datetime.now(timezone.utc)
    if run.started_at:
        run.duration_seconds = int((run.finished_at - _aware(run.started_at)).total_seconds())
    run.status_message = "Stopped by user via dashboard."
    db.commit()
    return {"message": f"Run {run_id} stopped successfully.", "status": "ABORTED"}


@router.post("/pipelines/current-run/stop")
def stop_current_pipeline_run_endpoint(db: Session = Depends(get_db)):
    """Stops currently active RUNNING pipeline run."""
    run = db.scalars(
        select(PipelineRun).where(PipelineRun.status == "RUNNING").order_by(PipelineRun.started_at.desc())
    ).first()
    if not run:
        return {"message": "No active pipeline run currently in progress."}
    return stop_pipeline_run_endpoint(run.run_id, db)



@router.get("/pipelines/runs/{run_id}")
def get_pipeline_run(run_id: str, db: Session = Depends(get_db)):
    run = db.scalars(select(PipelineRun).where(PipelineRun.run_id == run_id)).first()
    if not run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    sites = db.scalars(select(PipelineRunSite).where(PipelineRunSite.run_id == run_id)).all()
    all_sources = config_svc.load_sources().get("urls", [])
    enabled_sources = [s for s in all_sources if s.get("enabled", True)]
    meta_by_dom = {bare_domain(s.get("url") or ""): s for s in enabled_sources if s.get("url")}
    result = _run_to_dict(run)
    if sites:
        result["sites"] = [_site_to_dict(s, meta_by_dom.get(bare_domain(s.domain or ""))) for s in sites]
    else:
        from backend.failure_classifier import (
            build_human_reason_summary,
            classify_failure_code,
            extract_applied_optimizations,
            resolve_site_tier,
        )
        enriched_live = []
        for s in (result.get("live_site_outcomes") or []):
            dom = bare_domain(s.get("domain") or "")
            src_m = meta_by_dom.get(dom, {})
            tier = resolve_site_tier(src_m)
            t_lim = src_m.get("proposed_timeout_s") or tier["timeout_s"]
            fc = classify_failure_code(s.get("error_message"), urls_discovered=s.get("urls_discovered") or 0, matched=s.get("urls_matched") or 0) if s.get("error_message") else None
            enriched_live.append({
                **s,
                "batch_number": tier["batch_num"],
                "batch_name": tier["batch_name"],
                "site_timeout_sec": t_lim,
                "failure_class": fc,
                "applied_optimizations": extract_applied_optimizations(src_m),
                "new_articles": s.get("urls_matched") or 0,
                "updated_articles": 0,
                "duplicates": 0,
                "reason_summary": build_human_reason_summary(
                    status=s.get("status"),
                    failure_class=fc,
                    site_meta=src_m,
                    timeout_sec=t_lim,
                    new_articles=s.get("urls_matched") or 0,
                    error_message=s.get("error_message"),
                ),
            })
        result["sites"] = enriched_live
    result["batches"] = _compute_batch_cards(result["sites"], is_active_run=(run.status == "RUNNING"))
    _batch_failed_total = sum(int(b.get("failed_blocked") or 0) for b in result["batches"])
    _batch_isolated_catf = sum(int(b.get("failed_blocked") or 0) for b in result["batches"] if int(b.get("batch_number") or 0) == 5)
    if result["sites"]:
        result["sites_failed"] = _batch_failed_total
    result["actionable_failed"] = max(0, _batch_failed_total - _batch_isolated_catf)
    result["isolated_blocked_failed"] = _batch_isolated_catf
    result["system_optimizations"] = _compute_system_optimizations(enabled_sources)
    result["domains"] = [
        s.get("domain") if isinstance(s, dict) else s.domain
        for s in result["sites"]
        if (isinstance(s, dict) and s.get("domain")) or getattr(s, "domain", None)
    ]
    return result


@router.post("/pipelines/runs/{run_id}/retry-failed")
def retry_failed_pipeline_run(run_id: str, db: Session = Depends(get_db)):
    """Retries the failed websites from a specified pipeline run.
    Ensures safe, isolated recovery:
    1. Preserves historical completed websites and articles.
    2. Identifies websites that failed in the parent run and have not yet succeeded in any recovery run.
    3. Creates a new SearchQuery stamped with status_message='retry_parent:<run_id>' so the queue
       manager links the new PipelineRun as a child recovery run (trigger='retry', batch_id='<run_id>').
    4. Concurrency is strictly bounded by the configured 3 website workers.
    """
    parent_run = db.scalars(select(PipelineRun).where(PipelineRun.run_id == run_id)).first()
    if not parent_run:
        raise HTTPException(status_code=404, detail="Pipeline run not found")

    # Check if an active recovery run is already running for this parent run
    active_recovery = db.scalars(
        select(PipelineRun).where(
            PipelineRun.batch_id == run_id,
            PipelineRun.status == "RUNNING"
        )
    ).first()
    if active_recovery:
        raise HTTPException(
            status_code=409,
            detail=f"Recovery run {active_recovery.run_id} is already actively running for this run."
        )

    # Check if parent run itself is still running
    if parent_run.status == "RUNNING":
        raise HTTPException(status_code=409, detail="Parent run is still running; wait for completion before retrying.")

    all_sources = config_svc.load_sources().get("urls", [])
    enabled_sources = {bare_domain(s["url"]): s for s in all_sources if s.get("enabled", True)}

    # Collect successful domains from parent run and any completed recovery runs
    parent_sites = db.scalars(select(PipelineRunSite).where(PipelineRunSite.run_id == run_id)).all()
    succeeded_domains = set()
    for s in parent_sites:
        if s.status in ("SUCCESS", "EMPTY", "STALE"):
            succeeded_domains.add(s.domain)

    # Check existing recovery runs
    past_recoveries = db.scalars(select(PipelineRun).where(PipelineRun.batch_id == run_id)).all()
    for rec in past_recoveries:
        rec_sites = db.scalars(select(PipelineRunSite).where(PipelineRunSite.run_id == rec.run_id)).all()
        for rs in rec_sites:
            if rs.status in ("SUCCESS", "EMPTY", "STALE"):
                succeeded_domains.add(rs.domain)

    # Determine which enabled domains need to be retried
    failed_sources = [s for dom, s in enabled_sources.items() if dom not in succeeded_domains]
    if not failed_sources:
        return {
            "message": "All enabled websites have already completed successfully. No retries needed.",
            "sites_retried": 0,
            "parent_run_id": run_id,
        }

    failed_urls = [s["url"] for s in failed_sources]

    # Create SearchQuery for recovery
    recovery_query = SearchQuery(
        keyword="",
        match_type="phrase",
        case_sensitive=False,
        exact_match=False,
        engine="fast",
        source_type="direct",
        direct_urls="\n".join(failed_urls),
        ignore_robots=False,
        status="pending",
        schedule_id=parent_run.schedule_id or 155,
        status_message=f"retry_parent:{parent_run.run_id}",
    )
    db.add(recovery_query)
    db.commit()
    db.refresh(recovery_query)

    return {
        "message": f"Successfully scheduled recovery crawl for {len(failed_sources)} failed website(s).",
        "search_id": recovery_query.id,
        "parent_run_id": run_id,
        "sites_retried": len(failed_sources),
        "target_domains": [bare_domain(u) for u in failed_urls],
    }


@router.get("/pipelines/summary")
def pipeline_summary(db: Session = Depends(get_db)):
    """Latest run per pipeline_name. Uses a max(started_at) correlated
    subquery rather than Postgres's DISTINCT ON so this works identically
    on SQLite and Postgres (app.md 7.1) -- the app DB may be either."""
    latest_per_name = (
        select(PipelineRun.pipeline_name, func.max(PipelineRun.started_at).label("max_started"))
        .group_by(PipelineRun.pipeline_name)
        .subquery()
    )
    rows = db.scalars(
        select(PipelineRun).join(
            latest_per_name,
            (PipelineRun.pipeline_name == latest_per_name.c.pipeline_name)
            & (PipelineRun.started_at == latest_per_name.c.max_started),
        )
    ).all()
    return [_run_to_dict(r) for r in rows]


def get_latest_applicable_scheduled_run(db: Session, target_date: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Determines the latest applicable automatic scheduled run for all 135 enabled websites
    (Schedule ID 155, supporting both hourly scraping and twice-daily schedule).

    Health Criteria & Execution Rules:
    - Active Run Priority: If a scheduled run is currently RUNNING, its live execution state is evaluated.
    - Completed Fallback: If no run is actively running, the latest finished scheduled run is used.
    - Per-website Health: Evaluates each of the 135 configured enabled websites against its latest execution result:
        * HEALTHY (COMPLETED / SUCCESS): Crawl completed without fatal error.
        * FAILED: Crawl encountered fatal error, timeout (300s), HTTP 403, or crash.
        * RUNNING: Currently being crawled in the active run.
        * PENDING: Queued in the active run but not started yet.
        * SKIPPED / UNCRAWLED: Not reached before run completed.
    - Invariant: Completed, Failed, Running, Pending, and Skipped sum exactly to configured websites.
    """
    IST_OFFSET = timedelta(hours=5, minutes=30)
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc + IST_OFFSET

    if target_date:
        try:
            t_date = datetime.strptime(target_date, "%Y-%m-%d").date()
        except Exception:
            t_date = now_ist.date()
    else:
        t_date = now_ist.date()

    # Day window in UTC
    ist_start = datetime(t_date.year, t_date.month, t_date.day, 0, 0, 0, tzinfo=timezone.utc)
    ist_end = ist_start + timedelta(days=1)
    utc_start = ist_start - IST_OFFSET
    utc_end = ist_end - IST_OFFSET

    all_sources = config_svc.load_sources().get("urls", [])
    enabled_sources = [s for s in all_sources if s.get("enabled", True)]
    configured = len(enabled_sources)

    # 1. Look for currently RUNNING scheduled run
    target_run = db.scalars(
        select(PipelineRun)
        .where(
            PipelineRun.status == "RUNNING",
            or_(
                PipelineRun.schedule_id == 155,
                PipelineRun.trigger == "schedule",
                PipelineRun.pipeline_name.like("%trusted_sources%")
            ),
            PipelineRun.batch_id.is_(None)
        )
        .order_by(desc(PipelineRun.started_at))
    ).first()

    # 2. If no active run, look for latest finished run today
    if not target_run:
        target_run = db.scalars(
            select(PipelineRun)
            .where(
                PipelineRun.status.in_(["COMPLETED", "SUCCESS", "PARTIAL_SUCCESS", "PARTIAL SUCCESS", "FAILED", "ABORTED"]),
                or_(
                    PipelineRun.schedule_id == 155,
                    PipelineRun.trigger == "schedule",
                    PipelineRun.pipeline_name.like("%trusted_sources%")
                ),
                PipelineRun.started_at >= utc_start,
                PipelineRun.started_at < utc_end,
                PipelineRun.batch_id.is_(None)
            )
            .order_by(desc(PipelineRun.started_at))
        ).first()

    # 3. Fallback to latest historical scheduled run across all time
    if not target_run:
        target_run = db.scalars(
            select(PipelineRun)
            .where(
                PipelineRun.status.in_(["COMPLETED", "SUCCESS", "PARTIAL_SUCCESS", "PARTIAL SUCCESS", "FAILED", "ABORTED"]),
                or_(
                    PipelineRun.schedule_id == 155,
                    PipelineRun.trigger == "schedule",
                    PipelineRun.pipeline_name.like("%trusted_sources%")
                ),
                PipelineRun.batch_id.is_(None)
            )
            .order_by(desc(PipelineRun.started_at))
        ).first()

    if not target_run:
        return None

    # Load site rows and any recovery runs
    site_rows = db.scalars(
        select(PipelineRunSite).where(PipelineRunSite.run_id == target_run.run_id)
    ).all()
    recovery_runs = db.scalars(
        select(PipelineRun).where(PipelineRun.batch_id == target_run.run_id)
    ).all()
    site_by_domain = {s.domain: s for s in site_rows}
    for rec in recovery_runs:
        rec_site_rows = db.scalars(
            select(PipelineRunSite).where(PipelineRunSite.run_id == rec.run_id)
        ).all()
        for rs in rec_site_rows:
            site_by_domain[rs.domain] = rs

    is_active_running = (target_run.status == "RUNNING") or any(r.status == "RUNNING" for r in recovery_runs)

    sites_data = []
    completed_count = 0
    empty_count = 0
    running_count = 0
    failed_count = 0
    pending_count = 0
    skipped_count = 0

    for src in enabled_sources:
        dom = bare_domain(src["url"])
        s_row = site_by_domain.get(dom)
        site_label = src.get("label") or dom
        src_id = (s_row.source_id if s_row and s_row.source_id else None) or src.get("id")

        if s_row:
            st = s_row.status
            matched_cnt = s_row.urls_matched or 0
            if (st in ("SUCCESS", "COMPLETED")) and matched_cnt > 0:
                norm_status = "COMPLETED"
                completed_count += 1
            elif st in ("EMPTY", "STALE") or ((st in ("SUCCESS", "COMPLETED")) and matched_cnt == 0):
                norm_status = "EMPTY"
                empty_count += 1
            elif st == "RUNNING":
                norm_status = "RUNNING"
                running_count += 1
            elif st in ("FAILED", "ABORTED"):
                norm_status = "FAILED"
                failed_count += 1
            elif st == "SKIPPED":
                norm_status = "SKIPPED"
                skipped_count += 1
            else:
                norm_status = "COMPLETED" if matched_cnt > 0 else "EMPTY"
                if norm_status == "COMPLETED":
                    completed_count += 1
                else:
                    empty_count += 1

            if norm_status == "RUNNING" and s_row.started_at:
                site_start_dt = _aware(s_row.started_at)
                site_dur = int((now_utc - site_start_dt).total_seconds()) if site_start_dt else 0
            else:
                site_dur = s_row.duration_seconds

            sites_data.append({
                "domain": dom,
                "source_id": src_id,
                "website": dom,
                "website_name": site_label,
                "name": site_label,
                "source": site_label,
                "url": src["url"],
                "status": norm_status,
                "display_status": "COMPLETED — 0 matches" if (norm_status == "COMPLETED" and (s_row.urls_matched or 0) == 0) else norm_status,
                "started_at": _aware(s_row.started_at).isoformat() if s_row.started_at else None,
                "finished_at": _aware(s_row.finished_at).isoformat() if s_row.finished_at else None,
                "duration_seconds": site_dur,
                "duration_formatted": _format_duration_hms(site_dur),
                "articles_discovered": s_row.urls_discovered or 0,
                "articles_crawled": s_row.urls_crawled or 0,
                "articles_matched": s_row.urls_matched or 0,
                "error_message": s_row.error_message,
            })
        else:
            if is_active_running:
                norm_status = "PENDING"
                pending_count += 1
            else:
                norm_status = "SKIPPED"
                skipped_count += 1

            sites_data.append({
                "domain": dom,
                "source_id": src_id,
                "website": dom,
                "website_name": site_label,
                "name": site_label,
                "source": site_label,
                "url": src["url"],
                "status": norm_status,
                "display_status": norm_status,
                "started_at": None,
                "finished_at": None,
                "duration_seconds": None,
                "duration_formatted": None,
                "articles_discovered": 0,
                "articles_crawled": 0,
                "articles_matched": 0,
                "error_message": None if is_active_running else "Not reached before run completed.",
            })

    run_started_ist = _aware(target_run.started_at) + IST_OFFSET if target_run.started_at else None
    sched_label = run_started_ist.strftime("%I:00 %p IST") if run_started_ist else "Hourly Run"

    return {
        "run_id": target_run.run_id,
        "run_number": getattr(target_run, "run_number", None),
        "scheduled_time": sched_label,
        "status": "RUNNING" if is_active_running else target_run.status,
        "actual_start_time": _aware(target_run.started_at).isoformat() if target_run.started_at else None,
        "actual_finish_time": _aware(target_run.finished_at).isoformat() if target_run.finished_at else None,
        "total_websites": configured,
        "completed": completed_count,
        "completed_with_matches": completed_count,
        "empty": empty_count,
        "running": running_count,
        "failed": failed_count,
        "pending": pending_count,
        "skipped": skipped_count,
        "sites": sites_data,
    }


def _compute_pipeline_health(db: Session, target_date: Optional[str] = None) -> Dict[str, Any]:
    sources = config_svc.load_sources().get("urls", [])
    enabled_sources = [s for s in sources if s.get("enabled", True)]
    configured = len(enabled_sources)

    latest_run = get_latest_applicable_scheduled_run(db, target_date=target_date)
    if latest_run:
        completed = latest_run.get("completed_with_matches") if latest_run.get("completed_with_matches") is not None else latest_run.get("completed", 0)
        empty = latest_run.get("empty", 0)
        healthy = completed + empty
        failed = latest_run.get("failed", 0)
        running = latest_run.get("running", 0)
        skipped = latest_run.get("skipped", 0)
        pending = latest_run.get("pending", 0)
        uncrawled = skipped + pending

        return {
            "healthy": healthy,
            "completed_with_matches": completed,
            "empty": empty,
            "partial": 0,
            "failed": failed,
            "running": running,
            "uncrawled": uncrawled,
            "configured": configured,
            "latest_run_id": latest_run.get("run_id"),
            "latest_run_status": latest_run.get("status"),
            "latest_scheduled_time": latest_run.get("scheduled_time"),
            "latest_run_started_at": latest_run.get("actual_start_time"),
            "latest_run_finished_at": latest_run.get("actual_finish_time"),
        }

    return {
        "healthy": 0,
        "partial": 0,
        "failed": 0,
        "running": 0,
        "uncrawled": configured,
        "configured": configured,
        "latest_run_id": None,
        "latest_run_status": "PENDING",
        "latest_scheduled_time": None,
        "latest_run_started_at": None,
        "latest_run_finished_at": None,
    }


@router.get("/pipelines/health")
def pipeline_health(target_date: Optional[str] = None, db: Session = Depends(get_db)):
    """Pipeline health counts keyed by UNIQUE CONFIGURED WEBSITES for the
    LATEST APPLICABLE SCHEDULED RUN (Schedule ID 155, 06:00 AM / 06:00 PM IST).
    Never sums Run 1 and Run 2 counts together.
    """
    return _compute_pipeline_health(db, target_date=target_date)


@router.get("/pipelines/health/sites")
def pipeline_health_sites(target_date: Optional[str] = None, db: Session = Depends(get_db)):
    """Per-website health breakdown for the drill-down modal,
    scoped to the latest applicable scheduled run.
    """
    latest_run = get_latest_applicable_scheduled_run(db, target_date=target_date)
    sites_list = []
    if latest_run and latest_run.get("sites"):
        for s in latest_run["sites"]:
            st = s.get("status", "COMPLETED")
            if st in ("COMPLETED", "SUCCESS", "EMPTY"):
                h_status = "healthy"
            elif st == "FAILED":
                h_status = "failed"
            elif st == "RUNNING":
                h_status = "running"
            else:
                h_status = "uncrawled"

            sites_list.append({
                "domain": s.get("domain"),
                "label": s.get("website_name") or s.get("domain"),
                "url": s.get("url"),
                "status": h_status,
                "last_status": s.get("display_status") or s.get("status"),
                "started_at": s.get("started_at"),
                "finished_at": s.get("finished_at"),
                "duration_seconds": s.get("duration_seconds"),
                "error_message": s.get("error_message"),
                "run_id": latest_run.get("run_id"),
            })

        # Append any enabled configured sources not in latest_run["sites"] as uncrawled
        existing_domains = {s.get("domain") for s in sites_list if s.get("domain")}
        sources = config_svc.load_sources().get("urls", [])
        enabled_sources = [s for s in sources if s.get("enabled", True)]
        for s in enabled_sources:
            dom = bare_domain(s.get("url", ""))
            if dom and dom not in existing_domains:
                existing_domains.add(dom)
                sites_list.append({
                    "domain": dom,
                    "label": s.get("label") or dom,
                    "url": s.get("url"),
                    "status": "uncrawled",
                    "last_status": "UNCRAWLED",
                    "started_at": None,
                    "finished_at": None,
                    "duration_seconds": None,
                    "error_message": "Not yet crawled in this scheduled run",
                    "run_id": latest_run.get("run_id"),
                })

    else:
        # Fallback to configured enabled sources if no run sites
        sources = config_svc.load_sources().get("urls", [])
        enabled_sources = [s for s in sources if s.get("enabled", True)]
        for s in enabled_sources:
            dom = bare_domain(s.get("url", ""))
            sites_list.append({
                "domain": dom,
                "label": s.get("label") or dom,
                "url": s.get("url"),
                "status": "uncrawled",
                "last_status": None,
                "started_at": None,
                "finished_at": None,
                "duration_seconds": None,
                "error_message": None,
                "run_id": None,
            })

    # Sort: 1. FAILED, 2. PARTIAL, 3. RUNNING, 4. HEALTHY, 5. UNCRAWLED
    # Within each category, sort by latest execution timestamp descending.
    _order = {"failed": 0, "partial": 1, "running": 2, "healthy": 3, "uncrawled": 4}
    def _site_sort_key(s):
        st = s.get("started_at")
        ts_val = 0.0
        if isinstance(st, datetime):
            ts_val = st.timestamp()
        elif isinstance(st, str):
            try:
                ts_val = datetime.fromisoformat(st).timestamp()
            except Exception:
                ts_val = 0.0
        return (_order.get(s["status"], 9), -ts_val, s.get("domain") or "")

    sites_list.sort(key=_site_sort_key)
    return {"sites": sites_list}


@router.get("/pipelines/runs/{run_id}/log")
def pipeline_run_log(run_id: str, level: Optional[str] = None, search: Optional[str] = None,
                      limit: int = 500, db: Session = Depends(get_db)):
    run = db.scalars(select(PipelineRun).where(PipelineRun.run_id == run_id)).first()
    if not run or not run.log_file:
        raise HTTPException(status_code=404, detail="No log file recorded for this run")
    from backend.pipeline_logger import REPO_ROOT
    log_path = REPO_ROOT / run.log_file
    if not log_path.exists():
        raise HTTPException(status_code=404, detail=f"Log file {run.log_file} no longer exists")

    prefix = f"[{run.run_id[:8]}]"
    matches = []
    with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if prefix not in line:
                continue
            if level and f"| {level.upper():<7}" not in line and level.upper() not in line:
                continue
            if search and search.lower() not in line.lower():
                continue
            matches.append(line.rstrip("\n"))
    return {"run_id": run_id, "log_file": run.log_file, "lines": matches[-limit:]}


@router.get("/logs")
def get_system_logs(
    level: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 500,
    db: Session = Depends(get_db)
):
    """
    Returns real-time scraper execution log lines from the authoritative TrustedSources.log file,
    supporting log-level and text search filtering.
    """
    from backend.pipeline_logger import REPO_ROOT
    now_utc = datetime.now(timezone.utc)
    now_ist_dt = now_utc + timedelta(hours=5, minutes=30)
    log_file_rel = f"logs/{now_ist_dt.year}/{now_ist_dt.month:02d}/TrustedSources.log"
    log_path = REPO_ROOT / log_file_rel
    if not log_path.exists():
        candidates = sorted(REPO_ROOT.glob("logs/**/*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            log_path = candidates[0]
            log_file_rel = str(log_path.relative_to(REPO_ROOT))
        else:
            return {"log_file": "none", "lines": []}

    matches = []
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            all_lines = fh.readlines()
            for line in all_lines[-2000:]:
                if level and f"| {level.upper():<7}" not in line and level.upper() not in line:
                    continue
                if search and search.lower() not in line.lower():
                    continue
                matches.append(line.rstrip("\n"))
    except Exception as e:
        logger.warning("[get_system_logs] Error reading log file: %s", e)
    return {"log_file": log_file_rel, "lines": matches[-limit:]}


# ===========================================================================
# Sources -- URL CRUD (app.md 7.2)
# ===========================================================================

class SourceCreate(BaseModel):
    url: str
    label: str = ""
    group: str = ""
    type: str = "news"
    language: str = "en"
    notes: str = ""
    enabled: bool = True


class SourceUpdate(BaseModel):
    url: Optional[str] = None
    label: Optional[str] = None
    group: Optional[str] = None
    type: Optional[str] = None
    language: Optional[str] = None
    notes: Optional[str] = None
    enabled: Optional[bool] = None


@router.get("/sources")
def list_sources():
    data = config_svc.load_sources()
    return {"urls": data.get("urls", []), "groups": data.get("groups", {})}


@router.post("/sources")
def create_source(body: SourceCreate):
    if not body.url.strip().lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=422, detail="url must start with http:// or https://")
    return config_svc.add_source(body.model_dump())


@router.post("/sources/bulk")
def create_sources_bulk(body: Dict[str, Any]):
    entries = body.get("urls") or []
    if not isinstance(entries, list) or not entries:
        raise HTTPException(status_code=422, detail="Body must be {\"urls\": [...]} with at least one entry")
    for e in entries:
        if not isinstance(e, dict) or not str(e.get("url", "")).strip().lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail=f"Invalid entry, url required: {e}")
    return {"added": config_svc.bulk_add_sources(entries)}


@router.put("/sources/{source_id}")
def update_source(source_id: int, body: SourceUpdate):
    updated = config_svc.update_source(source_id, {k: v for k, v in body.model_dump().items() if v is not None})
    if not updated:
        raise HTTPException(status_code=404, detail="Source not found")
    return updated


@router.delete("/sources/{source_id}")
def delete_source(source_id: int):
    if not config_svc.delete_source(source_id):
        raise HTTPException(status_code=404, detail="Source not found")
    return {"deleted": source_id}


@router.patch("/sources/{source_id}/toggle")
def toggle_source(source_id: int):
    updated = config_svc.toggle_source(source_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Source not found")
    return updated


@router.get("/sources/{source_id}/health")
def source_health(source_id: int, limit: int = 10, db: Session = Depends(get_db)):
    source = config_svc.get_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    from urllib.parse import urlparse
    domain = urlparse(source["url"]).netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]
    rows = db.execute(
        select(PipelineRunSite, PipelineRun.started_at, PipelineRun.pipeline_name)
        .join(PipelineRun, PipelineRun.run_id == PipelineRunSite.run_id)
        .where(PipelineRunSite.domain == domain)
        .order_by(desc(PipelineRun.started_at))
        .limit(max(1, min(100, limit)))
    ).all()
    return {
        "source": source, "domain": domain,
        "recent_runs": [
            {**_site_to_dict(site), "run_started_at": _aware(started_at), "pipeline_name": pname}
            for site, started_at, pname in rows
        ],
    }


# ===========================================================================
# Keywords (app.md 7.3)
# ===========================================================================

class KeywordCreate(BaseModel):
    keyword: str
    group: str = ""
    match_type: str = "phrase"
    notes: str = ""
    enabled: bool = True
    target_source_ids: List[int] = []


class KeywordUpdate(BaseModel):
    keyword: Optional[str] = None
    group: Optional[str] = None
    match_type: Optional[str] = None
    notes: Optional[str] = None
    enabled: Optional[bool] = None
    target_source_ids: Optional[List[int]] = None


class KeywordTargets(BaseModel):
    source_ids: List[int] = []
    all: bool = False


class KeywordValidateRequest(BaseModel):
    keyword: str
    match_type: Optional[str] = "phrase"
    group: Optional[str] = "general"
    notes: Optional[str] = ""
    target_source_ids: Optional[List[int]] = None


@router.post("/keywords/validate")
def validate_keyword_endpoint(body: KeywordValidateRequest):
    """
    Validates a keyword for syntax, duplicates, and target source readiness.
    Persists validation execution for audit and monitoring.
    """
    return validate_keyword_comprehensive(
        keyword=body.keyword,
        match_type=body.match_type or "phrase",
        group=body.group or "general",
        notes=body.notes or "",
        target_source_ids=body.target_source_ids,
    )


@router.get("/keywords")
def list_keywords():
    data = config_svc.load_keywords()
    return {"keywords": data.get("keywords", []), "groups": data.get("groups", {})}


@router.post("/keywords")
def create_keyword(body: KeywordCreate):
    val_res = validate_keyword_comprehensive(
        keyword=body.keyword,
        match_type=body.match_type,
        group=body.group,
        notes=body.notes,
        target_source_ids=body.target_source_ids,
    )
    if not val_res.get("is_valid"):
        diag = val_res.get("diagnostic_info", {})
        raise HTTPException(status_code=422, detail=diag.get("reason", "Keyword validation failed"))
    return config_svc.add_keyword(body.model_dump())


# ===========================================================================
# Validation Telemetry & Monitoring Endpoints (URL & Keyword Validations)
# ===========================================================================

@router.get("/validations/summary")
def get_validations_summary_endpoint(db: Session = Depends(get_db)):
    """
    Returns summary statistics for URL and Keyword validation executions.
    """
    return get_validation_summary(db)


@router.get("/validations/list")
def list_validations_endpoint(
    type: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """
    Lists historical validation attempts with filtering by type, status, and search query.
    """
    return list_validations(
        db=db,
        validation_type=type,
        status=status,
        search=search,
        limit=max(1, min(200, limit)),
        offset=max(0, offset),
    )


@router.get("/validations/{validation_id}")
def get_validation_detail_endpoint(validation_id: int, db: Session = Depends(get_db)):
    """
    Returns full details for a single validation execution including sample article and payload.
    """
    record = get_validation_by_id(db, validation_id)
    if not record:
        raise HTTPException(status_code=404, detail="Validation execution record not found")
    return record


@router.put("/keywords/{keyword_id}")
def update_keyword(keyword_id: int, body: KeywordUpdate):
    updated = config_svc.update_keyword(keyword_id, {k: v for k, v in body.model_dump().items() if v is not None})
    if not updated:
        raise HTTPException(status_code=404, detail="Keyword not found")
    return updated


@router.delete("/keywords/{keyword_id}")
def delete_keyword(keyword_id: int):
    if not config_svc.delete_keyword(keyword_id):
        raise HTTPException(status_code=404, detail="Keyword not found")
    return {"deleted": keyword_id}


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword(keyword_id: int):
    updated = config_svc.toggle_keyword(keyword_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Keyword not found")
    return updated


@router.put("/keywords/{keyword_id}/targets")
def set_keyword_targets(keyword_id: int, body: KeywordTargets):
    updated = config_svc.set_keyword_targets(keyword_id, body.source_ids, all_sources=body.all)
    if not updated:
        raise HTTPException(status_code=404, detail="Keyword not found")
    return updated


@router.get("/keywords/efficacy")
def keyword_efficacy(limit_runs: int = 20, db: Session = Depends(get_db)):
    """Per-keyword match totals aggregated from recent pipeline_runs.
    keyword_stats JSON -- the "is keyword search genuinely working?" view
    (app.md 7.3)."""
    runs = db.scalars(
        select(PipelineRun).where(PipelineRun.keyword_stats.isnot(None))
        .order_by(desc(PipelineRun.started_at)).limit(max(1, min(200, limit_runs)))
    ).all()
    totals: Dict[str, int] = {}
    seen_runs: Dict[str, int] = {}
    for run in runs:
        stats = _parse_json_field(run.keyword_stats)
        for kw, n in stats.items():
            totals[kw] = totals.get(kw, 0) + n
            seen_runs[kw] = seen_runs.get(kw, 0) + 1
    return {
        "keywords": [
            {"keyword": kw, "total_matches": n, "runs_seen_in": seen_runs.get(kw, 0), "zero_hits": n == 0}
            for kw, n in sorted(totals.items(), key=lambda kv: -kv[1])
        ],
        "runs_considered": len(runs),
    }


# ===========================================================================
# Statistics (app.md 7.5)
# ===========================================================================

_RANGE_TO_TIMEDELTA = {
    "24h": timedelta(hours=24), "7d": timedelta(days=7),
    "30d": timedelta(days=30), "90d": timedelta(days=90), "all": None,
}


@router.get("/stats/overview")
def stats_overview(db: Session = Depends(get_db)):
    sources = config_svc.load_sources().get("urls", [])
    keywords = config_svc.load_keywords().get("keywords", [])
    enabled_sources = [s for s in sources if s.get("enabled", True)]
    configured = len(enabled_sources)

    articles_total = 0
    articles_window = 0
    articles_today = 0

    IST_OFFSET = timedelta(hours=5, minutes=30)
    now_utc = datetime.now(timezone.utc)
    now_ist = now_utc + IST_OFFSET

    # Start and end of today in India Standard Time (IST)
    ist_start = datetime(now_ist.year, now_ist.month, now_ist.day, 0, 0, 0, tzinfo=timezone.utc)
    ist_end = ist_start + timedelta(days=1)
    # Convert IST boundaries to UTC for querying database timestamps
    utc_start = ist_start - IST_OFFSET
    utc_end = ist_end - IST_OFFSET
    q_start = utc_start.replace(tzinfo=None)
    q_end = utc_end.replace(tzinfo=None)

    # 1. Primary source of truth: PostgreSQL table raw.scraped_articles_trusted
    pg_success = False
    if check_postgres_available():
        try:
            from backend.postgres_integration import SessionPostgres, ScrapedNews
            pg = SessionPostgres()
            try:
                # Count distinct article URLs using canonical URL field sourceurl (ScrapedNews.url)
                articles_total = pg.scalar(
                    select(func.count(distinct(ScrapedNews.url)))
                    .select_from(ScrapedNews)
                ) or 0

                since_30d = (now_utc - timedelta(days=30)).replace(tzinfo=None)
                articles_window = pg.scalar(
                    select(func.count(distinct(ScrapedNews.url)))
                    .select_from(ScrapedNews)
                    .where(ScrapedNews.scraped_date >= since_30d)
                ) or 0

                # Today's Total Articles in IST
                # Distinct article URLs genuinely inserted today AND published today (IST calendar day)
                # Strictly excludes older publications, updates, duplicate URLs, and missing publication dates
                articles_today = pg.scalar(
                    select(func.count(distinct(ScrapedNews.url)))
                    .select_from(ScrapedNews)
                    .where(
                        ScrapedNews.created_at >= q_start,
                        ScrapedNews.created_at < q_end,
                        ScrapedNews.published_date >= q_start,
                        ScrapedNews.published_date < q_end,
                    )
                ) or 0
                pg_success = True
            finally:
                pg.close()
        except Exception as pg_err:
            logger.warning("[stats_overview] PostgreSQL query error: %s", pg_err)

    # When PostgreSQL is unreachable, do not perform an unindexed 147GB SQLite scan for lifetime totals;
    # set articles_total = None to indicate unavailable state. Compute today's count using the indexed discovered_at column.
    if not pg_success:
        articles_total = None
        articles_window = None
        try:
            from backend.models import CrawledURL
            articles_today = db.scalar(
                select(func.count(distinct(CrawledURL.url)))
                .where(
                    CrawledURL.status == "matched",
                    CrawledURL.is_duplicate.is_(False),
                    CrawledURL.discovered_at >= utc_start,
                    CrawledURL.discovered_at < utc_end,
                    CrawledURL.published_date >= utc_start,
                    CrawledURL.published_date < utc_end,
                )
            ) or 0
        except Exception as sqlite_err:
            logger.warning("[stats_overview] SQLite today articles query error: %s", sqlite_err)
            articles_today = 0

    ph = _compute_pipeline_health(db)
    return {
        "articles_total": articles_total,
        "articles_window": articles_window,
        "articles_today": articles_today,
        "sources_enabled": configured,
        "sources_total": len(sources),
        "keywords_enabled": sum(1 for k in keywords if k.get("enabled", True)),
        "keywords_total": len(keywords),
        "pipelines_healthy": ph["healthy"],
        "pipelines_failed": ph["failed"],
        "pipelines_running": ph["running"],
        "pipelines_uncrawled": ph["uncrawled"],
        "pipelines_configured": ph["configured"],
        "database_source": "PostgreSQL (raw.scraped_articles_trusted)" if pg_success else "SQLite Fallback (crawled_urls)",
        "is_fallback": not pg_success,
        "counting_definition": "Distinct canonical article URLs inserted and published within the current IST calendar day (00:00:00 to 23:59:59 IST).",
    }


@router.get("/stats/timeseries")
def stats_timeseries(date_range: str = "7d", group_by: str = "day", db: Session = Depends(get_db)):
    delta = _RANGE_TO_TIMEDELTA.get(date_range, _RANGE_TO_TIMEDELTA["7d"])
    q = select(PipelineRun).order_by(PipelineRun.started_at)
    if delta is not None:
        q = q.where(PipelineRun.started_at >= datetime.now(timezone.utc) - delta)
    runs = db.scalars(q).all()

    fmt = {"hour": "%Y-%m-%dT%H:00", "day": "%Y-%m-%d", "week": "%Y-W%W", "month": "%Y-%m"}.get(group_by, "%Y-%m-%d")
    buckets: Dict[str, Dict[str, int]] = {}
    for run in runs:
        started = _aware(run.started_at)
        key = started.strftime(fmt) if started else "unknown"
        b = buckets.setdefault(key, {"runs": 0, "articles": 0, "failed": 0})
        b["runs"] += 1
        b["articles"] += run.urls_matched or 0
        if run.status == "FAILED":
            b["failed"] += 1
    return {"date_range": date_range, "group_by": group_by,
            "points": [{"bucket": k, **v} for k, v in sorted(buckets.items())]}


@router.get("/stats/sources")
def stats_sources(limit: int = 15, db: Session = Depends(get_db)):
    """Sourced from the deduplicated news_media.scraped_news table, same
    reasoning as stats/overview's articles_total -- crawled_urls' raw
    'matched' rows double-count every re-crawl of the same article."""
    if not check_postgres_available():
        return {"sources": []}
    try:
        from backend.postgres_integration import SessionPostgres, ScrapedNews
        pg = SessionPostgres()
        try:
            rows = pg.execute(
                select(ScrapedNews.source, func.count(ScrapedNews.id))
                .where(ScrapedNews.source.isnot(None))
                .group_by(ScrapedNews.source)
                .order_by(desc(func.count(ScrapedNews.id)))
                .limit(max(1, min(50, limit)))
            ).all()
            return {"sources": [{"domain": d, "articles": n} for d, n in rows]}
        finally:
            pg.close()
    except Exception:
        return {"sources": []}


@router.get("/stats/keywords")
def stats_keywords(limit: int = 15, db: Session = Depends(get_db)):
    data = keyword_efficacy(limit_runs=50, db=db)
    return {"keywords": data["keywords"][:max(1, min(50, limit))]}


@router.get("/stats/content")
def stats_content(db: Session = Depends(get_db)):
    """Content-analysis distributions over news_media.scraped_news -- a
    DIFFERENT database from the app DB (the Postgres sync target), which
    may be unreachable since the app itself falls back to SQLite by design
    (app.md 2.11/7.5). Only category/country/language/sentiment are
    charted: source_type and content_type are computed by classify_article()
    but never persisted (see backend/postgres_integration.py), so they
    cannot be reported here without a separate pipeline change."""
    if not check_postgres_available():
        return {"available": False, "reason": "sync target unreachable: host 10.10.116.215:13355 offline", "data": []}
    try:
        from backend.postgres_integration import SessionPostgres, ScrapedNews

        pg = SessionPostgres()
        try:
            def _distribution(column):
                rows = pg.execute(
                    select(column, func.count()).where(column.isnot(None))
                    .group_by(column).order_by(desc(func.count())).limit(15)
                ).all()
                return [{"value": v, "count": c} for v, c in rows]

            return {
                "available": True,
                "category": _distribution(ScrapedNews.category),
                "country": _distribution(ScrapedNews.country),
                "language": _distribution(ScrapedNews.language),
                "sentiment": _distribution(ScrapedNews.sentiment),
            }
        finally:
            pg.close()
    except Exception as exc:
        return {"available": False, "reason": f"sync target unreachable: {type(exc).__name__}", "data": []}


# ===========================================================================
# Notifications (app.md 7.6)
# ===========================================================================

@router.get("/notifications")
def list_notifications(unread_only: bool = False, kind: Optional[str] = None,
                        limit: int = 50, db: Session = Depends(get_db)):
    q = select(Notification).order_by(desc(Notification.created_at))
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    if kind:
        q = q.where(Notification.kind == kind)
    rows = db.scalars(q.limit(max(1, min(200, limit)))).all()
    return {"items": [
        {
            "id": n.id, "kind": n.kind, "severity": n.severity, "title": n.title, "body": n.body,
            "entity_type": n.entity_type, "entity_id": n.entity_id, "link_path": n.link_path,
            "read_at": _aware(n.read_at), "created_at": _aware(n.created_at),
        } for n in rows
    ]}


@router.get("/notifications/count")
def notifications_count(db: Session = Depends(get_db)):
    unread = db.scalar(select(func.count()).where(Notification.read_at.is_(None))) or 0
    return {"unread": unread}


@router.patch("/notifications/{notification_id}/read")
def mark_notification_read(notification_id: int, db: Session = Depends(get_db)):
    n = db.scalars(select(Notification).where(Notification.id == notification_id)).first()
    if not n:
        raise HTTPException(status_code=404, detail="Notification not found")
    n.read_at = datetime.now(timezone.utc)
    db.commit()
    return {"id": n.id, "read_at": n.read_at}


@router.post("/notifications/read-all")
def mark_all_notifications_read(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    rows = db.scalars(select(Notification).where(Notification.read_at.is_(None))).all()
    for n in rows:
        n.read_at = now
    db.commit()
    return {"marked_read": len(rows)}


@router.delete("/notifications/{notification_id}")
def delete_notification(notification_id: int, db: Session = Depends(get_db)):
    n = db.scalars(select(Notification).where(Notification.id == notification_id)).first()
    if not n:
        raise HTTPException(status_code=404, detail="Notification not found")
    db.delete(n)
    db.commit()
    return {"deleted": notification_id}


# ===========================================================================
# Scheduler (app.md 7.4, AD-10) -- reuses SearchSchedule/backend/scheduler.py.
# Every schedule created here carries config_json.source_type ==
# "trusted_sources", which backend/scheduler.py's scheduler_loop() (already
# running, already polling every 10s) recognizes and fans out per AD-10 --
# no new background thread, no new poller.
# ===========================================================================

class TrustedSourcesScheduleCreate(BaseModel):
    frequency: str  # "every_8_hours" | "daily" | "weekly" | "monthly" | "hourly"
    interval_hours: int = 8
    schedule_time_hour: int = 0
    schedule_time_minute: int = 0
    schedule_time_weekday: Optional[int] = None  # weekly only, 0=Sunday
    schedule_time_day: Optional[int] = None      # monthly only
    mode: str = "keyword"  # "keyword" (uncapped) or "full_dump" (no keyword, 90-day cap)
    keyword_ids: List[int] = []  # empty = all enabled keywords at fire time (keyword mode only)
    source_ids: List[int] = []  # empty = each keyword's own targets (keyword mode) / all enabled sources (full_dump)
    incremental: bool = True  # after the first fire, only fetch articles since last_run
    engine: str = "fast"
    match_type: str = "phrase"
    case_sensitive: bool = False
    exact_match: bool = False
    ignore_robots: bool = False
    active: bool = True


class TrustedSourcesScheduleUpdate(BaseModel):
    frequency: Optional[str] = None
    interval_hours: Optional[int] = None
    schedule_time_hour: Optional[int] = None
    schedule_time_minute: Optional[int] = None
    schedule_time_weekday: Optional[int] = None
    schedule_time_day: Optional[int] = None
    mode: Optional[str] = None
    keyword_ids: Optional[List[int]] = None
    source_ids: Optional[List[int]] = None
    incremental: Optional[bool] = None
    engine: Optional[str] = None
    match_type: Optional[str] = None
    case_sensitive: Optional[bool] = None
    exact_match: Optional[bool] = None
    ignore_robots: Optional[bool] = None
    active: Optional[bool] = None


def _is_ts_schedule(schedule: SearchSchedule) -> bool:
    try:
        return json.loads(schedule.config_json).get("source_type") == "trusted_sources"
    except Exception:
        return False


def _schedule_to_dict(schedule: SearchSchedule, db: Optional[Session] = None) -> Dict[str, Any]:
    config = _parse_json_field(schedule.config_json)
    # _aware() normalizes SQLite's naive read-back to UTC-aware before
    # this gets JSON-serialized. Without it, a naive datetime serializes
    # with no 'Z'/offset suffix (e.g. "2026-08-25T00:30:00"), which the
    # browser's `new Date(...)` then parses as LOCAL time rather than
    # UTC -- so "Next Run" would silently show the raw UTC clock number
    # mislabeled as IST, off by the full +5:30 offset. Confirmed live.
    last_run = _aware(schedule.last_run)
    # schedule.last_run is only written by the scheduler's fan-out loop.
    # A schedule triggered via "Run Now" fires PipelineRun rows immediately
    # but does NOT update SearchSchedule.last_run until the next scheduled
    # tick. Without the fallback below, those rows show "--" for Last Run
    # even though runs exist -- confirmed live. Query PipelineRun for the
    # latest started_at so the API always exposes the true last-run time.
    if last_run is None and db is not None:
        max_started = db.scalar(
            select(func.max(PipelineRun.started_at)).where(
                PipelineRun.schedule_id == schedule.id
            )
        )
        if max_started is not None:
            last_run = _aware(max_started)
    return {
        "id": schedule.id, "keyword": schedule.keyword, "frequency": schedule.frequency,
        "active": schedule.active, "engine": schedule.engine, "config": config,
        "last_run": last_run, "next_run": _aware(schedule.next_run),
        "created_at": _aware(schedule.created_at),
    }


@router.get("/schedules")
def list_ts_schedules(db: Session = Depends(get_db)):
    rows = db.scalars(select(SearchSchedule).order_by(desc(SearchSchedule.created_at))).all()
    return [_schedule_to_dict(s, db) for s in rows if _is_ts_schedule(s)]


@router.post("/schedules")
def create_ts_schedule(body: TrustedSourcesScheduleCreate, db: Session = Depends(get_db)):
    allowed = ("every_8_hours", "interval_8h", "8_hourly", "daily", "weekly", "monthly", "hourly")
    if body.frequency not in allowed:
        raise HTTPException(status_code=422, detail=f"frequency must be one of: {', '.join(allowed)}")
    if body.mode not in ("keyword", "full_dump"):
        raise HTTPException(status_code=422, detail="mode must be keyword or full_dump")
    config = body.model_dump()
    config["source_type"] = "trusted_sources"
    config["timezone"] = "Asia/Kolkata"
    if body.frequency in INTERVAL_8H_FREQUENCIES:
        config["interval_hours"] = max(1, int(body.interval_hours or DEFAULT_INTERVAL_HOURS))
    next_run = calculate_next_run(body.frequency, config, datetime.now(timezone.utc))

    label = "full_dump" if body.mode == "full_dump" else str(len(body.keyword_ids) or "all")
    schedule = SearchSchedule(
        keyword=f"trusted_sources:{label}",
        frequency=body.frequency, active=body.active, engine=body.engine,
        config_json=json.dumps(config), next_run=next_run,
    )
    db.add(schedule)
    db.commit()
    db.refresh(schedule)
    return _schedule_to_dict(schedule, db)


@router.put("/schedules/{schedule_id}")
def update_ts_schedule(schedule_id: int, body: TrustedSourcesScheduleUpdate, db: Session = Depends(get_db)):
    """New capability -- no update endpoint exists for any schedule type
    today (app.md 7.4)."""
    schedule = db.scalars(select(SearchSchedule).where(SearchSchedule.id == schedule_id)).first()
    if not schedule or not _is_ts_schedule(schedule):
        raise HTTPException(status_code=404, detail="Trusted Sources schedule not found")
    config = _parse_json_field(schedule.config_json)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    config.update({k: v for k, v in patch.items() if k != "active"})
    if "frequency" in patch:
        schedule.frequency = patch["frequency"]
    if "engine" in patch:
        schedule.engine = patch["engine"]
    if "active" in patch:
        schedule.active = patch["active"]
    if any(k in patch for k in ("frequency", "interval_hours", "schedule_time_hour", "schedule_time_minute", "schedule_time_weekday", "schedule_time_day")):
        config["timezone"] = "Asia/Kolkata"
        schedule.next_run = calculate_next_run(schedule.frequency, config, datetime.now(timezone.utc))
    schedule.config_json = json.dumps(config)
    db.commit()
    return _schedule_to_dict(schedule, db)


@router.patch("/schedules/{schedule_id}/toggle")
def toggle_ts_schedule(schedule_id: int, db: Session = Depends(get_db)):
    """New capability -- SearchSchedule.active exists but nothing could set
    it until now (app.md 7.4)."""
    schedule = db.scalars(select(SearchSchedule).where(SearchSchedule.id == schedule_id)).first()
    if not schedule or not _is_ts_schedule(schedule):
        raise HTTPException(status_code=404, detail="Trusted Sources schedule not found")
    schedule.active = not schedule.active
    db.commit()
    return _schedule_to_dict(schedule, db)


@router.delete("/schedules/{schedule_id}")
def delete_ts_schedule(schedule_id: int, db: Session = Depends(get_db)):
    schedule = db.scalars(select(SearchSchedule).where(SearchSchedule.id == schedule_id)).first()
    if not schedule or not _is_ts_schedule(schedule):
        raise HTTPException(status_code=404, detail="Trusted Sources schedule not found")
    # SearchSchedule.id is a plain SQLite INTEGER PRIMARY KEY (no
    # AUTOINCREMENT) -- once this row is deleted, the next schedule created
    # can be assigned this exact same id again. PipelineRun.schedule_id is
    # deliberately NOT a real FK (schedules must stay hard-deletable
    # without losing run history), but that means a future schedule
    # reusing this id would silently inherit this one's entire run
    # history, including old FAILED/ABORTED runs -- confirmed live
    # 2026-08-25: a brand-new schedule showed "failed" before it had ever
    # run, because the just-deleted schedule #1's old runs were still
    # tagged schedule_id=1. Disassociate (not delete) those runs instead --
    # they remain as real history, just no longer attributed to a live
    # schedule id that could be reused.
    db.execute(
        update(PipelineRun).where(PipelineRun.schedule_id == schedule_id).values(schedule_id=None)
    )
    db.delete(schedule)
    db.commit()
    return {"deleted": schedule_id}


@router.post("/schedules/{schedule_id}/run-now")
def run_ts_schedule_now(schedule_id: int, db: Session = Depends(get_db)):
    """Materializes the schedule's plan into pending SearchQuery rows
    immediately -- the existing queue worker picks them up within its
    normal ~2s poll (app.md AD-10).

    FIX (2026-09-23): this used to enqueue the work WITHOUT touching
    last_run/next_run, on the theory that "run now" is just an out-of-band
    peek and the schedule's own timeline shouldn't move. In practice that's
    exactly backwards from what the dashboard needs: the queue worker picks
    these queries up and produces real PipelineRun/PipelineRunSite rows with
    real statuses, so as far as anyone looking at the UI is concerned the
    schedule DID fire -- just manually instead of automatically. Leaving
    last_run untouched produced the two symptoms reported live: "Last Run"
    staying frozen on a stale date after a manual run, and showing "--"
    forever for a schedule that had only ever been fired via run-now. A
    manual fire is still a fire: stamp last_run to now, and recompute
    next_run the same way create_ts_schedule() does, so the schedule's
    forward timeline stays consistent with frequency/schedule_time_* after
    an out-of-band trigger instead of drifting from whatever automatic
    firing last set it to.
    """
    schedule = db.scalars(select(SearchSchedule).where(SearchSchedule.id == schedule_id)).first()
    if not schedule or not _is_ts_schedule(schedule):
        raise HTTPException(status_code=404, detail="Trusted Sources schedule not found")
    config = _parse_json_field(schedule.config_json)
    query_kwargs_list = config_svc.build_search_query_kwargs_for_schedule(
        config, last_run=schedule.last_run, schedule_id=schedule.id
    )
    if not query_kwargs_list:
        raise HTTPException(status_code=422, detail="Nothing resolved to any enabled source (check keywords/sources are enabled)")
    search_ids = []
    for kwargs in query_kwargs_list:
        q = SearchQuery(**kwargs)
        db.add(q)
        db.flush()
        search_ids.append(q.id)

    now = datetime.now(timezone.utc)
    schedule.last_run = now
    # Preserve upcoming scheduled slot time to avoid corrupting forward schedule times
    sched_next = _aware(schedule.next_run) if schedule.next_run else None
    if sched_next is None or sched_next <= now:
        schedule.next_run = calculate_next_run(schedule.frequency, config, now)

    db.commit()
    return {"search_ids": search_ids}


@router.get("/schedules/{schedule_id}/runs")
def ts_schedule_runs(schedule_id: int, limit: int = 20, db: Session = Depends(get_db)):
    schedule = db.scalars(select(SearchSchedule).where(SearchSchedule.id == schedule_id)).first()
    query = select(PipelineRun).where(PipelineRun.schedule_id == schedule_id)
    if schedule is not None:
        # Belt-and-suspenders against the id-reuse leak fixed in
        # delete_ts_schedule() above -- a run that started before this
        # schedule row was even created cannot genuinely belong to it,
        # regardless of what schedule_id ended up stamped on it.
        query = query.where(PipelineRun.started_at >= schedule.created_at)
    rows = db.scalars(
        query.order_by(desc(PipelineRun.started_at)).limit(max(1, min(200, limit)))
    ).all()
    return [_run_to_dict(r) for r in rows]


@router.get("/schedules/preview")
def preview_ts_schedule(keyword_ids: str = "", source_ids: str = "", mode: str = "keyword"):
    """Dry-runs AD-10's fan-out without creating anything -- lets the UI
    say plainly "this will create N crawl jobs" before the user commits
    to a schedule (app.md 7.4). Never passes last_run, so this always
    previews the "first fire" (full-scope) outcome -- incremental
    narrowing only ever affects a schedule's 2nd+ real fire."""
    def _parse_ids(raw: str) -> List[int]:
        return [int(x) for x in raw.split(",") if x.strip().lstrip("-").isdigit()] if raw else []

    query_kwargs_list = config_svc.build_search_query_kwargs_for_schedule({
        "keyword_ids": _parse_ids(keyword_ids),
        "source_ids": _parse_ids(source_ids),
        "mode": mode,
    })
    return {
        "jobs": [
            {
                "keywords": kwargs["keyword"].split(",") if kwargs["keyword"] else [],
                "url_count": len(kwargs["direct_urls"].splitlines()) if kwargs["direct_urls"] else 0,
            }
            for kwargs in query_kwargs_list
        ],
        "job_count": len(query_kwargs_list),
    }


# ---------------------------------------------------------------------------
# Stage 1-5 Failure Recovery Overview & Automated Excel Report Endpoints
# ---------------------------------------------------------------------------

@router.get("/recovery/summary")
def get_recovery_summary(db: Session = Depends(get_db)):
    """Returns canonical Stage 1-5 KPIs, 14 failure categories, and recovery cycle trend."""
    from backend.services.failure_recovery_service import (
        REPORT_DEFINITIONS,
        REPORTS_DIR,
        build_recovery_state,
    )

    state = build_recovery_state(db=db, save_snapshot=False)
    reports_status = []
    for rep in REPORT_DEFINITIONS:
        p = REPORTS_DIR / rep["filename"]
        exists = p.exists()
        reports_status.append({
            **rep,
            "exists": exists,
            "size_bytes": p.stat().st_size if exists else 0,
            "modified_at_ist": format_ist_datetime(datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)) if exists else "",
            "download_url": f"/api/ts/recovery/reports/{rep['key']}",
        })

    return {
        "generated_at_ist": state["generated_at_ist"],
        "scheduler": state["scheduler"],
        "stage1_config": state["stage1_config"],
        "kpis": state["kpis"],
        "stage2_categories": state["stage2_categories"],
        "stage3_summary": {
            "total_investigated": len(state["stage3_sites"]),
            "verified_recovered": sum(1 for s in state["stage3_sites"] if s.get("verified_recoverable")),
            "recovered_samples": [s for s in state["stage3_sites"] if s.get("verified_recoverable")][:15],
        },
        "stage4_vpn": {
            "total_vpn_isolated": len(state["stage4_vpn_sites"]),
            "vpn_disabled": bool(state["stage1_config"].get("vpn_disabled")),
            "sites": state["stage4_vpn_sites"],
        },
        "cycle_history": state["cycle_history"],
        "reports": reports_status,
    }


@router.get("/recovery/reports")
def list_recovery_reports():
    """Lists all 5 Stage 1-5 Excel recovery workbooks and their metadata."""
    from backend.services.failure_recovery_service import REPORT_DEFINITIONS, REPORTS_DIR

    items = []
    for rep in REPORT_DEFINITIONS:
        p = REPORTS_DIR / rep["filename"]
        exists = p.exists()
        items.append({
            **rep,
            "exists": exists,
            "size_bytes": p.stat().st_size if exists else 0,
            "modified_at_ist": format_ist_datetime(datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)) if exists else "",
            "download_url": f"/api/ts/recovery/reports/{rep['key']}",
        })
    return {"reports": items}


@router.post("/recovery/reports/generate")
def regenerate_recovery_reports(db: Session = Depends(get_db)):
    """Regenerates all 5 Stage 1-5 Excel workbooks cleanly from live DB & verified state."""
    from backend.services.failure_recovery_service import build_recovery_state
    from backend.services.recovery_reports import generate_all_recovery_reports

    state = build_recovery_state(db=db, save_snapshot=True)
    result = generate_all_recovery_reports(state=state, archive_cycle=True)
    return result


@router.get("/recovery/reports/{report_key}")
def download_recovery_report(report_key: str, db: Session = Depends(get_db)):
    """Downloads one of the 5 Excel workbooks (`stage1`..`stage5`)."""
    from backend.services.failure_recovery_service import (
        REPORT_DEFINITIONS,
        REPORTS_DIR,
        build_recovery_state,
    )
    from backend.services.recovery_reports import generate_all_recovery_reports

    rep_map = {r["key"]: r for r in REPORT_DEFINITIONS}
    rep = rep_map.get(report_key)
    if not rep:
        raise HTTPException(status_code=404, detail=f"Unknown recovery report key: {report_key}")

    file_path = REPORTS_DIR / rep["filename"]
    if not file_path.exists():
        state = build_recovery_state(db=db, save_snapshot=True)
        generate_all_recovery_reports(state=state, archive_cycle=False)

    if not file_path.exists():
        raise HTTPException(status_code=500, detail="Report generation did not produce target file.")

    return FileResponse(
        path=str(file_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=rep["filename"],
    )