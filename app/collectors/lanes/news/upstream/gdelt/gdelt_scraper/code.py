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
import faulthandler
import json
import random
import signal
import sqlite3
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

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
# native memory. Keep HTTP concurrency higher than parsing concurrency, and
# never queue all one million URLs as Future objects at once.
STAGE1_MAX_WORKERS = 64
STAGE1_PARSE_CONCURRENCY = 16
STAGE1_MAX_IN_FLIGHT = STAGE1_MAX_WORKERS * 4
STAGE1_TIMEOUT = (5, 15)          # (connect timeout, read timeout), seconds
STAGE1_COMMIT_EVERY = 100         # smaller loss window on forced termination
STAGE1_SEED_BATCH_SIZE = 10_000
STAGE1_DB_READ_BATCH_SIZE = 10_000
STAGE1_MAX_RESPONSE_BYTES = 12 * 1024 * 1024  # reject pages larger than 12 MiB
STAGE1_DOWNLOAD_CHUNK_BYTES = 64 * 1024
STAGE1_RETRY_TOTAL = 1

STAGE2_MAX_CONCURRENT = 5        # parallel Playwright tabs
STAGE2_TIMEOUT_MS = 20000        # ms per page load
STAGE2_PER_DOMAIN_DELAY = (1, 3) # random delay range (secs) between hits to same domain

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
# PER-THREAD POOLED HTTP SESSION (reuses TCP/TLS instead of
# opening a fresh connection for every single request)
# ============================================================
_thread_local = threading.local()
_parse_semaphore = threading.BoundedSemaphore(STAGE1_PARSE_CONCURRENCY)
_shutdown_requested = threading.Event()


def get_session():
    """Create one reusable Session per worker thread.

    Because each Session belongs to one thread, a small connection pool is
    sufficient. Automatic retries are limited so one bad host cannot hold a
    worker for an excessive period.
    """
    if not hasattr(_thread_local, "session"):
        retry = Retry(
            total=STAGE1_RETRY_TOTAL,
            connect=STAGE1_RETRY_TOTAL,
            read=STAGE1_RETRY_TOTAL,
            status=STAGE1_RETRY_TOTAL,
            backoff_factor=0.4,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=True,
            raise_on_status=False,
        )
        s = requests.Session()
        adapter = requests.adapters.HTTPAdapter(
            max_retries=retry,
            pool_connections=4,
            pool_maxsize=4,
            pool_block=True,
        )
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        s.headers.update(HEADERS)
        _thread_local.session = s
    return _thread_local.session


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

    return total


def get_status_count(conn, status):
    row = conn.execute(
        "SELECT COUNT(*) FROM articles WHERE status = ?", (status,)
    ).fetchone()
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
    wb = openpyxl.load_workbook(INPUT_XLSX, read_only=True)
    names = list(wb.sheetnames)
    wb.close()
    return names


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

        # Only a limited number of workers may enter native HTML parsing at once.
        with _parse_semaphore:
            extracted = trafilatura.extract(
                html,
                include_comments=False,
                include_tables=False,
                favor_precision=True,
                url=url,
            )
            metadata = trafilatura.extract_metadata(html)

        title = metadata.title if metadata else None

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
            "method": "fast",
            "http_status": status_code,
            "title": title,
            "content_excerpt": extracted,
            "topic": None,
            "error": None,
        }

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


