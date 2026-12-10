"""Run history and logs read from the shared news database instead of log files.

Set NEWS_DB_URL (postgresql://user:password@host:port/db) and
DB_SOURCES=ts,satp (comma list; a source not listed keeps reading its old way).

  ts   -> raw.website_scraper_logs   (Trusted Source: one run = one run_id)
  satp -> raw.pipeline_runs / raw.pipeline_logs (pipeline_source = 'SATP')
"""
from __future__ import annotations

import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .narrative import _RESULT as _RUN_RESULT, _RESULT_RANK, final_outcomes  # run status -> plain result, and which result is worst

TS_TABLE = os.getenv("TS_DB_TABLE", "raw.website_scraper_logs")
RUN_DAYS = int(os.getenv("DB_RUN_DAYS", "14"))
SATP_DAYS = int(os.getenv("SATP_DB_DAYS", "90"))
RUNNING_IF_LOG_WITHIN_MIN = int(os.getenv("TS_DB_RUNNING_MINUTES", "30"))
SATP_KEYS = ("terrorism_updates", "incidents", "second_sight", "assessments", "documents")
SATP_LABELS = {"terrorism_updates": "Terrorism Updates", "incidents": "Incidents", "second_sight": "Second Sight", "assessments": "Assessments", "documents": "Documents"}
_PREFIX = re.compile(r"^\[[0-9a-f]+\]\s+\S+\s+\|\s+")
_SITE = re.compile(r"SITE(?: START)?\s+(\S+)")
_CONN = None
_LOCK = threading.Lock()


class DbSourceError(RuntimeError):
    pass


def enabled(source: str) -> bool:
    if not os.getenv("NEWS_DB_URL", "").strip():
        return False
    return source in {s.strip().lower() for s in os.getenv("DB_SOURCES", "").split(",")}


def _query(sql: str, params: tuple = ()) -> list[dict]:
    """One shared read-only connection, reopened automatically if it drops."""
    global _CONN
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError as exc:
        raise DbSourceError("psycopg2 is not installed (pip install psycopg2-binary).") from exc
    with _LOCK:
        last_exc: Exception | None = None
        for _ in range(2):
            try:
                if _CONN is None or _CONN.closed:
                    _CONN = psycopg2.connect(os.environ["NEWS_DB_URL"], connect_timeout=8)
                    _CONN.set_session(readonly=True, autocommit=True)
                with _CONN.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SET statement_timeout = 20000")
                    cur.execute(sql, params)
                    return [dict(r) for r in cur.fetchall()]
            except Exception as exc:
                last_exc = exc
                try:
                    if _CONN is not None:
                        _CONN.close()
                finally:
                    _CONN = None
        raise DbSourceError(f"News database error: {last_exc}") from last_exc


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    return str(value) if value else None


# ----------------------------- Trusted Source ------------------------------

_RE_START = re.compile(r"Trigger\s*:\s*(\S+)")
_RE_FIN_STATUS = re.compile(r"Status\s*:\s*(\w+)")
_RE_FIN_DURATION = re.compile(r"Duration \(seconds\)\s*:\s*([\d.]+)")
_RE_FIN_SITES = re.compile(r"Sites\s+total/ok/empty/failed\s*:\s*(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s*/\s*(\d+)")
_RE_FIN_URLS = re.compile(r"URLs discovered/crawled/matched/failed\s*:\s*(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s*/\s*(\d+)")
_RE_FIN_WARN = re.compile(r"Warnings\s*:\s*(\d+)")
_RE_FIN_ERR = re.compile(r"Errors\s*:\s*(\d+)")
_RE_FIN_REASON = re.compile(r"Reason\s*:\s*(.+)")
# One site result line:  SITE  <domain> | status=FAILED adapter=- discovered=0 crawled=93 matched=92 failed=1 | 614s | <note>
_RE_SITE_RESULT = re.compile(r"SITE\s+(?P<site>\S+)\s*\|\s*status=(?P<status>\w+)(?P<kv>[^|]*)\|\s*(?P<dur>[\d.]+)s(?:\s*\|\s*(?P<note>.*))?$", re.S)
_RE_KV = re.compile(r"(\w+)=(\S*)")
# The scraper also writes PARTIAL_SUCCESS (time limit hit after some articles) and BLOCKED (site refused us). The monitor used to
# match only the first three, so those 120-odd results were invisible. The UI knows three outcomes: PARTIAL_SUCCESS shows as SUCCESS
# (it got articles; the reason text says it was partial) and BLOCKED as FAILED.
_SITE_RESULT_SQL = r"SITE  \S+ \| status=(SUCCESS|EMPTY|FAILED|PARTIAL_SUCCESS|BLOCKED)"
_STATUS_NORM = {"PARTIAL_SUCCESS": "SUCCESS", "BLOCKED": "FAILED"}


def _norm_status(st: str | None) -> str | None:
    return _STATUS_NORM.get(str(st or "").upper(), str(st).upper() if st else st)


def _final_site_results_sql(where: str) -> str:
    """SQL: the NEWEST result line of each (run, site), status normalised. Placeholders: the result regex first, then those in `where`.

    A site can log several result lines in one run (first pass, recovery retry, catch-up pass; each writes a new line and the earlier
    FAILED line stays). Counting lines made a site that failed and then passed count as a failure; the run's last word is the result.
    """
    return f"""SELECT DISTINCT ON (run_id, site) run_id, site, note, logged_at,
                   CASE st WHEN 'PARTIAL_SUCCESS' THEN 'SUCCESS' WHEN 'BLOCKED' THEN 'FAILED' ELSE st END AS st
               FROM (SELECT run_id, log_id, logged_at, substring(message from 'SITE\\s+(\\S+)\\s*\\|') AS site, substring(message from 'status=(\\w+)') AS st,
                            substring(message from '\\|\\s*[0-9.]+s\\s*\\|\\s*(.*)$') AS note
                     FROM {TS_TABLE} WHERE message ~ %s AND {where}) r
               WHERE site IS NOT NULL ORDER BY run_id, site, logged_at DESC, log_id DESC"""
TS_EXPECTED_SITES = int(os.getenv("TS_EXPECTED_SITES", "0") or 0)  # 0 = work it out from the most recent runs
TS_EXPECTED_RUNS = int(os.getenv("TS_EXPECTED_RUNS", "5"))


def _int(m, i=1) -> int | None:
    return int(m.group(i)) if m else None


def _parse_finish(msg: str | None) -> dict | None:
    """Read the 'PIPELINE FINISHED' summary block the scraper writes at the end of a run."""
    if not msg or "PIPELINE FINISHED" not in msg:
        return None
    tail = msg[msg.index("PIPELINE FINISHED"):]
    st, du = _RE_FIN_STATUS.search(tail), _RE_FIN_DURATION.search(tail)
    sites, urls = _RE_FIN_SITES.search(tail), _RE_FIN_URLS.search(tail)
    reason = _RE_FIN_REASON.search(tail)
    out = {"status": st.group(1).upper() if st else None, "duration": float(du.group(1)) if du else None,
           "warnings": _int(_RE_FIN_WARN.search(tail)), "errors": _int(_RE_FIN_ERR.search(tail)),
           "reason": reason.group(1).strip() if reason else None}
    if sites:
        total, ok, empty, failed = (int(sites.group(i)) for i in range(1, 5))
        out["sites"] = {"total": total, "ok": ok, "empty": empty, "failed": failed}  # 'ok' already includes the empty ones
    if urls:
        out["urls"] = dict(zip(("discovered", "crawled", "matched", "failed"), (int(urls.group(i)) for i in range(1, 5))))
    return out


def ts_expected_sites() -> tuple[int, list[str]]:
    """The websites a complete crawl covers: every site that reported a result in the last few runs."""
    rows = _query(
        f"""SELECT DISTINCT substring(message from 'SITE\\s+(\\S+)\\s*\\|') AS site FROM {TS_TABLE}
            WHERE message ~ %s AND run_id IN (SELECT run_id FROM {TS_TABLE} WHERE pipeline_name <> 'trusted_sources_scheduler' GROUP BY run_id ORDER BY min(logged_at) DESC LIMIT %s)""",
        (_SITE_RESULT_SQL, TS_EXPECTED_RUNS))
    sites = sorted(r["site"] for r in rows if r["site"])
    return (TS_EXPECTED_SITES or len(sites)), sites


def _ts_run_status(fin: dict | None, running: bool, results: int, failed: int, errors: int, covered_all: bool = False) -> str:
    if fin:
        st = fin.get("status") or ""
        if st in ("ABORTED", "CANCELLED", "CANCELED", "STOPPED", "INTERRUPTED") and not (covered_all and results):
            return "INTERRUPTED"
        if st in ("FAILED", "ERROR", "CRASHED"):
            return "FAILED"
        if not results:
            return "UNKNOWN"
        return "FAILED" if failed == results else ("PARTIAL" if failed else "SUCCESS")
    if running:
        return "RUNNING"
    return "FAILED" if (not results and errors) else "STALLED"


