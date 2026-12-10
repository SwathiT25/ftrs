"""
Import output files of the earlier standalone monitor into Postgres.

    python scripts/import_monitor_output.py output/latest_24h.json [more files...] [--dry-run]
    python scripts/import_monitor_output.py output/2026-10/videos_2026-10.jsonl

Accepts latest_24h.json ({"videos": [...]}), videos_YYYY-MM.json (a list) and
videos_YYYY-MM.jsonl.  Each row is RE-PARSED from its saved card text (`snippet`)
with the fixed parser, because the first monitor version mixed up titles and publish
times (e.g. a headline containing 今天 made a 6-month-old video look new).  Relative times
are measured from each row's own `collected_at`, and the 24h window is applied from
that moment too.  Rows with no readable publish time are skipped (--keep-unknown stores them).

Videos already in baidu_video_posts are left alone.  One row is written to
baidu_video_pipeline_run (pipeline_name = baidu_video_json_import).
"""
import argparse
import ast
import json
import re
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scraper.parsing import canon_url, items_from_dom  # noqa: E402
from scraper.posts import drop_same_title, evaluate_item, merge_by_url  # noqa: E402
from utils.BaiduVideoPipelineRunLogger import BaiduVideoPipelineRunLogger  # noqa: E402
from utils.baidu_video_db_insert import existing_urls, upsert_posts  # noqa: E402
from utils.date_parser import to_naive_utc  # noqa: E402
from utils.db import get_engine  # noqa: E402
from sqlalchemy import text  # noqa: E402

LOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \| \w+\s*\| (?:\w+ \| )?(Run start|Run end)\b(.*)$")
RUN_NAMESPACE = uuid.UUID("6f1b5d8e-0c1d-4a53-9d7e-2b8f3c4a9e10")


def parse_monitor_log(path, tz_hours=5.5):
    """Pair every 'Run start' with the following 'Run end' in the old monitor log.
    A start with no end (e.g. a --dry-run) is skipped.  Log times are the machine's
    local time (IST by default) and are converted to naive UTC."""
    runs, pending = [], None
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = LOG_LINE.match(line)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") - timedelta(hours=tz_hours)
        if m.group(2) == "Run start":
            kw = re.search(r"keywords=(\d+)", m.group(3))
            pending = {"started": ts, "keywords": int(kw.group(1)) if kw else 0,
                       "desc": m.group(3).strip()}
        elif pending:
            d = re.search(r"\{.*\}", m.group(3))
            try:
                stats = ast.literal_eval(d.group(0)) if d else {}
            except (ValueError, SyntaxError):
                stats = {}
            runs.append({**pending, "finished": ts, "stats": stats})
            pending = None
    return runs


def insert_log_runs(runs, stored_by_run=None):
    """One baidu_video_pipeline_run row per old run (idempotent: same run -> same run_id)."""
    sql = text("""
    INSERT INTO baidu_video_pipeline_run (
        run_id, pipeline_name, started_at, finished_at, duration_seconds, status, item_type,
        items_loaded, items_processed, rows_collected, rows_inserted, duplicates_skipped,
        rows_filtered, api_limit_hit, warnings, warning_summary, errors, error_summary, status_message)
    VALUES (:run_id, 'baidu_video_keyword_scraper', :started, :finished, :dur, :status, 'KEYWORD',
        :loaded, :processed, :found, :saved, :dup, :filtered, FALSE, :warn, CAST(:warn_sum AS JSONB),
        :errs, CAST(:err_sum AS JSONB), :msg)
    ON CONFLICT (run_id) DO NOTHING""")
    done = 0
    with get_engine().begin() as conn:
        for r in runs:
            st = r["stats"]
            errs = int(st.get("errors", 0))
            no_time = int(st.get("no_time", 0))
            rid = str(uuid.uuid5(RUN_NAMESPACE, r["started"].isoformat()))
            res = conn.execute(sql, {
                "run_id": rid, "started": r["started"], "finished": r["finished"],
                "dur": int((r["finished"] - r["started"]).total_seconds()),
                "status": "success" if errs == 0 else "partial_success",
                "loaded": r["keywords"], "processed": int(st.get("queries", 0)) or r["keywords"],
                "found": int(st.get("found", 0)), "saved": int(st.get("saved", 0)),
                "dup": int(st.get("dup", 0)),
                "filtered": int(st.get("too_old", 0)) + no_time,
                "warn": 1 if no_time else 0,
                "warn_sum": json.dumps({"Videos with no readable publish time were skipped": no_time}
                                       if no_time else {}, ensure_ascii=False),
                "errs": errs, "err_sum": json.dumps({"Search errors": errs} if errs else {}),
                "msg": "Imported from the old monitor log (original run; counts are from the first "
                       "monitor version, before the title/time fix). " + r["desc"][:300],
            })
            done += res.rowcount
    return done


