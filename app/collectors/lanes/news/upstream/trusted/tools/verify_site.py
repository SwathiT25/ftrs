"""
Phase 1g verification harness (see plan.md).

Runs one site end to end through the real pipeline (process_search_query --
same call test_crawl_60_sites.py uses) and prints a pass/fail scorecard. This
is the definition of "done" for a site conversion: agents in Phase 3 run this
after adding a spec/adapter and iterate until it's green.

Usage:
    python tools/verify_site.py eastmojo.com --keyword government
    python tools/verify_site.py chinadaily.com.cn --china
    python tools/verify_site.py sipri.org --keyword government --url https://www.sipri.org/

Exit code 0 = PASS, 1 = FAIL (so it's usable in a loop/CI check).
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.append(os.path.abspath(os.path.dirname(os.path.dirname(__file__))))

from sqlalchemy import select

from backend.database import SessionLocal, init_db
from backend.models import CrawledURL, SearchQuery
from backend.queue_manager import process_search_query
from backend.url_classifier import is_challenge_or_verification_page

REPO_ROOT = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
STATUS_PATH = os.path.join(REPO_ROOT, "SITE_STATUS.md")

MIN_ARTICLES = 20
MIN_DATE_COVERAGE = 0.95
MIN_CONTENT_COVERAGE = 0.95
MIN_CONTENT_CHARS = 500


def _seed_url_for(domain: str) -> str:
    urls_path = os.path.join(REPO_ROOT, "config", "urls.json")
    with open(urls_path, "r", encoding="utf-8") as fh:
        config = json.load(fh)
    for entry in config.get("urls", []):
        if domain in entry.get("url", ""):
            return entry["url"]
    return f"https://{domain}/"


def score_crawled_rows(rows: list) -> tuple:
    """
    Shared pass/fail scoring against a list of matched CrawledURL rows.
    Extracted so a caller with its own timeout on this process (e.g.
    tools/verify_all_sites.py) can score whatever was actually crawled
    before a kill, instead of unconditionally marking a timed-out domain as
    failed even when it already produced a large, healthy set of articles.
    Returns (checks_dict, article_count, reachable).

    "reachable" is a DIFFERENT, deliberately looser metric than the PASS
    bar below (>=20 articles/month, 95% date+content coverage, no challenge
    pages) -- it's just "did we get at least one real article with real
    content," comparable to what the earlier trustedSources branch's
    export_sitemaps_pipeline.py measured as "extractable" (53-55/61 there).
    That number and this tool's PASS count are NOT the same question --
    "can we discover/extract anything at all" vs. "does this site publish
    enough, with clean enough metadata, to hit a production-quality bar
    within this recency window" -- report both, don't conflate them.
    """
    n = len(rows)
    with_date = sum(1 for r in rows if r.published_date is not None)
    with_content = sum(1 for r in rows if r.full_content and len(r.full_content) >= MIN_CONTENT_CHARS)
    with_title = sum(1 for r in rows if r.title and r.title != "Untitled")
    challenge_pages = sum(1 for r in rows if r.full_content and is_challenge_or_verification_page(r.full_content))

    checks = {
        "min_articles": (n >= MIN_ARTICLES, f"{n} articles (need >= {MIN_ARTICLES})"),
        "date_coverage": (
            n > 0 and (with_date / n) >= MIN_DATE_COVERAGE,
            f"{with_date}/{n} with a real published_date ({(with_date / n * 100) if n else 0:.0f}%, need >= {MIN_DATE_COVERAGE*100:.0f}%)",
        ),
        "content_coverage": (
            n > 0 and (with_content / n) >= MIN_CONTENT_COVERAGE,
            f"{with_content}/{n} with >= {MIN_CONTENT_CHARS} chars of content",
        ),
        "titles_present": (
            n > 0 and (with_title / n) >= MIN_CONTENT_COVERAGE,
            f"{with_title}/{n} with a non-default title",
        ),
        "no_challenge_pages": (challenge_pages == 0, f"{challenge_pages} stored Cloudflare/challenge pages"),
    }
    reachable = with_content > 0
    return checks, n, reachable


def run_verification(domain: str, keyword: str, china: bool, seed_url: str, months: int, search_id_out: str = None) -> dict:
    init_db()
    db = SessionLocal()
    try:
        date_start = None
        if china:
            date_start = datetime.now(timezone.utc) - timedelta(days=30 * months)
        query = SearchQuery(
            keyword=keyword or "",
            match_type="phrase",
            case_sensitive=False,
            exact_match=False,
            engine="fast",
            source_type="direct",
            direct_urls=seed_url,
            ignore_robots=True,
            date_range_start=date_start,
            status="pending",
        )
        db.add(query)
        db.commit()
        db.refresh(query)
        search_id = query.id
    finally:
        db.close()

    # Written immediately (before the potentially-long process_search_query
    # call below) so a caller enforcing its own timeout on this process can
    # still look up partial CrawledURL results for this search_id even if it
    # has to kill this process mid-run.
    if search_id_out:
        with open(search_id_out, "w") as fh:
            fh.write(str(search_id))

    print(f"[verify_site] domain={domain} search_id={search_id} keyword={keyword!r} china={china}")

    # Pipeline-run logging (backend/pipeline_logger.py, app.md Phase 2).
    # process_search_query() below opens its own "crawl" run internally;
    # since it's called synchronously in this same thread, that inner run
    # detects this outer one as already-ambient and delegates to it instead
    # of writing a second row -- see PipelineRunLogger.start().
    from backend.pipeline_logger import PipelineRunLogger
    _run = PipelineRunLogger(pipeline_name="verify_site", search_id=search_id, trigger="cli")
    _run.start(sites_total=1, keywords_total=1 if keyword else 0)

    process_search_query(search_id)

    db = SessionLocal()
    try:
        rows = db.scalars(select(CrawledURL).where(
            CrawledURL.search_id == search_id, CrawledURL.status == "matched"
        )).all()

        checks, n, reachable = score_crawled_rows(rows)
        # PASS redefined (per explicit direction) to mean "reachable and
        # extractable" -- at least one real article with real content --
        # rather than the older, much stricter >=20-articles/95%-coverage
        # bar. The detailed `checks` dict is kept for diagnostic notes, but
        # no longer gates the overall pass/fail call.
        passed = reachable
        if passed:
            _run.finish_success(f"{n} article(s) extracted, reachable.")
        else:
            _run.finish_failed(f"{n} article(s) extracted, not reachable.")
        return {
            "domain": domain,
            "search_id": search_id,
            "seed_url": seed_url,
            "keyword": keyword,
            "china_mode": china,
            "article_count": n,
            "checks": checks,
            "passed": passed,
            "reachable": reachable,
        }
    finally:
        db.close()


def print_scorecard(result: dict) -> None:
    print(f"\n{'='*70}\nSITE: {result['domain']}  (search_id={result['search_id']}, seed={result['seed_url']})\n{'='*70}")
    for name, (ok, detail) in result["checks"].items():
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {name}: {detail}")
    print(f"\n  OVERALL: {'PASS' if result['passed'] else 'FAIL'} ({result['article_count']} articles)")


def append_to_status_file(result: dict) -> None:
    line = (
        f"| {result['domain']} | {'PASS' if result['passed'] else 'FAIL'} "
        f"| {result['article_count']} | {'china-3mo' if result['china_mode'] else result['keyword']} |\n"
    )
    is_new = not os.path.exists(STATUS_PATH)
    with open(STATUS_PATH, "a", encoding="utf-8") as fh:
        if is_new:
            fh.write("# Site adapter verification scoreboard\n\n")
            fh.write("| domain | result | articles | mode |\n|---|---|---|---|\n")
        fh.write(line)


def main():
    parser = argparse.ArgumentParser(description="Verify one site's adapter end to end.")
    parser.add_argument("domain", help="Bare domain, e.g. eastmojo.com")
    parser.add_argument("--keyword", default="government", help="Probe keyword (ignored with --china)")
    parser.add_argument("--china", action="store_true", help="Run in 3-month full-dump mode instead of keyword mode")
    parser.add_argument("--months", type=int, default=3, help="Window size in months for --china mode")
    parser.add_argument("--url", default=None, help="Override seed URL (default: looked up from config/urls.json)")
    parser.add_argument("--no-record", action="store_true", help="Don't append the result to SITE_STATUS.md")
    parser.add_argument("--json-out", default=None, help="Also write the full result dict as JSON to this path")
    parser.add_argument("--search-id-out", default=None,
                         help="Write the SearchQuery id to this path immediately after creating it "
                              "(before crawling starts), so a caller enforcing its own timeout on this "
                              "process can still look up partial results if it has to kill this process")
    args = parser.parse_args()

    seed_url = args.url or _seed_url_for(args.domain)
    keyword = "" if args.china else args.keyword

    # This script runs standalone, outside the FastAPI app -- the app's own
    # process_reaper thread (which cleans up orphaned Selenium chrome.exe
    # processes) never starts here, so a crashed/killed run's browser
    # processes accumulate forever across repeated verify_site.py calls.
    # Sweep before (clean up whatever a prior run left behind) and after
    # (clean up whatever this run itself may have orphaned).
    from backend.process_reaper import sweep_now
    sweep_now()
    try:
        result = run_verification(args.domain, keyword, args.china, seed_url, args.months, args.search_id_out)
    finally:
        sweep_now()
    print_scorecard(result)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, default=str)

    if not args.no_record:
        append_to_status_file(result)

    sys.exit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
