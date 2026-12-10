"""
Baidu Images (acjson) keyword scraper - FAST, no DB.

    python run.py
    python run.py --category "pakistan"
    python run.py --max-keywords 5 --pages 1      # quick test
    python run.py --workers 8                     # more parallel
    python run.py --push                          # also push to the DB when it is reachable

Flow: monitor_targets (baidu_image/keyword) -> translate to Chinese -> acjson pages -> in-run dedup ->
outputs/YYYY-MM/baidu_images_<ts>.jsonl (live) + .json (final summary with run stats).

Baidu needs the VPN, the database does not work on the VPN, so this script never
touches the DB. Turn the VPN off afterwards and run:

    python push_to_db.py        # 24h dedup against the DB + writes the run row the UI shows
"""
import argparse
import contextvars
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")           # must run before the os.getenv() calls below

_SOCIAL_MEDIA_ROOT = str(ROOT.parent)        # social_media/ -> target_store, central_logging
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import TargetStoreError, load_target_rows                  # noqa: E402

try:  # central pipeline logging is fail-open: the scraper must run without it
    from central_logging.run_scope import central_run, current_run, report_run
except Exception:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def current_run():
        return None

    def report_run(*_a, **_k):
        return None

from src.baidu_client import BaiduImageClient, BlockedError, build_record   # noqa: E402
from src.log_setup import set_run_id, setup_logging                          # noqa: E402
from src.run_stats import RunStats                                           # noqa: E402
from src.translator import Translator                                        # noqa: E402

CONFIG_DIR, LOG_DIR, OUT_DIR = ROOT / "config", ROOT / "logs", ROOT / "outputs"

PIPELINE_NAME = "baidu_image_acjson_scraper"

PAGES_PER_KEYWORD = int(os.getenv("PAGES_PER_KEYWORD", "2"))
PAGE_SIZE = int(os.getenv("PAGE_SIZE", "30"))
DELAY = (float(os.getenv("REQUEST_DELAY_MIN", "0")), float(os.getenv("REQUEST_DELAY_MAX", "0.3")))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "1"))
BLOCK_ABORT_AFTER = int(os.getenv("BLOCK_ABORT_AFTER", "5"))
WORKERS = int(os.getenv("WORKERS", "4"))
DOWNLOAD_IMAGES = os.getenv("DOWNLOAD_IMAGES", "false").lower() == "true"


