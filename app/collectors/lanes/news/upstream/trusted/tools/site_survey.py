"""
Phase 0 fingerprint survey (see plan.md).

Hits each URL in config/urls.json ONCE and records signals that let us decide,
per site, which adapter tier it belongs to: WordPress REST API, Quintype JSON
API, RSS/Atom/sitemap feed, or "no API -> needs an HTML spec / bespoke code".

Output: site_survey.json at repo root. Read-only network probing; no crawling,
no DB writes, no dependency on the FastAPI app.

Usage:
    python tools/site_survey.py
"""
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 12
RSS_PATHS = [
    "/feed", "/feed/", "/rss", "/rss.xml", "/rss2.xml",
    "/feeds/home", "/feeds/latest-news",
]


def _get(url, timeout=TIMEOUT, allow_redirects=True):
    try:
        return requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=allow_redirects)
    except requests.RequestException as exc:
        return exc


def _origin(url):
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def survey_one(entry):
    url = entry["url"]
    origin = _origin(url)
    result = {
        "url": url,
        "label": entry.get("label"),
        "group": entry.get("group"),
        "home_status": None,
        "home_error": None,
        "server_header": None,
        "cf_ray": None,
        "generator_meta": None,
        "wp_json_status": None,
        "wp_json_total": None,
        "quintype_status": None,
        "rss_found": [],
        "sitemap_status": None,
        "has_jsonld_newsarticle_sample": None,
        "search_form_present": None,
        "tier_guess": "unknown",
    }

    home = _get(url)
    if isinstance(home, Exception):
        result["home_error"] = type(home).__name__ + ": " + str(home)[:200]
        result["tier_guess"] = "unreachable"
        return result

    result["home_status"] = home.status_code
    result["server_header"] = home.headers.get("server")
    result["cf_ray"] = home.headers.get("cf-ray")
    html = home.text if home.status_code < 400 else ""

    gen = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', html, re.I)
    if gen:
        result["generator_meta"] = gen.group(1)[:120]

    if re.search(r'name=["\']s["\']|type=["\']search["\']|role=["\']search["\']', html, re.I):
        result["search_form_present"] = True

    if 'application-ld+json' in html.lower() or "NewsArticle" in html:
        result["has_jsonld_newsarticle_sample"] = "NewsArticle" in html

    # --- WordPress REST API ---
    wp = _get(urljoin(origin, "/wp-json/wp/v2/posts?per_page=1"))
    if isinstance(wp, Exception):
        result["wp_json_status"] = "error:" + type(wp).__name__
    else:
        result["wp_json_status"] = wp.status_code
        if wp.status_code == 200:
            try:
                result["wp_json_total"] = int(wp.headers.get("x-wp-total", "0"))
            except (TypeError, ValueError):
                pass

    # --- Quintype JSON API ---
    q = _get(urljoin(origin, "/api/v1/advanced-search?q=test&limit=1"))
    if isinstance(q, Exception):
        result["quintype_status"] = "error:" + type(q).__name__
    else:
        result["quintype_status"] = q.status_code

    # --- RSS/Atom feeds ---
    found_feeds = []
    alt = re.findall(
        r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]+href=["\']([^"\']+)',
        html, re.I,
    )
    for href in alt[:3]:
        found_feeds.append(urljoin(url, href))
    if not found_feeds:
        for path in RSS_PATHS:
            candidate = urljoin(origin, path)
            resp = _get(candidate, timeout=8)
            if not isinstance(resp, Exception) and resp.status_code == 200 and (
                "<rss" in resp.text[:500].lower() or "<feed" in resp.text[:500].lower()
            ):
                found_feeds.append(candidate)
                break
    result["rss_found"] = found_feeds

    # --- sitemap ---
    sm = _get(urljoin(origin, "/sitemap.xml"), timeout=8)
    if isinstance(sm, Exception):
        result["sitemap_status"] = "error:" + type(sm).__name__
    else:
        result["sitemap_status"] = sm.status_code

    # --- tier guess ---
    if result["wp_json_status"] == 200:
        result["tier_guess"] = "A1_wordpress"
    elif isinstance(result["wp_json_status"], int) and result["wp_json_status"] == 403 and (
        "cloudflare" in (result["server_header"] or "").lower()
        or result["cf_ray"]
        or "wordpress" in (result["generator_meta"] or "").lower()
    ):
        result["tier_guess"] = "A1_wordpress_blocked"
    elif result["quintype_status"] == 200:
        result["tier_guess"] = "A2_quintype"
    elif isinstance(result["quintype_status"], int) and result["quintype_status"] == 403:
        result["tier_guess"] = "A2_quintype_blocked"
    elif found_feeds:
        result["tier_guess"] = "A3_feed"
    elif result["home_status"] and result["home_status"] < 400:
        result["tier_guess"] = "B_declarative_or_C_bespoke"
    else:
        result["tier_guess"] = "unreachable"

    return result


def main():
    urls_path = REPO_ROOT / "config" / "urls.json"
    with open(urls_path, "r", encoding="utf-8") as fh:
        config = json.load(fh)

    entries = [e for e in config["urls"] if e["url"].startswith("http")]
    print(f"Surveying {len(entries)} sites...", file=sys.stderr)

    results = {}
    for i, entry in enumerate(entries, 1):
        print(f"[{i}/{len(entries)}] {entry['url']}", file=sys.stderr)
        r = survey_one(entry)
        results[entry["url"]] = r
        time.sleep(0.3)

    tier_counts = {}
    for r in results.values():
        tier_counts[r["tier_guess"]] = tier_counts.get(r["tier_guess"], 0) + 1

    output = {
        "surveyed_at_note": "run manually; no timestamp captured (Date.now unavailable in this harness)",
        "total_sites": len(entries),
        "tier_counts": tier_counts,
        "sites": results,
    }

    out_path = REPO_ROOT / "site_survey.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(output, fh, indent=2, ensure_ascii=False)

    print(f"\nWrote {out_path}", file=sys.stderr)
    print(json.dumps(tier_counts, indent=2), file=sys.stderr)


if __name__ == "__main__":
    main()
