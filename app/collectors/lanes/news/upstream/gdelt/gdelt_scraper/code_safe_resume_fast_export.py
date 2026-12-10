"""
scrape_articles.py
====================
Multi-stage, MULTI-SHEET scraper - SQLite progress backend.

------------------------------------------------------------------
WHY SQLITE INSTEAD OF JSON (read this if migrating from an older run)
------------------------------------------------------------------
The original version kept ALL progress (one record per URL, including
every PENDING placeholder) in a single Python dict, and rewrote the
ENTIRE dict to progress_<sheet>.json every 10 completions. At small
scale that's fine. At ~1,000,000 URLs per sheet, that means dumping a
multi-hundred-MB JSON file to disk over and over - and it gets SLOWER
as more records accumulate real content (titles/text). That is why
throughput kept degrading (1.30s/url -> 1.49s/url and climbing) and
the ETA read in the hundreds of hours.

SQLite fixes this: each completed URL is a single indexed UPDATE,
independent of how many million rows exist in total. No full-file
rewrites, no growing-with-size slowdown.

Each sheet gets its own DB file: progress_<sheet>.db
(If you have an old progress_<sheet>.json from a previous run, see
`migrate_json_to_sqlite()` at the bottom of this file - run it once
per sheet to import old progress before switching over.)

------------------------------------------------------------------
SETUP
------------------------------------------------------------------
pip install requests trafilatura playwright openpyxl tqdm
playwright install chromium

------------------------------------------------------------------
USAGE (single sheet)
------------------------------------------------------------------
python scrape_articles.py --sheet URLs_001 --stage1
python scrape_articles.py --sheet URLs_001 --all

------------------------------------------------------------------
USAGE (all sheets, one after another)
------------------------------------------------------------------
python scrape_articles.py --all-sheets --all
python scrape_articles.py --all-sheets --stage1
python scrape_articles.py --all-sheets --export

If you pass neither --sheet nor --all-sheets, it defaults to
--all-sheets (every sheet in the workbook, in file order).

------------------------------------------------------------------
ONE-TIME MIGRATION FROM AN OLDER JSON-BASED RUN
------------------------------------------------------------------
python scrape_articles.py --migrate-json --sheet URLs_001
python scrape_articles.py --migrate-json --all-sheets

------------------------------------------------------------------
RUNNING IN BACKGROUND WITH nohup
------------------------------------------------------------------
mkdir -p logs
nohup venv/bin/python -u code_safe_resume.py --sheet URLs_002 --stage1 \
  > logs/URLs_002_stage1.log 2>&1 &
echo $! > URLs_002_stage1.pid
disown
tail -f logs/URLs_002_stage1.log
kill "$(cat URLs_002_stage1.pid)"  # graceful stop; rerun to resume
"""

import argparse
import asyncio
from collections import Counter, defaultdict, deque
import faulthandler
import json
import ipaddress
import random
import signal
import socket
import sqlite3
import sys
import threading
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import dns.resolver
import requests
import trafilatura
import openpyxl
from urllib3.util.retry import Retry
from openpyxl.styles import Font
from tqdm import tqdm

# Emit Python thread stacks to stderr/nohup log if native code aborts again.
faulthandler.enable(all_threads=True)

# ============================================================
# CONFIG - edit these to match your setup
# ============================================================
BASE_DIR = Path(__file__).resolve().parent
INPUT_XLSX = BASE_DIR / "unique_gdelt_urls.xlsx"
SHEET_COLUMN_NAME = "sourceurl"   # header of the column that holds URLs (row 1)

# Stage 1 is network-heavy, but Trafilatura/lxml parsing also consumes CPU and
# native memory. Domain-aware scheduling prevents a clustered workbook from
# sending hundreds of simultaneous requests to one host.
STAGE1_MAX_WORKERS = 384
STAGE1_PARSE_CONCURRENCY = 24
STAGE1_PER_DOMAIN_CONCURRENCY = 4
STAGE1_MAX_PER_DOMAIN_CONCURRENCY = 32
STAGE1_MAX_IN_FLIGHT = STAGE1_MAX_WORKERS * 2
STAGE1_TIMEOUT = (2, 8)          # (connect timeout, read timeout), seconds
STAGE1_COMMIT_EVERY = 100         # smaller loss window on forced termination
STAGE1_SEED_BATCH_SIZE = 10_000
STAGE1_DB_READ_BATCH_SIZE = 10_000
STAGE1_MAX_RESPONSE_BYTES = 12 * 1024 * 1024  # reject pages larger than 12 MiB
STAGE1_DOWNLOAD_CHUNK_BYTES = 64 * 1024
STAGE1_RETRY_TOTAL = 0            # later passes/fallbacks handle retries
STAGE1_DOMAIN_BREAKER_THRESHOLD = 4
STAGE1_POOL_DOMAINS = 4096
STAGE1_DNS_TTL_SECONDS = 15 * 60
STAGE1_DNS_NEGATIVE_TTL_SECONDS = 60
STAGE1_DNS_MAX_CONCURRENT = 128
STAGE1_RETRY_WHERE = "status = 'PENDING'"

STAGE2_MAX_CONCURRENT = 64       # parallel Playwright tabs
STAGE2_TIMEOUT_MS = 20000        # ms per page load
STAGE2_PER_DOMAIN_DELAY = (0.2, 0.8) # random delay range (secs) between hits to same domain

# ---- Local Gemma / LLM topic tagging - FILL THESE IN ----
GEMMA_ENDPOINT = "http://<YOUR-LOCAL-IP>:<PORT>/api/generate"   # e.g. your Ollama endpoint
GEMMA_MODEL = "gemma3:1b"                                       # placeholder - set to your model name
ENABLE_TOPIC_TAGGING = True      # set False to skip Stage 3 entirely
GEMMA_TIMEOUT = 30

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


def log(msg):
    print(msg, flush=True)


# ============================================================
# SHARED HTTP POOL + SINGLE-FLIGHT DNS CACHE
# ============================================================
_parse_semaphore = threading.BoundedSemaphore(STAGE1_PARSE_CONCURRENCY)
_shutdown_requested = threading.Event()
_shared_session = None
_session_init_lock = threading.Lock()

_original_getaddrinfo = socket.getaddrinfo
_dns_cache = {}
_dns_cache_lock = threading.Lock()
_dns_key_locks = defaultdict(threading.Lock)
_dns_resolve_semaphore = threading.BoundedSemaphore(STAGE1_DNS_MAX_CONCURRENT)
_dns_negative_cache = {}
_dns_resolver = dns.resolver.Resolver(configure=False)
_dns_resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
_dns_resolver.rotate = True
_dns_resolver.timeout = 1.5
_dns_resolver.lifetime = 3.0


def _dns_answer(host, family):
    record_type = "AAAA" if family == socket.AF_INET6 else "A"
    try:
        answer = _dns_resolver.resolve(host, record_type)
    except dns.resolver.NoAnswer:
        if family == socket.AF_INET6:
            raise
        answer = _dns_resolver.resolve(host, "AAAA")
    addresses = [str(item) for item in answer][:1]
    ttl = answer.rrset.ttl if answer.rrset is not None else STAGE1_DNS_TTL_SECONDS
    return addresses, max(60, min(int(ttl), STAGE1_DNS_TTL_SECONDS))


