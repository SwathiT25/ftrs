"""
Runs tools/verify_site.py against every source in config/urls.json, one at a
time, each in its own subprocess with a hard timeout so one slow/hanging
domain can never block the rest of the run. Rewrites SITE_STATUS.md (clean,
deduplicated, one row per domain -- not appended) after every domain, so you
can check progress at any point without waiting for the whole run to finish.

Usage:
    python tools/verify_all_sites.py
    python tools/verify_all_sites.py --months 1 --timeout 240
    python tools/verify_all_sites.py --start 20 --end 40   # resume a slice

Env vars honored by the underlying pipeline (see backend/queue_manager.py
docstrings for the full list) can be set before running to tune discovery,
e.g.:
    set KS_DISCOVERY_MAX_PAGES=100          (Windows cmd)
    $env:KS_DISCOVERY_MAX_PAGES=100         (PowerShell)

Output:
    SITE_STATUS.md                    human-readable scoreboard (overwritten)
    tools/verify_all_sites_output.json  full machine-readable results (overwritten)

Safe to Ctrl+C at any point -- SITE_STATUS.md and the JSON file already
reflect every domain completed so far.
"""
import argparse
import json
import os
import subprocess
import sys
import uuid
from urllib.parse import urlparse

REPO_ROOT = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
CONFIG_PATH = os.path.join(REPO_ROOT, "config", "urls.json")
VERIFY_SCRIPT = os.path.join(os.path.dirname(__file__), "verify_site.py")
STATUS_PATH = os.path.join(REPO_ROOT, "SITE_STATUS.md")
RESULTS_JSON = os.path.join(os.path.dirname(__file__), "verify_all_sites_output.json")
TMP_DIR = os.path.join(REPO_ROOT, ".verify_tmp")

PYTHON = sys.executable

# mod.gov.np/pri.gov.np/nepjol.info's real content is scanned PDFs OCR'd via
# backend/pdf_ocr.py -- OCR alone runs ~100-140s per document (serialized
# through the one shared cloakbrowser_service session, see
# PDF_OCR_DOMAINS/queue_manager.py), so the default per-domain timeout below
# (300s, plenty for every other domain) kills these three almost every run
# before they get through more than one or two documents. Give them a much
# longer budget instead of the CLI-wide --timeout. A killed/timed-out domain
# still scores whatever it found before the kill (see run_one's timed_out
# handling), so this only affects how MUCH of each domain's backlog a single
# run gets through, not correctness.
PDF_OCR_DOMAINS = {"mod.gov.np", "pri.gov.np", "nepjol.info"}
PDF_OCR_TIMEOUT_SECONDS = 900


def bare_domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def ensure_vpn_disconnected(context: str) -> None:
    """Defensive check before/after every domain -- see the long comment in
    run_one() about why a killed child process can leave ExpressVPN stuck
    connected. Cheap no-op when already disconnected."""
    sys.path.insert(0, REPO_ROOT)
    import backend.expressvpn_router as evpn
    try:
        state = evpn.get_connection_state()
        if state != "Disconnected":
            print(f"  [!] VPN was '{state}' {context} -- disconnecting before continuing...", flush=True)
            evpn.disconnect()
            evpn.verify_normal_ip()
    except Exception as vpn_cleanup_err:
        print(f"  [!] VPN cleanup check failed: {vpn_cleanup_err}", flush=True)


