"""
backend/failure_classifier.py

Dynamic failure code taxonomy, retry eligibility rules, and 6-Batch execution planner
derived purely from runtime telemetry and structured metadata in config/urls.json
(zero hardcoded domain names, site names, or IDs).
"""
from typing import Any, Dict, List, Optional


PERMANENT_NO_RETRY_CODES = frozenset({
    "CF_BLOCK",
    "HTTP_403",
    "HTTP_404",
    "HTTP_410",
    "ORIGIN_DEAD",
    "DNS_NXDOMAIN",
    "ROBOTS_DISALLOWED",
    "GEO_BLOCKED_NO_VPN",
    "SSL_ERROR",
})

TRANSIENT_RETRY_CODES = frozenset({
    "HTTP_429",
    "HTTP_5XX",
    "SOFT_TIMEOUT",
    "HARD_TIMEOUT",
    "CONNECTION_ERROR",
})


# Dynamic 6-Batch Execution Specification (merging Categories C + D into Batch 3)
BATCH_EXECUTION_TIERS: List[Dict[str, Any]] = [
    {
        "batch_num": 1,
        "batch_name": "Batch 1: Fast Core",
        "batch_short": "Fast Core",
        "category": "A",
        "categories": ["A"],
        "timeout_s": 120,
        "soft_stop_s": 100,
        "timeout_label": "120s / site",
        "concurrency": 8,
        "concurrency_label": "8 concurrent",
        "batch_cap_minutes": 12,
        "max_retries": 2,
        "backoff_seconds": [5, 10],
        "retry_policy": "max 2 (5s/10s transient only)",
        "purpose": "High-speed newsrooms & RSS/WordPress feeds delivering articles cleanly under ~45s",
    },
    {
        "batch_num": 2,
        "batch_name": "Batch 2: Normal Core",
        "batch_short": "Normal Core",
        "category": "B",
        "categories": ["B"],
        "timeout_s": 240,
        "soft_stop_s": 210,
        "timeout_label": "240s / site",
        "concurrency": 6,
        "concurrency_label": "6 concurrent",
        "batch_cap_minutes": 18,
        "max_retries": 2,
        "backoff_seconds": [5, 15],
        "retry_policy": "max 2 (5s/15s transient only)",
        "purpose": "Standard portals and multi-section websites averaging ~1–2 minutes",
    },
    {
        "batch_num": 3,
        "batch_name": "Batch 3: Slow & Heavy Tail",
        "batch_short": "Slow & Heavy Tail",
        "category": "C",
        "categories": ["C", "D"],
        "timeout_s": 600,
        "soft_stop_s": 560,
        "timeout_label": "360s–600s / site",
        "concurrency": 4,
        "concurrency_label": "3–4 concurrent",
        "batch_cap_minutes": 65,
        "max_retries": 1,
        "backoff_seconds": [15, 20],
        "retry_policy": "max 1 (15s/20s transient only)",
        "purpose": "Large international archives, slow endpoints, and headless JS/SPA websites (Cat C+D)",
    },
    {
        "batch_num": 4,
        "batch_name": "Batch 4: Clean Empty Sweep",
        "batch_short": "Clean Empty Sweep",
        "category": "G",
        "categories": ["G"],
        "timeout_s": 90,
        "soft_stop_s": 75,
        "timeout_label": "90s / site",
        "concurrency": 6,
        "concurrency_label": "6 concurrent",
        "batch_cap_minutes": 6,
        "max_retries": 0,
        "backoff_seconds": [],
        "retry_policy": "0 retries on clean EMPTY",
        "purpose": "Healthy HTTP 200 sources that publish infrequently or have 0 new articles",
    },
    {
        "batch_num": 5,
        "batch_name": "Batch 5: Blocked / Dead Fail-Fast",
        "batch_short": "Blocked / Dead Fail-Fast",
        "category": "F",
        "categories": ["F"],
        "timeout_s": 60,
        "soft_stop_s": 50,
        "timeout_label": "60s / site",
        "concurrency": 4,
        "concurrency_label": "4 concurrent",
        "batch_cap_minutes": 10,
        "max_retries": 0,
        "backoff_seconds": [],
        "retry_policy": "0 retries (fail-fast)",
        "purpose": "Cloudflare/WAF blocked, 403/404, robots-disallowed, DNS/origin-dead sites isolated at 60s",
    },
    {
        "batch_num": 6,
        "batch_name": "Batch 6: Unstable / Bounded Triage",
        "batch_short": "Unstable / Bounded Triage",
        "category": "E",
        "categories": ["E"],
        "timeout_s": 300,
        "soft_stop_s": 260,
        "timeout_label": "300s / site",
        "concurrency": 5,
        "concurrency_label": "5 concurrent",
        "batch_cap_minutes": 60,
        "max_retries": 2,
        "backoff_seconds": [10, 20],
        "retry_policy": "max 2 (10s/20s exp backoff)",
        "purpose": "Intermittent/flaky portals protected by <=20-link depth-1 cap & 5-article micro-commits",
    },
]