def run_stage1(sheet):
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    _shutdown_requested.clear()
    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn

    try:
        total_links = seed_links(conn, iter_links(sheet))
        todo_count = get_status_count(conn, "PENDING")
        log(
            f"[{sheet}] [Stage 1] {todo_count} PENDING links to try "
            f"(of {total_links} workbook URLs)"
        )
        log(
            f"[{sheet}] [Stage 1] workers={STAGE1_MAX_WORKERS}, "
            f"parser_slots={STAGE1_PARSE_CONCURRENCY}, "
            f"max_in_flight={STAGE1_MAX_IN_FLIGHT}, "
            f"max_page={STAGE1_MAX_RESPONSE_BYTES // (1024 * 1024)} MiB"
        )

        if not todo_count:
            return

        url_iter = iter_urls_with_status(conn, "PENDING")
        in_flight = {}
        source_exhausted = False
        completed_count = 0

        executor = ThreadPoolExecutor(
            max_workers=STAGE1_MAX_WORKERS,
            thread_name_prefix="stage1",
        )
        bar = tqdm(
            total=todo_count,
            desc=f"[{sheet}] Stage1",
            unit="url",
            dynamic_ncols=True,
        )

        def fill_queue():
            nonlocal source_exhausted
            while (
                not source_exhausted
                and not _shutdown_requested.is_set()
                and len(in_flight) < STAGE1_MAX_IN_FLIGHT
            ):
                try:
                    url = next(url_iter)
                except StopIteration:
                    source_exhausted = True
                    break
                future = executor.submit(stage1_fetch_one, url)
                in_flight[future] = url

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
                    url = in_flight.pop(future)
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

                    completed_count += 1
                    update_record(
                        conn,
                        url,
                        result,
                        commit=(completed_count % STAGE1_COMMIT_EVERY == 0),
                    )
                    # Removing the Future from in_flight and dropping result here
                    # releases the downloaded/extracted article text immediately.
                    bar.update(1)

                fill_queue()

            conn.commit()
        finally:
            # With a bounded queue there are at most a few hundred futures here.
            # On SIGTERM, finish already-running work and cancel queued work.
            executor.shutdown(wait=True, cancel_futures=True)
            conn.commit()
            bar.close()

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
            await page.wait_for_timeout(1500)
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


async def _run_stage2_async(sheet):
    from playwright.async_api import async_playwright

    _shutdown_requested.clear()
    conn = open_db(sheet)
    _current_conn_ref["conn"] = conn

    todo = get_urls_with_status(conn, "PENDING")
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

        chunk_size = 20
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


