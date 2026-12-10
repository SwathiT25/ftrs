#!/usr/bin/env python3
"""
M2 Third Set 185 Websites — Full Fresh Re-Validation Script
===========================================================
Stage 1: Fix individual adapter JSON files (convert dict→list format)
Stage 2: Validate all 55 new eligible candidates + re-test 30 NEEDS_REVIEW
Stage 3: Produce final JSON results for Excel/report generation
"""

import json
import sys
import os
import time
import socket
import threading
import traceback
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

# Add project root to path
project_root = Path("/home/pazil/website-scraper")
sys.path.insert(0, str(project_root))
os.chdir(project_root)

VENV_PYTHON = str(project_root / ".venv/bin/python")
OUTPUT_DIR = project_root / "output" / "revalidation_185"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# ============================================================
# STAGE 1: Fix individual adapter files (dict -> list format)
# ============================================================

ADAPTERS_DIR = project_root / "config" / "site_adapters"

INDIVIDUAL_ADAPTER_FILES = [
    "channel24bd_tv.json",
    "narinjara_com.json",
    "popularmyanmar_com.json",
    "myanmar_now_org_en.json",
    "myanmar_now_org_mm.json",
    "thedailystar_com.json",
]

print("=" * 70)
print("STAGE 1: Fixing individual adapter files (dict -> list format)")
print("=" * 70)

fixed_domains = []
for fname in INDIVIDUAL_ADAPTER_FILES:
    fpath = ADAPTERS_DIR / fname
    if not fpath.exists():
        print(f"  MISSING: {fname}")
        continue
    with open(fpath) as f:
        data = json.load(f)
    if isinstance(data, list):
        print(f"  OK (already list): {fname}")
        continue
    # It's a dict — wrap in list
    backup_path = fpath.with_suffix(".json.bak")
    import shutil
    shutil.copy2(fpath, backup_path)
    with open(fpath, "w") as f:
        json.dump([data], f, indent=2, ensure_ascii=False)
    domain = data.get("domain", "unknown")
    fixed_domains.append(domain)
    print(f"  FIXED: {fname} -> [{{'domain': '{domain}', 'adapter': '{data.get('adapter', '?')}'}}]")

print(f"\nFixed {len(fixed_domains)} adapter files: {fixed_domains}")

# Reload registry to verify
from backend.adapters.registry import get_adapter_for_domain, get_adapter_info_for_domain

print("\nVerifying registry after fix:")
for domain in ["narinjara.com", "popularmyanmar.com", "myanmar-now.org", "channel24bd.tv", "thedailystar.net"]:
    info = get_adapter_info_for_domain(domain)
    status = "REGISTERED" if info["has_adapter"] else "MISSING"
    print(f"  {domain}: {status} -> adapter_type={info['adapter_type']}, class={info['adapter_class']}, valid={info['is_valid']}")

print()

# ============================================================
# STAGE 2: Build test target list
# ============================================================

print("=" * 70)
print("STAGE 2: Building validation target list")
print("=" * 70)

with open("/tmp/185_reconciled_full.json") as f:
    all_items = json.load(f)

# Target 1: All 55 new eligible candidates (must have a fresh status)
new_eligible = [
    i for i in all_items
    if i.get("inventory_category") == "NEW_ELIGIBLE" and i.get("duplicate_of_sno") is None
]

# Target 2: NEEDS_REVIEW items from already-configured (21 of them)
needs_review_configured = [
    i for i in all_items
    if i.get("inventory_category") == "ALREADY_CONFIGURED"
    and i.get("validation_category") == "NEEDS_REVIEW"
    and i.get("duplicate_of_sno") is None
]

print(f"New eligible candidates: {len(new_eligible)}")
print(f"Already-configured NEEDS_REVIEW: {len(needs_review_configured)}")
print(f"Total to test: {len(new_eligible) + len(needs_review_configured)}")

# ============================================================
# STAGE 3: Import validation function
# ============================================================

from backend.services.website_setup_service import validate_new_website

# Map internal status to our 4-status scheme
STATUS_MAP = {
    "PASS": "PASSED",
    "SUPPORTED": "PASSED",
    "BLOCKED": "BLOCKED",
    "UNSUPPORTED": "BLOCKED",
    "FAILED": "FAILED",
    "TEMPORARY_ERROR": "FAILED",
    "NEEDS_REVIEW": "NEEDS_REVIEW",   # will be forced to FAILED or remediated
    "ADDITIONAL_CONFIGURATION_REQUIRED": "NEEDS_REVIEW",
    "NO_ARTICLE_FOUND": "NO_ARTICLE_FOUND",
}

