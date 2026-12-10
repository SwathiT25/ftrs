"""Day and month views for GDELT and SATP, shaped like the Trusted Source ones so the three sources look and work the same.

Everything is built from the run summaries the Run Tracker already makes (tracker._all), so these screens and the Run Tracker
always agree. A "day" is a calendar day in DATA_TZ (IST). The day view is described by data (tiles, a progress block, an hourly
chart, problems) so one set of screens can draw both sources.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from . import db_source, narrative, satp_content, tracker

SOURCES = ("gdelt", "satp")


def _runs(source: str, ctx: dict) -> list[dict]:
    n = tracker._all(ctx)
    runs = list(n["daily"]) if source == "gdelt" else [r for v in n["satp"].values() for r in v]
    return sorted(runs, key=lambda r: r["started_at"] or "")


def _local_day(iso: str | None) -> date | None:
    if not iso:
        return None
    return datetime.fromisoformat(iso).astimezone(db_source._tz()).date()


def _items(source: str, run: dict) -> int:
    """New items a run saved: scraped articles for GDELT, new rows for SATP."""
    raw = run.get("raw") or {}
    return int(raw.get("total_inserted") or 0) if source == "gdelt" else int(raw.get("rows_new") or 0)


def _group_by_day(runs: list[dict]) -> dict[str, list[dict]]:
    """Runs per IST day. A GDELT run belongs to the day of the data window it covers (``window_start``), not to the day it ran:
    a catch-up run for yesterday's hours is yesterday's work, flagged ``processed_late``. Other runs have no window: started_at."""
    out: dict[str, list[dict]] = {}
    for r in runs:
        ran = _local_day(r["started_at"])
        win = _local_day((r.get("raw") or {}).get("window_start"))
        d = win or ran
        if d:
            if win and ran and win != ran:
                r["processed_late"] = True
                r["ran_on"] = str(ran)
            out.setdefault(str(d), []).append(r)
    return out


def _median(vals: list[int]) -> int | None:
    return db_source._median(vals)


def _final_url_counts(run: dict) -> dict:
    raw = run.get("raw") or {}
    first = (raw.get("scraping") or {}).get("outcome_counts") or {}
    retry = (raw.get("retry_scraping") or {}).get("outcome_counts") or {}
    return narrative.final_outcomes(first or raw.get("outcome_counts"), retry)


def _tiles_gdelt(runs, typical_runs, items, typical_items, urls):
    running = sum(1 for r in runs if r["result"] == "RUNNING")
    failed = sum(1 for r in runs if r["result"] == "FAILED")
    counted = urls["done"] + urls["skipped"] + urls["pending"]          # the same URLs the bar counts, so the two tally
    rate = f"{urls['done'] / counted * 100:.0f}%" if counted else "—"
    return [
        {"label": "Hourly runs", "value": f"{len(runs):,}", "sub": f"{running} running now" if running else (f"{failed} failed · " if failed else "") + (f"usually {typical_runs} a day" if typical_runs else "")},
        {"label": "Articles scraped", "value": f"{items:,}", "sub": f"a normal day is about {typical_items:,}" if typical_items else "saved by the runs"},
        {"label": "Share scraped", "value": rate, "sub": f"{urls['done']:,} of {counted:,} URLs"},
        {"label": "No usable text", "value": f"{urls['pending']:,}", "sub": "pages that came back empty, even after the retry"},
    ]


def _problems_gdelt(runs: list[dict]) -> dict:
    """Stages that failed. URLs that could not be scraped are routine and are not listed."""
    stages: dict[str, int] = {}
    for r in runs:
        for st in (r.get("raw") or {}).get("failed_stages") or []:
            if st.startswith("trusted"):
                continue          # shown under Trusted Source
            stages[st] = stages.get(st, 0) + 1
    items = [{"name": narrative.stage_name(k), "text": f"failed in {v} run{'s' if v != 1 else ''}"} for k, v in sorted(stages.items(), key=lambda x: -x[1])]
    return {"title": "What went wrong", "subtitle": "Stages that failed in a run.", "items": items}


def _problems_satp(runs: list[dict]) -> dict:
    items = []
    for r in runs:
        raw = r.get("raw") or {}
        for lvl, xs in (("error", raw.get("errors") or []), ("warning", raw.get("warnings") or [])):
            for x in xs[:3]:
                items.append({"name": f"{r['pipeline_label']} · {lvl}", "text": narrative.plain_error(x.get("raw")) or str(x.get("raw"))[:160]})
    return {"title": "Warnings and errors", "subtitle": "What the pipelines reported.", "items": items[:20]}


def _satp_progress(runs: list[dict]) -> dict:
    by: dict[str, dict] = {}
    for r in runs:
        row = by.setdefault(r["pipeline"], {"key": r["pipeline"], "label": r["pipeline_label"], "runs": 0, "items": 0, "result": r["result"], "warnings": 0, "errors": 0})
        raw = r.get("raw") or {}
        row["runs"] += 1
        row["items"] += int(raw.get("rows_new") or 0)
        row["warnings"] += len(raw.get("warnings") or [])
        row["errors"] += len(raw.get("errors") or [])
        if narrative._RESULT_RANK.get(r["result"], 0) > narrative._RESULT_RANK.get(row["result"], 0):
            row["result"] = r["result"]
    order = list(db_source.SATP_KEYS)
    return {"kind": "pipelines", "title": "How each pipeline went", "subtitle": "The worst result of the day for each of the five SATP pipelines.",
            "rows": sorted(by.values(), key=lambda x: order.index(x["key"]) if x["key"] in order else 99)}


def day(source: str, d: date) -> dict:
    ctx = tracker.load()
    allruns = _runs(source, ctx)
    start, end = db_source.ist_day_bounds(d)
    grouped = _group_by_day(allruns)
    runs = grouped.get(str(d), [])
    prev = [grouped.get(str(d - timedelta(days=k)), []) for k in range(1, 9)]
    typical_runs = _median([len(p) for p in prev if p]) if any(prev) else None
    typical_items = _median([sum(_items(source, r) for r in p) for p in prev if p]) if any(prev) else None
    items = sum(_items(source, r) for r in runs)
    results = [r["result"] for r in runs]

    hours = [0] * 24
    for r in runs:
        h = datetime.fromisoformat(r["finished_at"] or r["started_at"]).astimezone(db_source._tz()).hour
        hours[h] += _items(source, r)

    if source == "gdelt":
        agg = {"done": 0, "failed": 0, "skipped": 0, "pending": 0, "total": 0, "recovered_by_retry": 0}
        for r in runs:
            f = _final_url_counts(r)
            for k in agg:
                agg[k] += f.get(k, 0) or 0
        tiles = _tiles_gdelt(runs, typical_runs, items, typical_items, agg)
        shown = agg["done"] + agg["skipped"] + agg["pending"]
        progress = {"kind": "bar", "title": "How the URLs went", "subtitle": "The URLs of this day's runs that were scraped, skipped, or came back with no usable text (even after the retry).",
                    "bar": {"unit": "URLs", "labels": {"remaining": "No usable text"}, "success": agg["done"], "empty": agg["skipped"], "empty_label": "Skipped", "failed": 0, "in_progress": 0,
                            "remaining": agg["pending"], "total": shown}}
        problems = _problems_gdelt(runs)
        chart = {"title": "When the articles were scraped", "subtitle": "Articles saved by runs that finished in each hour (IST).", "unit": "Articles"}
    else:
        failed_p = sum(1 for r in runs if r["result"] in ("FAILED",))
        tiles = [
            {"label": "Pipeline runs", "value": f"{len(runs):,}", "sub": f"usually {typical_runs} a day" if typical_runs else "today"},
            {"label": "New items", "value": f"{items:,}", "sub": f"a normal day is about {typical_items:,}" if typical_items else "saved by the runs"},
            {"label": "Runs with warnings", "value": f"{sum(1 for r in runs if r['result'] == 'COMPLETE_WITH_ISSUES'):,}", "sub": "finished, with something to look at"},
            {"label": "Runs failed", "value": f"{failed_p:,}", "sub": "needs attention" if failed_p else "none", "accent": "critical" if failed_p else None},
        ]
        try:
            dated = satp_content.dated_counts(d)
        except db_source.DbSourceError:
            dated = []
        if dated:
            n_dated, n_saved = sum(x["dated"] for x in dated), sum(x["saved"] for x in dated)
            tiles.append({"label": "Items dated this day", "value": f"{n_dated:,}",
                          "sub": ", ".join(f"{x['dated']:,} {x['label'].lower()}" for x in dated if x["dated"]) + f" · {n_saved:,} saved on this day (SATP stores a day's news on a later run)"})
        progress = _satp_progress(runs)
        problems = _problems_satp(runs)
        chart = {"title": "When the new items arrived", "subtitle": "New items saved by runs that finished in each hour (IST).", "unit": "Items"}
    first = allruns[0]["started_at"] if allruns else None
    return {
        "source": source, "date": str(d), "tz": db_source.DATA_TZ, "has_run_log": bool(first and datetime.fromisoformat(first) < end), "run_log_from": first,
        "runs": runs, "tiles": tiles, "progress": progress, "chart": {**chart, "hours": hours}, "problems": problems,
        "totals": {"runs": len(runs), "complete": results.count("COMPLETE"), "with_issues": results.count("COMPLETE_WITH_ISSUES"), "stopped": results.count("STOPPED_EARLY"),
                   "failed": results.count("FAILED"), "running": results.count("RUNNING"), "new_articles": items, "typical_runs": typical_runs, "typical_new_articles": typical_items},
    }


def month(source: str, year: int, mon: int) -> dict:
    ctx = tracker.load()
    allruns = _runs(source, ctx)
    grouped = _group_by_day(allruns)
    first_run = allruns[0]["started_at"] if allruns else None
    first_day = str(_local_day(first_run)) if first_run else None
    d = date(year, mon, 1)
    nxt = date(year + (mon == 12), mon % 12 + 1, 1)
    days = []
    while d < nxt:
        rs = grouped.get(str(d), [])
        worst = max((r["result"] for r in rs), key=lambda x: narrative._RESULT_RANK.get(x, 0)) if rs else None
        days.append({"date": str(d), "runs": len(rs), "worst_result": worst, "new_articles": sum(_items(source, r) for r in rs),
                     "has_run_log": bool(first_day and str(d) >= first_day)})
        d += timedelta(days=1)
    return {"source": source, "month": f"{year:04d}-{mon:02d}", "tz": db_source.DATA_TZ, "run_log_from": first_run, "days": days}


# --------------------------------- day log ---------------------------------

def day_log(source: str, d: date, level: str | None = None, search: str | None = None, limit: int = 200) -> list[dict]:
    start, end = db_source.ist_day_bounds(d)
    lvl = (level or "").upper() or None
    lvl = "WARNING" if lvl == "WARN" else lvl
    limit = max(1, min(int(limit), 500))
    if source == "satp":
        rows = db_source._query(
            """SELECT run_id, pipeline_name, level, message, logged_at FROM raw.pipeline_logs
               WHERE pipeline_source = 'SATP' AND logged_at >= %s AND logged_at < %s AND (%s::text IS NULL OR level = %s::text)
                 AND (%s::text IS NULL OR message ILIKE '%%' || %s::text || '%%') ORDER BY logged_at DESC, log_id DESC LIMIT %s""",
            (start, end, lvl, lvl, search, search, limit))
        return [{"ts": db_source._iso(r["logged_at"]), "level": str(r["level"] or "INFO").upper(), "pipeline": r["pipeline_name"],
                 "message": " ".join(str(r["message"] or "").split())[:400], "run_id": str(r["run_id"]) if r["run_id"] else None} for r in rows]
    rows = db_source._query(
        """SELECT run_id::text AS run_id, step_name, attempt, retry_pass, status, exit_code, rows_affected, error_summary, started_at, finished_at
           FROM raw.gdelt_pipeline_steps WHERE started_at >= %s AND started_at < %s ORDER BY started_at DESC LIMIT %s""", (start, end, limit * 3))
    out = []
    for r in rows:
        if str(r["step_name"]).startswith("trusted_"):      # the trusted-articles pipeline is shown under Trusted Source
            continue
        status = str(r["status"] or "").lower()
        failed = status in ("failed", "error") or r["exit_code"] not in (0, None)
        lv = "ERROR" if failed else "INFO"
        label = narrative.stage_name(r["step_name"])
        bits = [label + (" (retry)" if r["retry_pass"] else ""), status or "unknown"]
        if r["rows_affected"] is not None:
            bits.append(f"{int(r['rows_affected']):,} rows")
        if r["error_summary"] and (failed or "ailure breakdown" not in str(r["error_summary"])):
            bits.append(" ".join(str(r["error_summary"]).split())[:200])
        msg = " · ".join(bits)
        if lvl and lv != lvl:
            continue
        if search and search.lower() not in msg.lower():
            continue
        out.append({"ts": db_source._iso(r["finished_at"] or r["started_at"]), "level": lv, "pipeline": "GDELT", "message": msg, "run_id": r["run_id"]})
        if len(out) >= limit:
            break
    return out