def ts_fetch_runs(limit: int = 20, pipeline_name: str | None = None,
                  start: datetime | None = None, end: datetime | None = None) -> list[dict]:
    """One row per run_id. Status comes from the run's own FINISHED summary when it has one.

    With `start`/`end` (timezone-aware) it returns the runs that *began* in [start, end) instead of using the
    rolling RUN_DAYS window. A run that crosses `end` is still aggregated over all of its log lines.
    """
    if start is not None and end is not None:
        window_sql = (f"run_id IN (SELECT run_id FROM {TS_TABLE} WHERE logged_at >= %s AND logged_at < %s)")
        window_params: tuple = (start, end)
        having_sql = "HAVING min(logged_at) >= %s AND min(logged_at) < %s"
        having_params: tuple = (start, end)
        cap = 1000
    else:
        window_sql, window_params = "logged_at > now() - (%s || ' days')::interval", (str(RUN_DAYS),)
        having_sql, having_params, cap = "", (), 200
    rows = _query(
        f"""SELECT run_id::text AS run_id, max(pipeline_name) AS pipeline_name,
                   min(logged_at) AS started_at, max(logged_at) AS last_log,
                   count(*) FILTER (WHERE message ~ %s) AS results,
                   count(*) FILTER (WHERE message ~ 'SITE  \\S+ \\| status=SUCCESS') AS s_success,
                   count(*) FILTER (WHERE message ~ 'SITE  \\S+ \\| status=EMPTY') AS s_empty,
                   count(*) FILTER (WHERE message ~ 'SITE  \\S+ \\| status=FAILED') AS s_failed,
                   count(*) FILTER (WHERE message ~ 'SITE START') AS s_started,
                   count(*) FILTER (WHERE level = 'ERROR') AS errors,
                   count(*) FILTER (WHERE level IN ('WARNING', 'WARN')) AS warns,
                   (array_agg(message) FILTER (WHERE message ~ 'PIPELINE FINISHED'))[1] AS finish_msg,
                   (array_agg(message) FILTER (WHERE message ~ 'PIPELINE STARTED'))[1] AS start_msg
            FROM {TS_TABLE}
            WHERE {window_sql}
              AND (%s::text IS NULL OR pipeline_name = %s::text)
              AND pipeline_name <> 'trusted_sources_scheduler'
            GROUP BY run_id {having_sql} ORDER BY min(logged_at) DESC LIMIT %s""",
        (_SITE_RESULT_SQL, *window_params, pipeline_name, pipeline_name, *having_params, max(1, min(int(limit), cap))))
    try:
        expected, _ = ts_expected_sites()
    except DbSourceError:
        expected = TS_EXPECTED_SITES
    now = datetime.now(timezone.utc)
    # Runs with no FINISHED summary (running / stalled): count each site once, by its newest result, not every result line.
    no_summary = [r["run_id"] for r in rows if not (_parse_finish(r["finish_msg"]) or {}).get("sites")]
    finals: dict[str, dict[str, int]] = {}
    if no_summary:
        for f in _query(f"SELECT run_id::text AS run_id, st, count(*) AS n FROM ({_final_site_results_sql('run_id::text = ANY(%s)')}) f GROUP BY run_id, st",
                        (_SITE_RESULT_SQL, no_summary)):
            finals.setdefault(f["run_id"], {})[f["st"]] = int(f["n"])
    runs = []
    for r in rows:
        last, begun = r["last_log"], r["started_at"]
        fin = _parse_finish(r["finish_msg"])
        running = fin is None and (now - last).total_seconds() < RUNNING_IF_LOG_WITHIN_MIN * 60
        results, started = int(r["results"]), int(r["s_started"])
        if fin and fin.get("sites"):  # trust the run's own totals; 'ok' includes the empty sites
            s = fin["sites"]
            success, empty, failed, done = max(s["ok"] - s["empty"], 0), s["empty"], s["failed"], s["total"]
        elif r["run_id"] in finals:
            fc = finals[r["run_id"]]
            success, empty, failed = fc.get("SUCCESS", 0), fc.get("EMPTY", 0), fc.get("FAILED", 0)
            done = results = success + empty + failed
        else:
            success, empty, failed, done = int(r["s_success"]), int(r["s_empty"]), int(r["s_failed"]), results
        status = _ts_run_status(fin, running, done, failed, int(r["errors"]), covered_all=bool(expected and done >= expected))
        in_progress = max(started - results, 0) if running else 0
        remaining = max(expected - max(done + in_progress, started if running else 0), 0) if expected else None
        trig = _RE_START.search(r["start_msg"] or "")
        reason = (fin or {}).get("reason")
        ok_part = f"{success} succeeded, {empty} empty, {failed} failed"
        if status == "RUNNING":
            msg = f"{done} of {expected or '?'} sites done ({ok_part}); {in_progress} in progress, {remaining if remaining is not None else '?'} not started."
        elif status == "INTERRUPTED":
            msg = f"Stopped before finishing{f' ({reason.rstrip(chr(46))})' if reason else ''}: {done} of {expected or '?'} sites processed ({ok_part}); {remaining if remaining is not None else '?'} not reached."
        elif status == "FAILED":
            msg = (reason or ("All sites failed." if done and failed == done else "Run failed before finishing any site.")).rstrip()
        elif status == "STALLED":
            msg = f"No log lines for over {RUNNING_IF_LOG_WITHIN_MIN} min and no finish record: {done} sites processed ({ok_part})."
        elif status == "PARTIAL":
            msg = f"All {done} sites were processed: {done - failed} succeeded or had no new content, {failed} failed."
        elif status == "SUCCESS":
            msg = f"All {done} sites completed ({ok_part})."
        else:
            msg = "No site results recorded."
        if reason and status in ("PARTIAL", "SUCCESS") and (fin or {}).get("status") in ("ABORTED", "CANCELLED", "STOPPED"):
            msg += f" The run record then ended as stopped ({reason.rstrip(chr(46))})."
        duration = (fin or {}).get("duration") or (last - begun).total_seconds()
        urls = (fin or {}).get("urls") or {}
        runs.append({
            "id": r["run_id"], "run_id": r["run_id"], "pipeline_name": r["pipeline_name"], "status": status,
            "started_at": _iso(begun), "finished_at": None if running else _iso(last),
            "duration_seconds": duration, "status_message": msg, "last_log_at": _iso(last),
            "trigger": trig.group(1) if trig else None, "stop_reason": reason, "run_record_status": (fin or {}).get("status"),
            # site counts (a site = one website crawled in the run)
            "sites": done, "sites_total": done, "sites_success": success, "sites_empty": empty, "sites_failed": failed,
            "sites_in_progress": in_progress, "sites_remaining": remaining, "expected_sites": expected or None,
            "urls_discovered": urls.get("discovered"), "urls_crawled": urls.get("crawled"),
            "urls_matched": urls.get("matched"), "urls_failed": urls.get("failed"),
            "warnings": (fin or {}).get("warnings") if fin else int(r["warns"]), "errors": (fin or {}).get("errors") if fin else int(r["errors"]),
        })
    return runs


def _site_reason(status: str, note: str | None) -> str | None:
    """A short tag for why a site failed or was empty, taken from the scraper's own note."""
    n = (note or "").strip()
    low = n.lower()
    if status == "SUCCESS":
        return None
    if "per-site budget" in low or "exceeded" in low and "budget" in low:
        return "Timed out (600 s budget)"
    if "page(s) failed" in low:
        return "Page failed during crawl"
    if "no new" in low:
        return "No new content"
    if "timeout" in low or "timed out" in low:
        return "Timeout"
    if re.search(r"\b(40[0-9]|50[0-9]|http)\b", low):
        return "HTTP error"
    return (n[:80] or None)


