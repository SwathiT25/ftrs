"""Data behind the Run Tracker screens: Today, Runs, a single Run, and Issues.

Reads through db_source (read-only) and turns the result into plain words with narrative.py and issues.py.
A short in-memory cache keeps the pages quick; nothing is written anywhere."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config, db_source, issues as issues_mod, narrative, status_engine, trusted_source_client

_CACHE: dict[str, tuple[float, Any]] = {}
_LOCK = threading.Lock()
STRIP_RUNS = {"trusted": 28, "gdelt": 48}
SOURCE_NAMES = {"satp": "SATP", "gdelt": "GDELT", "trusted": "Trusted Source"}
TS_CADENCE_HOURS = 6
SATP_KEYS = db_source.SATP_KEYS


class TrackerUnavailable(RuntimeError):
    pass


_REFRESHING: set[str] = set()


def _refresh(key: str, fn) -> None:
    try:
        value = fn()
        with _LOCK:
            _CACHE[key] = (time.time(), value)
    except Exception:
        pass          # keep serving the older value; the next request tries again
    finally:
        with _LOCK:
            _REFRESHING.discard(key)


def _cached(key: str, ttl: float, fn):
    """Cache with stale-while-revalidate: once a value exists, a request is never made to wait for a refresh.
    A value older than ttl is returned at once and refreshed in the background. Only the very first call computes inline."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        if hit:
            if key not in _REFRESHING:
                _REFRESHING.add(key)
                threading.Thread(target=_refresh, args=(key, fn), daemon=True, name=f"refresh-{key[:24]}").start()
            return hit[1]
    value = fn()
    with _LOCK:
        _CACHE[key] = (now, value)
    return value


def _require_db():
    missing = [s for s in ("ts", "satp", "gdelt") if not db_source.enabled(s)]
    if missing:
        raise TrackerUnavailable("The Run Tracker reads from the database. Set NEWS_DB_URL and DB_SOURCES=ts,satp,gdelt on the backend (missing: " + ", ".join(missing) + ").")


