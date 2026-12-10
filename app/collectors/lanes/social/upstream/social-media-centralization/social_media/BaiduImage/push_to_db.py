"""Push images saved by run.py into the database (24h dedup against the DB).

    python push_to_db.py                          # all pending files in outputs/
    python push_to_db.py outputs/2026-10/baidu_images_xxx.json   # specific file(s)

Run this with the VPN OFF (the database is not reachable through the VPN).

Reads: baidu_images_*.json (from run.py), baidu_images_*.jsonl (only if its .json
is missing, e.g. the run crashed), scraped_*.json and pending_inserts_*.json (old).
Pushed files are renamed *.done.

Run record: one row per scrape in `baidu_image_pipeline_run` (pipeline_name
'baidu_image_acjson_scraper'), keyed by the scrape's run_id and carrying the scrape's own
start/finish time and counters, so the Pipelines page, Statistics and failure alerts
describe the real scrape - not this push.
"""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from src import db
from src.pipeline_logger import DEFAULT_PIPELINE_NAME, BaiduImagePipelineRunLogger

ROOT = Path(__file__).resolve().parent
BATCH = 1000


def find_files(args):
    if args:
        return [Path(a) for a in args]
    out = ROOT / "outputs"
    files = []
    for pat in ("baidu_images_*.json", "scraped_*.json", "pending_inserts_*.json"):
        files += out.glob(f"**/{pat}")
    for j in out.glob("**/baidu_images_*.jsonl"):          # crashed run: no summary .json
        if not j.with_suffix(".json").exists():
            files.append(j)
    return sorted(files)


def read_file(f):
    """Return (meta, rows). meta is the run summary from run.py ({} for old/crashed files)."""
    if f.suffix == ".jsonl":
        rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
        return {"status": "partial_success",
                "status_message": "Run did not finish; recovered from the live .jsonl file."}, rows
    data = json.loads(f.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k != "images"}, data.get("images", [])
    return {}, data


def to_naive_utc(value):
    """str/datetime -> naive UTC datetime (None stays None). Naive input is kept as is."""
    if not value:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def normalise_rows(rows):
    for r in rows:
        for k in ("posted_time", "collected_time"):
            r[k] = to_naive_utc(r.get(k))
        r.setdefault("raw_data", {})
    return rows


def _valid_uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return None


def record_run(f, meta, rows, inserted, dups, push_failed=False):
    """Write/refresh this scrape's row in baidu_image_pipeline_run. Returns True if saved."""
    run_id = (_valid_uuid(meta.get("run_id"))
              or _valid_uuid(rows[0].get("run_id") if rows else None)
              or str(uuid.uuid4()))
    run = BaiduImagePipelineRunLogger(
        pipeline_name=meta.get("pipeline_name") or DEFAULT_PIPELINE_NAME, run_id=run_id)

    collected_times = [r["collected_time"] for r in rows if r.get("collected_time")]
    started = to_naive_utc(meta.get("started_at")) or (min(collected_times) if collected_times else db.utcnow())
    finished = to_naive_utc(meta.get("finished_at")) or (max(collected_times) if collected_times else db.utcnow())

    new_format = "images_collected" in meta              # summary written by the current run.py
    run.set_counter("items_loaded", meta.get("keywords_total") or meta.get("keywords_processed") or 0)
    run.set_counter("items_processed", meta.get("keywords_processed") or 0)
    run.set_counter("api_requests_made", meta.get("api_requests") or 0)
    run.set_counter("pages_fetched", meta.get("pages_fetched") or 0)
    run.set_counter("images_collected", meta.get("images_collected") or len(rows))
    run.set_counter("images_inserted", inserted)
    run.set_counter("duplicates_skipped", (meta.get("duplicates_skipped", 0) if new_format else 0) + dups)
    run.set_counter("images_downloaded", meta.get("images_downloaded") or 0)
    run.set_counter("translation_failures", meta.get("translation_failures") or 0)
    run.set_counter("blocked_hits", meta.get("blocked_hits") or 0)
    run.set_counter("api_limit_hit", bool(meta.get("aborted")))
    run.set_output_file(f)
    run.set_warnings(meta.get("warnings") or 0, meta.get("warning_summary"))
    run.set_errors(meta.get("errors") if isinstance(meta.get("errors"), int) else 0,
                   meta.get("error_summary"))

    status = meta.get("status") or "success"
    if push_failed and status == "success":
        status = "partial_success"
    message = (meta.get("status_message") or "").strip()
    message = (f"{message} " if message else "") + (
        f"Pushed {inserted} new images, {dups} already stored in the last {db.DEDUP_WINDOW_HOURS}h.")

    return run.save_final(status, message, started, finished)


def push_files(files):
    """Push each file (24h dedup against the DB). Returns a process exit code (0 = all pushed)."""
    if not files:
        print("No pending files found.")
        return 0

    failed = False
    total_inserted = total_dups = 0
    for f in files:
        f = Path(f)
        try:
            meta, rows = read_file(f)
            normalise_rows(rows)
            seen, inserted, dups = set(), 0, 0
            for i in range(0, len(rows), BATCH):
                chunk = rows[i:i + BATCH]
                recent = db.hashes_seen_recently({r["image_hash"] for r in chunk})
                fresh = []
                for r in chunk:
                    h = r["image_hash"]
                    if h in recent or h in seen:
                        continue
                    seen.add(h)
                    fresh.append(r)
                dups += len(chunk) - len(fresh)
                inserted += db.insert_images(fresh)

            if not record_run(f, meta, rows, inserted, dups):
                failed = True
                print(f"{f.name}: images pushed but the run record could not be saved - file kept.")
                continue

            total_inserted += inserted
            total_dups += dups
            f.rename(f.with_name(f.name + ".done"))
            if f.suffix == ".json":                        # also retire its live .jsonl
                j = f.with_suffix(".jsonl")
                if j.exists():
                    j.rename(j.with_name(j.name + ".done"))
            print(f"{f.name}: {len(rows)} rows, {dups} duplicates, {inserted} inserted -> done")
        except Exception as e:
            failed = True
            print(f"{f.name}: FAILED ({type(e).__name__}: {str(e).splitlines()[0][:150]}) - file kept, retry later")
            if type(e).__name__ == "OperationalError":
                print("Database unreachable - turn the VPN off and run push_to_db.py again.")
                break

    print(f"Totals: inserted={total_inserted} duplicates={total_dups} "
          f"{'(some files failed)' if failed else ''}".rstrip())
    return 1 if failed else 0


def main(argv=None):
    return push_files(find_files(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