def ts_fetch_run_sites(run_id: str) -> dict:
    """Per-site outcome of one run, plus the sites that never started (remaining)."""
    rows = _query(
        f"""SELECT message, logged_at FROM {TS_TABLE}
            WHERE run_id::text = %s AND (message ~ 'SITE START' OR message ~ %s) ORDER BY log_id""",
        (str(run_id), _SITE_RESULT_SQL))
    expected, expected_sites = ts_expected_sites()
    started: dict[str, str | None] = {}
    done: dict[str, dict] = {}
    for row in rows:
        text = _PREFIX.sub("", str(row["message"] or ""), count=1).strip()
        sm = re.match(r"SITE START\s+(\S+)", text)
        if sm:
            started.setdefault(sm.group(1), _iso(row["logged_at"]))
            continue
        m = _RE_SITE_RESULT.match(text)
        if not m:
            continue
        kv = dict(_RE_KV.findall(m.group("kv") or ""))
        raw_status = m.group("status").upper()
        status = _norm_status(raw_status)
        note = " ".join((m.group("note") or "").split()) or None
        if raw_status in _STATUS_NORM:
            note = f"[{raw_status}] {note or ''}".strip()
        done[m.group("site")] = {
            "site": m.group("site"), "status": status, "started_at": started.get(m.group("site")), "finished_at": _iso(row["logged_at"]),
            "seconds": float(m.group("dur")), "adapter": kv.get("adapter") if kv.get("adapter") not in (None, "-") else None,
            "discovered": int(kv.get("discovered") or 0), "crawled": int(kv.get("crawled") or 0),
            "matched": int(kv.get("matched") or 0), "failed": int(kv.get("failed") or 0),
            "note": note, "reason": _site_reason(status, note)}
    in_progress = [{"site": d, "status": "IN_PROGRESS", "started_at": t} for d, t in started.items() if d not in done]
    seen = set(started) | set(done)
    remaining = [{"site": d, "status": "REMAINING"} for d in expected_sites if d not in seen]
    sites = sorted(done.values(), key=lambda x: x["finished_at"] or "")
    counts = {"success": sum(1 for x in sites if x["status"] == "SUCCESS"), "empty": sum(1 for x in sites if x["status"] == "EMPTY"),
              "failed": sum(1 for x in sites if x["status"] == "FAILED"), "in_progress": len(in_progress), "remaining": len(remaining)}
    return {"run_id": str(run_id), "expected_sites": expected, "counts": counts, "sites": sites, "in_progress": in_progress, "remaining": remaining}


def ts_chronic_sites(last_runs: int = 5, min_failed: int = 3, limit: int = 25) -> list[dict]:
    """Websites that failed in at least `min_failed` of the last `last_runs` runs."""
    rows = _query(
        f"""WITH recent AS (SELECT run_id FROM {TS_TABLE} WHERE pipeline_name <> 'trusted_sources_scheduler' GROUP BY run_id ORDER BY min(logged_at) DESC LIMIT %s),
                 res AS ({_final_site_results_sql("run_id IN (SELECT run_id FROM recent)")})
            SELECT site, count(*) FILTER (WHERE st = 'FAILED') AS failed_runs, count(*) AS runs, max(note) FILTER (WHERE st = 'FAILED') AS note
            FROM res GROUP BY site HAVING count(*) FILTER (WHERE st = 'FAILED') >= %s
            ORDER BY failed_runs DESC, site LIMIT %s""",
        (last_runs, _SITE_RESULT_SQL, min_failed, limit))
    # (one row per run and site now: "failed_runs" is the number of runs in which the site's FINAL result was a failure)
    return [{"site": r["site"], "failed_runs": int(r["failed_runs"]), "runs": int(r["runs"]),
             "reason": _site_reason("FAILED", r["note"])} for r in rows]


def ts_site_history(domain: str, days: int = 30, limit: int = 40) -> list[dict]:
    """Every scrape result of one website in the run log, newest first: what the run found, what failed, and why."""
    like = "%SITE  " + domain.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + " | status=%"
    rows = _query(
        f"""SELECT run_id::text AS run_id, message, logged_at FROM {TS_TABLE}
            WHERE logged_at > now() - (%s || ' days')::interval AND message LIKE %s ORDER BY logged_at DESC LIMIT %s""",
        (str(days), like, max(1, min(int(limit), 200))))
    out = []
    for row in rows:
        text = _PREFIX.sub("", str(row["message"] or ""), count=1).strip()
        m = _RE_SITE_RESULT.match(text)
        if not m or m.group("site") != domain:
            continue
        kv = dict(_RE_KV.findall(m.group("kv") or ""))
        raw_status = m.group("status").upper()
        status = _norm_status(raw_status)
        note = " ".join((m.group("note") or "").split()) or None
        if raw_status in _STATUS_NORM:
            note = f"[{raw_status}] {note or ''}".strip()
        out.append({"run_id": row["run_id"], "at": _iso(row["logged_at"]), "status": status, "seconds": float(m.group("dur")),
                    "adapter": kv.get("adapter") if kv.get("adapter") not in (None, "-") else None,
                    "discovered": int(kv.get("discovered") or 0), "crawled": int(kv.get("crawled") or 0), "matched": int(kv.get("matched") or 0),
                    "failed": int(kv.get("failed") or 0), "reason": _site_reason(status, note), "note": note})
    return out


def ts_latest_site_results(days: int = 3) -> dict[str, dict]:
    """The newest result line of each website in the last few days: {domain: {status, reason, at, run_id}}."""
    rows = _query(
        f"""SELECT DISTINCT ON (site) site, st, note, logged_at, run_id::text AS run_id FROM (
                SELECT substring(message from 'SITE\\s+(\\S+)\\s*\\|') AS site, substring(message from 'status=(\\w+)') AS st,
                       substring(message from '\\|\\s*[0-9.]+s\\s*\\|\\s*(.*)$') AS note, logged_at, run_id
                FROM {TS_TABLE} WHERE logged_at > now() - (%s || ' days')::interval AND message ~ %s) r
            WHERE site IS NOT NULL ORDER BY site, logged_at DESC""", (str(days), _SITE_RESULT_SQL))
    return {r["site"]: {"status": _norm_status(r["st"]), "reason": _site_reason(_norm_status(r["st"]), r["note"]), "at": _iso(r["logged_at"]), "run_id": r["run_id"]} for r in rows}


def _ts_entry(row: dict) -> dict:
    raw = str(row["message"] or "")
    text = _PREFIX.sub("", raw, count=1)
    m = _SITE.search(text)
    level = str(row["level"] or "INFO").upper()
    return {"ts": _iso(row["logged_at"]), "level": "WARNING" if level == "WARN" else level, "pipeline": row["pipeline_name"],
            "site": m.group(1) if m else None, "message": " ".join(text.split())[:400] or "Log entry", "raw": raw, "run_id": str(row["run_id"])}


def ts_fetch_run_log(run_id: str, level: str | None = None, search: str | None = None, limit: int = 200) -> list[dict]:
    lvl = level.upper() if level else None
    rows = _query(
        f"""SELECT run_id::text AS run_id, pipeline_name, level, message, logged_at FROM {TS_TABLE}
            WHERE run_id::text = %s AND (%s::text IS NULL OR level = %s::text)
              AND (%s::text IS NULL OR message ILIKE '%%' || %s::text || '%%')
            ORDER BY log_id LIMIT %s""",
        (str(run_id), lvl, lvl, search, search, max(1, min(int(limit), 500))))
    return [_ts_entry(r) for r in rows]


def ts_day_log(start: datetime, end: datetime, level: str | None = None, search: str | None = None, limit: int = 200) -> list[dict]:
    """Log lines written in [start, end), newest first, across every run of that time."""
    lvl = level.upper() if level else None
    levels = ["WARNING", "WARN"] if lvl in ("WARNING", "WARN") else ([lvl] if lvl else None)
    rows = _query(
        f"""SELECT run_id::text AS run_id, pipeline_name, level, message, logged_at FROM {TS_TABLE}
            WHERE logged_at >= %s AND logged_at < %s AND (%s::text[] IS NULL OR level = ANY(%s::text[]))
              AND (%s::text IS NULL OR message ILIKE '%%' || %s::text || '%%')
            ORDER BY logged_at DESC, log_id DESC LIMIT %s""",
        (start, end, levels, levels, search, search, max(1, min(int(limit), 500))))
    return [_ts_entry(r) for r in rows]


def ts_get_logs(level: str | None = None, search: str | None = None, limit: int = 50) -> dict:
    lvl = level.upper() if level else None
    lvl = "WARNING" if lvl == "WARN" else lvl
    rows = _query(
        f"""SELECT run_id::text AS run_id, pipeline_name, level, message, logged_at FROM {TS_TABLE}
            WHERE (%s::text IS NULL OR level = %s::text)
              AND (%s::text IS NULL OR message ILIKE '%%' || %s::text || '%%')
            ORDER BY log_id DESC LIMIT %s""",
        (lvl, lvl, search, search, max(1, min(int(limit), 500))))
    return {"total": len(rows), "entries": [_ts_entry(r) for r in rows], "warnings": [], "origin": "database"}


# --------------------------------- SATP ------------------------------------

_STATUS = {"SUCCESS": "SUCCESS", "SUCCEEDED": "SUCCESS", "COMPLETED": "SUCCESS", "DONE": "SUCCESS",
           "PARTIAL": "PARTIAL", "PARTIAL_SUCCESS": "PARTIAL", "WARNING": "PARTIAL",
           "FAILED": "FAILED", "FAILURE": "FAILED", "ERROR": "FAILED",
           "RUNNING": "RUNNING", "STARTED": "RUNNING", "IN_PROGRESS": "RUNNING"}