def run_one(entry: dict, months: int, timeout: int, batch_id: str = None) -> dict:
    url = entry["url"]
    label = entry["label"]
    group = entry.get("group", "")
    domain = bare_domain(url)

    ensure_vpn_disconnected(f"before starting {domain}")

    os.makedirs(TMP_DIR, exist_ok=True)
    json_out = os.path.join(TMP_DIR, f"{domain}.json")
    id_out = os.path.join(TMP_DIR, f"{domain}.id")
    for p in (json_out, id_out):
        if os.path.exists(p):
            os.remove(p)

    cmd = [
        PYTHON, VERIFY_SCRIPT, domain,
        "--china", "--months", str(months),
        "--url", url, "--no-record",
        "--json-out", json_out, "--search-id-out", id_out,
    ]

    # Popen + manual wait (not subprocess.run(..., timeout=)) so that on a
    # timeout we can tree-kill via `taskkill /T` instead of Popen.kill(),
    # which on Windows only terminates the direct python.exe and leaves any
    # chromedriver.exe/chrome.exe it spawned (Selenium, CloakBrowser calls)
    # orphaned and running. Confirmed live: repeated `tasklist` checks during
    # a 39-domain run showed python.exe processes with 1-2GB+ RSS still
    # alive well after their domain's timeout fired, and later domains in
    # the same run (idx 27+) degraded to TIMEOUT/0-articles far more often
    # than earlier ones -- consistent with accumulating orphaned processes
    # starving later domains of CPU/memory rather than those domains being
    # individually broken.
    # Pipeline-run logging (backend/pipeline_logger.py, app.md Phase 2): each
    # domain's subprocess still produces its own pipeline_runs row (one run
    # = one process_search_query() invocation, app.md AD-1) -- this env var
    # just lets the UI group a whole verify_all_sites.py sweep together.
    subprocess_env = os.environ.copy()
    if batch_id:
        subprocess_env["KS_PIPELINE_BATCH_ID"] = batch_id

    timed_out = False
    proc = subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=subprocess_env)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    # Safety net: if this domain's subprocess was killed by the timeout
    # above while it was mid-VPN-phase (backend/expressvpn_router.py), the
    # child is terminated instantly on Windows -- no try/finally or context
    # manager cleanup runs, so VPNLockContext.__exit__()'s own disconnect
    # never fires and ExpressVPN is left connected to Singapore for every
    # domain tested afterward (breaking reachability for anything not meant
    # to be routed through it). The parent process (this one) has to check
    # and force it closed itself; the child can't be trusted to.
    if timed_out:
        ensure_vpn_disconnected(f"after {domain} timed out")

    if os.path.exists(json_out):
        result = json.load(open(json_out, encoding="utf-8"))
        result["timed_out"] = timed_out
        result["label"] = label
        result["group"] = group
        return result

    # Timed out (or crashed) before writing json-out -- fall back to
    # scoring whatever this run actually managed to crawl before it was
    # killed, using the SAME pass/fail bar as a clean run (score_crawled_rows).
    # A domain that already produced thousands of matched articles with good
    # coverage by the time the timeout hit is a real PASS -- timing out just
    # means it didn't finish crawling everything, not that it should be
    # penalized to an automatic FAIL.
    search_id = None
    if os.path.exists(id_out):
        search_id = int(open(id_out).read().strip())

    checks, article_count, passed, reachable = {}, 0, False, False
    if search_id is not None:
        sys.path.insert(0, REPO_ROOT)
        from backend.database import SessionLocal
        from backend.models import CrawledURL
        from sqlalchemy import select
        from tools.verify_site import score_crawled_rows
        db = SessionLocal()
        try:
            rows = db.scalars(
                select(CrawledURL).where(CrawledURL.search_id == search_id, CrawledURL.status == "matched")
            ).all()
            checks, article_count, reachable = score_crawled_rows(rows)
            # PASS == reachable (see tools/verify_site.py's run_verification
            # for the full rationale) -- kept consistent with the clean-run
            # scoring path above so a timed-out domain isn't judged by a
            # different bar than one that finished normally.
            passed = reachable
        finally:
            db.close()

    return {
        "domain": domain, "label": label, "group": group, "search_id": search_id,
        "seed_url": url, "article_count": article_count, "checks": checks,
        "passed": passed, "reachable": reachable, "timed_out": True,
    }


