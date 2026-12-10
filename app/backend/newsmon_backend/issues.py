"""Group technical failures into a short list of problems ("issues") with a plain explanation.

Pure functions: they take already-loaded run summaries (see tracker.py) and return issue dicts. Open/fixed is
computed from run history (an issue is open if it happened in the latest finished run of its pipeline), so nothing
is stored and nothing is written to the database."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from . import narrative

DOWN, ATTENTION = "down", "attention"


def _when(iso) -> str:
    """'24 Nov 16:00 IST' from an ISO timestamp with an offset."""
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return str(iso)
    zone = "IST" if dt.utcoffset() == timedelta(hours=5, minutes=30) else "UTC"
    return f"{dt:%d %b %H:%M} {zone}"


def issue_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def _iso(dt) -> str | None:
    return dt.isoformat() if isinstance(dt, datetime) else dt


def _make(key, source, pipeline, title, severity, explanation, check, occ, universe, items=None, sample=None) -> dict | None:
    """occ and universe are run summaries in time order; universe holds every finished run of the pipeline."""
    if not occ:
        return None
    ids = [r["id"] for r in universe]
    occ_ids = {r["id"] for r in occ}
    is_open = bool(universe) and universe[-1]["id"] in occ_ids
    consecutive = 0
    for r in reversed(universe):
        if r["id"] in occ_ids:
            consecutive += 1
        else:
            break
    fixed_at = None
    if not is_open:
        later = [r for r in universe if r["started_at"] > occ[-1]["started_at"]]
        fixed_at = later[0]["started_at"] if later else None
    return {
        "id": issue_id(key), "key": key, "source": source, "pipeline": pipeline, "title": title, "severity": severity,
        "state": "open" if is_open else "fixed", "explanation": explanation, "check": check,
        "first_seen": occ[0]["started_at"], "last_seen": occ[-1]["started_at"], "fixed_at": fixed_at,
        "runs_affected": len(occ), "runs_checked": len(ids), "consecutive": consecutive,
        "runs": [{"id": r["id"], "source": r["source"], "pipeline": r.get("pipeline"), "started_at": r["started_at"], "result": r.get("result"),
                  "result_label": r.get("result_label")} for r in occ[-15:]][::-1],
        "items": (items or [])[:60], "items_total": len(items or []), "sample": sample,
    }


def _finished(runs):
    return [r for r in runs if r.get("result") != "RUNNING"]


def build(inputs: dict) -> list[dict]:
    """inputs: ts_runs, ts_reasons, ts_chronic, gdelt_daily, gdelt_trusted, sched_hist, arrival, satp (dict key -> runs), now."""
    out: list[dict | None] = []
    now = inputs.get("now") or datetime.now(timezone.utc)

    # ------------------------------ Trusted Source ------------------------------
    ts = _finished(inputs.get("ts_runs") or [])
    reasons = inputs.get("ts_reasons") or {}
    chronic = inputs.get("ts_chronic") or []
    occ = [r for r in ts if (reasons.get(r["id"]) or {}).get("timeouts", 0) >= 5]
    out.append(_make(
        "ts:site_timeout", "trusted", "crawl", "Websites keep running out of time", ATTENTION,
        f"Each website gets 10 minutes. {len(chronic)} websites hit that limit in at least 3 of the last 5 crawls, so they are marked failed and their newest articles may be missed."
        if chronic else "Some websites hit the 10-minute limit per website and were marked failed.",
        "Check whether those websites are slow or blocking the crawler. Raising the limit would not help much: the crawl already uses the whole 6-hour window.",
        occ, ts, items=[{"name": c["site"], "detail": f"failed in {c['failed_runs']} of the last {c['runs']} crawls" + (f" — {c['reason']}" if c.get("reason") else "")} for c in chronic]))
    occ = [r for r in ts if (r.get("raw") or {}).get("run_record_status") == "ABORTED"]
    out.append(_make(
        "ts:cut_off", "trusted", "crawl", "Crawls are stopped before they end on their own", ATTENTION,
        "The scraper's own record for these crawls says “Manually stopped”. Most of them end at about 6 hours, when the next scheduled crawl is due to start.",
        "Find out whether a person or the scheduler stops each crawl. Either give the crawl more time or split the websites across runs.",
        occ, ts, sample=next(((r.get("raw") or {}).get("stop_reason") for r in reversed(occ)), None)))
    occ = [r for r in ts if (r.get("raw") or {}).get("status") == "STALLED"]
    out.append(_make(
        "ts:stalled", "trusted", "crawl", "Crawls stop logging without finishing", ATTENTION,
        "These crawls wrote log lines, then went quiet for over 30 minutes without a finish record, so they most likely died part-way.",
        "Look at the scraper service logs around the time the crawl went quiet (restart, out of memory, or a stuck website).", occ, ts))
    occ = [r for r in ts if r.get("result") == "FAILED"]
    out.append(_make(
        "ts:worker_crash", "trusted", "crawl", "The scraper's queue worker crashed", ATTENTION,
        narrative.plain_error(next(((r.get("raw") or {}).get("stop_reason") for r in reversed(occ)), None)) or "The crawl failed before it could finish.",
        "Check the scraper service for the error shown below; if it no longer happens it can be ignored.", occ, ts,
        sample=next(((r.get("raw") or {}).get("stop_reason") for r in reversed(occ)), None)))

    # ---------------------------------- GDELT -----------------------------------
    daily = _finished(inputs.get("gdelt_daily") or [])
    def _ex(r):
        return (r.get("raw") or {}).get("exits") or {}
    occ = [r for r in daily if any(narrative._bad(_ex(r).get(k)) for k in ("opensearch_exit", "retry_opensearch_exit", "index_bootstrap_exit"))]
    kind = next(((r.get("raw") or {}).get("embed_error_type") for r in reversed(occ)), None)
    blocked = next((((r.get("raw") or {}).get("blocked_reasons") or [None])[0] for r in reversed(occ)), None)
    out.append(_make(
        "gdelt:index", "gdelt", "gdelt_hourly", "Articles can't be added to the search index", DOWN,
        "Articles are downloaded and scraped, but cannot be added to the search index because OpenSearch is refusing the requests (HTTP 429, too many requests)."
        if kind and "429" in kind else (narrative.plain_error(blocked) or "The OpenSearch indexing step fails, so new articles do not reach search."),
        "Ask the OpenSearch owner to check the cluster's load and rate limits. Scraping catches up on its own once indexing works again.",
        occ, daily, sample=blocked))
    occ = [r for r in daily if narrative._bad(_ex(r).get("ingest_exit"))]
    out.append(_make(
        "gdelt:download", "gdelt", "gdelt_hourly", "GDELT files can't be downloaded or loaded", DOWN,
        "The first step of the hourly run (downloading the GDELT files and loading them into the database) failed, so no new GDELT records came in for that hour.",
        "Check network access to the GDELT servers and the database connection used by the loader.", occ, daily))
    sched = inputs.get("sched_hist") or []
    if sched:
        runs = [{"id": s["run_id"], "source": "gdelt", "pipeline": "scheduler", "started_at": s["ts"], "result": "FAILED" if s["status"] == "FAILED" else "COMPLETE",
                 "result_label": "Failed" if s["status"] == "FAILED" else "Complete"} for s in sched]
        streaks, cur = [], []
        for r in runs:
            if r["result"] == "FAILED":
                cur.append(r)
            else:
                if cur:
                    streaks.append(cur)
                cur = []
        if cur:
            streaks.append(cur)
        streaks = [s for s in streaks if len(s) >= 3]
        if streaks:
            last = sched[-1]
            fw = next((s.get("failed_window") for s in reversed(sched) if s.get("failed_window")), None)
            behind = last.get("windows_behind") or 0
            out.append(_make(
                "gdelt:scheduler_stuck", "gdelt", "scheduler", "The hourly scheduler is stuck on one batch", DOWN,
                f"It keeps failing on the batch of GDELT data from {_when(fw)}, so {behind} later hourly batches are waiting behind it. The backlog grows by one every hour." if behind
                else "The hourly scheduler failed several runs in a row.",
                "Fix the step that fails for that batch (see the “can't be added to the search index” problem); the scheduler then works through the waiting batches by itself.",
                streaks[-1], runs))
    trusted = _finished(inputs.get("gdelt_trusted") or [])
    occ = [r for r in trusted if r.get("result") == "FAILED"]
    step = next((r.get("failed_step") for r in reversed(occ)), None)
    out.append(_make(
        "trusted_articles:failed", "trusted", "trusted_articles", f"The trusted-article pipeline fails at the {str(step or 'last').lower()} step", ATTENTION,
        narrative.plain_error(next(((r.get("raw") or {}).get("raw_error") or ((r.get("raw") or {}).get("blocked_reasons") or [None])[0] for r in reversed(occ)), None))
        or "A required step of the trusted-article pipeline failed.",
        "Open the latest failed run to see which step failed and why.", occ, trusted))

    # ------------------------------ data arrival --------------------------------
    arr = inputs.get("arrival") or {}
    g = arr.get("gdelt") or {}
    if g.get("typical_day") and g.get("last_6h") is not None and g["last_6h"] < 0.1 * g["typical_day"] / 4:
        out.append(_silence("gdelt:no_new_data", "gdelt", "GDELT", g, f"Only {g['last_6h']:,} GDELT articles were stored in the last 6 hours; a normal 6 hours is about {int(g['typical_day'] / 4):,}.", now))
    t = arr.get("trusted") or {}
    if t.get("typical_day") and t.get("last_24h") is not None and t["last_24h"] < 0.25 * t["typical_day"]:
        out.append(_silence("trusted:no_new_data", "trusted", "Trusted Source", t, f"Only {t['last_24h']:,} Trusted Source articles were stored in the last 24 hours; a normal day is about {t['typical_day']:,}.", now))

    # ----------------------------------- SATP -----------------------------------
    for key, runs in (inputs.get("satp") or {}).items():
        fin = _finished(runs)
        occ = [r for r in fin if r.get("result") in ("FAILED", "COMPLETE_WITH_ISSUES")]
        msg = next((r.get("message") for r in reversed(occ) if r.get("message")), None)
        out.append(_make(f"satp:{key}", "satp", key, f"SATP {fin[-1]['pipeline_label'] if fin else key} had problems", ATTENTION,
                         msg or "The extraction logged warnings or errors.", "Open the run to see the warnings; “no new items” messages are normal.", occ, fin, sample=msg))

    issues = [i for i in out if i]
    issues.sort(key=lambda i: (i["state"] != "open", i["severity"] != DOWN, -(datetime.fromisoformat(i["last_seen"]).timestamp() if i["last_seen"] else 0)))
    return issues


def _silence(key, source, name, d, text, now) -> dict:
    return {"id": issue_id(key), "key": key, "source": source, "pipeline": "data", "title": f"Almost no new {name} articles are arriving", "severity": DOWN, "state": "open",
            "explanation": text + " The pipeline may look fine, but nothing new reaches the database.",
            "check": "Look at the failing steps listed in the other problems for this source; fixing those normally restores the flow.",
            "first_seen": d.get("last_at"), "last_seen": _iso(now), "fixed_at": None, "runs_affected": 0, "runs_checked": 0, "consecutive": 0, "runs": [],
            "items": [{"name": x["day"], "detail": f"{x['count']:,} articles"} for x in (d.get("daily") or [])[-7:]], "sample": f"Last article stored at {d.get('last_at')}"}
