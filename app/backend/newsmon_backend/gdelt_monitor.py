"""Derived GDELT monitoring metrics built only from available log artifacts."""
from __future__ import annotations
from collections import Counter
from datetime import datetime, timezone
from statistics import mean
from urllib.parse import urlparse

from .narrative import final_outcomes


def _dt(v):
    if not v: return None
    try: return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError: return None


def _seconds(a, b):
    a, b = _dt(a), _dt(b)
    if not a or not b: return None
    return max(0.0, (b-a).total_seconds())


def percentile(values, p):
    vals = sorted(float(v) for v in values if v is not None)
    if not vals: return None
    if len(vals) == 1: return round(vals[0], 2)
    k = (len(vals)-1) * (p/100)
    lo, hi = int(k), min(int(k)+1, len(vals)-1)
    return round(vals[lo] + (vals[hi]-vals[lo])*(k-lo), 2)


def stats(values):
    vals = [float(v) for v in values if v is not None]
    if not vals: return {"count": 0, "avg": None, "p50": None, "p90": None, "p95": None, "p99": None, "max": None}
    return {"count": len(vals), "avg": round(mean(vals),2), "p50": percentile(vals,50), "p90": percentile(vals,90), "p95": percentile(vals,95), "p99": percentile(vals,99), "max": round(max(vals),2)}


def _scrape_metrics(run, retry=False):
    obj = (run.get("retry_scraping") if retry else run.get("scraping")) or {}
    outcomes = obj.get("outcome_counts", {}) or {}
    total = sum(outcomes.values())
    done = outcomes.get("DONE", 0)
    failed = outcomes.get("FAILED", 0)
    skipped = outcomes.get("SKIPPED", 0)
    pending = outcomes.get("PENDING", 0)
    return {
        "unique_urls": obj.get("unique_urls"),
        "already_scraped": obj.get("already_in_db"),
        "to_scrape": obj.get("to_scrape"),
        "done": done, "failed": failed, "skipped": skipped, "pending": pending,
        "total": total, "success_rate": round(done/total*100,1) if total else None,
        "failure_rate": round(failed/total*100,1) if total else None,
        "duration_s": obj.get("duration_s"), "inserted": obj.get("inserted"),
        "total_rows": obj.get("row_count_after"), "result_log": obj.get("result_log"),
    }


def _final_scrape(run):
    """First-pass scrape details, with the counts replaced by the final result: URLs the retry pass recovered count as done."""
    first = _scrape_metrics(run)
    f = final_outcomes((run.get("scraping") or {}).get("outcome_counts"), (run.get("retry_scraping") or {}).get("outcome_counts"))
    return {**first, "done": f["done"], "failed": f["failed"], "skipped": f["skipped"], "pending": f["pending"], "total": f["total"],
            "success_rate": f["success_rate"], "failure_rate": f["failure_rate"], "recovered_by_retry": f["recovered_by_retry"],
            "first_pass": {k: first[k] for k in ("done", "failed", "skipped", "pending", "total")}}


def _stage_status(run, name, failed=False):
    if failed: return "FAILED"
    if run.get("in_progress"):
        return "RUNNING"
    return "SUCCESS" if run.get("status") in ("SUCCESS", "PARTIAL") else "FAILED"


def _failure_categories(runs):
    c = Counter()
    for r in runs:
        for x in []: c[x] += 1
        # Item-level outcome failure is a useful category even when no text error exists.
        failed = ((r.get("scraping") or {}).get("outcome_counts", {}) or {}).get("FAILED", 0)
        if failed: c["URL scrape failures"] += failed
    return [{"category": k, "count": v} for k,v in c.most_common()]


def _daily_summary(run):
    ingest = run.get("ingestion", {})
    rows = [v for v in ingest.values() if isinstance(v, dict)]
    inserted = sum(v.get("inserted",0) for v in rows)
    already = sum(v.get("already_processed",0) for v in rows)
    not_published = sum(v.get("not_published",0) for v in rows)
    scrape = _final_scrape(run)
    retry = _scrape_metrics(run, True)
    return {"records_received": inserted + already, "records_inserted": inserted,
            "duplicates": already, "not_published": not_published,
            "scrape": scrape, "retry_scrape": retry}


