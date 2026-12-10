"""
Baidu Video / Haokan keyword monitor -- one run = one invocation of main().

    python src/baidu_video_data.py [--lang zh|en|both] [--group TEXT] [--max-queries N]
                                   [--workers N] [--sources haokan,baidu] [--hours H]
                                   [--keep-unknown] [--headed] [--debug] [--dry-run]

Exit codes (read by src/baidu_video_scheduler.py):
    0  success
    1  failed (nothing usable was collected, or an unexpected error)
    3  partial -- finished, but data is incomplete (a worker was stopped by
       captchas / crashed, keywords were not searched) or some rows failed to store.

Flow per run
------------
1. load config/config.json + keywords/*.json; open the audit row (baidu_video_pipeline_run)
2. N headless Playwright workers search Haokan (and optionally the Baidu video tab)
   for every keyword.  Each worker keeps only videos published within the recency
   window and appends them to data/pending/<run_id>_w<k>.jsonl
3. the main process merges the spool (same video from several keywords -> one row),
   drops videos already in Postgres, upserts the rest into baidu_video_posts, archives
   what the DB accepted, and queues rejected rows in data/db_failed.jsonl for retry.
   Spool files left by a crashed earlier run are picked up here too.
   If the DB is timing out / unreachable, the insert waits 2-3 minutes and retries
   automatically (see db_call_with_retry / upsert_with_retry).
4. AUDIT SYNC: at the start and at the very end of every run, baidu_video_pipeline_run
   is reconciled from logs/baidu_video_audit.log (the log is the source of truth), so a
   run can never stay "running" because the DB was down when the run finished.

Importing this module does nothing; everything with side effects is in main().
"""

import argparse
import json
import logging
import multiprocessing as mp
import os
import queue as pyqueue
import sys
import time
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:      # `python src/baidu_video_data.py` without `pip install -e .`
    sys.path.insert(0, str(BASE_DIR))

from scraper import settings as S  # noqa: E402
from scraper.keywords import load_keywords  # noqa: E402
from scraper.posts import drop_same_title, evaluate_item, merge_by_url  # noqa: E402
from utils.BaiduVideoPipelineRunLogger import BaiduVideoPipelineRunLogger  # noqa: E402
from utils.audit_reconcile import reconcile  # noqa: E402
from utils.baidu_video_db_insert import existing_urls, upsert_posts  # noqa: E402
from utils.common import first, to_number, utcnow  # noqa: E402
from utils.logging_setup import archive_old_manifests, setup_logging  # noqa: E402
from utils.storage import append_jsonl, atomic_write_json, atomic_write_jsonl, read_jsonl  # noqa: E402

LOG_DIR = S.LOG_DIR
DATA_DIR = S.DATA_DIR
PENDING_DIR = S.PENDING_DIR
FAILED_QUEUE_PATH = DATA_DIR / "db_failed.jsonl"

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL = 0, 1, 3
WORKER_STAT_KEYS = ("queries", "keywords_done", "found", "kept", "stale", "undated", "no_url",
                    "errors", "captcha_stops")

# DB retry settings -- wait 2.5 minutes between tries, 3 retries after the first attempt.
DB_RETRY_ATTEMPTS = int(os.environ.get("DB_RETRY_ATTEMPTS", 3))
DB_RETRY_WAIT_SECONDS = int(os.environ.get("DB_RETRY_WAIT_SECONDS", 150))
_DB_CONN_HINTS = ("timeout", "timed out", "time out", "connection", "could not connect",
                  "connect to server", "server closed", "terminating connection",
                  "network", "unreachable", "refused", "reset by peer", "broken pipe",
                  "ssl", "too many clients", "the database system is")

_MAIN_LOGGER = None     # set in run_main(); used by sync_audit_log() after run_main returns


# ==========================================================================
# DB retry helpers
# ==========================================================================

def _looks_like_db_down(text):
    t = (text or "").lower()
    return any(h in t for h in _DB_CONN_HINTS)