def _build_addrinfo(addresses, port, family, sock_type, proto):
    try:
        port_number = int(port)
    except (TypeError, ValueError):
        port_number = socket.getservbyname(str(port), "tcp")

    result = []
    requested_type = sock_type or socket.SOCK_STREAM
    requested_proto = proto or socket.IPPROTO_TCP
    for address in addresses:
        resolved_family = socket.AF_INET6 if ":" in address else socket.AF_INET
        if family not in (0, socket.AF_UNSPEC, resolved_family):
            continue
        sockaddr = (
            (address, port_number, 0, 0)
            if resolved_family == socket.AF_INET6
            else (address, port_number)
        )
        result.append(
            (resolved_family, requested_type, requested_proto, "", sockaddr)
        )
    if not result:
        raise socket.gaierror(socket.EAI_NONAME, f"No address for {addresses!r}")
    return result


def _cached_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    """Resolve public hosts directly with TTL caching and single-flight misses."""
    if not host or str(host).lower() == "localhost":
        return _original_getaddrinfo(host, port, family, type, proto, flags)
    try:
        ipaddress.ip_address(str(host).strip("[]"))
        return _original_getaddrinfo(host, port, family, type, proto, flags)
    except ValueError:
        pass

    key = (str(host).lower(), port, family, type, proto, flags)
    now = time.monotonic()
    with _dns_cache_lock:
        cached = _dns_cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
        negative = _dns_negative_cache.get(key)
        if negative and negative[0] > now:
            raise socket.gaierror(*negative[1])
        key_lock = _dns_key_locks[key]

    with key_lock:
        now = time.monotonic()
        with _dns_cache_lock:
            cached = _dns_cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
            negative = _dns_negative_cache.get(key)
            if negative and negative[0] > now:
                raise socket.gaierror(*negative[1])

        try:
            with _dns_resolve_semaphore:
                addresses, ttl = _dns_answer(str(host), family)
            result = _build_addrinfo(addresses, port, family, type, proto)
        except dns.resolver.NXDOMAIN:
            error = socket.gaierror(socket.EAI_NONAME, f"NXDOMAIN: {host}")
            with _dns_cache_lock:
                _dns_negative_cache[key] = (
                    now + STAGE1_DNS_NEGATIVE_TTL_SECONDS,
                    error.args,
                )
            raise error
        except Exception as exc:
            if isinstance(exc, socket.gaierror):
                error = exc
            else:
                error = socket.gaierror(
                    socket.EAI_AGAIN,
                    f"DNS lookup failed for {host}: {type(exc).__name__}: {exc}",
                )
            with _dns_cache_lock:
                _dns_negative_cache[key] = (
                    now + STAGE1_DNS_NEGATIVE_TTL_SECONDS,
                    error.args,
                )
            raise error

        with _dns_cache_lock:
            _dns_cache[key] = (now + ttl, result)
            _dns_negative_cache.pop(key, None)
        return result


# Behind the crawler gateway (HTTPS_PROXY set) public resolvers are unreachable and the proxy resolves names,
# so the 8.8.8.8 resolver patch is not installed (sep v1.0).
_BEHIND_PROXY = bool(__import__("os").environ.get("HTTPS_PROXY") or __import__("os").environ.get("https_proxy"))
if not _BEHIND_PROXY:
    socket.getaddrinfo = _cached_getaddrinfo


def get_session():
    """Return one GET-only shared Session backed by urllib3's thread-safe pool."""
    global _shared_session
    if _shared_session is not None:
        return _shared_session

    with _session_init_lock:
        if _shared_session is not None:
            return _shared_session

        retry = Retry(
            total=STAGE1_RETRY_TOTAL,
            connect=STAGE1_RETRY_TOTAL,
            read=STAGE1_RETRY_TOTAL,
            status=STAGE1_RETRY_TOTAL,
            backoff_factor=0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            max_retries=retry,
            pool_connections=STAGE1_POOL_DOMAINS,
            pool_maxsize=STAGE1_PER_DOMAIN_CONCURRENCY,
            pool_block=True,
        )
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.headers.update(HEADERS)
        _shared_session = session
        return _shared_session


# ============================================================
# SQLITE PROGRESS STORE
# ============================================================
_db_lock = threading.Lock()  # guards writes; reads are cheap and rare

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    url TEXT PRIMARY KEY,
    domain TEXT,
    status TEXT,
    method TEXT,
    http_status INTEGER,
    title TEXT,
    content_excerpt TEXT,
    topic TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_status ON articles(status);