def _secs(a: str | None, b: str | None) -> float | None:
    try:
        return max(0.0, (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds())
    except (TypeError, ValueError):
        return None


# ------------------------------- loading ---------------------------------

def load() -> dict:
    """Everything the screens need, each piece cached for a minute (data arrival for five)."""
    _require_db()
    ts_runs = _cached("ts_runs", 60, lambda: db_source.ts_fetch_runs(150, None))
    return {
        "ts_runs": ts_runs,
        "ts_reasons": _cached("ts_reasons", 120, db_source.ts_run_reason_counts),
        "ts_chronic": _cached("ts_chronic", 120, lambda: db_source.ts_chronic_sites(5, 3, 400)),
        "ts_overview": _cached("ts_overview", 60, trusted_source_client.get_trusted_source_overview),
        "gdelt": _cached("gdelt", 60, db_source.load_gdelt),
        "sched": _cached("sched", 60, lambda: db_source.gdelt_scheduler_history(200)),
        "sched_state": _cached("sched_state", 60, db_source.gdelt_scheduler_state),
        "satp": _cached("satp", 60, db_source.load_satp)[0],
        "arrival": _cached("arrival", 300, db_source.data_arrival),
    }


# ----------------------------- normalised runs -----------------------------

def _summary(source, pipeline, label, rid, raw, result, failed_step, started, finished, duration, trigger, breakdown, message) -> dict:
    return {"id": str(rid), "source": source, "pipeline": pipeline, "pipeline_label": label, "result": result,
            "result_label": narrative.result_label(result, failed_step), "failed_step": failed_step, "started_at": started, "finished_at": finished,
            "duration_seconds": duration, "trigger": trigger, "breakdown": breakdown, "message": message, "raw": raw}


def ts_summaries(ctx: dict) -> list[dict]:
    out = []
    for r in sorted(ctx["ts_runs"], key=lambda x: x["started_at"] or ""):
        out.append(_summary("trusted", "crawl", "Website crawl", r["run_id"], r, narrative.run_result(r["status"]), None, r["started_at"], r["finished_at"],
                            r.get("duration_seconds"), r.get("trigger"), narrative.ts_breakdown(r), r.get("status_message")))
    return out


def gdelt_summaries(ctx: dict) -> tuple[list[dict], list[dict]]:
    daily, trusted = [], []
    # The trusted-articles pipeline belongs to Trusted Source: its runs come back as the second list, with source "trusted".
    for kind, runs, out, label in (("gdelt_hourly", ctx["gdelt"]["daily_ingestion"], daily, "Hourly GDELT run"),
                                    ("trusted_articles", ctx["gdelt"]["trusted_scraping"], trusted, "Trusted articles")):
        for r in runs:
            code, step = narrative.gdelt_result(r)
            reason = narrative.plain_error(r.get("embed_error") or r.get("ingestion_error") or r.get("raw_error")) or \
                (narrative.plain_error((r.get("blocked_reasons") or [None])[0]))
            msg = (f"Failed at the {step.lower()} step. {reason}" if code == "FAILED" and step and reason else reason) if code in ("FAILED", "COMPLETE_WITH_ISSUES") else None
            out.append(_summary("gdelt" if kind == "gdelt_hourly" else "trusted", kind, label, r["run_id"], r, code, step, r["started_at"], r.get("finished_at"), _secs(r["started_at"], r.get("finished_at")),
                                r.get("trigger"), narrative.gdelt_breakdown(r), msg))
    return daily, trusted


def satp_summaries(ctx: dict) -> dict[str, list[dict]]:
    out = {}
    for key, runs in ctx["satp"].items():
        items = []
        for r in runs:
            problem = (r["errors"] or r["warnings"] or [{}])[0].get("raw")
            msg = narrative.plain_error(problem) if r["status"] != "SUCCESS" else None
            res = narrative.run_result(r["status"])
            items.append(_summary("satp", key, r["label"], r["run_id"], r, res, None, r["started_at"], r.get("finished_at"),
                                  _secs(r["started_at"], r.get("finished_at")), None, None, msg or (f"{r['rows_new']} new item(s) stored." if r.get("rows_new") else None)))
        out[key] = sorted(items, key=lambda x: x["started_at"] or "")
    return out


def _all(ctx: dict) -> dict:
    ts = ts_summaries(ctx)
    daily, trusted = gdelt_summaries(ctx)
    return {"ts": ts, "daily": daily, "trusted": trusted, "satp": satp_summaries(ctx)}


def _public(s: dict) -> dict:
    return {k: v for k, v in s.items() if k != "raw"}


# --------------------------------- issues ----------------------------------

def build_issues(ctx: dict | None = None) -> list[dict]:
    ctx = ctx or load()
    n = _all(ctx)
    return issues_mod.build({"ts_runs": n["ts"], "ts_reasons": ctx["ts_reasons"], "ts_chronic": ctx["ts_chronic"], "gdelt_daily": n["daily"],
                             "gdelt_trusted": n["trusted"], "sched_hist": ctx["sched"], "arrival": ctx["arrival"], "satp": n["satp"],
                             "now": datetime.now(timezone.utc)})


def list_issues(state: str = "all") -> dict:
    items = _cached("issues", 60, build_issues)
    if state in ("open", "fixed"):
        items = [i for i in items if i["state"] == state]
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "open": sum(1 for i in items if i["state"] == "open"), "issues": items}


def get_issue(issue_id: str) -> dict | None:
    return next((i for i in _cached("issues", 60, build_issues) if i["id"] == issue_id), None)


# ---------------------------------- today ----------------------------------

def _streak_start(runs: list[dict], bad=("FAILED",)) -> str | None:
    first = None
    for r in reversed(runs):
        if r["result"] == "RUNNING":
            continue
        if r["result"] in bad:
            first = r["started_at"]
        else:
            break
    return first


def _strip(runs: list[dict], n: int) -> list[dict]:
    return [{"id": r["id"], "source": r["source"], "result": r["result"], "label": r["result_label"], "started_at": r["started_at"]} for r in runs[-n:]]


def _data_block(name: str, d: dict | None) -> dict | None:
    if not d:
        return None
    unit = "articles"
    return {"unit": unit, "today": d.get("today"), "typical_day": d.get("typical_day"), "last_at": d.get("last_at"), "last_6h": d.get("last_6h"),
            "last_24h": d.get("last_24h"), "daily": d.get("daily"), "tz": d.get("tz"),
            "text": narrative.data_sentence(name, d.get("today"), d.get("typical_day"), None)}


