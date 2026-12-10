"""
scrape_daily_urls.py
======================
For a given IST calendar day, collects every unique URL that appears across
raw.gdelt_events.sourceurl, raw.gdelt_mentions.mentionidentifier, and
raw.gdelt_gkg.v2documentidentifier for that day's data (same IST-day ->
UTC-window logic as gdelt_ingest_daily.py), scrapes the ones not already in
raw.scraped_articles (fast requests + trafilatura pass, up to
--max-retries retries per URL on transient failures), maps each successfully
scraped URL to the minimum matching globaleventid from gdelt_events /
gdelt_mentions (GKG-only matches keep globaleventid NULL -- consistent with
how the original bulk ingestion handled this), and inserts into
raw.scraped_articles.

Usage:
  python scrape_daily_urls.py                    # yesterday, IST calendar day
  python scrape_daily_urls.py --date 2026-08-06 --max-retries 2
"""

import argparse
import asyncio
import errno
import json
import multiprocessing
import os
import re
import socket
import time
from collections import defaultdict, deque, Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import aiohttp
import psycopg
import trafilatura
from aiohttp.resolver import AsyncResolver

from db_retry import is_transient_db_error, retry_settings, wait_before_retry
from published_at_backfill import (
    CREATE_PUBLICATION_TABLE_SQL,
    UPSERT_PUBLICATION_SQL,
    canonicalize_url,
    extract_publication,
)
from time_utils import iso_ist

DB = dict(
    host=os.environ.get("PGHOST", "10.10.180.241"),
    port=int(os.environ.get("PGPORT", "13355")),
    dbname=os.environ.get("PGDATABASE", "shaktidb_news"),
    user=os.environ.get("PGUSER", "REDACTED"),
    password=os.environ.get("PGPASSWORD"),
)

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

# Tuned 2026-08-07 on this machine (48 cores / 125GB RAM) against a real
# ~35K-URL sample of the Aug 1-6 GDELT backlog. See THROUGHPUT_TUNING.md in
# this directory for the full benchmark table and how to re-tune if the
# machine or workload changes materially. Headline finding: this workload is
# network/remote-latency bound, not CPU-bound (system CPU stayed ~3% during
# benchmarking) -- so throughput comes from connection concurrency, not from
# more parser processes.
GLOBAL_WORKERS = int(os.environ.get("SCRAPE_GLOBAL_WORKERS", "1024"))
PARSE_CONCURRENCY = int(os.environ.get("SCRAPE_PARSE_CONCURRENCY", "24"))
PER_DOMAIN_START = int(os.environ.get("SCRAPE_PER_DOMAIN_START", "8"))
PER_DOMAIN_MAX = int(os.environ.get("SCRAPE_PER_DOMAIN_MAX", "96"))
DOMAIN_BREAKER_THRESHOLD = int(os.environ.get("SCRAPE_DOMAIN_BREAKER_THRESHOLD", "6"))
CONNECT_TIMEOUT = int(os.environ.get("SCRAPE_CONNECT_TIMEOUT", "5"))
READ_TIMEOUT = int(os.environ.get("SCRAPE_READ_TIMEOUT", "15"))
TOTAL_TIMEOUT = int(os.environ.get("SCRAPE_TOTAL_TIMEOUT", "20"))
DNS_TTL_SECONDS = int(os.environ.get("SCRAPE_DNS_TTL_SECONDS", "900"))
URL_BUFFER_SIZE = int(os.environ.get("SCRAPE_URL_BUFFER_SIZE", str(max(GLOBAL_WORKERS * 4, 4096))))

# Publication metadata is extracted from the same response used for article
# scraping. These match the historical backfill defaults and avoid a second
# network request for newly scraped rows.
PUBLICATION_FUTURE_SKEW_MINUTES = int(os.environ.get("PUB_FUTURE_SKEW_MINUTES", "10"))
PUBLICATION_MIN_YEAR = int(os.environ.get("PUB_MIN_YEAR", "1990"))

MAX_RESPONSE_BYTES = int(os.environ.get("SCRAPE_MAX_RESPONSE_BYTES", str(12 * 1024 * 1024)))
MIN_CONTENT_CHARS = int(os.environ.get("SCRAPE_MIN_CONTENT_CHARS", "200"))
DEFAULT_MAX_RETRIES = int(os.environ.get("SCRAPE_MAX_RETRIES", "2"))
DB_RETRY_ATTEMPTS, DB_RETRY_DELAY_SECONDS, DB_RETRY_MAX_DELAY_SECONDS = retry_settings("SCRAPE")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}