def load_satp():
    """Same result as parsers.satp_parser.load_all_satp_data: (runs by pipeline key, scheduler failures)."""
    runs = {k: [] for k in SATP_KEYS}
    rows = _query(
        """SELECT run_id, pipeline_name, status, started_at, finished_at, rows_collected, error_message
           FROM raw.pipeline_runs WHERE pipeline_source = 'SATP' AND started_at > now() - (%s || ' days')::interval
           ORDER BY started_at, run_id""", (str(SATP_DAYS),))
    logs = _query(
        """SELECT run_id, pipeline_name, level, message, logged_at FROM raw.pipeline_logs
           WHERE pipeline_source = 'SATP' AND level IN ('WARNING','ERROR') AND logged_at > now() - (%s || ' days')::interval
           ORDER BY logged_at, log_id""", (str(SATP_DAYS),))
    by_run: dict[str, list[dict]] = {}
    failures = []
    for lg in logs:
        item = {"ts": _iso(lg["logged_at"]), "raw": str(lg["message"] or "")}
        if lg["run_id"] is not None:
            by_run.setdefault(str(lg["run_id"]), []).append({**item, "level": lg["level"]})
        if lg["pipeline_name"] == "scheduler" and lg["level"] == "ERROR":
            failures.append(item)
    for r in rows:
        key = r["pipeline_name"]
        if key not in runs:
            continue
        status = _STATUS.get(str(r["status"] or "").upper(), "PARTIAL")
        started = _iso(r["started_at"])
        mine = by_run.get(str(r["run_id"]), [])
        warnings = [{"ts": x["ts"], "raw": x["raw"]} for x in mine if x["level"] == "WARNING"]
        errors = [{"ts": x["ts"], "raw": x["raw"]} for x in mine if x["level"] == "ERROR"]
        msg = str(r["error_message"] or "").strip()
        if msg and status == "FAILED" and not errors:
            errors.append({"ts": _iso(r["finished_at"]) or started, "raw": msg})
        if msg and status == "PARTIAL" and not warnings:
            warnings.append({"ts": _iso(r["finished_at"]) or started, "raw": msg})
        run = {"pipeline": key, "label": SATP_LABELS[key], "started_at": started, "finished_at": _iso(r["finished_at"]) or started,
               "status": status, "rows_new": int(r["rows_collected"] or 0), "warnings": warnings, "errors": errors, "run_id": r["run_id"]}
        if status == "RUNNING":
            run["in_progress"] = True
        runs[key].append(run)
    return runs, failures


# --------------------------------- GDELT -----------------------------------
# raw.gdelt_pipeline_runs (one row per run) + raw.gdelt_pipeline_steps (one row per stage attempt).
#   hourly_scheduler -> parent run that walks the hourly windows
#   gdelt_daily      -> child: download/load -> scrape URLs -> publication -> OpenSearch -> retry scrape -> retry OpenSearch
#   trusted_articles -> child: trusted scrape -> OpenSearch
# load_gdelt() returns the same shape as parsers.gdelt_parser.load_all_gdelt_data so every existing endpoint keeps working.

GDELT_DAYS = int(os.getenv("GDELT_DB_DAYS", "14"))
GDELT_INCLUDE_HISTORY = os.getenv("GDELT_DB_INCLUDE_HISTORY", "0") == "1"  # 'historical_log_import' rows are back-filled from old log files
GDELT_UNFINISHED_HOURS = float(os.getenv("GDELT_DB_UNFINISHED_HOURS", "3"))
_G_STAMP = re.compile(r"^\[[^\]]+\]\s*")
_G_INGEST = re.compile(r"^\s*(\w+):\s+inserted=([\d,]+),\s*already_processed=([\d,]+),\s*not_published=([\d,]+)")
_G_FAILBREAK = re.compile(r"Failure breakdown:\s*(\{.*\})")
_G_SCRAPE_FIN = re.compile(r"finished in (\d+)s")
_G_CURL = re.compile(r"returned error:\s*(\d{3})")


def _n(v) -> int:
    return int(str(v).replace(",", "")) if v not in (None, "") else 0


def _g_lines(step: dict | None) -> list[str]:
    m = (step or {}).get("metrics") or {}
    return [str(x) for x in (m.get("summary_lines") or [])]


def _g_failbreak(step: dict | None) -> dict:
    import ast
    for line in _g_lines(step):
        mm = _G_FAILBREAK.search(line)
        if mm:
            try:
                return {k: int(v) for k, v in ast.literal_eval(mm.group(1)).items()}
            except (ValueError, SyntaxError):
                return {}
    return {}


def _g_scrape(step: dict | None) -> dict | None:
    if not step:
        return None
    m = step.get("metrics") or {}
    counts = {k: int(v) for k, v in (m.get("result_counts") or {}).items()}
    total = sum(counts.values())
    uniq = m.get("unique_urls")
    dur = next((int(x.group(1)) for x in (_G_SCRAPE_FIN.search(l) for l in _g_lines(step)) if x), None)
    return {"unique_urls": uniq, "already_in_db": (uniq - total) if isinstance(uniq, int) and total else None, "to_scrape": total or None,
            "duration_s": dur, "outcome_counts": counts, "inserted": step.get("rows_affected"), "row_count_after": None,
            "failure_breakdown": _g_failbreak(step), "finished_ts": _iso(step.get("finished_at")), "status": step.get("status")}


def _g_blocked(steps: list[dict]) -> list[str]:
    out = []
    for s in steps:
        for line in _g_lines(s) + str(s.get("error_summary") or "").splitlines():
            t = _G_STAMP.sub("", line).strip()
            if "stage blocked" in t and t not in out:
                out.append(t)
    return out


def _g_error(steps: list[dict]) -> tuple[str | None, str | None]:
    """Raw error text and a short type tag from the first failed step."""
    for s in steps:
        if s.get("status") == "failed" or (s.get("exit_code") not in (0, None)):
            txt = str(s.get("error_summary") or "").strip()
            if not txt:
                continue
            c = _G_CURL.search(txt)
            kind = f"HTTP {c.group(1)} from OpenSearch" if c else (re.search(r"(\w+Error)\b", txt) or [None, None])[1]
            return txt, kind
    return None, None


def _g_status(db_status: str | None, finished_at, started_at, now) -> str:
    st = str(db_status or "").lower()
    if st in ("succeeded", "success", "completed"):
        return "done"
    if st in ("failed", "error"):
        return "failed"
    if finished_at is None and (now - started_at).total_seconds() < GDELT_UNFINISHED_HOURS * 3600:
        return "running"
    return "failed"


def _gdelt_daily_run(r: dict, steps: list[dict], now) -> dict:
    by = {s["step_name"]: s for s in steps}  # a later attempt of the same step replaces an earlier one
    md = r.get("metadata") or {}
    exits = {k: int(v) for k, v in md.items() if k.endswith("_exit") and isinstance(v, int)}
    state = _g_status(r["status"], r["finished_at"], r["started_at"], now)
    scraping, retry = _g_scrape(by.get("scrape_gdelt_urls")), _g_scrape(by.get("retry_scrape_gdelt"))
    ingestion = {}
    for line in _g_lines(by.get("gdelt_download_load")):
        mm = _G_INGEST.match(_G_STAMP.sub("", line))
        if mm:
            ingestion[mm.group(1)] = {"inserted": _n(mm.group(2)), "already_processed": _n(mm.group(3)), "not_published": _n(mm.group(4))}
    load_err = str((by.get("gdelt_download_load") or {}).get("error_summary") or "").strip() or None
    embed_err, embed_kind = _g_error([s for s in steps if "opensearch" in s["step_name"]])
    nonzero = [k for k, v in exits.items() if v != 0 and not k.startswith("trusted")]    # the trusted-articles pipeline is judged under Trusted Source
    counts = (retry or {}).get("outcome_counts") or (scraping or {}).get("outcome_counts") or {}
    core_ok = exits.get("ingest_exit", 0) == 0 and exits.get("scrape_exit", 0) == 0 and (state != "failed" or bool(exits))
    if load_err and "--end-time must be after" in load_err:
        status = "SKIPPED_NO_WINDOW"
    elif state == "running":
        status = "RUNNING"
    elif not core_ok:
        status = "FAILED"
    elif state == "failed" or nonzero:
        status = "PARTIAL"  # data was ingested/scraped but a later stage failed (URLs that could not be scraped do not count)
    else:
        status = "SUCCESS"
    inserted = ((scraping or {}).get("inserted") or 0) + ((retry or {}).get("inserted") or 0)
    latency = None
    if scraping and scraping.get("finished_ts"):
        latency = (datetime.fromisoformat(scraping["finished_ts"]) - r["started_at"]).total_seconds()
    ws, we = r.get("window_start"), r.get("window_end")
    run = {
        "run_id": str(r["run_id"]), "parent_run_id": str(r["parent_run_id"]) if r.get("parent_run_id") else None,
        "trigger": r.get("trigger_name"), "db_status": r["status"], "exit_code": r.get("exit_code"),
        "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
        "target_window": (f"{ws:%Y-%m-%d %H:%M}–{we:%H:%M} UTC" if ws and we else (str(r["target_date"]) if r.get("target_date") else None)),
        "exits": exits, "ingestion": ingestion, "ingestion_error": load_err if status in ("FAILED", "SKIPPED_NO_WINDOW") or (load_err and exits.get("ingest_exit")) else None,
        "scraping": scraping, "retry_scraping": retry, "blocked_reasons": _g_blocked(steps),
        "embed_error": embed_err, "embed_error_type": embed_kind, "steps_seen": [s["step_name"] for s in steps],
        "outcome_counts": counts, "status": status, "failed_stages": nonzero, "total_inserted": inserted,
        "gdelt_to_scraper_latency_s": latency,
        # The hour of GDELT data this run covers. The monitor groups days by it (workspace._group_by_day), not by started_at: a run
        # that catches up on D-1 is part of D-1, shown as "processed late", not as work done on D.
        "window_start": _iso(ws), "window_end": _iso(we),
    }
    if status == "RUNNING":
        run["in_progress"] = True
    return run