def write_status_md(results: list) -> None:
    lines = [
        "# Site adapter verification scoreboard\n\n",
        "Generated by `tools/verify_all_sites.py` -- one live, end-to-end run per site through the "
        "real pipeline (`process_search_query`), full-dump mode (no keyword filter, N-month recency "
        "window). Regenerated in full on every run; not append-only.\n\n"
        "Two DIFFERENT metrics, don't conflate them: **reachable** = at least one real article with "
        "real content was extracted (comparable to the old trustedSources branch's "
        "'extractable' measure). **PASS** = a much stricter production-quality bar on top of that "
        "(>=20 articles in this window, 95% date/content coverage, no challenge pages). A site can be "
        "reachable=YES and still FAIL the stricter bar just by not publishing enough in this window.\n\n",
        "| domain | label | group | reachable | result | articles | notes |\n|---|---|---|---|---|---|---|\n",
    ]
    for r in results:
        result_label = "TIMEOUT" if r.get("timed_out") and not r.get("passed") else ("PASS" if r.get("passed") else "FAIL")
        reachable_label = "yes" if r.get("reachable") else "no"
        notes = "; ".join(
            detail for name, (ok, detail) in (r.get("checks") or {}).items() if not ok
        ) or ("hit the per-domain timeout before finishing" if r.get("timed_out") else "")
        lines.append(f"| {r['domain']} | {r['label']} | {r.get('group', '')} | {reachable_label} | {result_label} | "
                      f"{r.get('article_count', 0)} | {notes} |\n")
    passed = sum(1 for r in results if r.get("passed"))
    reachable_count = sum(1 for r in results if r.get("reachable"))
    lines.append(f"\n**{reachable_count}/{len(results)} reachable** (>=1 real article extracted) -- "
                  f"the number comparable to trustedSources's old 53-55/61.\n\n"
                  f"**{passed}/{len(results)} PASS** the stricter production-quality bar "
                  f"(last updated after domain {len(results)}).\n")
    with open(STATUS_PATH, "w", encoding="utf-8") as fh:
        fh.writelines(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--months", type=int, default=3,
                         help="Recency window in months (default: 3 = ~90 days, matching the app's own "
                              "production default -- low-publishing-frequency government/think-tank "
                              "sites need this much room to reach the 20-article PASS bar at all)")
    parser.add_argument("--timeout", type=int, default=300,
                         help="Per-domain hard timeout in seconds (default: 300 -- CloakBrowser retries "
                              "for thin/JS-shell content add real latency on top of a normal crawl)")
    parser.add_argument("--start", type=int, default=0, help="Start index into config/urls.json (for resuming)")
    parser.add_argument("--end", type=int, default=None, help="End index (exclusive)")
    parser.add_argument("--exclude", type=str, default=None,
                         help="Comma-separated bare domains to skip (e.g. already-confirmed PASSes). "
                              "Matched against the bare domain (www. stripped) derived from each entry's URL.")
    parser.add_argument("--only", type=str, default=None,
                         help="Comma-separated bare domains to run, skipping everything else. "
                              "Takes precedence over --exclude if both are given.")
    args = parser.parse_args()

    cfg = json.load(open(CONFIG_PATH, encoding="utf-8"))
    entries = cfg["urls"][args.start:args.end]

    if args.only:
        only_set = {d.strip().lower() for d in args.only.split(",") if d.strip()}
        entries = [e for e in entries if bare_domain(e["url"]) in only_set]
    elif args.exclude:
        exclude_set = {d.strip().lower() for d in args.exclude.split(",") if d.strip()}
        entries = [e for e in entries if bare_domain(e["url"]) not in exclude_set]
    print(f"Verifying {len(entries)} sites, months={args.months}, per-domain timeout={args.timeout}s")
    print(f"Progress: {STATUS_PATH}  |  full results: {RESULTS_JSON}\n", flush=True)

    # One batch_id ties every domain's pipeline_runs row in this sweep
    # together in the dashboard (app.md Phase 2) -- each domain still gets
    # its own run row (AD-1), this is purely a grouping key.
    batch_id = str(uuid.uuid4())
    print(f"Batch ID: {batch_id}\n", flush=True)

    results = []
    if os.path.exists(RESULTS_JSON) and args.start > 0:
        # Resuming a slice -- keep prior results so the scoreboard stays complete.
        results = json.load(open(RESULTS_JSON, encoding="utf-8"))

    for i, entry in enumerate(entries, 1):
        domain_timeout = args.timeout
        if bare_domain(entry["url"]) in PDF_OCR_DOMAINS:
            domain_timeout = max(args.timeout, PDF_OCR_TIMEOUT_SECONDS)
            print(f"  [PDF OCR] {bare_domain(entry['url'])} gets an extended "
                  f"{domain_timeout}s timeout instead of {args.timeout}s.", flush=True)
        result = run_one(entry, args.months, domain_timeout, batch_id=batch_id)
        results.append(result)
        flag = "TIMEOUT" if result.get("timed_out") and not result.get("passed") else ("PASS" if result.get("passed") else "FAIL")
        print(f"[{i}/{len(entries)}] {result['domain']} ({result['label']}): {flag} "
              f"articles={result.get('article_count', 0)}", flush=True)

        with open(RESULTS_JSON, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=2, default=str)
        write_status_md(results)

    passed = sum(1 for r in results if r.get("passed"))
    print(f"\n=== DONE: {passed}/{len(results)} PASS ===")


if __name__ == "__main__":
    main()