def db_call_with_retry(fn, *args, logger, label="DB call"):
    """Call fn(*args).  On a connection/timeout error wait DB_RETRY_WAIT_SECONDS and try
    again, up to DB_RETRY_ATTEMPTS retries.  Non-connection errors are raised at once."""
    for attempt in range(DB_RETRY_ATTEMPTS + 1):
        try:
            return fn(*args)
        except Exception as e:  # noqa: BLE001
            msg = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            if attempt >= DB_RETRY_ATTEMPTS or not (_looks_like_db_down(msg) or _looks_like_db_down(type(e).__name__)):
                raise
            logger.warning("[DB_RETRY] %s failed (%s) -- waiting %ds, retry %d/%d",
                           label, msg, DB_RETRY_WAIT_SECONDS, attempt + 1, DB_RETRY_ATTEMPTS)
            time.sleep(DB_RETRY_WAIT_SECONDS)


def upsert_with_retry(records, *, logger, label="upsert"):
    """upsert_posts() with automatic wait-and-retry when the DB is down / timing out.

    Always returns the same dict shape as upsert_posts():
        {"upserted", "errors", "error_samples", "failed_posts"}
    If the DB never comes back, every pending row is returned in failed_posts so the
    caller queues it in db_failed.jsonl (retried automatically on the next run)."""
    pending = list(records)
    total_upserted = 0
    last_samples = []

    for attempt in range(DB_RETRY_ATTEMPTS + 1):
        try:
            res = upsert_posts(pending)
        except Exception as e:  # noqa: BLE001
            msg = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
            last_samples = [msg]
            if attempt >= DB_RETRY_ATTEMPTS:
                logger.error("[DB_RETRY] %s: DB still unavailable after %d retries (%s) -- "
                             "%d row(s) will be queued for the next run",
                             label, DB_RETRY_ATTEMPTS, msg, len(pending))
                return {"upserted": total_upserted, "errors": len(pending),
                        "error_samples": last_samples, "failed_posts": pending}
            logger.warning("[DB_RETRY] %s raised (%s) -- waiting %ds, retry %d/%d",
                           label, msg, DB_RETRY_WAIT_SECONDS, attempt + 1, DB_RETRY_ATTEMPTS)
            time.sleep(DB_RETRY_WAIT_SECONDS)
            continue

        total_upserted += max(0, res.get("upserted", 0))      # FIX: upsert_posts can return negatives
        failed = res.get("failed_posts") or []
        samples = res.get("error_samples") or []
        last_samples = samples

        # Everything failed AND it looks like a connection problem -> wait and retry the failed rows.
        all_failed = bool(res.get("errors")) and len(failed) == len(pending) and len(failed) > 0
        conn_problem = any(_looks_like_db_down(s) for s in samples)
        if all_failed and conn_problem and attempt < DB_RETRY_ATTEMPTS:
            logger.warning("[DB_RETRY] %s: DB rejected all %d row(s) with a connection error -- "
                           "waiting %ds, retry %d/%d", label, len(failed),
                           DB_RETRY_WAIT_SECONDS, attempt + 1, DB_RETRY_ATTEMPTS)
            time.sleep(DB_RETRY_WAIT_SECONDS)
            pending = failed            # same objects -> id() matching in callers keeps working
            continue

        res["upserted"] = total_upserted
        return res

    return {"upserted": total_upserted, "errors": len(pending),
            "error_samples": last_samples, "failed_posts": pending}


# ==========================================================================
# Audit-log -> pipeline_run table sync
# ==========================================================================

def sync_audit_log(wait=False):
    """Make baidu_video_pipeline_run match logs/baidu_video_audit.log.  Never raises.

    wait=False : one quick attempt (used at start-up).
    wait=True  : wait-and-retry if the DB is down (used at the very end of the run)."""
    lg = _MAIN_LOGGER or logging.getLogger("BaiduVideoScraper")
    try:
        if wait:
            fixed, created = db_call_with_retry(reconcile, S.LOG_DIR, logger=lg, label="audit sync")
        else:
            fixed, created = reconcile(S.LOG_DIR)
        if fixed or created:
            lg.info("[AUDIT_SYNC] fixed=%d created=%d run row(s) from audit log", fixed, created)
    except Exception as e:  # noqa: BLE001
        lg.warning("[AUDIT_SYNC] skipped (%s: %s) -- next run will retry", type(e).__name__,
                   str(e).splitlines()[0] if str(e) else "")