def _gdelt_trusted_run(r: dict, steps: list[dict], now) -> dict:
    by = {s["step_name"]: s for s in steps}
    md = r.get("metadata") or {}
    state = _g_status(r["status"], r["finished_at"], r["started_at"], now)
    sc = by.get("trusted_scrape")
    counts = {k: int(v) for k, v in ((sc or {}).get("metrics") or {}).get("result_counts", {}).items()}
    os_m = ((by.get("trusted_opensearch") or {}).get("metrics") or {})
    index_stats = ({"articles": os_m.get("articles", 0), "embedded": os_m.get("embedded", 0), "indexed": os_m.get("indexed", 0),
                    "truncated": 0, "skipped": 0} if os_m.get("articles") is not None else None)
    scrape_exit, pub_exit, os_exit = md.get("scrape_exit"), md.get("publication_exit"), md.get("opensearch_exit")
    exits = [e for e in (scrape_exit, pub_exit, os_exit) if e not in (0, None)]
    root = None
    if scrape_exit not in (0, None):
        root = "Scrape trusted URLs"
    elif pub_exit not in (0, None):
        root = "Publication metadata"
    elif os_exit not in (0, None) or (state == "failed"):
        root = "OpenSearch indexing"
    total = sum(counts.values())
    if state == "running":
        status = "RUNNING"
    elif exits or state == "failed":
        status = "FAILED"
    elif total and counts.get("FAILED", 0) / total >= 0.25:
        status = "PARTIAL"
    else:
        status = "SUCCESS"
    raw_err, kind = _g_error(steps)
    run = {
        "run_id": str(r["run_id"]), "parent_run_id": str(r["parent_run_id"]) if r.get("parent_run_id") else None,
        "trigger": r.get("trigger_name"), "db_status": r["status"], "exit_code": r.get("exit_code"),
        "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
        "scrape_exit": scrape_exit, "publication_exit": pub_exit, "opensearch_exit": os_exit,
        "active_urls_pending": counts.get("PENDING"), "scrape_duration_s": next((int(x.group(1)) for x in (_G_SCRAPE_FIN.search(l) for l in _g_lines(sc)) if x), None),
        "outcome_counts": counts, "failure_breakdown": _g_failbreak(sc), "inserted": (sc or {}).get("rows_affected"),
        "reconcile_scanned": None, "reconcile_missing": None, "index_stats": index_stats, "throughput": None,
        "blocked_reasons": _g_blocked(steps), "raw_error": raw_err if status == "FAILED" else None, "raw_error_type": kind,
        "steps_seen": [s["step_name"] for s in steps], "status": status, "root_cause_stage": root if status == "FAILED" else None,
    }
    if status == "RUNNING":
        run["in_progress"] = True
    return run


def _gdelt_fetch(pipeline_names: tuple[str, ...], days: int, limit: int | None = None) -> tuple[list[dict], dict[str, list[dict]]]:
    hist = "" if GDELT_INCLUDE_HISTORY else "AND trigger_name <> 'historical_log_import'"
    lim = "LIMIT %s" if limit else ""
    params: tuple = (list(pipeline_names), str(days)) + ((int(limit),) if limit else ())
    runs = _query(
        f"""SELECT run_id::text AS run_id, pipeline_name, trigger_name, run_date, target_date, window_start, window_end, started_at, finished_at,
                   status, exit_code, parent_run_id::text AS parent_run_id, log_file, metadata
            FROM raw.gdelt_pipeline_runs
            WHERE pipeline_name = ANY(%s) AND started_at > now() - (%s || ' days')::interval {hist}
            ORDER BY started_at DESC {lim}""", params)
    steps: dict[str, list[dict]] = {}
    if runs:
        for s in _query(
                """SELECT run_id::text AS run_id, step_name, attempt, started_at, finished_at, status, exit_code, retry_pass, rows_affected,
                          metrics, error_summary, details
                   FROM raw.gdelt_pipeline_steps WHERE run_id::text = ANY(%s) ORDER BY started_at, attempt""",
                ([r["run_id"] for r in runs],)):
            steps.setdefault(s["run_id"], []).append(s)
    return runs, steps


def supersede_gdelt_attempts(daily: list[dict]) -> list[dict]:
    """One row per hour window: a FAILED attempt is dropped when a later attempt of the same window got its data in.

    The pipeline does not checkpoint a failed window; the next invocation retries it as a NEW run row. Both rows stay in
    raw.gdelt_pipeline_runs (history, still reachable through the run-steps view), but counting the first one made the day show FAILED
    for a window that was in fact recovered 30 s later. The surviving run carries ``attempts`` and ``earlier_attempts``. A window that
    never succeeded keeps every attempt, since repeated failure is the real story. ``daily`` is in started_at order.
    """
    by_window: dict[tuple, list[dict]] = {}
    for run in daily:
        if run.get("window_start") and run.get("window_end"):
            by_window.setdefault((run["window_start"], run["window_end"]), []).append(run)
    dropped: set[str] = set()
    for runs in by_window.values():
        if len(runs) < 2:
            continue
        winner = next((x for x in reversed(runs) if x["status"] in ("SUCCESS", "PARTIAL")), None)
        if winner is None:
            continue
        earlier = [x for x in runs if x is not winner and x["status"] == "FAILED" and x["started_at"] < winner["started_at"]]
        if earlier:
            winner["attempts"] = len(earlier) + 1
            winner["earlier_attempts"] = [{"run_id": x["run_id"], "status": x["status"], "started_at": x["started_at"], "finished_at": x["finished_at"]} for x in earlier]
            dropped.update(x["run_id"] for x in earlier)
    return [x for x in daily if x["run_id"] not in dropped]


def load_gdelt() -> dict:
    """Same result as parsers.gdelt_parser.load_all_gdelt_data, read from the database."""
    runs, steps = _gdelt_fetch(("gdelt_daily", "trusted_articles"), GDELT_DAYS)
    now = datetime.now(timezone.utc)
    trusted, daily = [], []
    for r in sorted(runs, key=lambda x: x["started_at"]):
        mine = steps.get(r["run_id"], [])
        if r["pipeline_name"] == "gdelt_daily":
            daily.append(_gdelt_daily_run(r, mine, now))
        else:
            trusted.append(_gdelt_trusted_run(r, mine, now))
    daily = supersede_gdelt_attempts(daily)
    return {"trusted_scraping": trusted, "daily_ingestion": daily, "checkpoints": [], "log_dir": "", "result_files": [], "origin": "database"}


def gdelt_run_steps(run_id: str) -> dict:
    """Stage-by-stage timeline of one run (and of its child runs when it is the hourly scheduler)."""
    rows = _query(
        """SELECT run_id::text AS run_id, pipeline_name, trigger_name, target_date, window_start, window_end, started_at, finished_at,
                  status, exit_code, parent_run_id::text AS parent_run_id, metadata
           FROM raw.gdelt_pipeline_runs WHERE run_id::text = %s OR parent_run_id::text = %s ORDER BY (run_id::text = %s) DESC, started_at""",
        (str(run_id), str(run_id), str(run_id)))
    if not rows:
        return {"run": None, "steps": [], "children": []}
    ids = [r["run_id"] for r in rows]
    steps = _query(
        """SELECT run_id::text AS run_id, step_name, attempt, started_at, finished_at, status, exit_code, retry_pass, rows_affected, metrics, error_summary
           FROM raw.gdelt_pipeline_steps WHERE run_id::text = ANY(%s) ORDER BY started_at, attempt""", (ids,))

    def shape(s):
        m = s.get("metrics") or {}
        rc = m.get("result_counts") or {}
        return {"step": s["step_name"], "attempt": s["attempt"], "retry_pass": bool(s["retry_pass"]), "status": str(s["status"] or "").upper(),
                "exit_code": s["exit_code"], "started_at": _iso(s["started_at"]), "finished_at": _iso(s["finished_at"]),
                "seconds": (s["finished_at"] - s["started_at"]).total_seconds() if s["finished_at"] and s["started_at"] else None,
                "rows_affected": s["rows_affected"], "result_counts": rc or None, "failure_breakdown": _g_failbreak(s) or None,
                "error": (" ".join(str(s["error_summary"]).split())[:400] if s["error_summary"] else None)}

    def run_shape(r):
        return {"run_id": r["run_id"], "pipeline_name": r["pipeline_name"], "trigger": r["trigger_name"], "status": str(r["status"] or "").upper(),
                "exit_code": r["exit_code"], "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
                "target_date": str(r["target_date"]) if r["target_date"] else None, "metadata": r["metadata"]}

    head, kids = rows[0], rows[1:]
    if head["run_id"] != str(run_id):
        head, kids = rows[0], []
    return {"run": run_shape(head), "steps": [shape(s) for s in steps if s["run_id"] == head["run_id"]],
            "children": [{**run_shape(k), "steps": [shape(s) for s in steps if s["run_id"] == k["run_id"]]} for k in kids]}