FOUR_STATUS_REMAP = {
    # NEEDS_REVIEW with NO_ARTICLES_DISCOVERED diag -> NO_ARTICLE_FOUND
    # NEEDS_REVIEW with SELECTORS_REQUIRED diag -> FAILED (selectors missing = not extractable yet)
    "NEEDS_REVIEW": "FAILED",   # default fallback
}

def map_to_four_status(raw_status, diag_code, has_adapter=False):
    """Map to strict 4-status: PASSED, FAILED, BLOCKED, NO_ARTICLE_FOUND."""
    s = raw_status.upper() if raw_status else ""
    d = diag_code.upper() if diag_code else ""

    if s in ("PASS", "SUPPORTED"):
        return "PASSED"
    if s in ("BLOCKED", "UNSUPPORTED") and "SSRF" in d:
        return "BLOCKED"
    if s == "BLOCKED" or (s == "UNSUPPORTED" and "BOT" in d):
        return "BLOCKED"
    if s == "TEMPORARY_ERROR" or s == "FAILED":
        return "FAILED"
    if s in ("NEEDS_REVIEW", "ADDITIONAL_CONFIGURATION_REQUIRED"):
        if "NO_ARTICLES" in d:
            return "NO_ARTICLE_FOUND"
        if "SELECTORS_REQUIRED" in d and has_adapter:
            # Has adapter but still selectors required during basic validate — treat as FAILED
            return "FAILED"
        if "SELECTORS_REQUIRED" in d:
            return "FAILED"
        return "NO_ARTICLE_FOUND"
    return "FAILED"


def normalize_url(raw_url):
    """Normalize raw_url to a testable https:// URL."""
    if not raw_url:
        return None
    raw_url = str(raw_url).strip()
    if raw_url.startswith("http://") or raw_url.startswith("https://"):
        return raw_url
    if raw_url.startswith("www."):
        return "https://" + raw_url
    if "." in raw_url:
        return "https://" + raw_url
    return None


def validate_site(item):
    """Run validate_new_website for one item. Returns result dict."""
    sno = item["sno"]
    name = item.get("name", "")
    domain = item.get("domain", "")
    raw_url = item.get("raw_url", "")
    configured_id = item.get("configured_id")
    inventory_cat = item.get("inventory_category", "")

    test_url = normalize_url(raw_url)
    if not test_url:
        # Try domain-based URL
        test_url = f"https://{domain}/"

    print(f"  [S.NO {sno}] Testing: {test_url} ...")
    t0 = time.time()
    
    try:
        result = validate_new_website(url=test_url, label=name)
    except Exception as exc:
        elapsed = round(time.time() - t0, 2)
        print(f"    ERROR: {exc}")
        return {
            "sno": sno,
            "name": name,
            "domain": domain,
            "raw_url": raw_url,
            "test_url": test_url,
            "inventory_category": inventory_cat,
            "configured_id": configured_id,
            "raw_status": "FAILED",
            "diagnostic_code": "EXCEPTION",
            "failure_reason": str(exc),
            "final_status": "FAILED",
            "urls_discovered": 0,
            "articles_extracted": 0,
            "discovery_method": None,
            "adapter_detected": None,
            "sample_article": None,
            "duration_seconds": elapsed,
            "validation_id": None,
            "error": str(exc),
        }

    elapsed = round(time.time() - t0, 2)
    raw_status = result.get("validation_status") or result.get("standard_status") or result.get("status", "FAILED")
    diag = result.get("diagnostic_info", {})
    diag_code = diag.get("code", "")
    
    # Check if site has an adapter
    from backend.adapters.registry import has_adapter_config
    has_adapter = has_adapter_config(domain)
    
    final_status = map_to_four_status(raw_status, diag_code, has_adapter)
    
    sample_article = result.get("extracted_sample_article") or (result.get("sample_articles") or [None])[0]
    
    print(f"    -> raw={raw_status}, diag={diag_code}, final={final_status}, urls={result.get('discovered_urls_count',0)}, elapsed={elapsed}s")

    return {
        "sno": sno,
        "name": name,
        "domain": domain,
        "raw_url": raw_url,
        "test_url": test_url,
        "inventory_category": inventory_cat,
        "configured_id": configured_id,
        "raw_status": raw_status,
        "diagnostic_code": diag_code,
        "failure_reason": diag.get("reason", ""),
        "final_status": final_status,
        "urls_discovered": result.get("discovered_urls_count", 0),
        "articles_extracted": 1 if sample_article else 0,
        "discovery_method": result.get("discovery_method"),
        "adapter_detected": result.get("adapter_name") or result.get("adapter_type"),
        "sample_article": sample_article,
        "duration_seconds": elapsed,
        "validation_id": result.get("validation_id"),
        "error": None,
    }


