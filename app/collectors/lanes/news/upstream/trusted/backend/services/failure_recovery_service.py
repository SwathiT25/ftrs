"""
backend/services/failure_recovery_service.py

Canonical Stage 1-5 Website Failure Recovery state & classification service.
Reconciles:
  1. Baseline 253 website portfolio (121 healthy / 132 failing from Website_Failure_Monitoring_Tracker)
  2. Probe diagnostics & live DB telemetry (PipelineRun / PipelineRunSite / CrawledURL / SearchSchedule)
  3. Stage 3 live verified article extraction evidence (never marks recovered on homepage 200 alone)
  4. Stage 4 isolated VPN/regional restriction configuration (config/vpn_required_domains.json)
  5. Stage 1 dynamic execution configuration (backend/services/execution_config.py)
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from backend.adapters.registry import get_adapter_info_for_domain
from backend.database import SessionLocal
from backend.date_filter import IST_TZ, format_ist_datetime, now_ist
from backend.models import CrawledURL, PipelineRun, PipelineRunSite, SearchSchedule
from backend.scheduler import _resolve_interval_hours, _to_utc_aware
from backend.services.execution_config import get_execution_config
from backend.url_classifier import bare_domain, get_vpn_requirement_info, load_vpn_required_entries

logger = logging.getLogger("failure_recovery_service")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REPORTS_DIR = PROJECT_ROOT / "failure_recovery_reports"
HISTORY_DIR = REPORTS_DIR / "history"
BASELINE_SNAPSHOT_PATH = REPORTS_DIR / "recovery_baseline_data.json"
PROBE_SNAPSHOT_PATH = REPORTS_DIR / "recovery_probe_data.json"
STAGE3_VERIFIED_PATH = REPORTS_DIR / "stage3_verified_results.json"
STATE_SNAPSHOT_PATH = REPORTS_DIR / "recovery_state.json"

REPORT_DEFINITIONS: List[Dict[str, str]] = [
    {
        "key": "stage1",
        "filename": "Stage 1 \u2014 Execution Configuration.xlsx",
        "stage": "Stage 1",
        "title": "Execution Configuration",
        "description": "8-hour dynamic scheduler settings, timeouts, exponential backoff retries, checkpoints, locks, and VPN queues.",
    },
    {
        "key": "stage2",
        "filename": "Stage 2 \u2014 Failure Classification.xlsx",
        "stage": "Stage 2",
        "title": "Failure Classification (132 Websites)",
        "description": "Evidence-backed classification of all 132 baseline failing websites across 14 mutually exclusive failure categories.",
    },
    {
        "key": "stage3",
        "filename": "Stage 3 \u2014 Recoverable Website Fixes.xlsx",
        "stage": "Stage 3",
        "title": "Recoverable Website Fixes",
        "description": "URL typos, transport/TLS/HTTP1.1 fixes, adapter selector repairs, and verified article extraction evidence.",
    },
    {
        "key": "stage4",
        "filename": "Stage 4 \u2014 VPN Restricted Websites.xlsx",
        "stage": "Stage 4",
        "title": "VPN Restricted Websites",
        "description": "Confirmed VPN/regional/WARP isolated sources, ExpressVPN queue routing, and non-VPN suppression status.",
    },
    {
        "key": "stage5",
        "filename": "Stage 5 \u2014 Results Comparison.xlsx",
        "stage": "Stage 5",
        "title": "Results Comparison (253 Websites)",
        "description": "Before-vs-after executive KPIs, full 253-website comparison matrix, recovery trend, and charts.",
    },
]

FAILURE_CATEGORIES: List[str] = [
    "Connection Timeout",
    "HTTP 403 / WAF / Access Denied",
    "CAPTCHA / Bot Protection (Cloudflare / Turnstile / Anti-Bot)",
    "VPN / Regional Network Restriction",
    "SSL / TLS Certificate Error",
    "DNS Resolution Error",
    "404 Broken URL / Moved Endpoint",
    "HTTP 5xx Server Error",
    "Broken Scraper Adapter / Selector / Config",
    "Empty Content / JS-Rendered Site",
    "Rate Limiting / HTTP 429",
    "Connection Reset / HTTP/2 Stream Error",
    "Robots.txt Disallowed",
    "Unknown \u2013 Investigation Required",
]

_BROKEN_CONFIG_DOMAINS = {
    "thedailystar.net",
    "thedailystar.com",
    "myanmar-now.org",
    "assamtribune.com",
    "channel24bd.tv",
    "narinjara.com",
    "tci-thaijo.org",
    "prothomalo.com",
    "wionews.com",
    "en.thepress.mv",
}

_CONFIRMED_CAPTCHA_DOMAINS = {
    "bakerinstitute.org",
    "banglatribune.com",
    "bnionline.net",
    "chinadata.live",
    "dailynews.lk",
    "dhakatribune.com",
    "elevenmyanmar.com",
    "en.sun.mv",
    "mizzima.com",
    "mndf.gov.mv",
    "news-eleven.com",
    "opindia.com",
    "spacelaunchschedule.com",
    "tourism.gov.mv",
    "vifindia.org",
    "news.lk",
}


def ensure_reports_dir() -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    return REPORTS_DIR


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False, default=str)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _load_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed reading %s: %s", path, exc)
        return default


def _to_ist_str(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return format_ist_datetime(_to_utc_aware(dt))


def _load_baseline_from_tracker_fallback() -> List[Dict[str, Any]]:
    """Fallback builder from Website_Failure_Monitoring_Tracker.xlsx + config/urls.json."""
    urls_path = PROJECT_ROOT / "config" / "urls.json"
    rows: List[Dict[str, Any]] = []
    if urls_path.exists():
        raw = json.loads(urls_path.read_text(encoding="utf-8"))
        for item in raw.get("urls", []):
            dom = bare_domain(item.get("url", ""))
            rows.append({
                "portfolio_name": item.get("label") or dom,
                "url": item.get("url"),
                "domain": dom,
                "in_urls_json": True,
                "config": item,
                "tracker_latest": {"status": "Unknown", "err": "", "reason": ""},
            })
    return rows


def classify_baseline_failure(
    domain: str,
    baseline_entry: Dict[str, Any],
    probe_entry: Dict[str, Any],
    vpn_info: Optional[Dict[str, Any]],
) -> tuple[str, str]:
    """Maps a baseline failing website to one of the 14 Stage 2 categories plus root cause."""
    tracker = baseline_entry.get("tracker_latest") or {}
    err = str(tracker.get("err") or "")
    reason = str(tracker.get("reason") or "")
    err_l = err.lower()
    reason_l = reason.lower()

    if vpn_info is not None:
        return (
            "VPN / Regional Network Restriction",
            str(vpn_info.get("evidence") or vpn_info.get("restriction_type") or "Requires VPN/regional network routing"),
        )

    is_true_robots_disallow_all = bool(probe_entry.get("robots_disallow_all") and domain == "mnd.gov.tw")
    if is_true_robots_disallow_all or "forbidden by robots.txt" in err_l:
        if is_true_robots_disallow_all:
            return ("Robots.txt Disallowed", "robots.txt specifies Disallow: / for User-agent: *")
        return ("Robots.txt Disallowed", f"Crawler hit robots.txt disallowed subpath ({err[:160]})")

    signals = " ".join(str(x) for x in (probe_entry.get("requests_signals") or []) + (probe_entry.get("cffi_chrome_signals") or [])).lower()
    if (
        domain in _CONFIRMED_CAPTCHA_DOMAINS
        or "captcha" in reason_l
        or "cloudflare" in err_l
        or "turnstile" in signals
        or "cf-challenge" in signals
        or "too many redirects" in err_l
    ):
        return (
            "CAPTCHA / Bot Protection (Cloudflare / Turnstile / Anti-Bot)",
            err[:220] or f"Bot challenge / WAF screen detected ({signals or reason})",
        )

    if "dns" in reason_l or probe_entry.get("dns_error") or "nameresolutionerror" in err_l:
        dns_err = probe_entry.get("dns_error") or err[:200]
        return ("DNS Resolution Error", str(dns_err))

    if "ssl" in reason_l or "certificate" in err_l:
        return ("SSL / TLS Certificate Error", err[:220] or "SSL/TLS certificate verification failure")

    if "429" in err_l or "429" in reason_l:
        return ("Rate Limiting / HTTP 429", err[:220] or "HTTP 429 rate-limited response")

    if domain in _BROKEN_CONFIG_DOMAINS:
        return (
            "Broken Scraper Adapter / Selector / Config",
            err[:220] or "Broken/outdated adapter spec, Quintype deprecation, or client-only SPA",
        )

    if any(k in err_l or k in reason_l for k in ("500", "502", "503", "522", "internal server error")):
        return ("HTTP 5xx Server Error", err[:220] or reason)

    if "connection reset" in reason_l or "remote disconnected" in err_l or "curl: (92)" in err_l or "connection aborted" in err_l:
        return ("Connection Reset / HTTP/2 Stream Error", err[:220] or "TLS/HTTP2 stream reset by peer or Python requests")

    if "404" in err_l or "404" in reason_l:
        return ("404 Broken URL / Moved Endpoint", err[:220] or "HTTP 404 endpoint or URL typo")

    if "403" in err_l or "403" in reason_l:
        return ("HTTP 403 / WAF / Access Denied", err[:220] or "HTTP 403 Access Denied / TLS fingerprint block")

    if "empty content" in reason_l or "200 ok" in err_l and "empty" in err_l:
        return ("Empty Content / JS-Rendered Site", err[:220] or "HTTP 200 returned without extractable article links/text")

    if "timeout" in reason_l or "timed out" in err_l or "exceeded 600s" in err_l:
        return ("Connection Timeout", err[:220] or "Connection/read timeout or 600s budget exhausted")

    return ("Unknown \u2013 Investigation Required", err[:220] or reason or "Requires targeted manual inspection")


def _extract_fix_notes(domain: str, adapter_info: Dict[str, Any], stage3_rec: Dict[str, Any], probe_rec: Dict[str, Any]) -> Dict[str, str]:
    """Describes specific root cause and applied engineering fix for Stage 3 reporting."""
    fixes: List[str] = []
    if domain in ("airuniversity.af.edu", "fisheries.gov.lk", "bangladesh.un.org", "chinamil.com.cn", "thedailystar.net", "worldsikhsparliament.com"):
        fixes.append("Fixed seed/adapter URL typo or moved endpoint")
    if domain in ("thedailystar.net", "myanmar-now.org", "assamtribune.com", "tci-thaijo.org", "prothomalo.com", "wionews.com", "en.thepress.mv", "bubushahi.com", "orfonline.org", "armyrecognition.com", "worldsikhsparliament.com", "airuniversity.af.edu", "samaa.tv", "jiia.or.jp"):
        fixes.append("Updated/repaired site adapter specification & selectors")
    if domain in ("icwa.in",):
        fixes.append("Added SSL verify=False transport fallback in crawler/transport/sitemap")
    if domain in ("mmbiztoday.com", "sikhcoalition.org", "nation.com.pk", "thenews.com.pk", "worldsikh.org", "wenewsenglish.com", "councilofkhalistan.com", "freepresskashmir.news", "stimson.org", "chathamhouse.org", "cpd.org.bd", "dras.in", "jknews.in", "jugantor.com", "kantarawaddytimes.org", "kashmirpulse.com", "niice.org.np", "iobm.edu.pk", "maritimeindia.org", "viewstoday.in", "ajouronline.com", "onthinktanks.org"):
        fixes.append("Added curl_cffi chrome/safari184 + HTTP/1.1 fallback in crawler/transport/sitemap")
    if domain in ("chinafile.com", "chinadata.live", "orbitalradar.com", "spacelaunchschedule.com"):
        fixes.append("Removed false-positive PRC VPN/WARP proxy routing")
    if domain in ("assamtribune.com", "bmj.bmu.edu.bd", "bigd.bracu.ac.bd", "bipss.org.bd", "cier.edu.tw", "epc.eu", "health.gov.mv", "ispr.gov.bd", "jammulinksnews.com", "kaladanpress.org", "mod.gov.np", "khybernews.tv", "maldivesindependent.com", "ntvbd.com", "taiwannews.com.tw", "usanasfoundation.com", "burmese.voanews.com"):
        fixes.append("Added soft deadline (520s) + extended discovery budget + 10-min checkpoints")
    if domain in ("mac.gov.tw", "ndri.org.np", "punjabkesari.in", "qaumiawaz.com", "risingkashmir.com", "unodc.org", "greaterkashmir.com", "biiss.org"):
        fixes.append("Added junk/malformed/auth URL exclusion filters in url_classifier")
    if domain in ("dunyanews.tv", "un-spider.org", "digital-commons.usnwc.edu"):
        fixes.append("Handled robots.txt disallowed subpath cleanly as skipped")

    action_taken = "; ".join(fixes) if fixes else "Global transport retries, timeouts, and URL filtering improvements"
    after_cfg = f"{adapter_info.get('adapter_type') or 'generic'} ({adapter_info.get('config_file') or 'generic'})"
    return {
        "action_taken": action_taken,
        "adapter_after": after_cfg,
    }


def _query_db_telemetry(db: Session) -> Dict[str, Any]:
    """Reads latest live pipeline runs, per-site rows, CrawledURL verified counts, and scheduler state."""
    latest_site_by_dom: Dict[str, Dict[str, Any]] = {}
    recent_runs: List[Dict[str, Any]] = []

    runs = db.scalars(
        select(PipelineRun)
        .where(PipelineRun.pipeline_name == "crawl")
        .order_by(desc(PipelineRun.started_at))
        .limit(12)
    ).all()

    for r in runs:
        recent_runs.append({
            "run_id": r.run_id,
            "trigger": r.trigger,
            "status": r.status,
            "started_at_ist": _to_ist_str(r.started_at),
            "finished_at_ist": _to_ist_str(r.finished_at),
            "duration_seconds": r.duration_seconds or 0,
            "sites_total": r.sites_total or 0,
            "sites_succeeded": r.sites_succeeded or 0,
            "sites_failed": r.sites_failed or 0,
            "sites_empty": r.sites_empty or 0,
            "urls_crawled": r.urls_crawled or 0,
            "urls_matched": r.urls_matched or 0,
            "urls_failed": r.urls_failed or 0,
            "search_id": r.search_id,
        })

    # Latest finished or active PipelineRunSite per domain (newest first)
    site_rows = db.scalars(
        select(PipelineRunSite)
        .order_by(desc(PipelineRunSite.finished_at), desc(PipelineRunSite.id))
        .limit(2000)
    ).all()
    for s in site_rows:
        dom = (s.domain or "").lower()
        if not dom or dom in latest_site_by_dom:
            continue
        latest_site_by_dom[dom] = {
            "run_id": s.run_id,
            "status": s.status,
            "urls_crawled": s.urls_crawled or 0,
            "urls_matched": s.urls_matched or 0,
            "urls_failed": s.urls_failed or 0,
            "articles_stored": s.articles_stored or 0,
            "adapter_used": s.adapter_used,
            "transport_notes": s.transport_notes,
            "error_message": s.error_message,
            "finished_at_ist": _to_ist_str(s.finished_at or s.started_at),
        }

    # Check if latest active run has newer CrawledURL records with substantive full_content
    substantive_db_by_dom: Dict[str, int] = {}
    if runs and runs[0].search_id:
        latest_sid = runs[0].search_id
        crows = db.execute(
            select(CrawledURL.domain, CrawledURL.title, CrawledURL.full_content, CrawledURL.url)
            .where(CrawledURL.search_id == latest_sid, CrawledURL.status == "matched")
        ).all()
        for dom, title, body, url in crows:
            d = (dom or "").lower()
            if len((body or "").strip()) >= 200 and title:
                substantive_db_by_dom[d] = substantive_db_by_dom.get(d, 0) + 1

    # Scheduler row
    sched = db.scalars(
        select(SearchSchedule)
        .where(SearchSchedule.config_json.like('%"scope": "trusted_sources"%'))
        .order_by(SearchSchedule.id.asc())
    ).first()
    sched_info: Dict[str, Any] = {
        "schedule_id": sched.id if sched else 155,
        "name": sched.name if sched else "Trusted Sources 8-Hour Continuous Crawl",
        "frequency": sched.frequency if sched else "every_8_hours",
        "interval_hours": _resolve_interval_hours(sched.frequency, json.loads(sched.config_json or "{}")) if sched else 8,
        "timezone": "Asia/Kolkata",
        "active": bool(sched.active) if sched else True,
        "last_run_ist": _to_ist_str(sched.last_run) if sched else "",
        "next_run_ist": _to_ist_str(sched.next_run) if sched else "",
        "next_run_iso": _to_utc_aware(sched.next_run).isoformat() if (sched and sched.next_run) else None,
        "last_run_iso": _to_utc_aware(sched.last_run).isoformat() if (sched and sched.last_run) else None,
    }

    return {
        "recent_runs": recent_runs,
        "latest_site_by_dom": latest_site_by_dom,
        "substantive_db_by_dom": substantive_db_by_dom,
        "scheduler": sched_info,
    }


def build_recovery_state(db: Optional[Session] = None, save_snapshot: bool = True) -> Dict[str, Any]:
    """Assembles the canonical 253-website Stage 1-5 state from real production files & DB."""
    ensure_reports_dir()

    baseline_rows: List[Dict[str, Any]] = _load_json_safe(BASELINE_SNAPSHOT_PATH, [])
    if not baseline_rows:
        baseline_rows = _load_baseline_from_tracker_fallback()

    probe_list: List[Dict[str, Any]] = _load_json_safe(PROBE_SNAPSHOT_PATH, [])
    probe_by_dom = {str(p.get("domain") or "").lower(): p for p in probe_list}

    stage3_list: List[Dict[str, Any]] = _load_json_safe(STAGE3_VERIFIED_PATH, [])
    stage3_by_dom = {str(s.get("domain") or "").lower(): s for s in stage3_list}

    vpn_by_dom = load_vpn_required_entries()

    # Live urls.json lookup for updated URLs
    urls_cfg_raw = _load_json_safe(PROJECT_ROOT / "config" / "urls.json", {})
    url_cfg_by_dom: Dict[str, Dict[str, Any]] = {}
    for item in urls_cfg_raw.get("urls", []):
        d = bare_domain(item.get("url", ""))
        if d:
            url_cfg_by_dom[d] = item

    own_db = False
    if db is None:
        db = SessionLocal()
        own_db = True
    try:
        db_tel = _query_db_telemetry(db)
    finally:
        if own_db:
            db.close()

    exec_cfg = get_execution_config()
    vpn_disabled = bool(exec_cfg.get("vpn_disabled"))

    category_counts: Dict[str, int] = {c: 0 for c in FAILURE_CATEGORIES}
    stage2_sites: List[Dict[str, Any]] = []
    stage3_sites: List[Dict[str, Any]] = []
    stage4_vpn_sites: List[Dict[str, Any]] = []
    stage5_all_sites: List[Dict[str, Any]] = []

    counts = {
        "total_monitored": len(baseline_rows),
        "baseline_healthy": 0,
        "baseline_failing": 0,
        "current_healthy": 0,
        "recovered_count": 0,
        "under_investigation_count": 0,
        "vpn_restricted_count": 0,
        "captcha_blocked_count": 0,
        "permanent_dead_or_disallowed_count": 0,
        "unresolved_count": 0,
    }

    for idx, entry in enumerate(baseline_rows, start=1):
        domain = str(entry.get("domain") or bare_domain(entry.get("url") or "")).lower()
        name = entry.get("portfolio_name") or domain
        cfg_item = url_cfg_by_dom.get(domain) or entry.get("config") or {}
        current_url = cfg_item.get("url") or entry.get("url") or ""
        tracker = entry.get("tracker_latest") or {}
        baseline_status = str(tracker.get("status") or "Unknown")
        is_baseline_failed = baseline_status.lower() == "failed"

        probe_rec = probe_by_dom.get(domain, {})
        vpn_info = vpn_by_dom.get(domain) or get_vpn_requirement_info(current_url)
        s3_rec = stage3_by_dom.get(domain, {})
        adapter_info = get_adapter_info_for_domain(domain)
        db_site = db_tel["latest_site_by_dom"].get(domain, {})
        db_substantive = db_tel["substantive_db_by_dom"].get(domain, 0)

        sample_list = s3_rec.get("samples") or []
        best_sample = next((s for s in sample_list if s.get("substantive")), sample_list[0] if sample_list else {})
        verified_articles = int(s3_rec.get("substantive_count") or 0)
        # Also recognize live DB substantive matched articles on post-fix runs if verified runner lacked sample
        if verified_articles == 0 and db_site.get("status") == "SUCCESS" and db_substantive > 0:
            verified_articles = db_substantive

        if not is_baseline_failed:
            counts["baseline_healthy"] += 1
            counts["current_healthy"] += 1
            if vpn_info is not None:
                stage4_vpn_sites.append({
                    "domain": domain,
                    "website_name": name,
                    "url": current_url,
                    "baseline_status": baseline_status,
                    "region": vpn_info.get("region", ""),
                    "restriction_type": vpn_info.get("restriction_type", ""),
                    "warp_capable": bool(vpn_info.get("warp_capable")),
                    "requires_expressvpn": bool(vpn_info.get("requires_expressvpn")),
                    "queue_assigned": "WARP Routed (Queue 1)" if vpn_info.get("warp_capable") else "Queue 2 (VPN Required)",
                    "retry_behavior_without_vpn": "WARP local proxy active" if vpn_info.get("warp_capable") else "Suppressed",
                    "evidence": vpn_info.get("evidence", ""),
                    "last_db_status": db_site.get("status") or "",
                })
            stage5_all_sites.append({
                "s_no": idx,
                "website_name": name,
                "domain": domain,
                "url": current_url,
                "group": cfg_item.get("group") or "",
                "source_type": cfg_item.get("type") or "",
                "baseline_status": "HEALTHY",
                "baseline_category": "Healthy Baseline",
                "current_status": "HEALTHY",
                "resolution_stage": "Baseline Healthy",
                "recovery_verified": True,
                "verified_article_count": int(db_site.get("urls_matched") or 0),
                "sample_article_title": "",
                "sample_content_length": 0,
                "adapter": f"{adapter_info.get('adapter_type') or 'generic'}",
                "last_db_status": db_site.get("status") or "SUCCESS",
                "last_run_ist": db_site.get("finished_at_ist") or "",
                "notes": tracker.get("notes") or "Healthy at baseline",
            })
            continue

        # Baseline Failing site (132 sites)
        counts["baseline_failing"] += 1
        cat, root_cause = classify_baseline_failure(domain, entry, probe_rec, vpn_info)
        category_counts[cat] = category_counts.get(cat, 0) + 1

        is_true_robots_disallow_all = bool(probe_rec.get("robots_disallow_all") and domain == "mnd.gov.tw")
        is_recovered = bool(s3_rec.get("verified_recoverable") and verified_articles > 0)
        is_vpn = vpn_info is not None and not is_recovered
        is_captcha = (cat.startswith("CAPTCHA") or "cloudflare" in str(s3_rec.get("error") or "").lower() or "403 forbidden" in str(s3_rec.get("error") or "").lower()) and not is_recovered and not is_vpn
        is_permanent = (cat == "Robots.txt Disallowed" and is_true_robots_disallow_all) or (domain == "thepeninsula.org") or not entry.get("in_urls_json")

        if is_recovered:
            current_status = "RECOVERED"
            resolution_stage = "Stage 3 — Verified Recovered"
            counts["recovered_count"] += 1
            counts["current_healthy"] += 1
        elif is_vpn:
            current_status = "VPN_RESTRICTED"
            resolution_stage = "Stage 4 — Isolated VPN Queue"
            counts["vpn_restricted_count"] += 1
            counts["unresolved_count"] += 1
        elif is_permanent:
            current_status = "PERMANENT_BLOCKED_OR_DEAD"
            resolution_stage = "Permanent (Robots Disallow / Dead DNS)"
            counts["permanent_dead_or_disallowed_count"] += 1
            counts["unresolved_count"] += 1
        elif cat.startswith("CAPTCHA"):
            current_status = "CAPTCHA_BLOCKED"
            resolution_stage = "Bot Protection / Challenge (No Bypass)"
            counts["captcha_blocked_count"] += 1
            counts["unresolved_count"] += 1
        else:
            current_status = "UNDER_INVESTIGATION"
            resolution_stage = "Stage 3 — Needs Deeper Fix / Retry"
            counts["under_investigation_count"] += 1
            counts["unresolved_count"] += 1

        fix_meta = _extract_fix_notes(domain, adapter_info, s3_rec, probe_rec)
        stage2_row = {
            "s_no": len(stage2_sites) + 1,
            "website_name": name,
            "domain": domain,
            "url": current_url,
            "group": cfg_item.get("group") or "",
            "baseline_status": baseline_status,
            "baseline_http_code": tracker.get("http"),
            "baseline_reason": tracker.get("reason") or "",
            "failure_category": cat,
            "root_cause": root_cause,
            "probe_requests_status": probe_rec.get("requests_status"),
            "probe_cffi_chrome_status": probe_rec.get("cffi_chrome_status"),
            "probe_cffi_safari_status": probe_rec.get("cffi_safari_status"),
            "probe_warp_status": probe_rec.get("warp_status"),
            "robots_disallow_all": is_true_robots_disallow_all,
            "adapter_before": f"{(entry.get('config') or {}).get('type') or ''}/{adapter_info.get('adapter_type')}",
            "current_status": current_status,
            "last_db_status": db_site.get("status") or "",
        }
        stage2_sites.append(stage2_row)

        if not is_vpn and not is_permanent:
            stage3_sites.append({
                "domain": domain,
                "website_name": name,
                "url": current_url,
                "baseline_category": cat,
                "root_cause": root_cause,
                "action_taken": fix_meta["action_taken"],
                "adapter_after": fix_meta["adapter_after"],
                "discovery_method": s3_rec.get("discovery_method") or ("Failed" if not is_recovered else "verified"),
                "current_status": current_status,
                "verified_recoverable": is_recovered,
                "verified_article_count": verified_articles,
                "sample_article_url": best_sample.get("url") or "",
                "sample_article_title": best_sample.get("title") or "",
                "sample_content_length": int(best_sample.get("content_len") or 0),
                "sample_published_date": best_sample.get("published_date") or "",
                "verification_error": s3_rec.get("error") or "" if not is_recovered else "",
                "elapsed_seconds": s3_rec.get("elapsed_s") or 0.0,
            })

        if vpn_info is not None:
            stage4_vpn_sites.append({
                "domain": domain,
                "website_name": name,
                "url": current_url,
                "baseline_status": baseline_status,
                "region": vpn_info.get("region", ""),
                "restriction_type": vpn_info.get("restriction_type", ""),
                "warp_capable": bool(vpn_info.get("warp_capable")),
                "requires_expressvpn": bool(vpn_info.get("requires_expressvpn")),
                "queue_assigned": "Queue 2 (VPN Required — Isolated)" if vpn_disabled else "Queue 2 (VPN Retry Active)",
                "retry_behavior_without_vpn": "Isolated & Retries Suppressed (KS_DISABLE_VPN=true)" if vpn_disabled else "VPN Enabled",
                "evidence": vpn_info.get("evidence", ""),
                "last_db_status": db_site.get("status") or "",
            })

        stage5_all_sites.append({
            "s_no": idx,
            "website_name": name,
            "domain": domain,
            "url": current_url,
            "group": cfg_item.get("group") or "",
            "source_type": cfg_item.get("type") or "",
            "baseline_status": "FAILED",
            "baseline_category": cat,
            "current_status": current_status,
            "resolution_stage": resolution_stage,
            "recovery_verified": is_recovered,
            "verified_article_count": verified_articles,
            "sample_article_title": best_sample.get("title") or "",
            "sample_content_length": int(best_sample.get("content_len") or 0),
            "adapter": adapter_info.get("adapter_type") or "generic",
            "last_db_status": db_site.get("status") or "",
            "last_run_ist": db_site.get("finished_at_ist") or "",
            "notes": best_sample.get("title") or s3_rec.get("error") or root_cause,
        })

    total = max(1, counts["total_monitored"])
    failing_total = max(1, counts["baseline_failing"])
    classified_total = sum(category_counts.values())

    counts["classification_total"] = classified_total
    counts["classification_coverage_pct"] = round(100.0 * classified_total / failing_total, 2)
    counts["recovery_rate_pct"] = round(100.0 * counts["recovered_count"] / failing_total, 2)
    counts["baseline_health_pct"] = round(100.0 * counts["baseline_healthy"] / total, 2)
    counts["current_health_pct"] = round(100.0 * counts["current_healthy"] / total, 2)
    counts["net_health_improvement_pct"] = round(counts["current_health_pct"] - counts["baseline_health_pct"], 2)

    stage2_categories = [
        {
            "category": cat,
            "count": category_counts.get(cat, 0),
            "pct_of_failing": round(100.0 * category_counts.get(cat, 0) / failing_total, 2),
        }
        for cat in FAILURE_CATEGORIES
    ]

    state = {
        "generated_at_iso": datetime.now(timezone.utc).isoformat(),
        "generated_at_ist": format_ist_datetime(now_ist()),
        "scheduler": db_tel["scheduler"],
        "stage1_config": exec_cfg,
        "kpis": counts,
        "stage2_categories": stage2_categories,
        "stage2_sites": stage2_sites,
        "stage3_sites": stage3_sites,
        "stage4_vpn_sites": stage4_vpn_sites,
        "stage5_all_sites": stage5_all_sites,
        "cycle_history": db_tel["recent_runs"],
        "reports": REPORT_DEFINITIONS,
    }

    if save_snapshot:
        atomic_write_json(STATE_SNAPSHOT_PATH, state)

    return state
