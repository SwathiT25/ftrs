"""Push rows left over from earlier runs to Postgres. No scraping.

    python src/push_last_run.py
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scraper import settings as S  # noqa: E402
from scraper.posts import merge_by_url  # noqa: E402
from utils.audit_reconcile import record_push  # noqa: E402
from utils.logging_setup import setup_logging  # noqa: E402
from utils.storage import append_jsonl, atomic_write_jsonl, read_jsonl  # noqa: E402
from src.baidu_video_data import upsert_with_retry, FAILED_QUEUE_PATH  # noqa: E402


def main():
    cfg = S.load_settings()
    logger = setup_logging("push_last_run", S.LOG_DIR, cfg.get("LOG_LEVEL", "INFO"),
                           cfg.get("LOG_RETENTION_MONTHS", 3))
    archive_path = S.DATA_DIR / cfg["OUTPUT_FILE"]

    # 1. rows the DB rejected earlier
    failed_rows, _ = read_jsonl(FAILED_QUEUE_PATH)
    # 2. spool files from crashed/unfinished runs
    spool_files = sorted(S.PENDING_DIR.glob("*.jsonl")) if S.PENDING_DIR.exists() else []
    spool_rows = []
    for f in spool_files:
        recs, _ = read_jsonl(f)
        spool_rows.extend(recs)

    records = merge_by_url(failed_rows + spool_rows)
    logger.info("Queued: %d failed-queue row(s) + %d spool row(s) -> %d unique",
                len(failed_rows), len(spool_rows), len(records))
    if not records:
        print("Nothing to push.")
        return 0

    res = upsert_with_retry(records, logger=logger, label="push_last_run")
    failed_ids = {id(p) for p in res["failed_posts"]}
    stored = [r for r in records if id(r) not in failed_ids]

    if stored:
        append_jsonl(archive_path, stored)
    atomic_write_jsonl(FAILED_QUEUE_PATH, res["failed_posts"])   # only what still fails stays queued

    if not res["failed_posts"]:
        for f in spool_files:            # safe to delete only when everything was stored
            try:
                f.unlink()
            except OSError:
                pass

    print(f"Pushed: {len(stored)} | Still failing: {len(res['failed_posts'])}")
    for s in res.get("error_samples", [])[:3]:
        print("  error:", s)

    try:                                  # show this push on the dashboard Pipelines page
        record_push(len(stored), len(res["failed_posts"]), len(records))
    except Exception as e:  # noqa: BLE001
        print("Could not write the run row:", e)

    return 0 if not res["failed_posts"] else 3


if __name__ == "__main__":
    sys.exit(main())