# ============================================================
# STAGE 4: Run validation with thread pool
# ============================================================

print("\n" + "=" * 70)
print("STAGE 4: Running fresh validation tests")
print("=" * 70)

all_targets = new_eligible + needs_review_configured
results = []
lock = threading.Lock()
start_time = time.time()

print(f"\nTesting {len(all_targets)} sites with max 4 parallel threads...")

TIMEOUT_SECONDS = 45  # generous per-site timeout

with ThreadPoolExecutor(max_workers=4) as executor:
    futures = {executor.submit(validate_site, item): item for item in all_targets}
    for i, future in enumerate(as_completed(futures)):
        item = futures[future]
        try:
            r = future.result(timeout=TIMEOUT_SECONDS)
        except Exception as exc:
            r = {
                "sno": item["sno"],
                "name": item.get("name", ""),
                "domain": item.get("domain", ""),
                "raw_url": item.get("raw_url", ""),
                "test_url": "",
                "inventory_category": item.get("inventory_category", ""),
                "configured_id": item.get("configured_id"),
                "raw_status": "FAILED",
                "diagnostic_code": "THREAD_TIMEOUT",
                "failure_reason": f"Thread timed out: {exc}",
                "final_status": "FAILED",
                "urls_discovered": 0,
                "articles_extracted": 0,
                "discovery_method": None,
                "adapter_detected": None,
                "sample_article": None,
                "duration_seconds": TIMEOUT_SECONDS,
                "validation_id": None,
                "error": str(exc),
            }
        with lock:
            results.append(r)
            print(f"  Progress: {len(results)}/{len(all_targets)}")

total_elapsed = round(time.time() - start_time, 1)
print(f"\nAll {len(results)} validations complete in {total_elapsed}s")

# Save raw results
raw_results_path = OUTPUT_DIR / "fresh_validation_results.json"
with open(raw_results_path, "w") as f:
    json.dump(results, f, indent=2, default=str)
print(f"Saved raw results: {raw_results_path}")

# ============================================================
# STAGE 5: Summary
# ============================================================

print("\n" + "=" * 70)
print("STAGE 5: Results summary")
print("=" * 70)

from collections import defaultdict

by_status = defaultdict(list)
for r in results:
    by_status[r["final_status"]].append(r)

print(f"\n{'Status':<20} {'Count':>6}  {'Sites'}")
print("-" * 70)
for status in ["PASSED", "FAILED", "BLOCKED", "NO_ARTICLE_FOUND"]:
    sites = by_status.get(status, [])
    names = ", ".join(f"S.NO{s['sno']}({s['domain']})" for s in sorted(sites, key=lambda x: x["sno"]))
    print(f"{status:<20} {len(sites):>6}  {names}")

print(f"\n{'TOTAL':<20} {len(results):>6}")

new_eligible_sno = {i["sno"] for i in new_eligible}

print("\n--- NEW ELIGIBLE CANDIDATES breakdown ---")
for status in ["PASSED", "FAILED", "BLOCKED", "NO_ARTICLE_FOUND"]:
    sites = [r for r in by_status.get(status, []) if r["sno"] in new_eligible_sno]
    if sites:
        print(f"  {status}: {len(sites)}")
        for s in sorted(sites, key=lambda x: x["sno"]):
            print(f"    S.NO {s['sno']}: {s['domain']} ({s.get('failure_reason','')[:60]})")

print("\n--- NEEDS_REVIEW (configured) re-test results ---")
nr_sno = {i["sno"] for i in needs_review_configured}
for status in ["PASSED", "FAILED", "BLOCKED", "NO_ARTICLE_FOUND"]:
    sites = [r for r in by_status.get(status, []) if r["sno"] in nr_sno]
    if sites:
        print(f"  {status}: {len(sites)}")
        for s in sorted(sites, key=lambda x: x["sno"]):
            print(f"    S.NO {s['sno']}: {s['domain']}")

print(f"\nResults saved to: {raw_results_path}")
print("Done.")