def build_today() -> dict:
    ctx = load()
    n = _all(ctx)
    issues = _cached("issues", 60, build_issues)
    open_by_source: dict[str, list[dict]] = {}
    for i in issues:
        if i["state"] == "open":
            open_by_source.setdefault(i["source"], []).append(i)

    cards = []

    # ----- Trusted Source
    ts = n["ts"]
    last_ts = ts[-1] if ts else None
    ov = ctx["ts_overview"]
    ts_state = "NOT_REPORTING" if ov.get("error") else narrative.pipeline_state(ov.get("aggregate_status"))
    next_ts = None
    if last_ts:
        try:
            next_ts = (datetime.fromisoformat(last_ts["started_at"]) + timedelta(hours=TS_CADENCE_HOURS)).isoformat()
        except (TypeError, ValueError):
            pass
    ta = n["trusted"]
    ta_status = status_engine.compute_pipeline_status("gdelt.trusted_scraping", ctx["gdelt"]["trusted_scraping"])
    ta_last = ta[-1] if ta else None
    ts_subs = [{"key": "crawl", "name": "Website crawl", "state": ts_state, "result": last_ts["result"] if last_ts else None, "result_label": last_ts["result_label"] if last_ts else None,
                "last_run_id": last_ts["id"] if last_ts else None, "started_at": last_ts["started_at"] if last_ts else None},
               {"key": "trusted_articles", "name": "Trusted articles", "state": narrative.pipeline_state(ta_status["status"]), "result": ta_last["result"] if ta_last else None,
                "result_label": ta_last["result_label"] if ta_last else None, "last_run_id": ta_last["id"] if ta_last else None, "started_at": ta_last["started_at"] if ta_last else None}]
    cards.append({"source": "trusted", "name": SOURCE_NAMES["trusted"], "state": ts_state, "last_run": _public(last_ts) if last_ts else None, "next_run_at": next_ts,
                  "strip": _strip(ts, STRIP_RUNS["trusted"]), "strip_note": f"last {min(len(ts), STRIP_RUNS['trusted'])} crawls (one every 6 hours)",
                  "data": _data_block("Trusted Source articles", ctx["arrival"].get("trusted")), "pipelines": ts_subs,
                  "sentence": narrative.ts_sentence(ts_state, {**(last_ts["raw"] if last_ts else {}), "result": last_ts["result"]} if last_ts else None, len(ctx["ts_chronic"])),
                  "since": _streak_start(ts, ("FAILED", "STOPPED_EARLY")) if ts_state in ("ATTENTION", "DOWN") else None})

    # ----- GDELT
    gd = ctx["gdelt"]
    statuses = {"daily_ingestion": status_engine.compute_pipeline_status("gdelt.daily_ingestion", gd["daily_ingestion"])}
    gstate = narrative.pipeline_state(status_engine.aggregate_source_status(statuses))
    daily = n["daily"]
    last_d = daily[-1] if daily else None
    sched = ctx["sched_state"] or {}
    stuck = bool(sched.get("available") and (sched.get("consecutive_failures") or 0) >= 3)
    last_fin = next((r for r in reversed(daily) if r["result"] != "RUNNING"), last_d)
    reason = narrative.plain_error(((last_fin or {}).get("raw") or {}).get("embed_error")) or narrative.plain_error((((last_fin or {}).get("raw") or {}).get("blocked_reasons") or [None])[0])
    subs = []
    for key, label, runs in (("gdelt_hourly", "Hourly download, scrape and index", daily),):
        last = runs[-1] if runs else None
        st = statuses["daily_ingestion"]
        subs.append({"key": key, "name": label, "state": narrative.pipeline_state(st["status"]), "result": last["result"] if last else None,
                     "result_label": last["result_label"] if last else None, "last_run_id": last["id"] if last else None, "started_at": last["started_at"] if last else None})
    cards.append({"source": "gdelt", "name": SOURCE_NAMES["gdelt"], "state": gstate, "last_run": _public(last_d) if last_d else None,
                  "next_run_at": statuses["daily_ingestion"].get("next_expected_run"), "strip": _strip(daily, STRIP_RUNS["gdelt"]),
                  "strip_note": f"last {min(len(daily), STRIP_RUNS['gdelt'])} hourly runs", "data": _data_block("GDELT articles", ctx["arrival"].get("gdelt")), "pipelines": subs,
                  "sentence": narrative.gdelt_sentence(gstate, last_fin["raw"] if last_fin else None, last_fin["failed_step"] if last_fin else None, reason, sched.get("windows_behind"), stuck),
                  "since": _streak_start(daily, ("FAILED",)) if gstate in ("ATTENTION", "DOWN") else None})

    # ----- SATP
    satp = n["satp"]
    sstatuses = {k: status_engine.compute_pipeline_status(f"satp.{k}", ctx["satp"].get(k, [])) for k in SATP_KEYS}
    sstate = narrative.pipeline_state(status_engine.aggregate_source_status(sstatuses))
    lasts = {k: v[-1] for k, v in satp.items() if v}
    problems = sum(1 for r in lasts.values() if r["result"] in ("FAILED", "COMPLETE_WITH_ISSUES"))
    rows_new = sum((r["raw"].get("rows_new") or 0) for r in lasts.values())
    newest = max(lasts.values(), key=lambda r: r["started_at"] or "", default=None)
    days: dict[str, list[dict]] = {}
    for runs in satp.values():
        for r in runs:
            days.setdefault((r["started_at"] or "")[:10], []).append(r)
    strip = []
    for day in sorted(days)[-14:]:
        w = max(days[day], key=lambda r: narrative._RESULT_RANK.get(r["result"], 0))
        strip.append({"id": w["id"], "source": "satp", "result": w["result"], "label": f"{day}: {w['result_label']}", "started_at": w["started_at"]})
    cards.append({"source": "satp", "name": SOURCE_NAMES["satp"], "state": sstate, "last_run": _public(newest) if newest else None,
                  "next_run_at": next((s.get("next_expected_run") for s in sstatuses.values() if s.get("next_expected_run")), None), "strip": strip, "strip_note": "last 14 days (worst result of each day)",
                  "data": {"unit": "items", "today": None, "typical_day": None, "last_at": None, "daily": ctx["arrival"].get("satp", {}).get("daily"), "text": None, "tz": "UTC"},
                  "pipelines": [{"key": k, "name": v[-1]["pipeline_label"], "state": narrative.pipeline_state(sstatuses[k]["status"]), "result": v[-1]["result"],
                                 "result_label": v[-1]["result_label"], "last_run_id": v[-1]["id"], "started_at": v[-1]["started_at"]} for k, v in satp.items() if v],
                  "sentence": narrative.satp_sentence(0, len(lasts), rows_new, problems),
                  "since": None})

    # a pipeline that "works" but has no new data is down; open problems are counted on each card
    for c in cards:
        mine = open_by_source.get(c["source"], [])
        c["open_issues"] = len(mine)
        if c["state"] in ("WORKING", "RUNNING") and any(i["severity"] == "down" for i in mine):
            c["state"] = "DOWN"
            c["since"] = next((i["first_seen"] for i in mine if i["severity"] == "down"), None)
        c["state_label"] = narrative.STATE_LABELS[c["state"]]

    open_issues = [i for i in issues if i["state"] == "open"]
    broken = [c for c in cards if c["state"] in ("DOWN", "ATTENTION", "NOT_REPORTING")]
    if not open_issues and not broken:
        headline = {"level": "ok", "text": "Everything is working."}
    else:
        names = ", ".join(c["name"] for c in broken) or "no source is down"
        headline = {"level": "down" if any(c["state"] == "DOWN" for c in cards) else "attention",
                    "text": f"{len(open_issues)} open problem{'s' if len(open_issues) != 1 else ''}" + (f" — {names} {'is' if len(broken) == 1 else 'are'} not working properly." if broken else ".")}
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "headline": headline, "cards": cards,
            "top_issues": [{k: i[k] for k in ("id", "title", "source", "severity", "state", "first_seen", "last_seen", "runs_affected", "consecutive", "explanation")} for i in open_issues[:3]]}