def load_rows(path):
    text = Path(path).read_text(encoding="utf-8-sig").strip()
    if not text:
        return []
    if text.startswith("{"):
        data = json.loads(text)
        return data.get("videos", []) if isinstance(data, dict) else []
    if text.startswith("["):
        return json.loads(text)
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return rows


def row_to_post(row, hours, keep_unknown):
    """-> (action, post).  action: keep | stale | undated | no_url | bad"""
    url = row.get("url")
    if not url:
        return "no_url", None
    collected = to_naive_utc(row.get("collected_at")) or None
    if collected is None:
        return "bad", None
    kw = {"keyword": row.get("keyword") or "", "group": row.get("group") or row.get("keyword") or "",
          "lang": row.get("lang")}
    lines = [l.strip() for l in (row.get("snippet") or "").split(" | ") if l.strip()]
    if lines:
        items = items_from_dom([{"href": url, "title": "", "text": "\n".join(lines)}], reference=collected)
        item = items[0] if items else None
    else:                                    # JSON-only row: just a title, no time
        title = row.get("title") or ""
        item = None if title.startswith("发布时间") or len(title) < 2 else {
            "title": title, "url": url, "author": (row.get("author") or "").replace("视频作者：", ""),
            "duration": row.get("duration") or "", "views": None, "time_raw": "", "time": None,
            "snippet": ""}
    if item is None:
        return "bad", None
    item["url"] = canon_url(url)
    item["source"] = row.get("source") or "haokan"
    return evaluate_item(item, kw, hours=hours, keep_unknown=keep_unknown, now=collected)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    ap.add_argument("--log", help="old monitor log (monitor_YYYY-MM-DD.log): its runs go to baidu_video_pipeline_run")
    ap.add_argument("--log-tz-hours", type=float, default=5.5, help="UTC offset of the times in the log (default 5.5 = IST)")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--keep-unknown", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    if not args.files and not args.log:
        ap.error("give at least one data file and/or --log")

    if args.log:
        runs = parse_monitor_log(args.log, args.log_tz_hours)
        for r in runs:
            print(f"log run: {r['started']} UTC -> {r['finished']} UTC | keywords={r['keywords']} | {r['stats']}")
        if not runs:
            print("no complete runs found in the log")
        elif not args.dry_run:
            print(f"pipeline runs inserted: {insert_log_runs(runs)} (already-imported runs are skipped)")
        if not args.files:
            return 0

    rows = []
    for f in args.files:
        part = load_rows(f)
        print(f"{f}: {len(part)} row(s)")
        rows.extend(part)

    counts = {"keep": 0, "stale": 0, "undated": 0, "no_url": 0, "bad": 0}
    posts = []
    for r in rows:
        action, post = row_to_post(r, args.hours, args.keep_unknown)
        counts[action] += 1
        if post:
            posts.append(post)
    posts = merge_by_url(posts)
    posts, same_title = drop_same_title(posts)
    print(f"parsed: kept={counts['keep']} stale={counts['stale']} undated={counts['undated']} "
          f"no_url={counts['no_url']} unusable={counts['bad']} | unique videos={len(posts)} "
          f"(same-title reposts dropped: {same_title})")

    if args.dry_run:
        for p in posts[:10]:
            print(f"  {p['posted_time']} | {p['title'][:50]} | {p['author']} | {p['url']}")
        print("dry run: nothing written")
        return 0

    log = BaiduVideoPipelineRunLogger()
    log.pipeline_name = "baidu_video_json_import"
    if args.log:                           # real runs already recorded from the log
        log._safe_db_operation = lambda name, op: None
    log.start()
    try:
        known = existing_urls([p["url"] for p in posts]) if posts else set()
        new = [p for p in posts if p["url"] not in known]
        res = upsert_posts(new) if new else {"upserted": 0, "errors": 0, "error_samples": []}
        log.set_items_loaded(len(rows))
        log.increment_items_processed(len(rows))
        log.increment_rows_collected(len(rows))
        log.increment_rows_filtered(counts["stale"] + counts["undated"] + counts["no_url"] + counts["bad"])
        log.increment_duplicates(len(posts) - len(new) + same_title)
        log.increment_rows_inserted(res["upserted"])
        if counts["undated"]:
            log.warning("Rows with no readable publish time were skipped", counts["undated"])
        if res["errors"]:
            log.log_run_error("DB row upsert failed", res["errors"])
            for s in res["error_samples"]:
                print("  error:", s)
        print(f"stored {res['upserted']} new video(s); {len(posts) - len(new)} already in the DB; "
              f"{res['errors']} error(s)")
        if res["errors"]:
            log.finish_partial_success("Import finished with row errors")
            return 3
        log.finish_success(f"Imported {res['upserted']} video(s) from {len(args.files)} file(s)")
        return 0
    except Exception as e:
        log.finish_failed(f"{log.map_exception(e)}: {e}"[:1900])
        raise


if __name__ == "__main__":
    sys.exit(main())