def run_stage2(sheet):
    asyncio.run(_run_stage2_async(sheet))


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
    conn = open_db(sheet)
    output_json = output_json_for(sheet)
    output_xlsx = output_xlsx_for(sheet)

    records = get_all_records(conn)

    with open(output_json, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2, ensure_ascii=False)

    done_records = [r for r in records if r["status"] == "DONE"]
    pending_records = [r for r in records if r["status"] == "PENDING"]
    # NOTE: SKIPPED (paywall-detected) is bucketed into "failed" here since
    # it's still not usable content, same as your earlier request.
    failed_records = [r for r in records if r["status"] in ("FAILED", "SKIPPED")]

    # ---- Separate JSON files: done / pending / failed ----
    with open(output_done_json_for(sheet), "w", encoding="utf-8") as f:
        json.dump(done_records, f, indent=2, ensure_ascii=False)
    with open(output_pending_json_for(sheet), "w", encoding="utf-8") as f:
        json.dump(pending_records, f, indent=2, ensure_ascii=False)
    with open(output_failed_json_for(sheet), "w", encoding="utf-8") as f:
        json.dump(failed_records, f, indent=2, ensure_ascii=False)

    # ---- Cross-check counts against the DB directly, so the numbers
    # reported are guaranteed correct even if something above got missed ----
    db_counts = get_status_counts(conn)
    db_done = db_counts.get("DONE", 0)
    db_pending = db_counts.get("PENDING", 0)
    db_failed = db_counts.get("FAILED", 0) + db_counts.get("SKIPPED", 0)
    db_total = sum(db_counts.values())

    if (db_done, db_pending, db_failed) != (len(done_records), len(pending_records), len(failed_records)):
        log(f"[{sheet}] [Export] WARNING: JSON bucket counts don't match DB counts - "
            f"DB(done={db_done}, pending={db_pending}, failed={db_failed}) vs "
            f"JSON(done={len(done_records)}, pending={len(pending_records)}, failed={len(failed_records)})")

    wb = openpyxl.Workbook()

    def style_header(ws, headers):
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(name="Arial", bold=True)

    def autosize(ws, widths):
        for col_letter, w in zip("ABCDEFGHI", widths):
            ws.column_dimensions[col_letter].width = w

    ws_done = wb.active
    ws_done.title = "Done"
    done_headers = ["url", "domain", "method", "http_status", "title", "topic", "content_excerpt"]
    style_header(ws_done, ["url", "domain", "method", "http_status", "title", "topic", "content"])
    for rec in done_records:
        ws_done.append([rec.get(h) for h in done_headers])
        for col in range(1, len(done_headers) + 1):
            ws_done.cell(row=ws_done.max_row, column=col).font = Font(name="Arial")
    autosize(ws_done, [50, 25, 12, 12, 40, 20, 100])

    ws_pending = wb.create_sheet("Pending")
    pending_headers = ["url", "domain", "http_status", "error"]
    style_header(ws_pending, pending_headers)
    for rec in pending_records:
        ws_pending.append([rec.get(h) for h in pending_headers])
        for col in range(1, len(pending_headers) + 1):
            ws_pending.cell(row=ws_pending.max_row, column=col).font = Font(name="Arial")
    autosize(ws_pending, [50, 25, 12, 40])

    ws_failed = wb.create_sheet("Failed")
    failed_headers = ["url", "domain", "status", "http_status", "error"]
    style_header(ws_failed, failed_headers)
    for rec in failed_records:
        ws_failed.append([rec.get(h) for h in failed_headers])
        for col in range(1, len(failed_headers) + 1):
            ws_failed.cell(row=ws_failed.max_row, column=col).font = Font(name="Arial")
    autosize(ws_failed, [50, 25, 12, 12, 40])

    wb.save(output_xlsx)
    log(f"[{sheet}] [Export] Wrote:")
    log(f"[{sheet}]   {output_json}  (all {db_total} records)")
    log(f"[{sheet}]   {output_done_json_for(sheet)}  ({db_done} records)")
    log(f"[{sheet}]   {output_pending_json_for(sheet)}  ({db_pending} records)")
    log(f"[{sheet}]   {output_failed_json_for(sheet)}  ({db_failed} records, includes SKIPPED/paywalled)")
    log(f"[{sheet}]   {output_xlsx}  (Done/Pending/Failed tabs)")
    log(f"[{sheet}] [Export] Verified counts from DB -> Done: {db_done} | Pending: {db_pending} | Failed: {db_failed} | Total: {db_total}")
    conn.close()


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
def process_sheet(sheet, args):
    log(f"\n========== STARTING SHEET: {sheet} ==========")
    if args.migrate_json:
        migrate_json_to_sqlite(sheet)
        return

    if args.all:
        run_stage1(sheet)
        if _shutdown_requested.is_set():
            log(f"[{sheet}] Shutdown requested; not starting later stages.")
            return
        run_stage2(sheet)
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
            run_stage1(sheet)
        if _shutdown_requested.is_set():
            return
        if args.stage2:
            run_stage2(sheet)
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
    parser.add_argument("--stage2", action="store_true", help="Run Playwright fallback pass")
    parser.add_argument("--stage3", action="store_true", help="Run Gemma topic tagging")
    parser.add_argument("--export", action="store_true", help="(Re)write JSON + Excel outputs")
    parser.add_argument("--all", action="store_true", help="Run all stages in order")
    parser.add_argument("--sheet", type=str, default=None, help="Process only this one sheet name")
    parser.add_argument("--all-sheets", action="store_true",
                         help="Process every sheet in the workbook, one at a time, in order")
    parser.add_argument("--migrate-json", action="store_true",
                         help="One-time: import an old progress_<sheet>.json into progress_<sheet>.db")
    args = parser.parse_args()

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