_CAT_C_SPEC: Dict[str, Any] = {
    **BATCH_EXECUTION_TIERS[2],
    "category": "C",
    "timeout_s": 360,
    "soft_stop_s": 320,
    "timeout_label": "360s / site",
    "concurrency": 4,
    "concurrency_label": "4 concurrent",
    "backoff_seconds": [15],
}

_CAT_D_SPEC: Dict[str, Any] = {
    **BATCH_EXECUTION_TIERS[2],
    "category": "D",
    "timeout_s": 600,
    "soft_stop_s": 560,
    "timeout_label": "600s / site",
    "concurrency": 3,
    "concurrency_label": "3 concurrent",
    "backoff_seconds": [20],
}

TIER_BY_CATEGORY: Dict[str, Dict[str, Any]] = {
    "A": BATCH_EXECUTION_TIERS[0],
    "B": BATCH_EXECUTION_TIERS[1],
    "C": _CAT_C_SPEC,
    "D": _CAT_D_SPEC,
    "G": BATCH_EXECUTION_TIERS[3],
    "F": BATCH_EXECUTION_TIERS[4],
    "E": BATCH_EXECUTION_TIERS[5],
}

BATCH_BY_NUM: Dict[int, Dict[str, Any]] = {b["batch_num"]: b for b in BATCH_EXECUTION_TIERS}


def classify_failure_code(
    error_msg: Optional[str],
    status_code: Optional[int] = None,
    html: Optional[str] = None,
    urls_discovered: int = 0,
    matched: int = 0,
) -> str:
    """
    Maps any transport/HTTP/challenge/timeout failure into a strict standardized code.
    Never masks seed errors as EMPTY.
    """
    msg = (error_msg or "").strip()
    low = msg.lower()
    html_low = (html or "")[:8000].lower()

    if matched > 0 and ("soft_timeout" in low or "soft_stop" in low or "soft deadline" in low):
        return "PARTIAL_SUCCESS"

    if status_code == 451 or "geo_blocked_no_vpn" in low or "geo-block" in low or "not available in your country" in html_low or "vpn required" in low or "egress" in low:
        return "GEO_BLOCKED_NO_VPN"

    if "origin_dead" in low or "origin dead" in low or status_code == 410 or "410 gone" in low or "connection refused" in low or "econnrefused" in low:
        return "ORIGIN_DEAD"

    if status_code == 404 or "http 404" in low or "404 client error" in low:
        return "HTTP_404"

    if "robots" in low and "disallow" in low:
        return "ROBOTS_DISALLOWED"

    if (
        "nameresolutionerror" in low
        or "name or service not known" in low
        or "nxdomain" in low
        or "err_name_not_resolved" in low
        or "failed to resolve" in low
        or "getaddrinfo failed" in low
        or "dns_nxdomain" in low
    ):
        return "DNS_NXDOMAIN"

    if (
        "cloudflare" in low
        or "turnstile" in low
        or "cf_block" in low
        or "cf-mitigated" in low
        or "cf-ray" in low
        or "captcha" in low
        or "just a moment" in html_low
        or "attention required" in html_low
    ):
        return "CF_BLOCK"

    if status_code == 403 or "http 403" in low or "403 client error" in low or "forbidden" in low:
        return "HTTP_403"

    if status_code == 429 or "429" in low or "too many requests" in low:
        return "HTTP_429"

    if (
        "sslcertverificationerror" in low
        or "certificate verify failed" in low
        or "curl: (60)" in low
        or "ssl_error" in low
        or "self signed certificate" in low
        or "ssl: " in low
    ):
        return "SSL_ERROR"

    if "soft_timeout" in low or "soft_stop" in low or "soft deadline" in low:
        return "SOFT_TIMEOUT"

    if "exceeded" in low and ("budget" in low or "timeout" in low) or "futurestimeout" in low or "hard_timeout" in low:
        return "HARD_TIMEOUT"

    if status_code and status_code >= 500 or any(c in low for c in ("http 500", "http 502", "http 503", "http 504", "502 bad gateway", "503 service unavailable")):
        return "HTTP_5XX"

    if "timeout" in low or "timed out" in low or "connecttimeout" in low or "readtimeout" in low:
        return "HARD_TIMEOUT"

    if msg:
        return "CONNECTION_ERROR"

    if urls_discovered == 0 and matched == 0:
        return "CLEAN_EMPTY"

    return "CLEAN_EMPTY"