def gdelt_scheduler_state() -> dict:
    """Is the hourly scheduler stuck? Counts consecutive failures and how many hourly windows are waiting behind the failed one."""
    rows = _query(
        """SELECT run_id::text AS run_id, status, started_at, finished_at, metadata FROM raw.gdelt_pipeline_runs
           WHERE pipeline_name = 'hourly_scheduler' AND trigger_name <> 'historical_log_import' AND status IN ('succeeded', 'failed') ORDER BY started_at DESC LIMIT 200""")
    if not rows:
        return {"available": False}
    consecutive = 0
    for r in rows:
        if str(r["status"]).lower() in ("failed", "error"):
            consecutive += 1
        else:
            break
    last_ok = next((r for r in rows if str(r["status"]).lower() in ("succeeded", "success")), None)
    latest = rows[0]
    md = latest.get("metadata") or {}
    failed_window = md.get("failed_window")
    behind = None
    if failed_window:
        try:
            fw = datetime.fromisoformat(str(failed_window))
            behind = max(int((datetime.now(timezone.utc) - fw).total_seconds() // 3600), 0)
        except ValueError:
            pass
    return {"available": True, "latest_status": str(latest["status"]).upper(), "latest_started_at": _iso(latest["started_at"]),
            "consecutive_failures": consecutive, "last_success_at": _iso(last_ok["finished_at"] or last_ok["started_at"]) if last_ok else None,
            "failed_window": failed_window, "windows_behind": behind, "max_windows_per_run": md.get("max_windows_per_run")}


# ------------------------------- Analytics ---------------------------------
# Compact, chart-ready series. Everything below is read from the same tables as the run views above.

TS_HEATMAP_RUNS = int(os.getenv("TS_HEATMAP_RUNS", "15"))
GDELT_STAGES = [("gdelt_download_load", "Download & load"), ("scrape_gdelt_urls", "Scrape URLs"), ("publication_metadata_inline", "Publication"),
                ("opensearch_gdelt", "Index (OpenSearch)"), ("retry_scrape_gdelt", "Retry scrape"), ("retry_opensearch_gdelt", "Retry index"),
                ("log_archive", "Archive logs")]
_RANK = {"FAILED": 3, "PARTIAL": 2, "RUNNING": 1, "SUCCESS": 0}


def ts_site_heatmap(last_runs: int = TS_HEATMAP_RUNS, limit: int = 60) -> dict:
    """Websites x runs grid: the outcome of every website in each of the last runs (oldest run first)."""
    runs = _query(
        f"SELECT run_id::text AS run_id, min(logged_at) AS started_at FROM {TS_TABLE} WHERE pipeline_name <> 'trusted_sources_scheduler' GROUP BY run_id ORDER BY min(logged_at) DESC LIMIT %s",
        (max(1, min(int(last_runs), 40)),))
    runs = list(reversed(runs))
    ids = [r["run_id"] for r in runs]
    rows = _query(
        f"SELECT run_id::text AS run_id, site, st FROM ({_final_site_results_sql('run_id::text = ANY(%s)')}) f", (_SITE_RESULT_SQL, ids))
    col = {rid: i for i, rid in enumerate(ids)}
    grid: dict[str, list] = {}
    for r in rows:
        if not r["site"]:
            continue
        grid.setdefault(r["site"], [None] * len(ids))[col[r["run_id"]]] = r["st"]
    problem = [(s, c) for s, c in grid.items() if "FAILED" in c]
    problem.sort(key=lambda sc: (-sum(1 for x in sc[1] if x == "FAILED"), sc[0]))
    return {"runs": [{"run_id": r["run_id"], "started_at": _iso(r["started_at"])} for r in runs],
            "sites": [{"site": s, "cells": c, "failed": sum(1 for x in c if x == "FAILED")} for s, c in problem[:limit]],
            "sites_total": len(grid), "sites_with_failures": len(problem)}


def ts_failure_reasons(last_runs: int = 10) -> list[dict]:
    rows = _query(
        f"""WITH recent AS (SELECT run_id FROM {TS_TABLE} WHERE pipeline_name <> 'trusted_sources_scheduler' GROUP BY run_id ORDER BY min(logged_at) DESC LIMIT %s)
            SELECT st, note FROM ({_final_site_results_sql("run_id IN (SELECT run_id FROM recent)")}) f WHERE st IN ('FAILED', 'EMPTY')""",
        (last_runs, _SITE_RESULT_SQL))
    counts: dict[tuple, int] = {}
    for r in rows:
        key = (r["st"], _site_reason(r["st"], r["note"]) or "No reason recorded")
        counts[key] = counts.get(key, 0) + 1
    return sorted(({"outcome": k[0], "reason": k[1], "count": v} for k, v in counts.items()), key=lambda x: -x["count"])[:12]


def ts_analytics(limit: int = 30) -> dict:
    runs = list(reversed(ts_fetch_runs(limit, None)))
    keep = ("run_id", "status", "started_at", "finished_at", "duration_seconds", "sites_success", "sites_empty", "sites_failed",
            "sites_in_progress", "sites_remaining", "expected_sites", "stop_reason")
    return {"runs": [{k: r.get(k) for k in keep} for r in runs], "heatmap": ts_site_heatmap(), "reasons": ts_failure_reasons(),
            "cadence_seconds": 6 * 3600, "site_budget_seconds": 600}


def gdelt_stage_matrix(limit: int = 48) -> dict:
    runs, steps = _gdelt_fetch(("gdelt_daily",), GDELT_DAYS, limit)
    runs = list(reversed(runs))
    cols = []
    cells: dict[str, list] = {key: [] for key, _ in GDELT_STAGES}
    for r in runs:
        by = {}
        for s in steps.get(r["run_id"], []):
            by[s["step_name"]] = s  # later attempt wins
        cols.append({"run_id": r["run_id"], "started_at": _iso(r["started_at"])})
        for key, _ in GDELT_STAGES:
            s = by.get(key)
            if not s:
                cells[key].append(None)
            elif str(s["status"]).lower() in ("succeeded", "success"):
                cells[key].append("SUCCEEDED")
            elif str(s["status"]).lower() in ("failed", "error"):
                cells[key].append("FAILED")
            else:
                cells[key].append(str(s["status"]).upper())
    return {"runs": cols, "stages": [{"key": k, "label": lbl, "cells": cells[k]} for k, lbl in GDELT_STAGES]}


def gdelt_scheduler_history(limit: int = 72) -> list[dict]:
    rows = _query(
        """SELECT run_id::text AS run_id, started_at, finished_at, status, metadata FROM raw.gdelt_pipeline_runs
           WHERE pipeline_name = 'hourly_scheduler' AND trigger_name <> 'historical_log_import' AND status IN ('succeeded', 'failed')
           ORDER BY started_at DESC LIMIT %s""", (limit,))
    out = []
    for r in reversed(rows):
        fw, behind = (r.get("metadata") or {}).get("failed_window"), 0
        if str(r["status"]).lower() == "failed" and fw:
            try:
                behind = max(int((r["started_at"] - datetime.fromisoformat(str(fw))).total_seconds() // 3600), 0)
            except ValueError:
                pass
        out.append({"run_id": r["run_id"], "ts": _iso(r["started_at"]), "status": str(r["status"]).upper(), "windows_behind": behind, "failed_window": fw})
    return out


def gdelt_analytics(hours: int = 48) -> dict:
    daily = load_gdelt()["daily_ingestion"]
    recent = daily[-hours:]
    series = []
    for r in recent:
        first = (r.get("scraping") or {}).get("outcome_counts") or {}
        retry = (r.get("retry_scraping") or {}).get("outcome_counts") or {}
        f = final_outcomes(first, retry)
        # The screens count the URLs that were scraped, skipped or are still waiting, so the bars, the totals and the rate all tally.
        counted = f["done"] + f["skipped"] + f["pending"]
        fb: dict[str, int] = {}
        for slot in ("scraping", "retry_scraping"):
            for k, v in ((r.get(slot) or {}).get("failure_breakdown") or {}).items():
                fb[k] = max(fb.get(k, 0), v)  # the retry pass re-reports the same URLs, so take the larger, not the sum
        series.append({"run_id": r["run_id"], "ts": r["started_at"], "status": r["status"], "done": f["done"], "failed": f["failed"], "pending": f["pending"],
                       "skipped": f["skipped"], "total": counted, "success_rate": round(f["done"] / counted * 100, 1) if counted else None, "failure_breakdown": fb})
    funnel = None
    for r in reversed(daily):
        sc = r.get("scraping")
        if sc and sc.get("unique_urls"):
            first = sc.get("outcome_counts") or {}
            retry = (r.get("retry_scraping") or {}).get("outcome_counts") or {}
            f = final_outcomes(first, retry)
            to_scrape = f["done"] + f["skipped"] + f["pending"]
            already = sc.get("already_in_db") or 0
            funnel = {"run_id": r["run_id"], "started_at": r["started_at"], "gdelt_records": sum((v or {}).get("inserted", 0) for v in (r.get("ingestion") or {}).values()),
                      "unique_urls": already + to_scrape, "already_scraped": sc.get("already_in_db"), "to_scrape": to_scrape,
                      "scraped": f["done"], "failed": f["failed"], "remaining": f["pending"], "skipped": f["skipped"]}
            break
    return {"series": series, "funnel": funnel, "stage_matrix": gdelt_stage_matrix(hours), "scheduler": gdelt_scheduler_history(),
            "runs_14d": [{"ts": r["started_at"], "status": r["status"]} for r in daily]}


# ------------------------- Data arrival and issues -------------------------
# "Did new articles actually arrive?" — job status alone cannot say this. scraped_at is stored as a plain
# timestamp in DATA_TZ (checked against known run times: GDELT's newest row is hours ahead of UTC).

DATA_TZ = os.getenv("DATA_TZ", "Asia/Kolkata")
# The zone each articles table stores its plain (naive) timestamps in. GDELT's is DATA_TZ; the Trusted Source
# table is UTC (its newest scraped_at lines up with the UTC time its last run wrote its final log line).
TS_ARTICLES_TZ = os.getenv("TS_ARTICLES_TZ", "UTC")
ARRIVAL_DAYS = 9
_ARRIVAL_TABLES = {"gdelt": ("raw.scraped_articles", DATA_TZ), "trusted": ("raw.scraped_articles_trusted", TS_ARTICLES_TZ)}
_ZONE_NAME = re.compile(r"^[A-Za-z0-9_+\-/]+$")


def _zone_sql(name: str) -> str:
    """A time-zone name as a SQL literal. Names come from environment settings, never from a request."""
    if not _ZONE_NAME.match(name):
        raise DbSourceError(f"Unusable time zone name: {name!r}")
    return "'" + name + "'"


def _local_sql(col: str, table_tz: str) -> str:
    """SQL for a naive timestamp column expressed as a naive DATA_TZ time (so ::date gives the local calendar day)."""
    if table_tz == DATA_TZ:
        return col
    return f"(({col} AT TIME ZONE {_zone_sql(table_tz)}) AT TIME ZONE {_zone_sql(DATA_TZ)})"


def _median(vals: list[int]) -> int | None:
    v = sorted(vals)
    if not v:
        return None
    mid = len(v) // 2
    return int(v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2)


def data_arrival() -> dict:
    """Per source: articles stored per day (in DATA_TZ), the newest article, and how recent volume compares with a normal day."""
    out: dict[str, dict] = {}
    for key, (table, tbl_tz) in _ARRIVAL_TABLES.items():
        tz = _zone_sql(tbl_tz)
        now_tbl = _query(f"SELECT (now() AT TIME ZONE {tz}) AS t")[0]["t"]          # "now" in the table's own clock
        now_local = _query("SELECT (now() AT TIME ZONE %s) AS t", (DATA_TZ,))[0]["t"]
        local = _local_sql("scraped_at", tbl_tz)
        days = _query(f"SELECT {local}::date AS d, count(*) AS n FROM {table} WHERE scraped_at >= %s::timestamp - interval '{ARRIVAL_DAYS + 1} days' GROUP BY 1 ORDER BY 1", (now_tbl,))
        last = _query(f"SELECT max(scraped_at) AS t FROM {table}")[0]["t"]
        h6 = _query(f"SELECT count(*) AS n FROM {table} WHERE scraped_at >= %s::timestamp - interval '6 hours'", (now_tbl,))[0]["n"]
        h24 = _query(f"SELECT count(*) AS n FROM {table} WHERE scraped_at >= %s::timestamp - interval '24 hours'", (now_tbl,))[0]["n"]
        today = str(now_local.date())
        first_day = str((now_local - timedelta(days=ARRIVAL_DAYS)).date())
        series = [{"day": str(r["d"]), "count": int(r["n"])} for r in days if str(r["d"]) >= first_day]
        prev = [r["count"] for r in series if r["day"] < today][-7:]
        typical = _median(prev)
        last_utc = None
        if last is not None:
            last_utc = _query("SELECT (%s::timestamp AT TIME ZONE %s) AS t", (last, tbl_tz))[0]["t"]
        out[key] = {"daily": series, "today": next((r["count"] for r in series if r["day"] == today), 0), "typical_day": typical,
                    "last_at": _iso(last_utc), "last_6h": int(h6), "last_24h": int(h24), "tz": DATA_TZ}
    sat = _query("""SELECT started_at::date AS d, sum(rows_collected) AS n FROM raw.pipeline_runs
                    WHERE pipeline_source = 'SATP' AND started_at > now() - interval '15 days' GROUP BY 1 ORDER BY 1""")
    out["satp"] = {"daily": [{"day": str(r["d"]), "count": int(r["n"] or 0)} for r in sat], "today": None, "typical_day": None, "last_at": None,
                   "last_6h": None, "last_24h": None, "tz": "UTC"}
    return out


# ---------------------- Trusted Source: by day / by month ----------------------
# A "day" is a calendar day in DATA_TZ (IST). Run times are UTC in the log table; article timestamps are
# plain (naive) values already in DATA_TZ. "New articles" counts created_at, the first time a URL was saved
# (scraped_at is overwritten whenever an article is scraped again, so it overstates days with many re-scrapes).

_TS_ARTICLES = _ARRIVAL_TABLES["trusted"][0]


def _tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo(DATA_TZ)


def local_iso(value: Any) -> str | None:
    """A naive timestamp from the Trusted Source articles table, as an ISO string that carries its UTC offset."""
    from zoneinfo import ZoneInfo
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=ZoneInfo(TS_ARTICLES_TZ))).isoformat()
    return str(value) if value else None


def attach_zone(value: Any, zone_name: str) -> str | None:
    """A naive timestamp from an articles table, as an ISO string carrying the offset of the zone that table's clock uses."""
    from zoneinfo import ZoneInfo
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=ZoneInfo(zone_name))).isoformat()
    return str(value) if value else None


