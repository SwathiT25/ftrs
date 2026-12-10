"""Is the OSM monitor really working? One verdict, with the reasons, for the border-monitor screen's health tab.

The checks are plain and each one says what is wrong and what to do about it. The overall status is the worst of them: `fail` (it is not doing its job), `warn` (it
works but something needs attention), `ok`, or `none` (nothing has run yet). Pure functions: the caller gathers the facts (areas, collector, runs, data quality).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

POLL_HOURS = 24.0
GRACE_HOURS = 2.0                          # a daily check may be this late before it counts as late
RANK = {"ok": 0, "info": 0, "none": 1, "warn": 2, "fail": 3}


def _parse(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:                       # the collector says "due now" / "on request" instead of a time before its first success: not a date, not an error
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _ago(t: Optional[datetime], now: datetime) -> str:
    if not t:
        return "never"
    s = max(0, int((now - t).total_seconds()))
    return "just now" if s < 90 else f"{s // 60} min ago" if s < 5400 else f"{s // 3600} h ago" if s < 172800 else f"{s // 86400} days ago"


def _check(cid: str, name: str, status: str, detail: str, hint: str = "") -> dict[str, str]:
    return {"id": cid, "name": name, "status": status, "detail": detail, "hint": hint}


def region_status(h: dict[str, Any], now: datetime) -> tuple[str, str]:
    """(status, reason) of one watched area: fail / none / warn / ok, with the sentence for its card."""
    read, err = h.get("last_read"), h.get("last_error")
    if err:
        return "fail", f"The last attempt failed: {err}"
    if read is None:
        return "none", "Not read yet. The next check reads it." if h.get("active", True) else "Paused and never read."
    age = (now - read.replace(tzinfo=timezone.utc)).total_seconds() / 3600 if read.tzinfo is None else (now - read).total_seconds() / 3600
    if not h.get("active", True):
        return "none", f"Paused. Last read {_ago(read if read.tzinfo else read.replace(tzinfo=timezone.utc), now)}."
    if age > POLL_HOURS * 2:
        return "warn", f"Not read for {int(age)} h (it should be read every {int(POLL_HOURS)} h)."
    return "ok", f"Read {_ago(read if read.tzinfo else read.replace(tzinfo=timezone.utc), now)}: {h.get('last_found') or 0} object(s) edited in the window."


def build(*, areas: list[dict[str, Any]], collector: Optional[dict[str, Any]], collector_error: Optional[str], runs: list[dict[str, Any]], dead_letters: Optional[int],
          quality: dict[str, int], mail_configured: bool, now: Optional[datetime] = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    checks: list[dict[str, str]] = []

    # 1 can we reach the collector at all
    if collector_error:
        checks.append(_check("collector", "Collector (ingestion service)", "fail", collector_error, "Start the ingestion container and check GEOINT_INGEST_CONTROL_URL and the two tokens (tools/geoint.sh doctor)."))
    elif collector is None or not collector.get("configured", False):
        checks.append(_check("collector", "Collector (ingestion service)", "fail", (collector or {}).get("reason") or "The OSM feed is not set up in the collector.", "Set the collector's address and tokens, then restart it."))
    else:
        checks.append(_check("collector", "Collector (ingestion service)", "ok", "Reachable and set up."))

    # 2 is the schedule on
    if collector and collector.get("configured"):
        if collector.get("paused"):
            checks.append(_check("schedule", "Daily schedule", "warn", "The schedule is paused: nothing is read by itself.", "Resume it on the Data feeds page."))
        else:
            raw_next = collector.get("next_run")
            nxt = _parse(raw_next)
            when = nxt.strftime('%Y-%m-%d %H:%M UTC') if nxt else (str(raw_next) if raw_next else "due now")      # "due now" before the first success, "on request" for a manual schedule
            checks.append(_check("schedule", "Daily schedule", "ok", f"On. Next check {when}."))

    # 3 did a check run lately
    ok_at = _parse((collector or {}).get("last_success"))
    if collector and collector.get("configured"):
        if ok_at is None:
            checks.append(_check("recent", "A check ran recently", "none", "No check has finished yet.", "Press Scan Now."))
        else:
            hrs = (now - ok_at).total_seconds() / 3600
            late = POLL_HOURS + GRACE_HOURS
            checks.append(_check("recent", "A check ran recently", "ok" if hrs <= late else "warn" if hrs <= late * 2 else "fail",
                                 f"Last good check {_ago(ok_at, now)}." + ("" if hrs <= late else f" It should run every {int(POLL_HOURS)} h."),
                                 "" if hrs <= late else "Press Scan Now, and look at the last run below."))

    # 4 result of the last run (and whether one is running now)
    last = (collector or {}).get("last_run")
    active = (collector or {}).get("active_request")
    if active:
        checks.append(_check("last_run", "Last run", "info", "A check is " + ("running now." if active.get("state") != "queued" else "queued and starts within seconds.")))
    elif last and last.get("status") == "running":           # a run is going (started by the schedule or its own retry): that is not a failure
        since = _parse(last.get("started_at"))
        checks.append(_check("last_run", "Last run", "info", f"Running now{(' since ' + _ago(since, now)) if since else ''}" + (f": {last['progress']}" if last.get("progress") else ".")))
    elif last:
        st = last.get("status")
        why = last.get("error") or ""
        streak, retry = int((collector or {}).get("failure_streak") or 0), _parse((collector or {}).get("retry_at"))
        again = (f" It tries again by itself {('in ' + str(max(1, int((retry - now).total_seconds() // 60))) + ' min') if retry and retry > now else 'now'}"
                 + (f" (failed {streak} times in a row)." if streak > 1 else ".")) if st in ("failed", "interrupted") and not (collector or {}).get("paused") else ""
        status = "ok" if st in ("ok", "idle") else "warn" if st in ("partial", "cancelled", "interrupted") or (st == "failed" and streak < 3 and why.startswith("interrupted")) else "fail"
        checks.append(_check("last_run", "Last run", status,
                             {"ok": "Finished without problems.", "idle": "Nothing to do (no area was watched).", "partial": "Finished with a problem" + (f": {why}" if why else "."),
                              "cancelled": "Was stopped on request.", "failed": "Failed" + (f": {why}" if why else ".") + again,
                              "interrupted": "Was cut off by a restart of the collector." + again}.get(str(st), str(st)),
                             "See the recent runs below." if st not in ("ok", "idle") else ""))

    # 5 what is watched, and was every area read
    active_areas = [a for a in areas if a.get("active", True)]
    if not areas:
        checks.append(_check("watch", "Watch list", "fail", "No region or place is watched, so nothing can be found.", "Add an area on the OSM changes page, or set FORTRESS_OSM_DEFAULT_RELATIONS."))
    else:
        st = [region_status(a, now) for a in active_areas]
        bad = [a["name"] for a, (s, _r) in zip(active_areas, st) if s == "fail"]
        late = [a["name"] for a, (s, _r) in zip(active_areas, st) if s == "warn"]
        unread = [a["name"] for a, (s, _r) in zip(active_areas, st) if s == "none"]
        paused = len(areas) - len(active_areas)
        if bad:
            checks.append(_check("regions", "Every watched area was read", "fail", f"{len(bad)} could not be read: {', '.join(bad[:4])}.", "The reason is on each area's card below."))
        elif late:
            checks.append(_check("regions", "Every watched area was read", "warn", f"Not read lately: {', '.join(late[:4])}.", "Press Scan Now."))
        elif unread:
            checks.append(_check("regions", "Every watched area was read", "none", f"Not read yet: {', '.join(unread[:4])}.", "The next check reads them; or press Scan Now."))
        else:
            checks.append(_check("regions", "Every watched area was read", "ok", f"All {len(active_areas)} watched area(s) were read in the last check." + (f" {paused} paused." if paused else "")))

    # 6 are the edits complete (editor, changeset): a collector that loses OSM's metadata is caught here
    if quality.get("total", 0) > 0:
        pct = round(100 * quality["with_editor"] / quality["total"])
        pc = round(100 * quality["with_changeset"] / quality["total"])
        checks.append(_check("complete", "Edits carry their editor and changeset", "ok" if pct >= 90 and pc >= 90 else "fail" if pct < 50 else "warn",
                             f"{pct}% have an editor and {pc}% a changeset ({quality['total']:,} stored).",
                             "" if pct >= 90 else "OpenStreetMap's metadata is being lost: check the collector's Overpass query (it must end with `out meta center;`)."))

    # 7 undelivered work
    if dead_letters is not None:
        checks.append(_check("deliveries", "Everything found was delivered", "ok" if dead_letters == 0 else "warn" if dead_letters <= 50 else "fail",
                             "Nothing is waiting." if dead_letters == 0 else f"{dead_letters} item(s) could not be delivered to GeoInt and are held.",
                             "" if dead_letters == 0 else "Retry them on the Data feeds page once the cause is fixed."))

    # 8 will people hear about it
    checks.append(_check("mail", "Alert e-mails", "ok" if mail_configured else "info", "Set up: alerts are e-mailed to the alert recipients." if mail_configured else "Not set up: alerts show in the bell and on this screen only.",
                         "" if mail_configured else "Set the SMTP settings and the alert recipients (Administration -> Scans & data -> Alert e-mails)."))

    # 9 did the last run use most of its time
    if last and last.get("started_at") and last.get("finished_at") and collector and collector.get("time_limit_s"):
        took = (_parse(last["finished_at"]) - _parse(last["started_at"])).total_seconds()
        if took > 0.6 * collector["time_limit_s"]:
            checks.append(_check("duration", "Run time", "warn", f"The last run took {int(took // 60)} min of the {int(collector['time_limit_s'] // 60)} min allowed.", "Watch fewer areas, or shorten the look-back."))

    worst = max((RANK[c["status"]] for c in checks), default=0)
    status = {0: "ok", 1: "none", 2: "warn", 3: "fail"}[worst]
    problems = [c for c in checks if c["status"] in ("fail", "warn")]
    headline = ({"ok": "All checks pass", "none": "Waiting for the first check to finish", "warn": "Needs attention", "fail": "Not working properly"}[status])
    reasons = [f"{c['name']}: {c['detail']}" for c in sorted(problems, key=lambda c: -RANK[c["status"]])][:3]
    recent = [{"run_id": r["run_id"], "status": r["status"], "started_at": r.get("started_at"), "finished_at": r.get("finished_at"), "rows_in": r.get("rows_in", 0), "rows_out": r.get("rows_out", 0),
               "error": r.get("error"), "stages": [{"stage": g.get("stage"), "status": g.get("status"), "seconds": g.get("seconds"), "error": g.get("error")} for g in (r.get("stages") or [])], "seconds": int((_parse(r["finished_at"]) - _parse(r["started_at"])).total_seconds()) if r.get("finished_at") and r.get("started_at") else None}
              for r in runs[:8]]
    return {"overall": {"status": status, "headline": headline, "reasons": reasons, "counts": {k: sum(1 for c in checks if c["status"] == k) for k in ("ok", "warn", "fail", "none")}},
            "checks": checks, "recent_runs": recent}