def _daily_latency(run):
    scrape = run.get("scraping") or {}
    ingest = run.get("ingestion", {})
    ingestion_end = ingest.get("end_time") or ingest.get("last_activity")
    scrape_start = scrape.get("start_time")
    scrape_end = scrape.get("end_time")
    run_end = run.get("finished_at")
    # Acquisition/polling delay: GDELT target-window end -> first observed scrape activity.
    acquisition = run.get("gdelt_to_scraper_latency_s")
    # Explicit scrape duration is authoritative when present.
    scrape_duration = scrape.get("duration_s")
    # Processing is deliberately labelled as post-scrape orchestration time; the
    # source logs do not expose translation/embedding/index timestamps for this run.
    processing = _seconds(scrape_end, run_end)
    return {"acquisition_delay_s": acquisition, "scrape_duration_s": scrape_duration,
            "post_scrape_processing_s": processing,
            "ingestion_to_scrape_s": _seconds(ingestion_end, scrape_start),
            "note": "Translation/embedding/classification/chatbot timestamps are not present in the supplied GDELT daily logs."}


def build_monitoring(data):
    daily = data.get("daily_ingestion", [])
    trusted = data.get("trusted_scraping", [])
    checkpoints = data.get("checkpoints", [])
    latest_daily = daily[-1] if daily else None
    latest_trusted = trusted[-1] if trusted else None
    all_runs = daily

    summaries = [_daily_summary(r) for r in daily]
    scrape_runs = [x["scrape"] for x in summaries if x["scrape"].get("duration_s") is not None]
    acquisition_values = [_daily_latency(r)["acquisition_delay_s"] for r in daily]
    processing_values = [_daily_latency(r)["post_scrape_processing_s"] for r in daily]
    scrape_duration_values = [x["duration_s"] for x in scrape_runs]

    total_received = sum(x["records_received"] for x in summaries)
    total_scraped = sum(x["scrape"]["done"] for x in summaries)
    total_failed = sum(x["scrape"]["failed"] for x in summaries)
    total_processed = sum((r.get("index", {}).get("indexed") or 0) for r in daily)
    if total_processed == 0 and checkpoints:
        total_processed = sum((c.get("indexed_articles") or 0) for c in checkpoints)
    latest_scrape = _final_scrape(latest_daily) if latest_daily else {}
    latest_ingest = _daily_summary(latest_daily) if latest_daily else {}

    retry_attempts = sum((r.get("retry_scrape", {}).get("done",0) + r.get("retry_scrape", {}).get("failed",0) + r.get("retry_scrape", {}).get("pending",0) + r.get("retry_scrape", {}).get("skipped",0)) for r in summaries)
    retry_recovered = sum((r.get("retry_scrape", {}).get("done",0)) for r in summaries)

    run_intervals = []
    for a,b in zip(daily,daily[1:]):
        d = _seconds(a.get("started_at"), b.get("started_at"))
        if d is not None: run_intervals.append(d)

    result_files = data.get("result_files", [])

    failure_breakdown_totals = Counter()
    for r in daily:
        for source_key in ("scraping", "retry_scraping"):
            fb = (r.get(source_key) or {}).get("failure_breakdown") or {}
            for k, v in fb.items():
                failure_breakdown_totals[k] += v
    has_failure_breakdown = bool(failure_breakdown_totals)

    scrape_diagnostics = {
        "timeout_count": failure_breakdown_totals.get("timeout") if has_failure_breakdown else None,
        "http_error_count": failure_breakdown_totals.get("http_error") if has_failure_breakdown else None,
        "blocked_pages": failure_breakdown_totals.get("blocked_domains") if has_failure_breakdown else None,
        "paywall_failures": failure_breakdown_totals.get("paywall") if has_failure_breakdown else None,
        "empty_content_failures": failure_breakdown_totals.get("empty_content") if has_failure_breakdown else None,
        "other_failures": failure_breakdown_totals.get("other_failure") if has_failure_breakdown else None,
        "retry_count": None, "result_records": None,
        "available": has_failure_breakdown or bool(result_files),
        "note": (
            "From the failure-taxonomy logging patch, aggregated across all tracked runs."
            if has_failure_breakdown else
            "Per-URL JSONL result files are not parsed during every dashboard refresh. If exposed locally, the Article Trace endpoint can inspect them on demand."
        ),
    }

    latest_checkpoint = checkpoints[0] if checkpoints else None  # parser returns newest first
    last_successful_ingestion = next((r.get("finished_at") or r.get("last_activity") for r in reversed(daily) if r.get("exits", {}).get("ingest_exit") == 0), None)
    last_successful_scrape = next((( r.get("scraping") or {}).get("finished_ts") for r in reversed(daily) if r.get("exits", {}).get("scrape_exit") == 0 and (r.get("scraping") or {}).get("finished_ts")), None)
    batch_id = None
    if latest_daily:
        batch_id = latest_daily.get("target_window")
    if latest_checkpoint:
        batch_id = latest_checkpoint.get("file")

    recent_for_sla = daily[-24:]
    completed_recent = [r for r in recent_for_sla if not r.get("in_progress")]
    # Freshness/SLA is a schedule-timeliness metric, separate from pipeline success.
    # For the hourly GDELT schedule, a run-to-run gap <= 75 minutes is considered on time.
    cadence_seconds = 3600 if daily else 86400
    intervals = [_seconds(a.get("started_at"), b.get("started_at")) for a,b in zip(completed_recent, completed_recent[1:])]
    intervals = [x for x in intervals if x is not None]
    freshness_sla = round(sum(1 for x in intervals if x <= cadence_seconds * 1.25) / len(intervals) * 100, 1) if intervals else None
    ingestion_ok = [r for r in completed_recent if r.get("exits", {}).get("ingest_exit") == 0]
    ingestion_success_rate = round(len(ingestion_ok) / len(completed_recent) * 100, 1) if completed_recent else None
    next_expected = None
    if latest_daily:
        try:
            from datetime import timedelta
            next_expected = (_dt(latest_daily.get("started_at")) + timedelta(hours=1)).isoformat()
        except Exception:
            next_expected = None

    stages = []
    if latest_daily:
        exits = latest_daily.get("exits", {})
        stage_defs = [
            ("GDELT ingestion", "ingest_exit", "ingest"),
            ("URL scraping", "scrape_exit", "scrape"),
            ("OpenSearch bootstrap", "index_bootstrap_exit", "index"),
            ("OpenSearch indexing", "opensearch_exit", "retry_index"),
            ("Article scraping", "trusted_pipeline_exit", "trusted"),
        ]
        for label,key,section in stage_defs:
            sec = latest_daily.get(section,{})
            stages.append({"stage":label, "status":"FAILED" if exits.get(key) not in (0,None) else ("RUNNING" if latest_daily.get("in_progress") else "SUCCESS"),
                           "start_time":sec.get("start_time"), "end_time":sec.get("end_time") or sec.get("last_activity"),
                           "duration_s":sec.get("duration_s") or _seconds(sec.get("start_time"), sec.get("end_time")),
                           "available": True})
        for label in ("Translation", "Embedding", "Classification", "Chatbot"):
            stages.append({"stage":label,"status":"NOT_INTEGRATED","start_time":None,"end_time":None,"duration_s":None,"available":False})

    # Use daily orchestrator as the source-health signal.  A run is operational
    # even when it contains item-level failures; those are reported separately.
    freshness_candidates = [x for x in [
        latest_daily.get("last_activity") if latest_daily else None,
        latest_trusted.get("last_activity") if latest_trusted else None,
        latest_checkpoint.get("updated_at") if latest_checkpoint else None,
    ] if x]
    freshness = max(freshness_candidates, key=lambda x: _dt(x)) if freshness_candidates else None

    return {
        "kpis": {
            "articles_received": total_received,
            "articles_scraped": total_scraped,
            "articles_processed": total_processed,
            "failed_articles": total_failed,
            "current_backlog": latest_scrape.get("pending") if latest_scrape else None,
            "freshness_timestamp": freshness,
            "last_batch_id": batch_id,
            "next_expected_run": next_expected,
            "ingestion_success_rate": ingestion_success_rate,
            "last_successful_ingestion": last_successful_ingestion,
            "last_successful_scrape": last_successful_scrape,
            "freshness_sla_percent": freshness_sla,
        },
        "latest": {
            "daily": latest_daily,
            "daily_summary": latest_ingest,
            "trusted": latest_trusted,
            "checkpoint": latest_checkpoint,
        },
        "latency": {
            "acquisition": stats(acquisition_values),
            "scraping": stats(scrape_duration_values),
            "post_scrape_processing": stats(processing_values),
            "note": "Acquisition delay is calculated from the GDELT target-window end to first scrape activity. Translation, embedding, classification, indexing and chatbot timing are shown as unavailable until those components expose timestamps."
        },
        "throughput": {
            "gdelt_received_per_run": [x["records_received"] for x in summaries],
            "urls_scraped_per_run": [x["scrape"]["done"] for x in summaries],
            "articles_indexed_per_run": [r.get("index",{}).get("indexed") for r in daily],
        },
        "retry": {
            "attempts": retry_attempts,
            "recovered": retry_recovered,
            "recovery_rate": round(retry_recovered/retry_attempts*100,1) if retry_attempts else None,
            "per_url_retry_count": scrape_diagnostics["retry_count"],
        },
        "scrape_diagnostics": scrape_diagnostics,
        "failure_categories": _failure_categories(daily + trusted),
        "stages": stages,
        "daily_runs": daily,
        "trusted_runs": trusted,
        "checkpoints": checkpoints,
        "run_interval_stats": stats(run_intervals),
        "data_availability": {
            "daily_logs": bool(daily),
            "trusted_logs": bool(trusted),
            "checkpoints": bool(checkpoints),
            "per_url_results": bool(data.get("result_files")),
            "translation": False,
            "embedding": bool(any(r.get("index",{}).get("embedded") is not None for r in daily) or any(r.get("index_stats") for r in trusted)),
            "classification": False,
            "chatbot": False,
        },
    }