def articles_naive(moment: datetime) -> datetime:
    """A timezone-aware moment as the naive timestamp the Trusted Source articles table would store for it."""
    from zoneinfo import ZoneInfo
    return moment.astimezone(ZoneInfo(TS_ARTICLES_TZ)).replace(tzinfo=None)


def articles_local_sql(col: str) -> str:
    """The articles table's naive column as a naive DATA_TZ time, for grouping by local day or hour."""
    return _local_sql(col, TS_ARTICLES_TZ)


def ist_day_bounds(day: "date") -> tuple[datetime, datetime]:
    """[start, end) of a calendar day in DATA_TZ, as timezone-aware datetimes."""
    start = datetime(day.year, day.month, day.day, tzinfo=_tz())
    return start, start + timedelta(days=1)


def _run_window(r: dict, next_start: datetime | None = None) -> tuple[datetime, datetime]:
    """The time a run was saving articles: its first log line to a few minutes after its last, or to the start of the next run.

    Articles reach the landing table when the search is exported (scraped_at/created_at = that sync time), which is often after the run's
    last log line, just before the next run begins: 1,132 articles of 08/12 landed 16:06:54-16:07:10 UTC, 2 s before the next run's first
    log line, and no run was credited with them. So a run's window runs on until the next one starts.
    """
    a = datetime.fromisoformat(r["started_at"])
    b = datetime.fromisoformat(r.get("last_log_at") or r["started_at"]) + timedelta(minutes=10)
    return a, max(b, next_start) if next_start else b