# ==========================================================================
# Worker (runs in its own process; no DB access)
# ==========================================================================

def _worker_logger(run_id, wid, level):
    lg = logging.getLogger("BaiduVideoScraper.worker")
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    for h in list(lg.handlers):
        lg.removeHandler(h)
    fmt = logging.Formatter(f"%(asctime)s | %(levelname)s | w{wid} | %(message)s", "%Y-%m-%d %H:%M:%S")
    d = LOG_DIR / "workers"
    d.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(d / f"run_{run_id}_w{wid}.log", encoding="utf-8")
    sh = logging.StreamHandler(sys.stdout)
    for h in (fh, sh):
        h.setLevel(getattr(logging, str(level).upper(), logging.INFO))
        h.setFormatter(fmt)
        lg.addHandler(h)
    try:
        sh.stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    return lg


def worker(kws, a, wid, q):
    """Search `kws`, spool kept videos, put a stats dict on `q` (always, even on crash)."""
    from scraper.browser import Browser, CaptchaError   # imported here: spawn-safe, lazy Playwright
    cfg = a["cfg"]
    log = _worker_logger(a["run_id"], wid, cfg["LOG_LEVEL"])
    stats = dict.fromkeys(WORKER_STAT_KEYS, 0)
    stats["keywords_total"] = len(kws)
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    spool = PENDING_DIR / f"{a['run_id']}_w{wid}.jsonl"
    captchas = 0
    try:
        with Browser(cfg, headless=not a["headed"], debug=a["debug"], worker=wid) as br:
            for i, kw in enumerate(kws, 1):
                kw_ok = True
                for src in a["sources"]:
                    stats["queries"] += 1
                    try:
                        items = br.search(src, kw["keyword"])
                        captchas = 0
                    except CaptchaError as e:
                        captchas += 1
                        stats["errors"] += 1
                        kw_ok = False
                        log.error("CAPTCHA %s '%s': %s (%d in a row)", src, kw["keyword"], e, captchas)
                        if captchas >= cfg["MAX_CONSECUTIVE_CAPTCHAS"]:
                            stats["captcha_stops"] += 1
                            log.error("Too many captchas - worker stopping. "
                                      "Run once with --workers 1 --headed to solve it by hand.")
                            return
                        time.sleep(30 * captchas)
                        continue
                    stats["found"] += len(items)
                    kept = []
                    for it in items:
                        action, post = evaluate_item(it, kw, hours=a["hours"],
                                                     keep_unknown=a["keep_unknown"])
                        if action == "keep":
                            kept.append(post)
                        else:
                            stats[action] += 1
                    if kept:
                        append_jsonl(spool, kept)
                    stats["kept"] += len(kept)
                    for p in kept:
                        log.info("NEW [%s] (%s) %s", src, kw["keyword"], (p["title"] or "")[:80])
                    log.info("[%d/%d] %s | %s -> %d results, %d kept", i, len(kws), src,
                             kw["keyword"], len(items), len(kept))
                if kw_ok:
                    stats["keywords_done"] += 1
    except Exception as e:  # noqa: BLE001
        log.exception("worker crashed: %s", e)
        stats["errors"] += 1
        stats["crashed"] = 1
    finally:
        q.put(stats)


# ==========================================================================
# Persistence (main process)
# ==========================================================================

class RunState:
    """Mutable per-run counters + flags."""

    def __init__(self):
        self.truncated = False
        self.truncation_reasons = []
        self.stored_new = 0
        self.db_errors = 0
        self.duplicates = 0
        self.same_title = 0
        self.archive_urls = None        # lazy fallback dedupe set


def _flag_truncated(state, pipeline_logger, logger, reason):
    state.truncated = True
    state.truncation_reasons.append(reason)
    pipeline_logger.log_run_error(f"Incomplete: {reason}")
    logger.error("[TRUNCATED] %s -- data for this run is INCOMPLETE", reason)