def is_code_retryable(code: str, error_msg: Optional[str] = None) -> bool:
    """True only for genuinely transient failures; strictly False for permanent/fail-fast errors."""
    if code in PERMANENT_NO_RETRY_CODES or code == "CLEAN_EMPTY":
        return False
    if code in TRANSIENT_RETRY_CODES:
        return True
    if error_msg:
        c2 = classify_failure_code(error_msg)
        return c2 in TRANSIENT_RETRY_CODES
    return False


def resolve_site_tier(
    site_meta: Optional[Dict[str, Any]] = None,
    historical_durations: Optional[List[float]] = None,
    historical_statuses: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Dynamically determines execution tier (Batches 1-6) from config metadata
    and historical database telemetry without hardcoding any domains or IDs.
    """
    meta = site_meta or {}
    cat = (meta.get("category") or "").strip().upper()
    if cat in TIER_BY_CATEGORY:
        return dict(TIER_BY_CATEGORY[cat])

    access = (meta.get("access_status") or "").strip().upper()
    net_flag = (meta.get("network_flag") or "").strip().upper()
    render_mode = (meta.get("render_mode") or "http").strip().lower()

    if (
        net_flag == "GEO_BLOCKED_NO_VPN"
        or access in ("BLOCKED", "DEAD", "GEO_BLOCKED_NO_VPN", "CF_BLOCK", "HTTP_403", "HTTP_404", "ORIGIN_DEAD", "DNS_NXDOMAIN", "ROBOTS_DISALLOWED")
    ):
        return dict(TIER_BY_CATEGORY["F"])
    if access == "CLEAN_EMPTY":
        return dict(TIER_BY_CATEGORY["G"])

    statuses = historical_statuses or []
    durs = [float(d) for d in (historical_durations or []) if d is not None]
    fail_cnt = sum(1 for s in statuses if s == "FAILED")
    succ_cnt = sum(1 for s in statuses if s in ("SUCCESS", "PARTIAL_SUCCESS"))
    empty_cnt = sum(1 for s in statuses if s in ("EMPTY", "STALE"))
    max_d = max(durs) if durs else 0.0
    avg_d = (sum(durs) / len(durs)) if durs else 0.0

    if fail_cnt >= 2 and succ_cnt >= 1:
        return dict(TIER_BY_CATEGORY["E"])
    if statuses and fail_cnt == len(statuses):
        return dict(TIER_BY_CATEGORY["F"])
    if statuses and empty_cnt == len(statuses) and succ_cnt == 0:
        return dict(TIER_BY_CATEGORY["G"])
    if render_mode == "playwright" or max_d > 320 or avg_d > 240:
        return dict(TIER_BY_CATEGORY["D"])
    if max_d > 160 or avg_d > 110:
        return dict(TIER_BY_CATEGORY["C"])
    if avg_d > 45 or max_d > 80:
        return dict(TIER_BY_CATEGORY["B"])
    return dict(TIER_BY_CATEGORY["A"])


def extract_applied_optimizations(site_meta: Optional[Dict[str, Any]]) -> List[str]:
    """Derives clear human-readable applied fix badges purely from config/urls.json metadata."""
    meta = site_meta or {}
    badges: List[str] = []
    if meta.get("previous_url") and meta.get("previous_url") != meta.get("url"):
        badges.append("Seed URL Repaired")
    if meta.get("adapter_override") or meta.get("previous_adapter"):
        adp = (meta.get("adapter") or "").lower()
        if adp == "feed":
            badges.append("RSS Feed Switched")
        elif adp:
            badges.append(f"Adapter: {adp}")
    ssl_mode = (meta.get("ssl_mode") or "strict").lower()
    if ssl_mode == "http1":
        badges.append("SSL HTTP/1.1 Fix")
    elif ssl_mode in ("relaxed", "http_fallback"):
        badges.append("SSL Fixed")
    if (meta.get("render_mode") or "").lower() == "playwright" or meta.get("render_js"):
        badges.append("Headless JS Mode")
    if meta.get("prev_vpn_unlocked"):
        badges.append("Direct No-VPN Verified")
    if (meta.get("category") or "").upper() == "F" or (meta.get("access_status") or "").upper() in ("BLOCKED", "DEAD"):
        badges.append("60s Fail-Fast Isolated")
    return badges


def build_human_reason_summary(
    status: str,
    failure_class: Optional[str] = None,
    site_meta: Optional[Dict[str, Any]] = None,
    duration_sec: Optional[int] = None,
    soft_stop_sec: Optional[int] = None,
    timeout_sec: Optional[int] = None,
    new_articles: int = 0,
    updated_articles: int = 0,
    duplicates: int = 0,
    error_message: Optional[str] = None,
) -> str:
    """Produces a concise plain-English explanation for why a website succeeded, was empty, or failed."""
    st = (status or "").upper()
    fc = (failure_class or "").upper()
    meta = site_meta or {}
    ssl_mode = (meta.get("ssl_mode") or "strict").lower()
    adp = (meta.get("adapter") or "").lower()
    t_lim = timeout_sec or meta.get("proposed_timeout_s") or 60

    if st in ("RUNNING",):
        return "Actively crawling in current batch..."
    if st in ("PENDING", "NOT YET EXECUTED"):
        return f"Queued for Batch {meta.get('batch_num') or resolve_site_tier(meta)['batch_num']} execution ({t_lim}s budget)."

    if st == "PARTIAL_SUCCESS":
        stop_at = soft_stop_sec or meta.get("soft_stop_s") or duration_sec or t_lim
        saved = max(new_articles + updated_articles, 0)
        return f"Soft-stopped at {stop_at}s after saving {saved} article(s)."

    if st in ("SUCCESS", "COMPLETED", "PASS — ARTICLES COLLECTED"):
        parts: List[str] = []
        if ssl_mode == "http1":
            parts.append("SSL HTTP/1.1 mode applied — healthy")
        elif ssl_mode in ("relaxed", "http_fallback"):
            parts.append("SSL fix applied — healthy")
        elif meta.get("previous_url"):
            parts.append("Repaired seed URL — healthy")
        elif adp == "feed" and (meta.get("adapter_override") or meta.get("previous_adapter")):
            parts.append("HTTP 200 RSS feed switched — healthy")

        counts = []
        if new_articles > 0:
            counts.append(f"{new_articles} new")
        if updated_articles > 0:
            counts.append(f"{updated_articles} updated")
        if duplicates > 0:
            counts.append(f"{duplicates} duplicates skipped")
        count_txt = ", ".join(counts) if counts else "articles collected"

        if parts:
            return f"{parts[0]} ({count_txt})."
        return f"Collected cleanly ({count_txt})."

    if st in ("EMPTY", "STALE", "NO_NEW_ARTICLES"):
        if duplicates > 0:
            return f"HTTP 200 — all {duplicates} discovered URL(s) already exist unchanged (duplicates)."
        if ssl_mode == "http1":
            return "SSL HTTP/1.1 mode applied — no new articles published in this window (HTTP 200)."
        return "No new articles published in this window (HTTP 200)."

    # Failure reasons mapped to human-readable diagnostics
    if fc == "CF_BLOCK":
        return f"Cloudflare / anti-bot 403 block — isolated at {t_lim}s."
    if fc == "HTTP_403":
        return f"HTTP 403 Access Forbidden — isolated fail-fast at {t_lim}s."
    if fc == "HTTP_404":
        return f"Seed URL returned HTTP 404 Not Found — isolated at {t_lim}s."
    if fc == "ORIGIN_DEAD" or fc == "HTTP_410":
        return f"Origin dead / server unreachable (HTTP 410 / refused) — isolated at {t_lim}s."
    if fc == "DNS_NXDOMAIN":
        return f"DNS resolution failed (NXDOMAIN) — isolated at {t_lim}s."
    if fc == "ROBOTS_DISALLOWED":
        return f"Blocked by site robots.txt policy — isolated at {t_lim}s."
    if fc == "SSL_ERROR":
        return f"TLS/SSL handshake failure — isolated at {t_lim}s."
    if fc == "GEO_BLOCKED_NO_VPN":
        return f"Geo-restricted origin unavailable from direct server egress — isolated at {t_lim}s."
    if fc == "HTTP_429":
        return f"Rate limited (HTTP 429) — bounded backoff applied."
    if fc == "HTTP_5XX":
        return f"Remote server HTTP 5xx error — transient retry applied."
    if fc == "SOFT_TIMEOUT":
        return f"Reached soft deadline ({soft_stop_sec or duration_sec or t_lim}s) with 0 new articles."
    if fc == "HARD_TIMEOUT":
        return f"Exceeded {duration_sec or t_lim}s time limit — bounded fail-safe stopped."
    if error_message:
        clean_err = error_message.strip()
        if clean_err.startswith("[") and "]" in clean_err:
            clean_err = clean_err.split("]", 1)[1].strip()
        return clean_err[:180]
    return "Crawl attempt failed during execution."