# ----------------------------------- runs ----------------------------------

def list_runs(source: str | None = None, result: str | None = None, days: int = 7, limit: int = 200) -> dict:
    ctx = load()
    n = _all(ctx)
    runs = list(n["ts"]) + list(n["daily"]) + list(n["trusted"]) + [r for v in n["satp"].values() for r in v]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    runs = [r for r in runs if (r["started_at"] or "") >= cutoff and (not source or r["source"] == source) and (not result or r["result"] == result)]
    runs.sort(key=lambda r: r["started_at"] or "", reverse=True)
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "total": len(runs), "runs": [_public(r) for r in runs[:limit]]}


def _state(code: str) -> str:
    return code


def _stages_gdelt(run_id: str) -> tuple[list[dict], dict | None]:
    """Five GDELT stages from the step table (a scheduler run shows its first hourly child run)."""
    det = db_source.gdelt_run_steps(run_id)
    if not det.get("run"):
        return [], None
    head = det["run"]
    steps = det["steps"]
    if head["pipeline_name"] == "hourly_scheduler":
        child = next((c for c in det["children"] if c["pipeline_name"] == "gdelt_daily"), None)
        steps = child["steps"] if child else []
    by: dict[str, dict] = {}
    for s in steps:
        by[s["step"]] = s
    stages = []
    trusted_run = head["pipeline_name"] == "trusted_articles"
    plan = ([("scrape", "Scrape articles", ("trusted_scrape",)), ("index", "Index for search", ("trusted_opensearch",))] if trusted_run
            else [(k, lbl, names) for k, lbl, names in narrative.GDELT_STAGES])
    for key, label, names in plan:
        sub = [by[n_] for n_ in names if n_ in by]
        if not sub:
            stages.append({"key": key, "label": label, "state": "SKIPPED", "detail": "Did not run", "seconds": None, "counts": None, "error": None, "error_raw": None})
            continue
        failed = [s for s in sub if s["status"] in ("FAILED", "ERROR")]
        state = "FAILED" if failed else ("ACTIVE" if any(s["status"] == "RUNNING" for s in sub) else "DONE")
        raw_err = next((s["error"] for s in failed if s.get("error")), None)
        rc = next((s["result_counts"] for s in sub if s.get("result_counts")), None)
        rows = next((s["rows_affected"] for s in sub if s.get("rows_affected")), None)
        detail = None
        if rc and trusted_run:
            detail = f"{rc.get('DONE', 0):,} scraped · {rc.get('FAILED', 0):,} failed · {rc.get('PENDING', 0):,} no usable text"
        elif rc:      # GDELT's own scrape: URLs that could not be scraped are not shown
            detail = f"{rc.get('DONE', 0):,} scraped · {rc.get('PENDING', 0):,} no usable text"
        elif rows is not None:
            detail = f"{int(rows):,} rows"
        stages.append({"key": key, "label": label, "state": state, "detail": detail, "seconds": sum((s["seconds"] or 0) for s in sub) or None,
                       "counts": rc, "error": narrative.plain_error(raw_err), "error_raw": raw_err})
    seen_failure = False
    for st in stages:  # unrecognised technical errors should not show a vague sentence
        if st["state"] == "FAILED":
            if st["error"] and st["error"].startswith("Something unexpected"):
                st["error"] = "The retry failed too, for the same reason as the step above." if seen_failure and st["key"] == "retry" else "This step failed. The technical details have the exact error."
            seen_failure = True
    return stages, head