def retry_failed_queue(logger, pipeline_logger, archive_path, state):
    """Re-attempt rows the DB rejected on earlier runs."""
    records, bad = read_jsonl(FAILED_QUEUE_PATH)
    if bad:
        logger.warning("[RETRY] %d unreadable line(s) in %s were skipped", bad, FAILED_QUEUE_PATH.name)
    if not records:
        return
    logger.info("[RETRY] Re-trying %d row(s) that failed to store on a previous run", len(records))
    res = upsert_with_retry(records, logger=logger, label="failed-queue upsert")
    failed_ids = {id(p) for p in res["failed_posts"]}
    stored = [r for r in records if id(r) not in failed_ids]
    if stored:
        append_jsonl(archive_path, stored)
        pipeline_logger.increment_rows_inserted(len(stored))
        state.stored_new += len(stored)
    atomic_write_jsonl(FAILED_QUEUE_PATH, res["failed_posts"])
    logger.info("[RETRY] stored=%d still_failing=%d", len(stored), len(res["failed_posts"]))
    if res["failed_posts"]:
        pipeline_logger.warning("Rows from earlier runs still failing to store", len(res["failed_posts"]))


def known_urls(urls, *, logger, pipeline_logger, state, archive_path):
    """URLs already stored.  The DB is the source of truth; the JSONL archive is
    the fallback if the DB lookup fails (after waiting and retrying)."""
    try:
        return set(db_call_with_retry(existing_urls, urls, logger=logger, label="existing_urls"))
    except Exception as e:
        logger.error("[DEDUPE] DB lookup failed (%s: %s) -- falling back to the JSONL archive",
                     type(e).__name__, str(e).splitlines()[0] if str(e) else "")
        pipeline_logger.warning("Dedupe fell back to the JSONL archive (DB lookup failed)")
        if state.archive_urls is None:
            archived, bad = read_jsonl(archive_path)
            if bad:
                logger.warning("[DEDUPE] %d unreadable archive line(s) skipped", bad)
            state.archive_urls = {first(a, "url") for a in archived}
        return state.archive_urls.intersection(urls)


def persist_records(records, *, logger, pipeline_logger, state, archive_path):
    """Merge -> drop known -> upsert -> archive.  Only NEW videos are written."""
    if not records:
        return
    records = merge_by_url(records)
    records, same_title = drop_same_title(records)
    state.same_title += same_title
    if same_title:
        pipeline_logger.increment_duplicates(same_title)
        state.duplicates += same_title

    urls = [first(r, "url", "videoUrl", "link") for r in records]
    existing = known_urls(urls, logger=logger, pipeline_logger=pipeline_logger,
                          state=state, archive_path=archive_path)
    new_records = [r for r, u in zip(records, urls) if u not in existing]
    dup_count = len(records) - len(new_records)
    state.duplicates += dup_count
    pipeline_logger.increment_duplicates(dup_count)

    if not new_records:
        logger.info("[DB] Nothing new to store | AlreadyKnown=%d | SameTitle=%d", dup_count, same_title)
        return

    res = upsert_with_retry(new_records, logger=logger, label="upsert")
    failed_ids = {id(p) for p in res["failed_posts"]}

    if res["errors"]:
        state.db_errors += res["errors"]
        pipeline_logger.log_run_error("DB row upsert failed", res["errors"])
        for sample in res["error_samples"]:
            logger.error("[DB_ERROR] %s", sample)
        append_jsonl(FAILED_QUEUE_PATH, res["failed_posts"])
        logger.error("[DB] %d row(s) failed to store; queued in %s for retry",
                     res["errors"], FAILED_QUEUE_PATH.name)

    stored_new = [r for r in new_records if id(r) not in failed_ids]
    if stored_new:
        append_jsonl(archive_path, stored_new)      # archive only what the DB accepted
    state.stored_new += len(stored_new)
    pipeline_logger.increment_rows_inserted(len(stored_new))

    for r in stored_new:
        logger.debug("[SAVED] Title=%s | Keyword=%s | URL=%s",
                     first(r, "title", default="Untitled"), r.get("keyword_used"), first(r, "url"))
    logger.info("[DB] Upserted=%d | New=%d | AlreadyKnown=%d | SameTitle=%d | Errors=%d",
                res["upserted"], len(stored_new), dup_count, same_title, res["errors"])