CREATE TABLE IF NOT EXISTS run_metadata (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def db_path_for(sheet):
    # Always use the script directory, regardless of the shell's current path.
    return BASE_DIR / f"progress_{sheet}.db"


def open_db(sheet):
    conn = sqlite3.connect(str(db_path_for(sheet)), check_same_thread=False, timeout=60)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=60000;")
    conn.execute("PRAGMA wal_autocheckpoint=1000;")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def seed_links(conn, links):
    """Insert URLs in bounded batches without building a second million-row list.

    Returns the number of non-empty URLs read from the workbook. Existing rows
    are kept unchanged, which makes every restart safe.
    """
    total = 0
    batch = []

    for url in links:
        batch.append((url, urlparse(url).netloc, "PENDING"))
        total += 1
        if len(batch) >= STAGE1_SEED_BATCH_SIZE:
            with _db_lock:
                conn.executemany(
                    "INSERT OR IGNORE INTO articles (url, domain, status) VALUES (?, ?, ?)",
                    batch,
                )
                conn.commit()
            batch.clear()

    if batch:
        with _db_lock:
            conn.executemany(
                "INSERT OR IGNORE INTO articles (url, domain, status) VALUES (?, ?, ?)",
                batch,
            )
            conn.commit()

    with _db_lock:
        conn.execute(
            "INSERT OR REPLACE INTO run_metadata (key, value) VALUES (?, ?)",
            ("workbook_seed_complete", "1"),
        )
        conn.commit()
    return total


def seed_is_complete(conn):
    row = conn.execute(
        "SELECT value FROM run_metadata WHERE key = ?",
        ("workbook_seed_complete",),
    ).fetchone()
    return bool(row and row[0] == "1")


def get_status_count(conn, status):
    row = conn.execute(
        "SELECT COUNT(*) FROM articles WHERE status = ?", (status,)
    ).fetchone()
    return int(row[0]) if row else 0


def get_retry_count(conn):
    row = conn.execute(f"SELECT COUNT(*) FROM articles WHERE {STAGE1_RETRY_WHERE}").fetchone()
    return int(row[0]) if row else 0


def get_urls_with_status(conn, status):
    """Compatibility helper used by Stage 2.

    Stage 1 deliberately avoids this function because loading nearly one
    million URLs into a list was one of the original memory problems.
    """
    cur = conn.execute("SELECT url FROM articles WHERE status = ?", (status,))
    return [row[0] for row in cur.fetchall()]


def iter_urls_with_status(conn, status, batch_size=STAGE1_DB_READ_BATCH_SIZE):
    """Yield URLs in rowid pages instead of loading all pending URLs into RAM.

    Paging avoids a long-lived SELECT transaction, allowing WAL checkpoints to
    continue while Stage 1 updates rows.
    """
    last_rowid = 0
    while not _shutdown_requested.is_set():
        rows = conn.execute(
            "SELECT rowid, url FROM articles "
            "WHERE status = ? AND rowid > ? "
            "ORDER BY rowid LIMIT ?",
            (status, last_rowid, batch_size),
        ).fetchall()
        if not rows:
            return
        for rowid, url in rows:
            last_rowid = rowid
            yield url


def update_record(conn, url, fields, commit=True):
    fields = dict(fields)
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [url]
    with _db_lock:
        conn.execute(f"UPDATE articles SET {set_clause} WHERE url = ?", values)
        if commit:
            conn.commit()


def get_status_counts(conn):
    cur = conn.execute("SELECT status, COUNT(*) FROM articles GROUP BY status")
    return dict(cur.fetchall())


def get_all_records(conn):
    cur = conn.execute(
        "SELECT url, domain, status, method, http_status, title, content_excerpt, topic, error FROM articles"
    )
    cols = ["url", "domain", "status", "method", "http_status", "title", "content_excerpt", "topic", "error"]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def get_records_by_status(conn, statuses):
    placeholders = ",".join("?" for _ in statuses)
    cur = conn.execute(
        f"SELECT url, domain, status, method, http_status, title, content_excerpt, topic, error "
        f"FROM articles WHERE status IN ({placeholders})",
        statuses,
    )
    cols = ["url", "domain", "status", "method", "http_status", "title", "content_excerpt", "topic", "error"]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


# ============================================================
# GRACEFUL SHUTDOWN - sqlite is committed continuously anyway,
# but this ensures a final commit + clean close on Ctrl+C/kill.
# ============================================================
_current_conn_ref = {"conn": None}


def _save_and_exit(signum, frame):
    # Do not close SQLite from inside the signal handler while the main thread
    # may be writing. Ask the loops to stop submitting work; they will finish
    # the small bounded in-flight set, commit, and close cleanly.
    if not _shutdown_requested.is_set():
        log(
            f"[Signal] Caught signal {signum}. "
            "Stopping new submissions and committing in-flight results..."
        )
        _shutdown_requested.set()


signal.signal(signal.SIGINT, _save_and_exit)
signal.signal(signal.SIGTERM, _save_and_exit)


# ============================================================
# WORKBOOK HELPERS
# ============================================================
def get_sheet_names():
    # Reading workbook.xml avoids loading the 1+ GiB shared-string table merely
    # to discover nine sheet names.
    with zipfile.ZipFile(INPUT_XLSX) as archive:
        root = ET.fromstring(archive.read("xl/workbook.xml"))
    namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    return [
        sheet.attrib["name"]
        for sheet in root.findall("x:sheets/x:sheet", namespace)
    ]


def output_json_for(sheet):
    return BASE_DIR / f"articles_output_{sheet}.json"


def output_done_json_for(sheet):
    return BASE_DIR / f"articles_output_{sheet}_done.json"


def output_pending_json_for(sheet):
    return BASE_DIR / f"articles_output_{sheet}_pending.json"


def output_failed_json_for(sheet):
    return BASE_DIR / f"articles_output_{sheet}_failed.json"


def output_xlsx_for(sheet):
    return BASE_DIR / f"articles_output_{sheet}.xlsx"


def iter_links(sheet):
    """Stream URLs from the workbook so a million-item Python list is avoided."""
    wb = openpyxl.load_workbook(INPUT_XLSX, read_only=True, data_only=True)
    try:
        ws = wb[sheet]
        header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        try:
            col_idx = [str(h).strip().lower() if h else "" for h in header].index(
                SHEET_COLUMN_NAME.lower()
            )
        except ValueError:
            col_idx = 0

        for row in ws.iter_rows(min_row=2, values_only=True):
            if col_idx < len(row):
                value = row[col_idx]
                if value and str(value).strip():
                    yield str(value).strip()
    finally:
        wb.close()


def load_links(sheet):
    # Retained for compatibility with any external imports. Stage 1 itself uses
    # iter_links() and therefore does not materialize the full sheet in memory.
    return list(iter_links(sheet))


def is_paywalled(text):
    lower = text.lower()
    return any(kw in lower for kw in PAYWALL_KEYWORDS)


# ============================================================
# STAGE 1 - fast pass (requests + trafilatura)
# ============================================================
def _decode_response_body(resp, body):
    encoding = resp.encoding or "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _parse_stage1_html(html, url, status_code, method):
    document = trafilatura.bare_extraction(
        html,
        url=url,
        fast=True,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
        with_metadata=True,
    )
    extracted = document.text if document else None
    title = document.title if document else None

    if not extracted or len(extracted.strip()) < 200:
        return {
            "status": "PENDING",
            "method": None,
            "http_status": status_code,
            "title": title,
            "content_excerpt": None,
            "topic": None,
            "error": "thin/blank content",
        }

    if is_paywalled(extracted) or (title and is_paywalled(title)):
        return {
            "status": "SKIPPED",
            "method": None,
            "http_status": status_code,
            "title": title,
            "content_excerpt": None,
            "topic": None,
            "error": "paywall detected",
        }

    return {
        "status": "DONE",
        "method": method,
        "http_status": status_code,
        "title": title,
        "content_excerpt": extracted,
        "topic": None,
        "error": None,
    }


def stage1_fetch_one(url):
    """Download and parse one URL with strict memory bounds.

    All results are plain dictionaries so the main thread can write them to
    SQLite. A normal worker error never terminates the run. Native parser bugs
    cannot be caught by Python, but parser concurrency and page size are capped
    to greatly reduce that risk.
    """
    try:
        session = get_session()
        with session.get(
            url,
            timeout=STAGE1_TIMEOUT,
            allow_redirects=True,
            stream=True,
        ) as resp:
            status_code = resp.status_code

            if status_code >= 400:
                # 403/408/425/429/5xx may succeed in Playwright or on a later run.
                retryable = status_code in (403, 408, 425, 429) or status_code >= 500
                return {
                    "status": "PENDING" if retryable else "FAILED",
                    "method": None,
                    "http_status": status_code,
                    "title": None,
                    "content_excerpt": None,
                    "topic": None,
                    "error": "HTTP error",
                }

            content_type = (resp.headers.get("Content-Type") or "").lower()
            if content_type and not any(
                allowed in content_type
                for allowed in ("text/html", "application/xhtml+xml", "text/plain")
            ):
                return {
                    "status": "FAILED",
                    "method": None,
                    "http_status": status_code,
                    "title": None,
                    "content_excerpt": None,
                    "topic": None,
                    "error": f"unsupported content type: {content_type[:120]}",
                }

            declared_size = resp.headers.get("Content-Length")
            if declared_size:
                try:
                    if int(declared_size) > STAGE1_MAX_RESPONSE_BYTES:
                        return {
                            "status": "FAILED",
                            "method": None,
                            "http_status": status_code,
                            "title": None,
                            "content_excerpt": None,
                            "topic": None,
                            "error": (
                                "response too large: "
                                f"Content-Length={declared_size} bytes"
                            ),
                        }
                except ValueError:
                    pass

            body = bytearray()
            for chunk in resp.iter_content(chunk_size=STAGE1_DOWNLOAD_CHUNK_BYTES):
                if _shutdown_requested.is_set():
                    return {
                        "status": "PENDING",
                        "method": None,
                        "http_status": status_code,
                        "title": None,
                        "content_excerpt": None,
                        "topic": None,
                        "error": "shutdown requested during download",
                    }
                if not chunk:
                    continue
                body.extend(chunk)
                if len(body) > STAGE1_MAX_RESPONSE_BYTES:
                    return {
                        "status": "FAILED",
                        "method": None,
                        "http_status": status_code,
                        "title": None,
                        "content_excerpt": None,
                        "topic": None,
                        "error": (
                            "response exceeded "
                            f"{STAGE1_MAX_RESPONSE_BYTES} byte limit"
                        ),
                    }

        html = _decode_response_body(resp, bytes(body))
        del body

        with _parse_semaphore:
            return _parse_stage1_html(
                html, url, status_code, "fast-threaded"
            )

    except requests.exceptions.RequestException as exc:
        return {
            "status": "PENDING",
            "method": None,
            "http_status": None,
            "title": None,
            "content_excerpt": None,
            "topic": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    except Exception as exc:
        # Catch parser/decoding Python exceptions. A native SIGABRT/segfault is
        # outside Python's exception model, which is why concurrency is bounded.
        return {
            "status": "PENDING",
            "method": None,
            "http_status": None,
            "title": None,
            "content_excerpt": None,
            "topic": None,
            "error": f"Unhandled worker error: {type(exc).__name__}: {exc}",
        }


def _load_pending_domain_queues(conn):
    """Use RAM to de-cluster pending URLs into per-domain FIFO queues."""
    queues = defaultdict(deque)
    cursor = conn.execute(
        "SELECT url, COALESCE(domain, '') FROM articles "
        f"WHERE {STAGE1_RETRY_WHERE} ORDER BY rowid"
    )
    while True:
        rows = cursor.fetchmany(STAGE1_DB_READ_BATCH_SIZE)
        if not rows:
            break
        for url, domain in rows:
            queues[domain].append(url)
    return queues


def _is_domain_breaker_failure(result):
    if result.get("status") != "PENDING":
        return False
    status = result.get("http_status")
    if status in (403, 408, 425, 429) or (status is not None and status >= 500):
        return True
    error = result.get("error") or ""
    return error.startswith((
        "ConnectionError:",
        "ConnectTimeout:",
        "ReadTimeout:",
        "ProxyError:",
        "SSLError:",
        "TimeoutError:",
        "ClientConnector",
        "ClientOSError:",
        "ClientSSLError:",
        "ServerTimeoutError:",
    ))


async def _stage1_fetch_one_async(session, url, parser_pool):
    try:
        async with session.get(url, allow_redirects=True) as response:
            status_code = response.status
            if status_code >= 400:
                retryable = (
                    status_code in (403, 408, 425, 429)
                    or status_code >= 500
                )
                return {
                    "status": "PENDING" if retryable else "FAILED",
                    "method": None,
                    "http_status": status_code,
                    "title": None,
                    "content_excerpt": None,
                    "topic": None,
                    "error": "HTTP error",
                }

            content_type = (response.headers.get("Content-Type") or "").lower()
            if content_type and not any(
                allowed in content_type
                for allowed in ("text/html", "application/xhtml+xml", "text/plain")
            ):
                return {
                    "status": "FAILED",
                    "method": None,
                    "http_status": status_code,
                    "title": None,
                    "content_excerpt": None,
                    "topic": None,
                    "error": f"unsupported content type: {content_type[:120]}",
                }

            declared_size = response.headers.get("Content-Length")
            if declared_size:
                try:
                    if int(declared_size) > STAGE1_MAX_RESPONSE_BYTES:
                        return {
                            "status": "FAILED",
                            "method": None,
                            "http_status": status_code,
                            "title": None,
                            "content_excerpt": None,
                            "topic": None,
                            "error": (
                                "response too large: "
                                f"Content-Length={declared_size} bytes"
                            ),
                        }
                except ValueError:
                    pass

            body = bytearray()
            async for chunk in response.content.iter_chunked(
                STAGE1_DOWNLOAD_CHUNK_BYTES
            ):
                if _shutdown_requested.is_set():
                    return {
                        "status": "PENDING",
                        "method": None,
                        "http_status": status_code,
                        "title": None,
                        "content_excerpt": None,
                        "topic": None,
                        "error": "shutdown requested during download",
                    }
                body.extend(chunk)
                if len(body) > STAGE1_MAX_RESPONSE_BYTES:
                    return {
                        "status": "FAILED",
                        "method": None,
                        "http_status": status_code,
                        "title": None,
                        "content_excerpt": None,
                        "topic": None,
                        "error": (
                            "response exceeded "
                            f"{STAGE1_MAX_RESPONSE_BYTES} byte limit"
                        ),
                    }

            encoding = response.charset or "utf-8"
            try:
                html = bytes(body).decode(encoding, errors="replace")
            except LookupError:
                html = bytes(body).decode("utf-8", errors="replace")
            del body

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            parser_pool,
            _parse_stage1_html,
            html,
            url,
            status_code,
            "fast-async",
        )
    except asyncio.TimeoutError as exc:
        return {
            "status": "PENDING",
            "method": None,
            "http_status": None,
            "title": None,
            "content_excerpt": None,
            "topic": None,
            "error": f"TimeoutError: {exc}",
        }
    except aiohttp.ClientError as exc:
        return {
            "status": "PENDING",
            "method": None,
            "http_status": None,
            "title": None,
            "content_excerpt": None,
            "topic": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    except Exception as exc:
        return {
            "status": "PENDING",
            "method": None,
            "http_status": None,
            "title": None,
            "content_excerpt": None,
            "topic": None,
            "error": f"Async worker error: {type(exc).__name__}: {exc}",
        }


async def _run_stage1_async(sheet, stage1_limit=None):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from aiohttp.resolver import AsyncResolver

    _shutdown_requested.clear()
    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn
    # Trafilatura/lxml can segfault during concurrent extraction in threads.
    # Spawned processes isolate C-extension state and use multiple CPU cores.
    parser_pool = ProcessPoolExecutor(
        max_workers=STAGE1_PARSE_CONCURRENCY,
        mp_context=multiprocessing.get_context("spawn"),
    )

    try:
        if seed_is_complete(conn):
            total_links = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            log(
                f"[{sheet}] [Stage 1 async] Reusing completed SQLite seed "
                f"({total_links:,} URLs)"
            )
        else:
            total_links = seed_links(conn, iter_links(sheet))

        todo_count = get_retry_count(conn)
        target_count = min(todo_count, stage1_limit) if stage1_limit else todo_count
        log(
            f"[{sheet}] [Stage 1 async] {todo_count} PENDING; "
            f"attempt target={target_count} (of {total_links} workbook URLs)"
        )
        log(
            f"[{sheet}] [Stage 1 async] connections={STAGE1_MAX_WORKERS}, "
            f"parser_slots={STAGE1_PARSE_CONCURRENCY}, "
            f"per_domain={STAGE1_PER_DOMAIN_CONCURRENCY}.."
            f"{STAGE1_MAX_PER_DOMAIN_CONCURRENCY}, "
            f"timeout={STAGE1_TIMEOUT}"
        )
        if not target_count:
            return

        log(f"[{sheet}] [Stage 1 async] Loading domain queues into RAM...")
        domain_queues = _load_pending_domain_queues(conn)
        active_domains = deque(domain_queues)
        domain_in_flight = Counter()
        domain_failures = Counter()
        domain_successes = Counter()
        domain_limits = defaultdict(lambda: STAGE1_PER_DOMAIN_CONCURRENCY)
        blocked_domains = set()
        submitted_count = 0
        completed_count = 0
        deferred_count = 0
        outstanding = 0
        source_exhausted = False

        log(
            f"[{sheet}] [Stage 1 async] Queued {todo_count:,} URLs across "
            f"{len(active_domains):,} domains"
        )

        resolver = None if _BEHIND_PROXY else AsyncResolver(nameservers=["8.8.8.8", "1.1.1.1"])
        connector = aiohttp.TCPConnector(
            limit=STAGE1_MAX_WORKERS,
            limit_per_host=STAGE1_MAX_PER_DOMAIN_CONCURRENCY,
            ttl_dns_cache=STAGE1_DNS_TTL_SECONDS,
            resolver=resolver,
            family=socket.AF_INET,
            keepalive_timeout=30,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(
            total=sum(STAGE1_TIMEOUT) + 2,
            connect=STAGE1_TIMEOUT[0],
            sock_connect=STAGE1_TIMEOUT[0],
            sock_read=STAGE1_TIMEOUT[1],
        )
        job_queue = asyncio.Queue(maxsize=STAGE1_MAX_IN_FLIGHT)
        result_queue = asyncio.Queue()
        bar = tqdm(
            total=target_count,
            desc=f"[{sheet}] Stage1-async",
            unit="url",
            dynamic_ncols=True,
        )

        def next_job():
            nonlocal source_exhausted, submitted_count, deferred_count
            if submitted_count >= target_count:
                source_exhausted = True
                return None

            spins = len(active_domains)
            while spins:
                domain = active_domains.popleft()
                queue = domain_queues[domain]

                if domain in blocked_domains:
                    deferred_count += len(queue)
                    queue.clear()
                    spins -= 1
                    continue
                if not queue:
                    spins -= 1
                    continue
                if domain_in_flight[domain] >= domain_limits[domain]:
                    active_domains.append(domain)
                    spins -= 1
                    continue

                url = queue.popleft()
                domain_in_flight[domain] += 1
                submitted_count += 1
                if queue:
                    active_domains.append(domain)
                return url, domain

            if not active_domains:
                source_exhausted = True
            return None

        def fill_jobs():
            nonlocal outstanding
            while (
                not source_exhausted
                and not _shutdown_requested.is_set()
                and outstanding < STAGE1_MAX_IN_FLIGHT
            ):
                job = next_job()
                if job is None:
                    break
                job_queue.put_nowait(job)
                outstanding += 1

        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=True,
            timeout=timeout,
            headers=HEADERS,
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=True,
        ) as session:
            async def worker():
                while True:
                    job = await job_queue.get()
                    if job is None:
                        job_queue.task_done()
                        return
                    url, domain = job
                    result = await _stage1_fetch_one_async(
                        session, url, parser_pool
                    )
                    await result_queue.put((url, domain, result))
                    job_queue.task_done()

            worker_tasks = [
                asyncio.create_task(worker())
                for _ in range(STAGE1_MAX_WORKERS)
            ]
            fill_jobs()

            try:
                while outstanding:
                    url, domain, result = await result_queue.get()
                    outstanding -= 1
                    domain_in_flight[domain] -= 1

                    if _is_domain_breaker_failure(result):
                        domain_failures[domain] += 1
                        domain_successes[domain] = 0
                        if (
                            domain_failures[domain]
                            >= STAGE1_DOMAIN_BREAKER_THRESHOLD
                            and domain not in blocked_domains
                        ):
                            blocked_domains.add(domain)
                            queued = len(domain_queues[domain])
                            deferred_count += queued
                            domain_queues[domain].clear()
                            bar.update(min(queued, max(0, target_count - bar.n)))
                            log(
                                f"[{sheet}] [Circuit breaker] {domain}: "
                                f"{domain_failures[domain]} consecutive failures; "
                                f"deferred {queued:,} URLs"
                            )
                    else:
                        domain_failures[domain] = 0
                        if result.get("http_status") is not None:
                            domain_successes[domain] += 1
                            if domain_successes[domain] in (4, 12, 28):
                                domain_limits[domain] = min(
                                    STAGE1_MAX_PER_DOMAIN_CONCURRENCY,
                                    domain_limits[domain] * 2,
                                )

                    completed_count += 1
                    update_record(
                        conn,
                        url,
                        result,
                        commit=(completed_count % STAGE1_COMMIT_EVERY == 0),
                    )
                    bar.update(1)
                    result_queue.task_done()
                    fill_jobs()
            finally:
                for _ in worker_tasks:
                    await job_queue.put(None)
                await asyncio.gather(*worker_tasks, return_exceptions=True)

        conn.commit()
        bar.close()
        log(
            f"[{sheet}] [Stage 1 async] attempted={completed_count:,}, "
            f"deferred_by_breakers={deferred_count:,}, "
            f"blocked_domains={len(blocked_domains):,}"
        )
        _print_summary(conn, f"{sheet} - Stage 1 async")
    finally:
        parser_pool.shutdown(wait=True, cancel_futures=True)
        _current_conn_ref["conn"] = None
        conn.close()


def run_stage1_async(sheet, stage1_limit=None):
    asyncio.run(_run_stage1_async(sheet, stage1_limit))


def run_stage1(sheet, stage1_limit=None):
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    _shutdown_requested.clear()
    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn

    try:
        if seed_is_complete(conn):
            total_links = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            log(
                f"[{sheet}] [Stage 1] Reusing completed SQLite seed "
                f"({total_links:,} URLs)"
            )
        else:
            total_links = seed_links(conn, iter_links(sheet))
        todo_count = get_retry_count(conn)
        target_count = min(todo_count, stage1_limit) if stage1_limit else todo_count
        log(
            f"[{sheet}] [Stage 1] {todo_count} PENDING links; "
            f"attempt target={target_count} (of {total_links} workbook URLs)"
        )
        log(
            f"[{sheet}] [Stage 1] workers={STAGE1_MAX_WORKERS}, "
            f"parser_slots={STAGE1_PARSE_CONCURRENCY}, "
            f"per_domain={STAGE1_PER_DOMAIN_CONCURRENCY}, "
            f"max_in_flight={STAGE1_MAX_IN_FLIGHT}, "
            f"timeout={STAGE1_TIMEOUT}, retries={STAGE1_RETRY_TOTAL}"
        )

        if not target_count:
            return

        log(f"[{sheet}] [Stage 1] Loading domain queues into RAM...")
        domain_queues = _load_pending_domain_queues(conn)
        active_domains = deque(domain_queues)
        domain_in_flight = Counter()
        domain_failures = Counter()
        blocked_domains = set()
        in_flight = {}
        source_exhausted = False
        submitted_count = 0
        completed_count = 0
        deferred_count = 0

        log(
            f"[{sheet}] [Stage 1] Queued {todo_count:,} URLs across "
            f"{len(active_domains):,} domains"
        )

        executor = ThreadPoolExecutor(
            max_workers=STAGE1_MAX_WORKERS,
            thread_name_prefix="stage1",
        )
        bar = tqdm(
            total=target_count,
            desc=f"[{sheet}] Stage1",
            unit="url",
            dynamic_ncols=True,
        )

        def next_job():
            nonlocal source_exhausted, submitted_count, deferred_count
            if submitted_count >= target_count:
                source_exhausted = True
                return None

            spins = len(active_domains)
            while spins:
                domain = active_domains.popleft()
                queue = domain_queues[domain]

                if domain in blocked_domains:
                    deferred_count += len(queue)
                    queue.clear()
                    spins -= 1
                    continue

                if not queue:
                    spins -= 1
                    continue

                if domain_in_flight[domain] >= STAGE1_PER_DOMAIN_CONCURRENCY:
                    active_domains.append(domain)
                    spins -= 1
                    continue

                url = queue.popleft()
                domain_in_flight[domain] += 1
                submitted_count += 1
                if queue:
                    active_domains.append(domain)
                return url, domain

            if not active_domains:
                source_exhausted = True
            return None

        def fill_queue():
            while (
                not source_exhausted
                and not _shutdown_requested.is_set()
                and len(in_flight) < STAGE1_MAX_IN_FLIGHT
            ):
                job = next_job()
                if job is None:
                    break
                url, domain = job
                future = executor.submit(stage1_fetch_one, url)
                in_flight[future] = (url, domain)

        try:
            fill_queue()

            while in_flight:
                finished, _ = wait(
                    tuple(in_flight),
                    timeout=1.0,
                    return_when=FIRST_COMPLETED,
                )
                if not finished:
                    continue

                for future in finished:
                    url, domain = in_flight.pop(future)
                    domain_in_flight[domain] -= 1
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {
                            "status": "PENDING",
                            "method": None,
                            "http_status": None,
                            "title": None,
                            "content_excerpt": None,
                            "topic": None,
                            "error": (
                                "Unhandled future error: "
                                f"{type(exc).__name__}: {exc}"
                            ),
                        }

                    if _is_domain_breaker_failure(result):
                        domain_failures[domain] += 1
                        if (
                            domain_failures[domain]
                            >= STAGE1_DOMAIN_BREAKER_THRESHOLD
                            and domain not in blocked_domains
                        ):
                            blocked_domains.add(domain)
                            queued = len(domain_queues[domain])
                            deferred_count += queued
                            domain_queues[domain].clear()
                            bar.update(min(queued, max(0, target_count - bar.n)))
                            log(
                                f"[{sheet}] [Circuit breaker] {domain}: "
                                f"{domain_failures[domain]} consecutive failures; "
                                f"deferred {queued:,} URLs"
                            )
                    else:
                        domain_failures[domain] = 0

                    completed_count += 1
                    update_record(
                        conn,
                        url,
                        result,
                        commit=(completed_count % STAGE1_COMMIT_EVERY == 0),
                    )
                    bar.update(1)

                fill_queue()

            conn.commit()
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
            conn.commit()
            bar.close()

        log(
            f"[{sheet}] [Stage 1] attempted={completed_count:,}, "
            f"deferred_by_breakers={deferred_count:,}, "
            f"blocked_domains={len(blocked_domains):,}"
        )
        _print_summary(conn, f"{sheet} - Stage 1")
        if _shutdown_requested.is_set():
            log(
                f"[{sheet}] [Stage 1] Graceful stop complete. "
                "Run the same command to resume remaining PENDING rows."
            )
    finally:
        _current_conn_ref["conn"] = None
        conn.close()


# ============================================================
# STAGE 2 - Playwright fallback for leftovers
# ============================================================
async def stage2_fetch_one(context, url, domain_locks):
    domain = urlparse(url).netloc
    lock = domain_locks.setdefault(domain, asyncio.Lock())

    async with lock:
        await asyncio.sleep(random.uniform(*STAGE2_PER_DOMAIN_DELAY))
        page = await context.new_page()
        try:
            await page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "font", "media", "stylesheet")
                else route.continue_(),
            )
            resp = await page.goto(url, timeout=STAGE2_TIMEOUT_MS, wait_until="domcontentloaded")
            await page.wait_for_timeout(500)
            html = await page.content()
            status_code = resp.status if resp else None

            extracted = trafilatura.extract(
                html, include_comments=False, include_tables=False,
                favor_precision=True, url=url,
            )
            metadata = trafilatura.extract_metadata(html)
            title = metadata.title if metadata else None

            if not extracted or len(extracted.strip()) < 200:
                return {"status": "FAILED", "http_status": status_code, "error": "thin/blank after render"}

            if is_paywalled(extracted) or (title and is_paywalled(title)):
                return {"status": "SKIPPED", "http_status": status_code, "error": "paywall detected"}

            return {
                "status": "DONE",
                "method": "playwright",
                "http_status": status_code,
                "title": title,
                "content_excerpt": extracted,
            }
        except Exception as e:
            return {"status": "FAILED", "error": f"{type(e).__name__}: {e}"}
        finally:
            await page.close()