def _new_articles_per_run(runs: list[dict]) -> dict[str, int]:
    """New articles saved while each run was running. Overlapping runs each get credit for the overlap."""
    if not runs:
        return {}
    order = sorted(range(len(runs)), key=lambda i: runs[i]["started_at"])
    nxt = {order[k]: datetime.fromisoformat(runs[order[k + 1]]["started_at"]) for k in range(len(order) - 1)}
    wins = [_run_window(r, nxt.get(i)) for i, r in enumerate(runs)]
    rows = _query(
        f"""SELECT w.i AS i, count(a.id) AS n
            FROM unnest(%s::timestamptz[], %s::timestamptz[]) WITH ORDINALITY AS w(s, e, i)
            JOIN {_TS_ARTICLES} a ON a.created_at >= (w.s AT TIME ZONE %s) AND a.created_at < (w.e AT TIME ZONE %s)
            GROUP BY w.i""",
        ([w[0] for w in wins], [w[1] for w in wins], TS_ARTICLES_TZ, TS_ARTICLES_TZ))
    by_index = {int(r["i"]): int(r["n"]) for r in rows}
    return {r["run_id"]: by_index.get(i + 1, 0) for i, r in enumerate(runs)}


def _run_log_start() -> datetime | None:
    rows = _query(f"SELECT min(logged_at) AS t FROM {TS_TABLE}")
    return rows[0]["t"] if rows else None


def ts_day_sites(run_ids: list[str]) -> list[dict]:
    """The newest result of each website across the given runs: a website that failed in the morning and worked in the afternoon counts as worked."""
    if not run_ids:
        return []
    rows = _query(
        f"""SELECT DISTINCT ON (site) site, st, note FROM (
                SELECT substring(message from 'SITE\\s+(\\S+)\\s*\\|') AS site, substring(message from 'status=(\\w+)') AS st,
                       substring(message from '\\|\\s*[0-9.]+s\\s*\\|\\s*(.*)$') AS note, logged_at
                FROM {TS_TABLE} WHERE run_id::text = ANY(%s) AND message ~ %s) r
            WHERE site IS NOT NULL ORDER BY site, logged_at DESC""", (run_ids, _SITE_RESULT_SQL))
    return [{"site": r["site"], "status": _norm_status(r["st"]), "reason": _site_reason(_norm_status(r["st"]), r["note"])} for r in rows]


_MISSED_RE = re.compile(r"SLOT MISSED slot=(\S+) schedule_id=(\S+) reason=(\S+) next=(\S+)")


def ts_missed_slots(start: datetime, end: datetime) -> list[dict]:
    """Schedule slots the Trusted Source scheduler skipped (offline or overrun), written by the scraper as `SLOT MISSED` lines."""
    try:
        rows = _query(
            f"""SELECT message, logged_at FROM {TS_TABLE}
                WHERE pipeline_name = 'trusted_sources_scheduler' AND message ~ 'SLOT MISSED'
                  AND logged_at >= %s AND logged_at < %s ORDER BY logged_at""", (start, end))
    except DbSourceError:
        return []
    out = []
    for r in rows:
        m = _MISSED_RE.search(r["message"] or "")
        if m:
            out.append({"slot": m.group(1), "schedule_id": m.group(2), "reason": m.group(3), "next": m.group(4), "logged_at": _iso(r["logged_at"])})
    return out


def ts_day(day: "date") -> dict:
    """Everything the Today and Runs-by-day screens need for one calendar day."""
    start, end = ist_day_bounds(day)
    runs = ts_fetch_runs(1000, None, start, end)
    runs.sort(key=lambda r: r["started_at"] or "")
    per_run = _new_articles_per_run(runs)
    for r in runs:
        r["new_articles"] = per_run.get(r["run_id"], 0)
        r["result"] = _RUN_RESULT.get(r["status"], "FAILED")
    created_local = articles_local_sql("created_at")
    hourly = _query(
        f"""SELECT extract(hour FROM {created_local})::int AS h, count(*) AS n FROM {_TS_ARTICLES}
            WHERE created_at >= %s AND created_at < %s GROUP BY 1""", (articles_naive(start), articles_naive(end)))
    hours = [0] * 24
    for r in hourly:
        hours[int(r["h"])] = int(r["n"])
    daily = _query(
        f"""SELECT {created_local}::date AS d, count(*) AS n FROM {_TS_ARTICLES}
            WHERE created_at >= %s AND created_at < %s GROUP BY 1 ORDER BY 1""", (articles_naive(ist_day_bounds(day - timedelta(days=13))[0]), articles_naive(end)))
    series = {str(r["d"]): int(r["n"]) for r in daily}
    last14 = [{"day": str(day - timedelta(days=k)), "count": series.get(str(day - timedelta(days=k)), 0)} for k in range(13, -1, -1)]
    prev = [p["count"] for p in last14[:-1]][-7:]
    per_day = _query(
        f"""SELECT (min_t AT TIME ZONE %s)::date AS d, count(*) AS n
            FROM (SELECT run_id, min(logged_at) AS min_t FROM {TS_TABLE} WHERE logged_at >= %s AND logged_at < %s AND pipeline_name <> 'trusted_sources_scheduler' GROUP BY run_id) s
            GROUP BY 1""", (DATA_TZ, start - timedelta(days=8), start))
    typical_runs = _median([int(r["n"]) for r in per_day])
    log_start = _run_log_start()
    results = [r["result"] for r in runs]
    covered = ts_day_sites([r["run_id"] for r in runs])
    expected = max([int(r.get("expected_sites") or 0) for r in runs] or [0])
    by_status = {k: sum(1 for c in covered if c["status"] == k) for k in ("SUCCESS", "EMPTY", "FAILED")}
    expected = max(expected, len(covered))
    sites = {"covered": len(covered), "expected": expected, "success": by_status["SUCCESS"], "empty": by_status["EMPTY"], "failed": by_status["FAILED"],
             "not_reached": expected - len(covered), "failing": sorted((c for c in covered if c["status"] == "FAILED"), key=lambda c: c["site"])[:60]}
    return {
        "date": str(day), "sites": sites, "tz": DATA_TZ, "has_run_log": bool(log_start and log_start < end),
        "run_log_from": _iso(log_start),
        "runs": runs,
        "totals": {
            "runs": len(runs), "complete": results.count("COMPLETE"), "with_issues": results.count("COMPLETE_WITH_ISSUES"),
            "stopped": results.count("STOPPED_EARLY"), "failed": results.count("FAILED"), "running": results.count("RUNNING"),
            "websites_failed": sum(int(r.get("sites_failed") or 0) for r in runs),
            "new_articles": sum(hours), "typical_runs": typical_runs, "typical_new_articles": _median(prev),
        },
        "hourly_new_articles": hours, "new_articles_14d": last14,
        "missed_slots": ts_missed_slots(start, end),
    }


def ts_month(year: int, month: int) -> dict:
    """One cell per calendar day: how many runs, the worst result, new articles and failed websites."""
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    start, _ = ist_day_bounds(first)
    end, _ = ist_day_bounds(nxt)
    runs = ts_fetch_runs(1000, None, start, end)
    arts = _query(
        f"""SELECT {articles_local_sql("created_at")}::date AS d, count(*) AS n FROM {_TS_ARTICLES}
            WHERE created_at >= %s AND created_at < %s GROUP BY 1""", (articles_naive(start), articles_naive(end)))
    by_art = {str(r["d"]): int(r["n"]) for r in arts}
    by_day: dict[str, list[dict]] = {}
    for r in runs:
        local = datetime.fromisoformat(r["started_at"]).astimezone(_tz()).date()
        by_day.setdefault(str(local), []).append(r)
    log_start = _run_log_start()
    days = []
    d = first
    while d < nxt:
        key = str(d)
        rs = by_day.get(key, [])
        results = [_RUN_RESULT.get(r["status"], "FAILED") for r in rs]
        _, d_end = ist_day_bounds(d)
        worst = max(results, key=lambda x: _RESULT_RANK.get(x, 0)) if results else None
        days.append({"date": key, "runs": len(rs), "worst_result": worst, "new_articles": by_art.get(key, 0),
                     "websites_failed": sum(int(r.get("sites_failed") or 0) for r in rs),
                     "has_run_log": bool(log_start and log_start < d_end)})
        d += timedelta(days=1)
    return {"month": f"{year:04d}-{month:02d}", "tz": DATA_TZ, "run_log_from": _iso(log_start), "days": days}


def ts_run_reason_counts(days: int = 14) -> dict[str, dict]:
    """Per run: how many websites timed out, and how many failed for any reason."""
    rows = _query(
        f"""SELECT run_id::text AS run_id,
                   count(*) FILTER (WHERE note ~ 'per-site budget') AS timeouts,
                   count(*) AS failed
            FROM ({_final_site_results_sql("logged_at > now() - (%s || ' days')::interval")}) f WHERE st = 'FAILED' GROUP BY run_id""", (_SITE_RESULT_SQL, str(days)))
    return {r["run_id"]: {"timeouts": int(r["timeouts"]), "failed": int(r["failed"])} for r in rows}


def ts_sample_error(run_id_like: str | None = None) -> str | None:
    rows = _query(f"SELECT message FROM {TS_TABLE} WHERE level = 'ERROR' ORDER BY log_id DESC LIMIT 1")
    return str(rows[0]["message"]) if rows else None