def _utc(dt):
    if not dt: return None
    if dt.tzinfo is None: return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def filter_runs(runs, start=None, end=None):
    if not start and not end: return runs
    s, e = _utc(_dt(start)), _utc(_dt(end))
    out=[]
    for r in runs:
        t=_utc(_dt(r.get("started_at")))
        if not t: continue
        if s and t < s: continue
        if e and t > e: continue
        out.append(r)
    return out


def article_trace(data, query: str):
    q = (query or "").strip().lower()
    if not q: return {"available": False, "message":"Enter an article URL or identifier."}
    matches=[]
    log_dir = __import__("pathlib").Path(data.get("log_dir", ""))
    for filename in data.get("result_files", []):
        path = log_dir / filename
        try:
            with open(path, "r", errors="replace") as f:
                for line in f:
                    try: row=json.loads(line)
                    except json.JSONDecodeError: continue
                    hay=" ".join(str(row.get(k,"")) for k in ("url","sourceurl","title","article_id","event_id","globaleventid" )).lower()
                    if q in hay:
                        row["_file"] = filename
                        matches.append(row)
                        if len(matches)>=50: break
        except OSError: continue
        if len(matches)>=50: break
    if not matches:
        return {"available": False, "message":"No local per-URL result record matched this article. The monitoring server only sees the log/checkpoint artifacts currently exposed in GDELT_LOG_DIR."}
    row=matches[0]
    return {
        "available": True,
        "query": query,
        "article": {
            "id": row.get("article_id") or row.get("globaleventid") or row.get("event_id"),
            "url": row.get("url") or row.get("sourceurl"),
            "title": row.get("title"),
            "status": row.get("status"),
            "http_status": row.get("http_status"),
            "error": row.get("error"),
            "attempts": row.get("attempts"),
            "domain": urlparse(row.get("url") or row.get("sourceurl") or "").netloc or None,
            "result_file": row.get("_file"),
        },
        "stages": [
            {"stage":"GDELT ingestion","status":"AVAILABLE","timestamp":None},
            {"stage":"URL scraping","status":"SUCCESS" if row.get("status")=="DONE" else row.get("status","UNKNOWN"),"timestamp":None},
            {"stage":"Translation","status":"NOT_INTEGRATED","timestamp":None},
            {"stage":"Embedding","status":"NOT_INTEGRATED","timestamp":None},
            {"stage":"Indexing","status":"NOT_INTEGRATED","timestamp":None},
            {"stage":"Chatbot","status":"NOT_INTEGRATED","timestamp":None},
        ]
    }