def build_run(source: str, run_id: str) -> dict | None:
    ctx = load()
    n = _all(ctx)
    pools = {"trusted": [n["ts"], n["trusted"]], "gdelt": [n["daily"]], "satp": list(n["satp"].values())}.get(source, [])
    run, pool = None, None
    for p in pools:
        run = next((r for r in p if r["id"] == run_id), None)
        if run:
            pool = p
            break
    stages: list[dict] = []
    articles_run = bool(run and run.get("pipeline") == "trusted_articles")      # the trusted-articles pipeline: GDELT-style steps, Trusted Source section
    if source == "gdelt" or articles_run:
        stages, head = _stages_gdelt(run_id)
        if not run and head:  # e.g. a scheduler run
            ok = str(head["status"]).upper() in ("SUCCEEDED", "SUCCESS")
            res = "COMPLETE" if ok else "FAILED"
            run = _summary("gdelt", "scheduler", "Hourly scheduler", run_id, {}, res, None, head["started_at"], head["finished_at"], _secs(head["started_at"], head["finished_at"]),
                           head.get("trigger"), None, None)
            pool = []
    if not run:
        return None
    raw = run["raw"]
    if source == "trusted" and not articles_run:
        res = run["result"]
        crawl_state = {"RUNNING": "ACTIVE", "COMPLETE": "DONE", "COMPLETE_WITH_ISSUES": "DONE", "STOPPED_EARLY": "STOPPED", "FAILED": "FAILED"}[res]
        b = run["breakdown"]
        stages = [
            {"key": "start", "label": "Start", "state": "DONE", "detail": f"trigger: {run.get('trigger') or 'schedule'}", "seconds": None, "counts": None, "error": None, "error_raw": None},
            {"key": "crawl", "label": "Crawl websites", "state": crawl_state, "seconds": run.get("duration_seconds"), "counts": None,
             "detail": f"{raw.get('sites_total', 0):,} of {b['total']:,} websites · {b['success']:,} saved · {b['empty']:,} nothing new · {b['failed']:,} failed",
             "error": narrative.plain_error(raw.get("stop_reason")) if res in ("FAILED", "STOPPED_EARLY") else None, "error_raw": raw.get("stop_reason")},
            {"key": "finish", "label": "Finish", "state": {"RUNNING": "PENDING", "STOPPED_EARLY": "STOPPED", "FAILED": "FAILED"}.get(res, "DONE"), "detail": None, "seconds": None, "counts": None, "error": None, "error_raw": None},
        ]
    elif source == "satp":
        problem = (raw.get("errors") or raw.get("warnings") or [{}])[0].get("raw")
        stages = [{"key": "extract", "label": "Extract", "state": {"COMPLETE": "DONE", "COMPLETE_WITH_ISSUES": "DONE", "FAILED": "FAILED", "RUNNING": "ACTIVE"}.get(run["result"], "DONE"),
                   "detail": f"{raw.get('rows_new', 0):,} new items", "seconds": run.get("duration_seconds"), "counts": None,
                   "error": narrative.plain_error(problem) if run["result"] != "COMPLETE" else None, "error_raw": problem}]
    where = next((s for s in stages if s["state"] in ("FAILED", "STOPPED")), None)
    ordered = [r for r in (pool or []) if r["result"] != "RUNNING"]
    prev = next((r for r in reversed(ordered) if (r["started_at"] or "") < (run["started_at"] or "")), None)
    compare = None
    if prev:
        b0, b1 = prev.get("breakdown") or {}, run.get("breakdown") or {}
        compare = {"id": prev["id"], "source": prev["source"], "result": prev["result"], "result_label": prev["result_label"], "started_at": prev["started_at"],
                   "failed_delta": (b1.get("failed", 0) - b0.get("failed", 0)) if b0 and b1 else None,
                   "duration_delta_seconds": (run["duration_seconds"] - prev["duration_seconds"]) if run.get("duration_seconds") is not None and prev.get("duration_seconds") is not None else None}
    items: dict[str, Any] = {"kind": source}
    if source == "gdelt" or articles_run:
        fb = {}
        for slot in ("scraping", "retry_scraping"):
            for k, v in ((raw.get(slot) or {}).get("failure_breakdown") or (raw.get("failure_breakdown") if slot == "scraping" else None) or {}).items():
                fb[k] = max(fb.get(k, 0), v)
        items["failure_types"] = fb
    elif source == "satp":
        items["messages"] = [{"level": lvl, "text": narrative.plain_error(x.get("raw")), "raw": x.get("raw")} for lvl, xs in (("ERROR", raw.get("errors") or []), ("WARNING", raw.get("warnings") or [])) for x in xs][:30]
    linked = [i["id"] for i in _cached("issues", 60, build_issues) if any(r["id"] == run_id for r in i["runs"])]
    return {"run": _public(run), "stages": stages, "where_stopped": {"label": where["label"], "reason": where["error"] or where.get("detail")} if where else None,
            "compare": compare, "items": items, "issue_ids": linked}