def collect_pending(logger):
    """Read every spool file (this run's and any left by a crashed run)."""
    files = sorted(PENDING_DIR.glob("*.jsonl")) if PENDING_DIR.exists() else []
    records = []
    for f in files:
        recs, bad = read_jsonl(f)
        if bad:
            logger.warning("[SPOOL] %d unreadable line(s) in %s skipped", bad, f.name)
        records.extend(recs)
    return files, records


# ==========================================================================
# Crawl orchestration
# ==========================================================================

def run_workers(kws, a, n):
    """Run the keyword crawl with n workers; returns the list of per-worker stats."""
    chunks = [kws[i::n] for i in range(n)]
    results = []
    if n == 1:
        q = pyqueue.Queue()
        worker(chunks[0], a, 0, q)
        results.append(q.get())
        return results
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    procs = [ctx.Process(target=worker, args=(chunks[i], a, i, q)) for i in range(n)]
    for p in procs:
        p.start()
    while len(results) < len(procs):
        try:
            results.append(q.get(timeout=5))
        except pyqueue.Empty:
            if not any(p.is_alive() for p in procs):     # a worker died without reporting
                break
    for p in procs:
        p.join(timeout=30)
    while True:
        try:
            results.append(q.get_nowait())
        except pyqueue.Empty:
            break
    return results


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Baidu Haokan/video keyword monitor")
    ap.add_argument("--lang", choices=["zh", "en", "both"])
    ap.add_argument("--sources", help="haokan,baidu")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--group", help="only keyword groups containing this text")
    ap.add_argument("--max-queries", type=int, help="limit number of keywords (testing)")
    ap.add_argument("--hours", type=float)
    ap.add_argument("--keep-unknown", action="store_true", help="also save videos with unreadable time")
    ap.add_argument("--headed", action="store_true", help="show the browser (captcha solving)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="list keywords, touch nothing")
    return ap.parse_args(argv)


def resolve_sources(value):
    out = []
    for s in (value if isinstance(value, (list, tuple)) else str(value).split(",")):
        s = s.strip().lower()
        if not s:
            continue
        out.append("haokan" if s.startswith("h") else "baidu_video")
    return list(dict.fromkeys(out)) or ["haokan"]


def run_main(argv=None):
    global _MAIN_LOGGER
    run_t0 = time.time()
    run_started = utcnow()

    # Windows consoles default to cp1252; titles are Chinese.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    args = parse_args(argv)

    if args.dry_run:
        cfg = S.load_settings()
        kws = load_keywords(args.lang or cfg["KEYWORD_LANG"], args.group)
        if args.max_queries:
            kws = kws[:args.max_queries]
        for k in kws[:40]:
            print(f"  [{k['lang']}] {k['keyword']}  ({k['group']})")
        print(f"... {len(kws)} keywords total (dry run, nothing was run or stored)")
        return EXIT_OK

    pipeline_logger = BaiduVideoPipelineRunLogger()   # ONE run id, used everywhere
    run_id = pipeline_logger.run_id

    # Read config before logging so retention/level are honoured; a config error
    # is reported through the normal failure path below.
    cfg, config_error = None, None
    try:
        cfg = S.load_settings()
    except Exception as e:
        config_error = e

    logger = setup_logging(run_id, LOG_DIR, (cfg or {}).get("LOG_LEVEL", "INFO"),
                           (cfg or {}).get("LOG_RETENTION_MONTHS", 3))
    _MAIN_LOGGER = logger
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("[EXECUTION] Baidu Video scraper started")

    # Open the audit row BEFORE anything that can fail.
    pipeline_logger.start()

    # Close rows left stuck "running" by earlier runs (log is the source of truth).
    sync_audit_log()

    state = RunState()
    try:
        if config_error is not None:
            raise config_error

        sources = resolve_sources(args.sources or cfg["SOURCES"])
        lang = args.lang or cfg["KEYWORD_LANG"]
        hours = args.hours if args.hours is not None else float(cfg["RECENCY_WINDOW_HOURS"])
        keep_unknown = args.keep_unknown or cfg["UNPARSEABLE_DATE_POLICY"].lower() == "keep"
        n_workers = args.workers or int(cfg["WORKERS"])

        kws = load_keywords(lang, args.group)
        kw_batch_offset = 0
        kw_total = len(kws)
        kw_per_run = int(os.environ.get("BAIDU_VIDEO_KEYWORDS_PER_RUN") or cfg.get("KEYWORDS_PER_RUN", 0) or 0)
        kw_state_path = DATA_DIR / "keyword_batch_state.json"
        if args.max_queries:
            kws = kws[:args.max_queries]
        elif kw_per_run > 0 and not args.group and len(kws) > kw_per_run:
            try:
                st = json.loads(kw_state_path.read_text(encoding="utf-8"))
                kw_batch_offset = int(st.get("offset", 0)) % len(kws)
            except Exception:
                kw_batch_offset = 0
            kws = [kws[(kw_batch_offset + i) % len(kws)] for i in range(kw_per_run)]
            logger.info("[BATCH] Baidu Video keyword rotation: %d/%d keywords (offset=%d)",
                        len(kws), kw_total, kw_batch_offset)
        if not kws:
            raise RuntimeError("No keywords found (check keywords/*.json, --lang and --group)")
        search_terms = [k["keyword"] for k in kws]
        n = max(1, min(n_workers, len(kws)))

        archive_path = DATA_DIR / cfg["OUTPUT_FILE"]
        logger.info("[CONFIG] keywords=%d lang=%s sources=%s workers=%d window=%gh undated=%s",
                    len(kws), lang, sources, n, hours, "keep" if keep_unknown else "drop")
        atomic_write_json(LOG_DIR / f"run_{run_id}_keywords.json", {
            "run_id": run_id,
            "started_at_utc": run_started.strftime("%Y-%m-%d %H:%M:%S"),
            "effective_settings": {"sources": sources, "lang": lang, "workers": n, "hours": hours,
                                   "keep_unknown": keep_unknown},
            "total_keywords": len(search_terms),
            "keywords_sent": search_terms,
        })
        archive_old_manifests(LOG_DIR, cfg["LOG_RETENTION_MONTHS"])
        pipeline_logger.set_items_loaded(len(kws))

        retry_failed_queue(logger, pipeline_logger, archive_path, state)

        # ---- crawl ----------------------------------------------------------
        a = {"cfg": cfg, "sources": sources, "hours": hours, "keep_unknown": keep_unknown,
             "headed": args.headed, "debug": args.debug, "run_id": run_id}
        results = run_workers(kws, a, n)

        total = Counter()
        for r in results:
            for k, v in r.items():
                total[k] += v
        if not args.max_queries and not args.group and kw_per_run > 0 and kw_total > kw_per_run:
            advanced = int(total["keywords_done"] or 0)
            if advanced > 0:
                next_offset = (kw_batch_offset + advanced) % kw_total
                atomic_write_json(kw_state_path, {
                    "offset": next_offset,
                    "total_keywords": kw_total,
                    "updated_at": utcnow().strftime("%Y-%m-%d %H:%M:%S"),
                })
                logger.info("[BATCH] Cursor advanced: %d -> %d (total=%d)",
                            kw_batch_offset, next_offset, kw_total)
        pipeline_logger.increment_items_processed(total["keywords_done"])
        pipeline_logger.increment_rows_collected(total["found"])
        pipeline_logger.increment_rows_filtered(total["stale"] + total["undated"] + total["no_url"])
        if total["errors"]:
            pipeline_logger.log_run_error("Search errors (captcha / worker crash)", total["errors"])
        logger.info("[CRAWL] workers_reported=%d/%d | queries=%d | keywords_done=%d/%d | found=%d | kept=%d | "
                    "stale(>%gh)=%d | undated_dropped=%d | no_url=%d | errors=%d",
                    len(results), n, total["queries"], total["keywords_done"], len(kws), total["found"],
                    total["kept"], hours, total["stale"], total["undated"], total["no_url"], total["errors"])
        if total["undated"]:
            pipeline_logger.warning("Videos with no readable publish time were skipped", total["undated"])

        if len(results) < n:
            _flag_truncated(state, pipeline_logger, logger,
                            f"{n - len(results)} worker(s) died without reporting")
        if total["captcha_stops"]:
            pipeline_logger.set_api_limit_hit()     # "blocked by the site" = this scraper's rate limit
            _flag_truncated(state, pipeline_logger, logger,
                            f"{total['captcha_stops']} worker(s) stopped by Baidu captchas")
        if total["crashed"]:
            _flag_truncated(state, pipeline_logger, logger, f"{total['crashed']} worker(s) crashed")
        not_done = len(kws) - total["keywords_done"]
        if not_done > 0 and not state.truncated:
            _flag_truncated(state, pipeline_logger, logger, f"{not_done} keyword(s) were not fully searched")

        # ---- store ----------------------------------------------------------
        try:
            files, records = collect_pending(logger)
            logger.info("[SPOOL] %d file(s), %d candidate row(s)", len(files), len(records))
            persist_records(records, logger=logger, pipeline_logger=pipeline_logger,
                            state=state, archive_path=archive_path)
            for f in files:               # rows are now in the DB, the archive or db_failed.jsonl
                try:
                    f.unlink()
                except OSError:
                    logger.warning("[SPOOL] could not delete %s", f.name)
        except Exception as e:
            logger.exception("[PERSIST] Could not persist the collected videos (spool kept for next run)")
            pipeline_logger.log_error(e, "Persist failed")
            _flag_truncated(state, pipeline_logger, logger, f"persist failed ({type(e).__name__})")

        logger.info("[FILTER] AlreadyKnown+SameTitle=%d | NewStored=%d | DBErrors=%d",
                    state.duplicates, state.stored_new, state.db_errors)

        if total["found"] == 0 and total["queries"] and not state.stored_new:
            raise RuntimeError("No data collected: every search failed or returned nothing "
                               "(Baidu markup change or captcha? run with --debug)")

        logger.info("[PERFORMANCE] ExecutionTime=%.2f seconds", time.time() - run_t0)

        if state.truncated:
            msg = "INCOMPLETE: " + "; ".join(state.truncation_reasons[:5])
            logger.error("[EXECUTION] Baidu Video scraper finished PARTIAL -- %s", msg)
            pipeline_logger.finish_partial_success(msg[:1900])
            return EXIT_PARTIAL
        if pipeline_logger.error_count > 0:
            msg = f"Run completed with {pipeline_logger.error_count} recorded error(s)."
            logger.warning("[EXECUTION] Baidu Video scraper finished PARTIAL -- %s", msg)
            pipeline_logger.finish_partial_success(msg)
            return EXIT_PARTIAL

        logger.info("[EXECUTION] Baidu Video scraper completed successfully")
        pipeline_logger.finish_success()
        return EXIT_OK

    except KeyboardInterrupt:
        # Ctrl+C is not an Exception: without this the run would stay "running" forever.
        logger.error("[EXECUTION] Baidu Video scraper failed: KeyboardInterrupt - Interrupted by user")
        try:
            pipeline_logger.finish_failed("KeyboardInterrupt: Interrupted by user")
        except Exception:  # noqa: BLE001
            pass
        return EXIT_FAILED

    except Exception as e:
        logger.exception("[EXECUTION] Baidu Video scraper failed: %s - %s", type(e).__name__, e)
        pipeline_logger.log_error(e, pipeline_logger.map_exception(e))
        pipeline_logger.finish_failed(f"{pipeline_logger.map_exception(e)}: {e}"[:1900])
        return EXIT_FAILED


def main(argv=None):
    """Run once, then make the pipeline_run table match the audit log (even if the DB
    was down when the run finished)."""
    code = run_main(argv)
    if "--dry-run" not in (argv if argv is not None else sys.argv[1:]):
        sync_audit_log(wait=True)
    return code


if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())