async def _run_stage2_async(sheet, stage2_limit=None):
    from playwright.async_api import async_playwright

    _shutdown_requested.clear()
    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn

    todo = get_urls_with_status(conn, "PENDING")
    if stage2_limit is not None:
        todo = todo[:stage2_limit]
    log(f"[{sheet}] [Stage 2] {len(todo)} links need Playwright")

    if not todo:
        conn.close()
        return

    semaphore = asyncio.Semaphore(STAGE2_MAX_CONCURRENT)
    domain_locks = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=HEADERS["User-Agent"],
            viewport={"width": 1366, "height": 768},
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        async def worker(url):
            async with semaphore:
                result = await stage2_fetch_one(context, url, domain_locks)
                update_record(conn, url, result, commit=False)

        chunk_size = max(STAGE2_MAX_CONCURRENT * 4, 64)
        bar = tqdm(total=len(todo), desc=f"[{sheet}] Stage2", unit="url", dynamic_ncols=True)
        for i in range(0, len(todo), chunk_size):
            chunk = todo[i:i + chunk_size]
            await asyncio.gather(*(worker(u) for u in chunk))
            conn.commit()  # one commit per chunk, not per URL
            bar.update(len(chunk))
        bar.close()

        await browser.close()

    conn.commit()
    _print_summary(conn, f"{sheet} - Stage 2")
    conn.close()