PAYWALL_KEYWORDS = [
    "subscribe to continue", "subscribe now", "create a free account",
    "sign in to continue", "log in to continue", "please log in",
    "become a member", "this content is for subscribers",
    "you have reached your limit", "register to read more",
    "paywall", "premium content", "unlock this article",
    "sign up to read", "members only",
]

RETRYABLE_STATUSES = {403, 408, 425, 429}

# Binary documents are never articles. The Content-Type header can't be
# trusted alone (servers label PDFs text/html, text/plain, or omit it), so we
# also check the URL extension and sniff the first bytes of the body.
BINARY_URL_EXTENSIONS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".gz",
    ".rar", ".7z", ".tar", ".exe", ".dmg", ".iso", ".mp3", ".mp4", ".avi",
    ".mov", ".jpg", ".jpeg", ".png", ".gif", ".webp",
)
BINARY_MAGIC_PREFIXES = (
    b"%PDF-", b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"\x1f\x8b", b"Rar!", b"7z\xbc\xaf",
    b"\x89PNG", b"\xff\xd8\xff", b"GIF8",
)
BINARY_SNIFF_BYTES = 8192


def binary_url_reason(url):
    """Return a reason string if the URL path looks like a binary document."""
    path = urlparse(url).path.lower()
    if path.endswith(BINARY_URL_EXTENSIONS):
        return f"binary document url ({path.rsplit('.', 1)[-1]})"
    return None


def binary_body_reason(head):
    """Return a reason string if the first bytes of a body are binary data."""
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    for magic in BINARY_MAGIC_PREFIXES:
        if stripped.startswith(magic):
            return f"binary body (magic {magic[:5]!r})"
    if b"\x00" in head[:BINARY_SNIFF_BYTES]:
        return "binary body (NUL bytes)"
    return None


def log(msg):
    print(f"[{iso_ist()}] {msg}", flush=True)


def is_paywalled(text):
    lower = text.lower()
    return any(kw in lower for kw in PAYWALL_KEYWORDS)