def _json_default(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def load_keywords(category_filter=None):
    """Return [(keyword, category), ...] - enabled, de-duplicated (case-insensitive).

    Source: PostgreSQL public.monitor_targets (baidu_image/keyword); group_name is the category.
    """
    seen, out = set(), []
    for row in load_target_rows("baidu_image", "keyword"):
        kw, cat = str(row["value"] or ""), str(row["group_name"] or "general")
        if category_filter and category_filter.lower() not in cat.lower():
            continue
        k = kw.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append((kw.strip(), cat))
    return out


@central_run("baidu-image", PIPELINE_NAME, target_type="KEYWORD")
def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--category", help="substring of a keyword category")
    ap.add_argument("--max-keywords", type=int, default=0, help="0 = all")
    ap.add_argument("--pages", type=int, default=PAGES_PER_KEYWORD)
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--push", action="store_true",
                    help="after scraping, push the result to the DB (only works when the DB is reachable)")
    args = ap.parse_args(argv)

    logger = setup_logging(LOG_DIR)
    try:    # "baidu_images" logger does not propagate to root: attach the central handler directly
        _central = current_run()
        if _central is not None:
            logger.addHandler(_central.logging_handler())
    except Exception:
        pass
    run = RunStats()
    set_run_id(run.run_id)
    started = datetime.now(timezone.utc)
    logger.info("=== Run %s started ===", run.run_id)

    try:
        keywords = load_keywords(args.category)
    except (FileNotFoundError, ValueError, json.JSONDecodeError, TargetStoreError) as e:
        logger.error("Config problem: %s", e)
        return 1
    if args.max_keywords:
        keywords = keywords[: args.max_keywords]
    if not keywords:
        logger.warning("No keywords to process")
        return 0

    month_dir = datetime.now().strftime("%Y-%m")
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    out_dir = OUT_DIR / month_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"baidu_images_{stamp}.jsonl"
    json_path = out_dir / f"baidu_images_{stamp}.json"

    translator = Translator(CONFIG_DIR, logger, run)
    client = BaiduImageClient(logger, run, max_retries=MAX_RETRIES, delay=DELAY,
                              proxy=os.getenv("BAIDU_PROXY") or None)
    err = client.preflight()
    if err:
        logger.error("Cannot reach image.baidu.com (%s). Turn the VPN on or set BAIDU_PROXY.",
                     type(err).__name__)
        return 1

    lock = threading.Lock()
    seen, results = set(), []
    searched = set()   # Chinese queries already sent this run
    stats = {"pages": 0, "collected": 0, "dups": 0, "blocked": 0, "errors": 0,
             "downloaded": 0, "processed": 0}
    consecutive_blocks = [0]
    abort = threading.Event()
    interrupted = False
    jsonl = open(jsonl_path, "a", encoding="utf-8")

    def work(idx, kw, category):
        if abort.is_set():
            return
        zh = translator.to_chinese(kw)
        if zh is None:
            logger.warning("[%d/%d] %r skipped - no Chinese translation", idx, len(keywords), kw)
            return
        with lock:   # several English keywords can translate to the same Chinese query: search it once
            already = zh in searched
            searched.add(zh)
            if already:
                stats["processed"] += 1
        if already:
            logger.info("[%d/%d] %r -> %r already searched in this run, skipping", idx, len(keywords), kw, zh)
            return
        logger.info("[%d/%d] %r -> %r (%s)", idx, len(keywords), kw, zh, category)
        got_page = False
        for page in range(args.pages):
            if abort.is_set():
                break
            try:
                items = client.fetch_page(zh, pn=page * PAGE_SIZE, rn=PAGE_SIZE)
                with lock:
                    consecutive_blocks[0] = 0
            except BlockedError as e:
                with lock:
                    stats["blocked"] += 1
                    consecutive_blocks[0] += 1
                    if consecutive_blocks[0] >= BLOCK_ABORT_AFTER:
                        logger.error("Too many consecutive blocks - aborting run")
                        abort.set()
                logger.error("Blocked on %r: %s", zh, e)
                run.error("Network error reaching Baidu (VPN?)" if getattr(e, "network", False)
                          else "Baidu blocked / rate limited the request")
                break
            got_page = True
            now = datetime.now(timezone.utc)
            records = [r for r in (build_record(i, kw, zh, category, run.run_id, now)
                                   for i in items) if r]
            if not records:
                break
            with lock:
                stats["pages"] += 1
                stats["collected"] += len(records)
                fresh = []
                for r in records:
                    h = r["image_hash"]
                    if h in seen:
                        continue
                    seen.add(h)
                    fresh.append(r)
                stats["dups"] += len(records) - len(fresh)
            if DOWNLOAD_IMAGES:
                for r in fresh:
                    p = client.download(r["image_url"] or r["thumb_url"],
                                        OUT_DIR / "images" / month_dir, r["image_hash"])
                    if p:
                        r["local_path"] = p
                        with lock:
                            stats["downloaded"] += 1
            if fresh:
                with lock:
                    results.extend(fresh)
                    for r in fresh:
                        jsonl.write(json.dumps({k: v for k, v in r.items() if k != "raw_data"},
                                               ensure_ascii=False, default=_json_default) + "\n")
                    jsonl.flush()
            client.sleep_between_requests()
        if got_page:
            with lock:
                stats["processed"] += 1

    ex = ThreadPoolExecutor(max_workers=max(1, args.workers))
    try:
        # copy_context(): worker threads must see the active central run, or their log lines are dropped
        futs = [ex.submit(contextvars.copy_context().run, work, i, kw, cat)
                for i, (kw, cat) in enumerate(keywords, 1)]
        for f in as_completed(futs):
            try:
                f.result()
            except Exception as exc:
                stats["errors"] += 1
                run.error(type(exc).__name__)
                logger.exception("Keyword failed")
    except KeyboardInterrupt:
        interrupted = True
        abort.set()
        logger.warning("Interrupted - finishing in-flight requests and saving what was collected")
    finally:
        ex.shutdown(wait=True, cancel_futures=True)
        jsonl.close()
        translator.save()

    aborted = abort.is_set()
    problems = stats["blocked"] or stats["errors"] or aborted
    if stats["processed"] == 0:
        status, message = "failed", "No keyword produced a result."
    elif problems:
        status = "partial_success"
        message = ("Run interrupted by the user." if interrupted else
                   "Run aborted after repeated Baidu blocks." if aborted else
                   "Run completed with recorded errors.")
    else:
        status, message = "success", "Run completed successfully."

    report_run(status=status, message=message, targets_loaded=len(keywords),
               targets_processed=stats["processed"], items_processed=stats["collected"],
               items_saved=len(results), duplicates=stats["dups"], errors=run.error_count)

    payload = {
        "run_id": run.run_id,
        "pipeline_name": PIPELINE_NAME,
        "item_type": "KEYWORD",
        "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "status_message": message,
        "aborted": aborted,
        "keywords_total": len(keywords),
        "keywords_processed": stats["processed"],
        "api_requests": run.api_requests,
        "pages_fetched": stats["pages"],
        "images_collected": stats["collected"],
        "images_unique": len(results),
        "duplicates_skipped": stats["dups"],
        "images_downloaded": stats["downloaded"],
        "translation_failures": run.translation_failures,
        "blocked_hits": stats["blocked"],
        "errors": run.error_count,
        "error_summary": run.error_summary,
        "warnings": run.warning_count,
        "warning_summary": run.warning_summary,
        "images": [{k: v for k, v in r.items() if k != "raw_data"} for r in results],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
                         encoding="utf-8")
    logger.info("=== Done (%s): unique=%d dup=%d blocked=%d errors=%d | %s ===",
                status, len(results), stats["dups"], stats["blocked"], run.error_count, json_path)

    if args.push:
        try:
            from push_to_db import push_files
            push_files([json_path])
        except Exception as exc:
            logger.error("Push to DB failed (%s: %s). Run push_to_db.py later.",
                         type(exc).__name__, str(exc).splitlines()[0][:150])

    return 1 if status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