def run_stage2(sheet, stage2_limit=None):
    asyncio.run(_run_stage2_async(sheet, stage2_limit))


# ============================================================
# STAGE 3 - topic tagging via local Gemma model
# ============================================================
def tag_topic(title, excerpt):
    prompt = (
        "Read this news article title and excerpt. Reply with ONLY a short "
        "topic/category label (2-5 words), nothing else.\n\n"
        f"Title: {title}\n\nExcerpt: {excerpt[:800]}"
    )
    try:
        resp = requests.post(
            GEMMA_ENDPOINT,
            json={"model": GEMMA_MODEL, "prompt": prompt, "stream": False},
            timeout=GEMMA_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("response", "").strip() or data.get("text", "").strip()
    except Exception as e:
        return f"[tagging failed: {type(e).__name__}]"


def run_stage3(sheet):
    _shutdown_requested.clear()
    if not ENABLE_TOPIC_TAGGING:
        log(f"[{sheet}] [Stage 3] Skipped (ENABLE_TOPIC_TAGGING = False)")
        return

    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn

    cur = conn.execute(
        "SELECT url, title, content_excerpt FROM articles WHERE status = 'DONE' AND (topic IS NULL OR topic = '')"
    )
    todo = cur.fetchall()
    log(f"[{sheet}] [Stage 3] Tagging topics for {len(todo)} articles")

    if not todo:
        conn.close()
        return

    bar = tqdm(todo, desc=f"[{sheet}] Stage3", unit="article", dynamic_ncols=True)
    for i, (url, title, excerpt) in enumerate(bar, 1):
        topic = tag_topic(title or "", excerpt or "")
        update_record(conn, url, {"topic": topic}, commit=(i % 20 == 0))
    bar.close()

    conn.commit()
    log(f"[{sheet}] [Stage 3] Done.")
    conn.close()


# ============================================================
# EXPORT - JSON + Excel (one pair of files per sheet)
# ============================================================
def export_outputs(sheet):
    """Stream DB rows directly to compact JSON and a write-only XLSX.

    This keeps memory bounded for million-row sheets. Final files are replaced
    atomically only after the complete export succeeds, so an interruption
    leaves the previous completed export untouched and only `.tmp` files may
    remain.
    """
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.utils import get_column_letter

    conn = open_db(sheet)

    output_json = Path(output_json_for(sheet))
    output_done = Path(output_done_json_for(sheet))
    output_pending = Path(output_pending_json_for(sheet))
    output_failed = Path(output_failed_json_for(sheet))
    output_xlsx = Path(output_xlsx_for(sheet))

    temp_paths = {
        "all": output_json.with_name(output_json.name + ".tmp"),
        "done": output_done.with_name(output_done.name + ".tmp"),
        "pending": output_pending.with_name(output_pending.name + ".tmp"),
        "failed": output_failed.with_name(output_failed.name + ".tmp"),
        "xlsx": output_xlsx.with_name(output_xlsx.name + ".tmp"),
    }

    db_counts = get_status_counts(conn)
    db_done = db_counts.get("DONE", 0)
    db_pending = db_counts.get("PENDING", 0)
    db_failed = db_counts.get("FAILED", 0) + db_counts.get("SKIPPED", 0)
    db_total = sum(db_counts.values())

    log(
        f"[{sheet}] [Export] Streaming {db_total:,} rows: "
        f"DONE={db_done:,}, PENDING={db_pending:,}, "
        f"FAILED/SKIPPED={db_failed:,}"
    )

    # Write-only mode prevents openpyxl from retaining a million rows/cells.
    wb = openpyxl.Workbook(write_only=True)
    ws_done = wb.create_sheet("Done")
    ws_pending = wb.create_sheet("Pending")
    ws_failed = wb.create_sheet("Failed")

    def set_widths(ws, widths):
        for index, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(index)].width = width

    def append_header(ws, headers):
        row = []
        for value in headers:
            cell = WriteOnlyCell(ws, value=value)
            cell.font = Font(name="Arial", bold=True)
            row.append(cell)
        ws.append(row)

    done_headers = [
        "url", "domain", "method", "http_status", "title", "topic",
        "content_excerpt",
    ]
    pending_headers = ["url", "domain", "http_status", "error"]
    failed_headers = ["url", "domain", "status", "http_status", "error"]

    append_header(
        ws_done,
        ["url", "domain", "method", "http_status", "title", "topic", "content"],
    )
    append_header(ws_pending, pending_headers)
    append_header(ws_failed, failed_headers)
    set_widths(ws_done, [50, 25, 12, 12, 40, 20, 100])
    set_widths(ws_pending, [50, 25, 12, 40])
    set_widths(ws_failed, [50, 25, 12, 12, 40])

    def excel_safe(value):
        if not isinstance(value, str):
            return value
        # Excel cells cannot contain XML control characters and are limited to
        # 32,767 characters. JSON still receives the complete original text.
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
        return value[:32767]

    json_files = {
        "all": open(temp_paths["all"], "w", encoding="utf-8"),
        "done": open(temp_paths["done"], "w", encoding="utf-8"),
        "pending": open(temp_paths["pending"], "w", encoding="utf-8"),
        "failed": open(temp_paths["failed"], "w", encoding="utf-8"),
    }
    first_item = {key: True for key in json_files}

    def write_json_item(bucket, record):
        fp = json_files[bucket]
        if not first_item[bucket]:
            fp.write(",\n")
        json.dump(
            record,
            fp,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        first_item[bucket] = False

    exported = {"done": 0, "pending": 0, "failed": 0}
    cols = [
        "url", "domain", "status", "method", "http_status", "title",
        "content_excerpt", "topic", "error",
    ]

    try:
        for fp in json_files.values():
            fp.write("[\n")

        cursor = conn.execute(
            "SELECT url, domain, status, method, http_status, title, "
            "content_excerpt, topic, error FROM articles"
        )

        bar = tqdm(
            total=db_total,
            desc=f"[{sheet}] Export",
            unit="row",
            dynamic_ncols=True,
            mininterval=0.5,
        )

        while True:
            rows = cursor.fetchmany(5000)
            if not rows:
                break

            for row in rows:
                record = dict(zip(cols, row))
                status = record["status"]
                write_json_item("all", record)

                if status == "DONE":
                    write_json_item("done", record)
                    ws_done.append([
                        excel_safe(record.get(name)) for name in done_headers
                    ])
                    exported["done"] += 1
                elif status == "PENDING":
                    write_json_item("pending", record)
                    ws_pending.append([
                        excel_safe(record.get(name)) for name in pending_headers
                    ])
                    exported["pending"] += 1
                elif status in ("FAILED", "SKIPPED"):
                    write_json_item("failed", record)
                    ws_failed.append([
                        excel_safe(record.get(name)) for name in failed_headers
                    ])
                    exported["failed"] += 1

                bar.update(1)

        bar.close()

        for fp in json_files.values():
            fp.write("\n]\n")
            fp.flush()

    finally:
        for fp in json_files.values():
            try:
                fp.close()
            except Exception:
                pass
        conn.close()

    expected = {
        "done": db_done,
        "pending": db_pending,
        "failed": db_failed,
    }
    if exported != expected:
        raise RuntimeError(
            f"Export count mismatch: expected={expected}, actual={exported}. "
            "Temporary files were retained; final files were not replaced."
        )

    log(f"[{sheet}] [Export] Saving write-only XLSX...")
    wb.save(temp_paths["xlsx"])

    # Replace final files only after every output has completed successfully.
    temp_paths["all"].replace(output_json)
    temp_paths["done"].replace(output_done)
    temp_paths["pending"].replace(output_pending)
    temp_paths["failed"].replace(output_failed)
    temp_paths["xlsx"].replace(output_xlsx)

    log(f"[{sheet}] [Export] Wrote:")
    log(f"[{sheet}]   {output_json}  (all {db_total:,} records)")
    log(f"[{sheet}]   {output_done}  ({db_done:,} records)")
    log(f"[{sheet}]   {output_pending}  ({db_pending:,} records)")
    log(
        f"[{sheet}]   {output_failed}  "
        f"({db_failed:,} records, includes SKIPPED/paywalled)"
    )
    log(f"[{sheet}]   {output_xlsx}  (Done/Pending/Failed tabs)")
    log(f"[{sheet}] [Export] Verified counts successfully.")


def _print_summary(conn, label):
    counts = get_status_counts(conn)
    log(f"[{label}] Summary: {counts}")


# ============================================================
# ONE-TIME MIGRATION: old progress_<sheet>.json -> progress_<sheet>.db
# ============================================================
def migrate_json_to_sqlite(sheet):
    json_file = f"progress_{sheet}.json"
    if not Path(json_file).exists():
        log(f"[{sheet}] [Migrate] No {json_file} found, skipping.")
        return

    log(f"[{sheet}] [Migrate] Reading {json_file} ...")
    with open(json_file, encoding="utf-8") as f:
        old_progress = json.load(f)

    conn = open_db(sheet)
    rows = []
    for url, rec in old_progress.items():
        rows.append((
            url,
            rec.get("domain") or urlparse(url).netloc,
            rec.get("status") or "PENDING",
            rec.get("method"),
            rec.get("http_status"),
            rec.get("title"),
            rec.get("content_excerpt"),
            rec.get("topic"),
            rec.get("error"),
        ))

    with _db_lock:
        conn.executemany(
            """INSERT INTO articles
               (url, domain, status, method, http_status, title, content_excerpt, topic, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET
                 domain=excluded.domain, status=excluded.status, method=excluded.method,
                 http_status=excluded.http_status, title=excluded.title,
                 content_excerpt=excluded.content_excerpt, topic=excluded.topic, error=excluded.error
            """,
            rows,
        )
        conn.commit()

    log(f"[{sheet}] [Migrate] Imported {len(rows)} records into {db_path_for(sheet)}.")
    conn.close()


# ============================================================
# PER-SHEET ORCHESTRATION
# ============================================================
def run_selected_stage1(sheet, args):
    if args.http_engine == "async":
        run_stage1_async(sheet, args.stage1_limit)
    else:
        run_stage1(sheet, args.stage1_limit)


def process_sheet(sheet, args):
    log(f"\n========== STARTING SHEET: {sheet} ==========")
    if args.migrate_json:
        migrate_json_to_sqlite(sheet)
        return

    if args.all:
        run_selected_stage1(sheet, args)
        if _shutdown_requested.is_set():
            log(f"[{sheet}] Shutdown requested; not starting later stages.")
            return
        run_stage2(sheet, args.stage2_limit)
        if _shutdown_requested.is_set():
            log(f"[{sheet}] Shutdown requested; not starting later stages.")
            return
        run_stage3(sheet)
        if _shutdown_requested.is_set():
            log(f"[{sheet}] Shutdown requested; export was not started.")
            return
        export_outputs(sheet)
    else:
        if args.stage1:
            run_selected_stage1(sheet, args)
        if _shutdown_requested.is_set():
            return
        if args.stage2:
            run_stage2(sheet, args.stage2_limit)
        if _shutdown_requested.is_set():
            return
        if args.stage3:
            run_stage3(sheet)
        if _shutdown_requested.is_set():
            return
        if args.export:
            export_outputs(sheet)

    log(f"========== FINISHED SHEET: {sheet} ==========\n")


# ============================================================
# CLI
# ============================================================
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage1", action="store_true", help="Run fast requests+trafilatura pass")
    parser.add_argument("--stage1-limit", type=int, default=None, help="Attempt at most N pending URLs per sheet")
    parser.add_argument("--http-engine", choices=("async", "threaded"), default="async", help="Stage 1 network engine")
    parser.add_argument("--workers", type=int, default=None, help="Override Stage 1 worker count")
    parser.add_argument("--parse-concurrency", type=int, default=None, help="Override parser slots")
    parser.add_argument("--domain-concurrency", type=int, default=None, help="Override requests per domain")
    parser.add_argument("--breaker-threshold", type=int, default=None, help="Consecutive domain failures before deferring during Stage 1")
    parser.add_argument("--retry-category", choices=("all", "thin200", "deferred", "ratelimited"), default="all", help="Pending category for Stage 1 recovery")
    parser.add_argument("--stage2", action="store_true", help="Run Playwright fallback pass")
    parser.add_argument("--stage2-limit", type=int, default=None, help="Process at most N pending URLs per sheet in Stage 2")
    parser.add_argument("--stage2-concurrency", type=int, default=None, help="Override Playwright fallback tab count")
    parser.add_argument("--stage3", action="store_true", help="Run Gemma topic tagging")
    parser.add_argument("--export", action="store_true", help="(Re)write JSON + Excel outputs")
    parser.add_argument("--all", action="store_true", help="Run all stages in order")
    parser.add_argument("--sheet", type=str, default=None, help="Process only this one sheet name")
    parser.add_argument("--all-sheets", action="store_true",
                         help="Process every sheet in the workbook, one at a time, in order")
    parser.add_argument("--migrate-json", action="store_true",
                         help="One-time: import an old progress_<sheet>.json into progress_<sheet>.db")
    args = parser.parse_args()

    if args.workers:
        STAGE1_MAX_WORKERS = max(1, args.workers)
        STAGE1_MAX_IN_FLIGHT = STAGE1_MAX_WORKERS * 2
    if args.parse_concurrency:
        STAGE1_PARSE_CONCURRENCY = max(1, args.parse_concurrency)
        _parse_semaphore = threading.BoundedSemaphore(STAGE1_PARSE_CONCURRENCY)
    if args.domain_concurrency:
        STAGE1_PER_DOMAIN_CONCURRENCY = max(1, args.domain_concurrency)
    if args.stage2_concurrency:
        STAGE2_MAX_CONCURRENT = max(1, args.stage2_concurrency)
    if args.breaker_threshold:
        STAGE1_DOMAIN_BREAKER_THRESHOLD = max(1, args.breaker_threshold)
    retry_where = {
        "all": "status = 'PENDING'",
        "thin200": "status = 'PENDING' AND http_status = 200 AND error = 'thin/blank content'",
        "deferred": "status = 'PENDING' AND http_status IS NULL",
        "ratelimited": "status = 'PENDING' AND http_status IN (403, 429)",
    }
    STAGE1_RETRY_WHERE = retry_where[args.retry_category]

    if not any([args.stage1, args.stage2, args.stage3, args.export, args.all, args.migrate_json]):
        log("No stage selected. Use --stage1 / --stage2 / --stage3 / --export / --all / --migrate-json")
        sys.exit(0)

    if args.sheet:
        sheets_to_run = [args.sheet]
    else:
        sheets_to_run = get_sheet_names()
        log(f"[Init] Found {len(sheets_to_run)} sheets: {sheets_to_run}")

    for sheet in sheets_to_run:
        process_sheet(sheet, args)

    log("\nALL SHEETS COMPLETE.")