def is_file_limit_error(exc):
    pending = [exc]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if getattr(current, "errno", None) in (errno.EMFILE, errno.ENFILE):
            return True
        if "too many open files" in str(current).lower():
            return True
        for attribute in ("os_error", "__cause__", "__context__"):
            nested = getattr(current, attribute, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


def is_domain_breaker_failure(result):
    return (
        result.get("status") == "FAILED"
        and result.get("retryable")
        and not result.get("file_limit_error")
        and not result.get("egress_denied")      # the crawler gateway refused, not the site: never close the domain
    )


# Crawler gateway refusals (sep v1.0). The gateway answers 403 with X-Fortress-Deny = the rule that refused
# (fortress-deploy/egress/squid.conf). Capacity refusals are retried like a timeout; policy refusals are not retried
# automatically but stay pending (not written to raw.scraped_articles), so a later run picks them up once the policy
# is changed. Every refusal is in the per-URL results log with its reason and counted in the run summary.
EGRESS_RETRYABLE = {"ERR_FC_MAXCONN", "", "-"}


def egress_denied_result(exc):
    headers = getattr(exc, "headers", None) or {}
    reason = (headers.get("X-Fortress-Deny") or "").strip()
    status = getattr(exc, "status", None)
    if not reason and status != 403:
        # Not a refusal: the gateway tried and the SITE failed (Squid 502/503 with X-Squid-Error ERR_CONNECT_FAIL,
        # ERR_DNS_FAIL, ...). Same as a direct connect error before the gateway: retried, and it counts towards the
        # domain breaker like any site failure. Counting it as egress_denied made site outages look like policy denials.
        squid = (headers.get("X-Squid-Error") or "").split(" ")[0] or f"proxy {status}"
        return {"status": "FAILED", "http_status": None, "title": None, "content": None,
                "error": f"site_unreachable_via_gateway: {squid}", "retryable": True}
    return {"status": "FAILED", "http_status": None, "title": None, "content": None,
            "error": f"egress_denied: {reason or 'proxy ' + str(status)}",
            "retryable": reason in EGRESS_RETRYABLE, "egress_denied": reason or "unknown"}


def ist_day_utc_range(ist_date):
    start_ist = datetime(ist_date.year, ist_date.month, ist_date.day, 0, 0, 0, tzinfo=IST)
    end_ist = start_ist + timedelta(days=1)
    return start_ist.astimezone(UTC), end_ist.astimezone(UTC)


def ist_window_utc_range(ist_date, start_time, end_time):
    """Return a half-open UTC range for an IST time window.

    An end time earlier than the start time belongs to the following IST
    calendar day, which is required for windows such as 23:00-00:00.
    """
    start_ist = datetime.combine(ist_date, start_time, tzinfo=IST)
    end_date = ist_date + timedelta(days=1) if end_time < start_time else ist_date
    end_ist = datetime.combine(end_date, end_time, tzinfo=IST)
    if end_ist <= start_ist:
        raise ValueError("end time must be after start time")
    return start_ist.astimezone(UTC), end_ist.astimezone(UTC)


def gdelt_ts(dt):
    return dt.strftime("%Y%m%d%H%M%S")


def _parse_html(html, url):
    """Runs in a worker process: trafilatura/lxml can segfault on some inputs,
    so parsing is isolated from the event loop (and from other parses)."""
    publication = extract_publication(
        html.encode("utf-8"), "text/html",
        assume_timezone=None,
        future_skew_minutes=PUBLICATION_FUTURE_SKEW_MINUTES,
        min_year=PUBLICATION_MIN_YEAR,
    )
    document = trafilatura.bare_extraction(
        html, url=url, fast=True, include_comments=False, include_tables=False,
        favor_precision=True, with_metadata=True,
    )
    extracted = document.text if document else None

    if not extracted or len(extracted.strip()) < MIN_CONTENT_CHARS:
        recall_document = trafilatura.bare_extraction(
            html, url=url, favor_recall=True, with_metadata=True,
        )
        recall_extracted = recall_document.text if recall_document else None
        if recall_extracted and (
            not extracted or len(recall_extracted.strip()) > len(extracted.strip())
        ):
            document = recall_document
            extracted = recall_extracted

    title = document.title if document else None

    if not extracted or len(extracted.strip()) < MIN_CONTENT_CHARS:
        return {"status": "PENDING", "title": title, "content": None,
                "error": "thin/blank content", "retryable": True, "publication": publication}

    if is_paywalled(extracted) or (title and is_paywalled(title)):
        return {"status": "SKIPPED", "title": title, "content": None,
                "error": "paywall detected", "retryable": False, "publication": publication}

    return {"status": "DONE", "title": title, "content": extracted,
            "error": None, "retryable": False, "publication": publication}


async def _fetch_one_async(session, url, parser_pool):
    reason = binary_url_reason(url)
    if reason:
        return {"status": "FAILED", "http_status": None, "title": None,
                "content": None, "error": f"unsupported content: {reason}", "retryable": False}
    try:
        async with session.get(url, allow_redirects=True) as response:
            status_code = response.status
            if status_code >= 400:
                retryable = status_code in RETRYABLE_STATUSES or status_code >= 500
                return {"status": "FAILED", "http_status": status_code, "title": None,
                        "content": None, "error": "HTTP error", "retryable": retryable}

            content_type = (response.headers.get("Content-Type") or "").lower()
            if content_type and not any(a in content_type for a in ("text/html", "application/xhtml+xml", "text/plain")):
                return {"status": "FAILED", "http_status": status_code, "title": None,
                        "content": None, "error": f"unsupported content type: {content_type[:120]}",
                        "retryable": False}

            reason = binary_url_reason(str(response.url))
            if reason:
                return {"status": "FAILED", "http_status": status_code, "title": None,
                        "content": None, "error": f"unsupported content: {reason}",
                        "retryable": False}

            body = bytearray()
            sniffed = False
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if not sniffed and len(body) >= min(BINARY_SNIFF_BYTES, 16):
                    sniffed = True
                    reason = binary_body_reason(bytes(body[:BINARY_SNIFF_BYTES]))
                    if reason:
                        return {"status": "FAILED", "http_status": status_code, "title": None,
                                "content": None, "error": f"unsupported content: {reason}",
                                "retryable": False}
                if len(body) > MAX_RESPONSE_BYTES:
                    return {"status": "FAILED", "http_status": status_code, "title": None,
                            "content": None, "error": "response too large", "retryable": False}

            encoding = response.charset or "utf-8"
            try:
                html = bytes(body).decode(encoding, errors="replace")
            except LookupError:
                html = bytes(body).decode("utf-8", errors="replace")

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(parser_pool, _parse_html, html, url)
        result["http_status"] = status_code
        return result

    except aiohttp.ClientHttpProxyError as exc:
        return egress_denied_result(exc)
    except asyncio.TimeoutError as exc:
        return {"status": "FAILED", "http_status": None, "title": None, "content": None,
                "error": f"TimeoutError: {exc}", "retryable": True,
                "file_limit_error": is_file_limit_error(exc)}
    except aiohttp.ClientError as exc:
        return {"status": "FAILED", "http_status": None, "title": None, "content": None,
                "error": f"{type(exc).__name__}: {exc}", "retryable": True,
                "file_limit_error": is_file_limit_error(exc)}
    except Exception as exc:
        return {"status": "FAILED", "http_status": None, "title": None, "content": None,
                "error": f"Unhandled: {type(exc).__name__}: {exc}", "retryable": True,
                "file_limit_error": is_file_limit_error(exc)}


async def _scrape_urls_async(urls, max_retries, on_result, on_batch_flush, flush_every):
    """Domain-aware scheduler with a bounded URL buffer.

    URLs are pulled incrementally from the PostgreSQL portal. This preserves
    the adaptive domain scheduling while avoiding a Python list/deque holding
    an entire multi-million-row scrape range.
    """
    if URL_BUFFER_SIZE <= 0:
        raise ValueError("SCRAPE_URL_BUFFER_SIZE must be positive")

    url_iter = iter(urls)
    domain_queues = defaultdict(deque)
    active_domains = deque()
    buffered_urls = 0
    source_exhausted = False
    domain_in_flight = Counter()
    domain_limits = defaultdict(lambda: PER_DOMAIN_START)
    domain_failures = Counter()
    domain_successes = Counter()
    throttled_domains = set()

    outstanding = 0
    job_queue = asyncio.Queue(maxsize=GLOBAL_WORKERS * 2)
    result_queue = asyncio.Queue()
    counts = Counter()
    reason_counts = Counter()  # monitoring: failure-taxonomy breakdown
    flush_batch = []

    def fill_domain_buffer():
        nonlocal source_exhausted, buffered_urls
        while not source_exhausted and buffered_urls < URL_BUFFER_SIZE:
            try:
                url = next(url_iter)
            except StopIteration:
                source_exhausted = True
                break
            domain = urlparse(url).netloc
            domain_queues[domain].append((url, 0))
            buffered_urls += 1
            if domain not in active_domains:
                active_domains.append(domain)

    def next_job():
        nonlocal buffered_urls
        spins = len(active_domains)
        while spins:
            domain = active_domains.popleft()
            queue = domain_queues[domain]
            if not queue:
                spins -= 1
                continue
            if domain_in_flight[domain] >= domain_limits[domain]:
                active_domains.append(domain)
                spins -= 1
                continue
            item = queue.popleft()
            buffered_urls -= 1
            domain_in_flight[domain] += 1
            if queue:
                active_domains.append(domain)
            return domain, item
        return None

    def fill_jobs():
        nonlocal outstanding
        fill_domain_buffer()
        while outstanding < GLOBAL_WORKERS * 2:
            job = next_job()
            if job is None:
                # No active queue can currently issue work. If the source is
                # not exhausted, it will be refilled after a result frees a
                # domain slot; do not mark it complete here.
                break
            job_queue.put_nowait(job)
            outstanding += 1

    # Behind the crawler egress gateway (HTTPS_PROXY set) the proxy resolves sites; public resolvers are not
    # reachable there and could not resolve the proxy's own name. Without a proxy: unchanged.
    resolver = None if (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")) else AsyncResolver(nameservers=["8.8.8.8", "1.1.1.1"])
    connector = aiohttp.TCPConnector(
        limit=GLOBAL_WORKERS, limit_per_host=PER_DOMAIN_MAX,
        ttl_dns_cache=DNS_TTL_SECONDS, resolver=resolver, family=socket.AF_INET,
        keepalive_timeout=30, enable_cleanup_closed=True,
    )
    timeout = aiohttp.ClientTimeout(
        total=TOTAL_TIMEOUT, connect=CONNECT_TIMEOUT,
        sock_connect=CONNECT_TIMEOUT, sock_read=READ_TIMEOUT,
    )
    parser_pool = ProcessPoolExecutor(
        max_workers=PARSE_CONCURRENCY, mp_context=multiprocessing.get_context("spawn"),
    )

    try:
        async with aiohttp.ClientSession(
            trust_env=True,  # honour HTTPS_PROXY / NO_PROXY (crawler egress gateway)
            connector=connector, timeout=timeout, headers=HEADERS,
            cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=True,
        ) as session:

            async def worker():
                while True:
                    job = await job_queue.get()
                    if job is None:
                        job_queue.task_done()
                        return
                    domain, (url, attempts) = job
                    result = await _fetch_one_async(session, url, parser_pool)
                    await result_queue.put((domain, url, attempts, result))
                    job_queue.task_done()

            worker_tasks = [asyncio.create_task(worker()) for _ in range(GLOBAL_WORKERS)]
            fill_jobs()

            while outstanding:
                domain, url, attempts, result = await result_queue.get()
                outstanding -= 1
                domain_in_flight[domain] -= 1

                if result.get("retryable") and attempts < max_retries:
                    domain_queues[domain].append((url, attempts + 1))
                    buffered_urls += 1
                    if domain not in active_domains:
                        active_domains.append(domain)
                    result_queue.task_done()
                    fill_jobs()
                    continue

                if is_domain_breaker_failure(result):
                    domain_failures[domain] += 1
                    if (domain_failures[domain] >= DOMAIN_BREAKER_THRESHOLD
                            and domain not in throttled_domains):
                        throttled_domains.add(domain)
                        domain_limits[domain] = 1
                        log(
                            f"Domain breaker throttled {domain} to 1 concurrent "
                            "request; queued URLs will still be attempted"
                        )
                elif not result.get("file_limit_error"):
                    domain_failures[domain] = 0
                    if (result.get("http_status") is not None
                            and domain not in throttled_domains):
                        domain_successes[domain] += 1
                        if domain_successes[domain] in (4, 12, 28):
                            domain_limits[domain] = min(PER_DOMAIN_MAX, domain_limits[domain] * 2)

                result["url"] = url
                result["attempts"] = attempts + 1
                counts[result["status"]] += 1

                # monitoring: classify into a failure-taxonomy bucket (additive only)
                err = (result.get("error") or "")
                err_lower = err.lower()
                if result.get("file_limit_error"):
                    reason_counts["file_limit_error"] += 1
                elif result.get("egress_denied"):
                    reason_counts[f"egress_denied:{result['egress_denied']}"] += 1
                elif result["status"] == "FAILED":
                    if err.startswith("site_unreachable_via_gateway"):
                        reason_counts["site_unreachable:" + err.split(": ", 1)[-1]] += 1
                    elif "timeout" in err_lower:
                        reason_counts["timeout"] += 1
                    elif (
                        isinstance(result.get("http_status"), int)
                        and result["http_status"] >= 400
                    ):
                        reason_counts["http_error"] += 1
                    else:
                        reason_counts["other_failure"] += 1
                elif result["status"] == "SKIPPED" and "paywall" in err:
                    reason_counts["paywall"] += 1
                elif result["status"] == "PENDING" and "thin/blank" in err:
                    reason_counts["empty_content"] += 1

                flush_batch.append(result)
                on_result(result)

                if len(flush_batch) >= flush_every:
                    await asyncio.get_running_loop().run_in_executor(None, on_batch_flush, list(flush_batch))
                    flush_batch.clear()

                result_queue.task_done()
                fill_jobs()

            for _ in worker_tasks:
                await job_queue.put(None)
            await asyncio.gather(*worker_tasks, return_exceptions=True)
    finally:
        parser_pool.shutdown(wait=True, cancel_futures=True)
    if flush_batch:
        await asyncio.get_running_loop().run_in_executor(
            None, on_batch_flush, flush_batch
        )

    reason_counts["throttled_domains"] = len(throttled_domains)
    log(f"Failure breakdown: {dict(reason_counts)}")
    return counts

def scrape_urls(urls, max_retries, on_result, on_batch_flush, flush_every):
    return asyncio.run(_scrape_urls_async(urls, max_retries, on_result, on_batch_flush, flush_every))


SCRAPE_CANDIDATE_TABLE = "_gdelt_scrape_candidates"


def stage_candidate_urls(conn, start_utc, end_utc):
    """Stage and deduplicate candidates in PostgreSQL, without a Python URL list."""
    start_s, end_s = gdelt_ts(start_utc), gdelt_ts(end_utc)
    with conn.cursor() as cur:
        cur.execute(
            f"CREATE TEMP TABLE IF NOT EXISTS {SCRAPE_CANDIDATE_TABLE} "
            "(sourceurl TEXT PRIMARY KEY) ON COMMIT PRESERVE ROWS"
        )
        cur.execute(f"TRUNCATE {SCRAPE_CANDIDATE_TABLE}")
        cur.execute(
            f"""
            INSERT INTO {SCRAPE_CANDIDATE_TABLE} (sourceurl)
            SELECT sourceurl FROM raw.gdelt_events
            WHERE dateadded >= %s AND dateadded < %s
              AND sourceurl IS NOT NULL AND sourceurl <> ''
            UNION ALL
            SELECT mentionidentifier FROM raw.gdelt_mentions
            WHERE mentiontimedate >= %s AND mentiontimedate < %s
              AND mentionidentifier IS NOT NULL AND mentionidentifier <> ''
            UNION ALL
            SELECT v2documentidentifier FROM raw.gdelt_gkg
            WHERE v2_1date >= %s AND v2_1date < %s
              AND v2documentidentifier IS NOT NULL AND v2documentidentifier <> ''
            ON CONFLICT (sourceurl) DO NOTHING
            """,
            (start_s, end_s, start_s, end_s, start_s, end_s),
        )
        cur.execute(f"SELECT COUNT(*) FROM {SCRAPE_CANDIDATE_TABLE}")
        total_count = cur.fetchone()[0]
        cur.execute(
            f"""
            SELECT COUNT(*)
            FROM {SCRAPE_CANDIDATE_TABLE} c
            WHERE NOT EXISTS (
                SELECT 1 FROM raw.scraped_articles a
                WHERE a.sourceurl = c.sourceurl
            )
            """
        )
        pending_count = cur.fetchone()[0]
    conn.commit()
    return total_count, pending_count


def iter_pending_urls(conn, fetch_size=10000):
    """Yield pending URLs through a PostgreSQL portal instead of materializing them."""
    with conn.cursor(name="gdelt_pending_urls", withhold=True) as cur:
        cur.itersize = fetch_size
        cur.execute(
            f"""
            SELECT c.sourceurl
            FROM {SCRAPE_CANDIDATE_TABLE} c
            WHERE NOT EXISTS (
                SELECT 1 FROM raw.scraped_articles a
                WHERE a.sourceurl = c.sourceurl
            )
            ORDER BY c.sourceurl
            """
        )
        for (url,) in cur:
            yield url


def map_event_ids(conn, urls):
    if not urls:
        return {}
    cur = conn.cursor()
    cur.execute(
        "SELECT sourceurl, MIN(globaleventid::bigint) FROM raw.gdelt_events "
        "WHERE sourceurl = ANY(%s) GROUP BY sourceurl",
        (urls,),
    )
    from_events = dict(cur.fetchall())

    cur.execute(
        "SELECT mentionidentifier, MIN(globaleventid::bigint) FROM raw.gdelt_mentions "
        "WHERE mentionidentifier = ANY(%s) GROUP BY mentionidentifier",
        (urls,),
    )
    from_mentions = dict(cur.fetchall())

    mapping = {}
    for url in urls:
        candidates = [v for v in (from_events.get(url), from_mentions.get(url)) if v is not None]
        mapping[url] = min(candidates) if candidates else None
    return mapping


def ensure_publication_table(conn):
    """Create the publication sidecar once before inline scrape upserts.

    Only when missing: Postgres checks table OWNERSHIP before "IF NOT EXISTS", so a non-owner role (the per-lane DB
    role of the crawler separation) failed here on every run even though the table and index already exist.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('raw.article_publication_metadata'), "
                    "to_regclass('raw.article_publication_metadata_retry_idx')")
        table_exists, index_exists = cur.fetchone()
        if table_exists is None:
            cur.execute(CREATE_PUBLICATION_TABLE_SQL)
        if index_exists is None:
            cur.execute(
                "CREATE INDEX IF NOT EXISTS article_publication_metadata_retry_idx "
                "ON raw.article_publication_metadata "
                "(source_table, extraction_status, last_attempt_at)"
            )
    conn.commit()


def _publication_params(source_table, article_id, url, publication):
    publication = publication or {
        "published_at": None,
        "published_at_raw": None,
        "published_at_source": "unknown",
        "published_at_confidence": "unknown",
        "published_at_precision": None,
        "published_at_timezone": None,
        "published_at_conflict": False,
        "publication_candidates": [],
        "extraction_status": "unknown",
        "extraction_reason": "publication extraction unavailable",
    }
    observed_at = iso_ist()
    return {
        "source_table": source_table,
        "article_id": article_id,
        "url": url,
        "canonical_url": canonicalize_url(url),
        "published_at": publication.get("published_at"),
        "published_at_raw": publication.get("published_at_raw"),
        "published_at_source": publication.get("published_at_source") or "unknown",
        "published_at_confidence": publication.get("published_at_confidence") or "unknown",
        "published_at_precision": publication.get("published_at_precision"),
        "published_at_timezone": publication.get("published_at_timezone"),
        "published_at_conflict": bool(publication.get("published_at_conflict")),
        "publication_candidates": json.dumps(
            publication.get("publication_candidates") or [], ensure_ascii=False
        ),
        "extraction_status": publication.get("extraction_status") or "unknown",
        "extraction_reason": publication.get("extraction_reason"),
        "observed_at": observed_at,
        "last_attempt_at": observed_at,
    }


def insert_scraped(conn, rows):
    if not rows:
        return 0
    cur = conn.cursor()
    cur.execute(
        "CREATE TEMP TABLE IF NOT EXISTS _stage_scraped_articles ("
        "sourceurl TEXT, globaleventid BIGINT, article_title TEXT, article_content TEXT)"
    )
    cur.execute("TRUNCATE _stage_scraped_articles")
    with cur.copy(
        "COPY _stage_scraped_articles "
        "(sourceurl, globaleventid, article_title, article_content) FROM STDIN"
    ) as copy:
        for row in rows:
            copy.write_row((row["url"], row["globaleventid"], row["title"], row["content"]))
    cur.execute(
        "INSERT INTO raw.scraped_articles "
        "(sourceurl, globaleventid, article_title, article_content) "
        "SELECT sourceurl, globaleventid, article_title, article_content "
        "FROM _stage_scraped_articles "
        "ON CONFLICT (sourceurl) DO NOTHING"
    )
    inserted = cur.rowcount
    cur.execute(
        "SELECT id, sourceurl FROM raw.scraped_articles "
        "WHERE sourceurl = ANY(%s)",
        ([row["url"] for row in rows],),
    )
    article_ids = {sourceurl: article_id for article_id, sourceurl in cur.fetchall()}
    params = [
        _publication_params(
            "scraped_articles", article_ids[row["url"]], row["url"],
            row.get("publication"),
        )
        for row in rows
        if row["url"] in article_ids
    ]
    if params:
        cur.executemany(UPSERT_PUBLICATION_SQL, params)
    conn.commit()
    return inserted


FLUSH_EVERY = int(os.environ.get("SCRAPE_FLUSH_EVERY", "1000"))


def flush_buffer(conn, buffer):
    """Map event IDs and insert a batch of DONE results immediately.

    Called periodically during the scrape (not just at the end) so a kill
    or crash mid-run only loses the current partial batch, not everything.
    """
    if not buffer:
        return 0
    event_id_map = map_event_ids(conn, [r["url"] for r in buffer])
    rows = [
        {
            "url": r["url"],
            "globaleventid": event_id_map.get(r["url"]),
            "title": r["title"],
            "content": r["content"],
            "publication": r.get("publication"),
        }
        for r in buffer
    ]
    return insert_scraped(conn, rows)


def _run_once(
    target_date, max_retries, end_date=None, start_time=None, end_time=None,
    result_suffix="",
):
    if start_time is not None:
        start_utc, end_utc = ist_window_utc_range(target_date, start_time, end_time)
        label = f"{target_date}_{start_time:%H%M}_to_{end_time:%H%M}{result_suffix}"
        range_label = f"IST window: {target_date} {start_time:%H:%M}-{end_time:%H:%M}"
    else:
        range_end = end_date or target_date
        start_utc, _ = ist_day_utc_range(target_date)
        _, end_utc = ist_day_utc_range(range_end)
        base_label = str(target_date) if range_end == target_date else f"{target_date}_to_{range_end}"
        label = f"{base_label}{result_suffix}"
        range_label = f"IST range: {target_date} -> {range_end}"
    log(f"Target {range_label}, IST window [{iso_ist(start_utc)}, {iso_ist(end_utc)})")

    conn = psycopg.connect(**DB, connect_timeout=15)
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
    conn.commit()
    ensure_publication_table(conn)

    # Keep the candidate portal on its own connection. The scraper flushes
    # completed batches on conn in a background executor, while this portal is
    # consumed by the async scheduler on the event-loop thread.
    candidate_conn = psycopg.connect(**DB, connect_timeout=15)
    all_url_count, pending_url_count = stage_candidate_urls(
        candidate_conn, start_utc, end_utc
    )
    log(f"Unique URLs across events/mentions/gkg for this range: {all_url_count:,}")
    log(f"Already in raw.scraped_articles: {all_url_count - pending_url_count:,}; "
        f"to scrape: {pending_url_count:,}")
    to_scrape = iter_pending_urls(candidate_conn)

    LOG_DIR.mkdir(exist_ok=True)
    results_path = LOG_DIR / f"gdelt_daily_scrape_{label}.jsonl"

    total_inserted = {"n": 0}
    done_n = {"n": 0}
    start = time.time()
    logf = open(results_path, "w", encoding="utf-8")

    def on_result(result):
        logf.write(json.dumps(result, ensure_ascii=False) + "\n")
        done_n["n"] += 1
        if done_n["n"] % 2000 == 0:
            log(f"  ...{done_n['n']}/{pending_url_count} scraped ({time.time()-start:.0f}s), "
                f"inserted so far={total_inserted['n']:,}")

    def on_batch_flush(batch):
        done_results = [r for r in batch if r["status"] == "DONE"]
        total_inserted["n"] += flush_buffer(conn, done_results)

    try:
        counts = scrape_urls(to_scrape, max_retries, on_result, on_batch_flush, FLUSH_EVERY)
    finally:
        logf.close()
        candidate_conn.close()

    log(f"Scrape finished in {time.time()-start:.0f}s: {dict(counts)}")
    log(f"Total inserted into raw.scraped_articles this run: {total_inserted['n']:,}")

    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM raw.scraped_articles")
    log(f"raw.scraped_articles total row count now: {cur.fetchone()[0]:,}")

    conn.close()
    log(f"Per-URL results logged to {results_path}")
    return counts, total_inserted["n"]


def run(
    target_date, max_retries, end_date=None, start_time=None, end_time=None,
    result_suffix="",
):
    """Run the scrape, reconnecting and resuming after transient DB outages.

    A retry reruns DB-side URL selection, but committed rows are removed by
    the ``NOT EXISTS`` predicate and the unique sourceurl constraint makes a
    partially committed batch safe to replay.
    """
    for attempt in range(1, DB_RETRY_ATTEMPTS + 1):
        try:
            return _run_once(
                target_date, max_retries, end_date=end_date,
                start_time=start_time, end_time=end_time,
                result_suffix=result_suffix,
            )
        except psycopg.Error as exc:
            if not is_transient_db_error(exc) or attempt >= DB_RETRY_ATTEMPTS:
                raise
            delay = wait_before_retry(
                attempt, DB_RETRY_DELAY_SECONDS, DB_RETRY_MAX_DELAY_SECONDS
            )
            log(
                f"Transient PostgreSQL failure during scrape (attempt "
                f"{attempt}/{DB_RETRY_ATTEMPTS}): {type(exc).__name__}; "
                f"retrying from durable sourceurl checkpoint in {delay}s"
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=str, default=None,
                         help="IST calendar date YYYY-MM-DD (default: yesterday IST)")
    parser.add_argument("--end-date", type=str, default=None,
                         help="Optional: treat --date..--end-date (inclusive) as one combined "
                              "range, deduping URLs across all days before scraping")
    parser.add_argument("--start-time", type=str, default=None,
                         help="Optional IST window start HH:MM (requires --end-time; same date)")
    parser.add_argument("--end-time", type=str, default=None,
                         help="Optional exclusive IST window end HH:MM (requires --start-time)")
    parser.add_argument("--max-retries", type=int, default=DEFAULT_MAX_RETRIES,
                         help="Retries per URL on transient failures (default: 2)")
    parser.add_argument("--result-suffix", type=str, default="",
                         help="Optional safe suffix for the per-URL JSONL result filename")
    args = parser.parse_args()

    if args.result_suffix and not re.fullmatch(r"_[A-Za-z0-9-]+", args.result_suffix):
        parser.error("--result-suffix must be empty or match _[A-Za-z0-9-]+")

    if args.date:
        target_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        target_date = (datetime.now(IST) - timedelta(days=1)).date()

    end_date = datetime.strptime(args.end_date, "%Y-%m-%d").date() if args.end_date else None
    if (args.start_time is None) != (args.end_time is None):
        parser.error("--start-time and --end-time must be supplied together")
    if end_date is not None and args.start_time is not None:
        parser.error("--end-date cannot be combined with --start-time/--end-time")
    start_time = end_time = None
    if args.start_time is not None:
        try:
            start_time = datetime.strptime(args.start_time, "%H:%M").time()
            end_time = datetime.strptime(args.end_time, "%H:%M").time()
        except ValueError as exc:
            parser.error(f"window times must use HH:MM: {exc}")
        if end_time == start_time:
            parser.error("--start-time and --end-time must differ")
        if start_time.minute % 15 or end_time.minute % 15:
            parser.error("window times must align to 15-minute GDELT slots")

    run(
        target_date, args.max_retries, end_date=end_date,
        start_time=start_time, end_time=end_time,
        result_suffix=args.result_suffix,
    )


if __name__ == "__main__":
    main()
