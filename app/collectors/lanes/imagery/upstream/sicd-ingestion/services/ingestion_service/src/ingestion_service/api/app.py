"""Control API: one way to see and trigger every feed. Internal + administrators only (no business data here).

  GET  /health/live                        no token (container health check)
  GET  /health/ready                       feed states (token)
  GET  /feeds                              every feed: what it is, its options, schedule, next run, configured?, last run
  POST /feeds/{feed}/run     {options}     queue a run now -> 202 {request_id}; while one is queued or running that one is returned
  POST /feeds/{feed}/backfill?days=N       read N days back (quiet by default)
  POST /feeds/{feed}/pause | /resume       stop / allow the schedule
  GET  /requests/{id}                      what happened to a trigger (queued, running -> its run, done, cancelled)
  POST /requests/{id}/cancel
  GET  /runs, GET /runs/{id}               the run ledger, stage by stage
  POST /runs/{id}/cancel                   stop between steps (long steps stop at the next item)
  GET  /dead-letters, POST /dead-letters/{id}/retry
Every call except /health/live needs `Authorization: Bearer <INGEST_CONTROL_TOKEN>`; with no token configured nothing is allowed.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query

from ..feeds import FEED_INFO, FEED_NAMES, safe_build, sinks_of
from ..platform.config import Settings
from ..platform.errors import DeliveryError, NotConfigured
from ..runner import options as opt
from ..runner import schedule as sched
from ..runner.ledger import Ledger
from ..infrastructure.egress import Egress, EgressFailed
from ..infrastructure.nightlight import auto_state as nl_auto
from ..infrastructure.nightlight import laads as jpss_download
from ..infrastructure.nightlight import retention as nl_retention
from ..workers import osm_changeset, osm_history, osm_snapshot

import json as _json


def create_app(settings: Settings, ledger: Ledger) -> FastAPI:
    app = FastAPI(title="ingestion_service", docs_url=None, redoc_url=None)

    def authed(authorization: str = Header(default="")) -> None:
        want = settings.control_token
        got = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        if not want or not hmac.compare_digest(got.encode(), want.encode()):
            raise HTTPException(401, "control token required")

    def known(feed: str) -> str:
        if feed not in FEED_NAMES:
            raise HTTPException(404, f"unknown feed {feed!r}")
        return feed

    def describe(name: str) -> dict[str, Any]:
        info = FEED_INFO[name]
        feed, why = safe_build(name, settings)
        runs = ledger.runs(name, 1)
        last = runs[0] if runs else None
        nxt: Optional[str] = None
        default_spec = None
        if feed is not None:
            default_schedule = feed.schedule
            chosen = ledger.get_schedule(name)
            if chosen:
                try:
                    feed.schedule = sched.parse_schedule(chosen)
                except ValueError:
                    feed.schedule = default_schedule
        if feed is not None and getattr(feed.schedule, "manual", False):
            nxt = "on request"
        elif feed is not None and not ledger.is_paused(name):
            ref = ledger.last_success(name)
            nxt = feed.schedule.next_after(datetime.fromisoformat(ref)).isoformat() if ref else "due now"
        streak, streak_at = ledger.failure_streak(name)
        retry_at: Optional[str] = None
        if streak and streak_at and feed is not None and not getattr(feed.schedule, "manual", False) and not ledger.is_paused(name):
            from ..runner.feed import RETRY_CAP_S, RETRY_FIRST_S
            from datetime import timedelta
            t = datetime.fromisoformat(streak_at)
            retry_at = ((t if t.tzinfo else t.replace(tzinfo=timezone.utc)) + timedelta(seconds=min(RETRY_CAP_S, RETRY_FIRST_S * 2 ** (streak - 1)))).isoformat()
        queued = [r for r in ledger.requests(name, 5) if r["status"] in ("queued", "running")]
        if queued and queued[0].get("run_id") and last and last["run_id"] == queued[0]["run_id"]:
            queued[0] = {**queued[0], "progress": last.get("progress"), "progress_pct": last.get("progress_pct"), "stage": last.get("stage")}
        if not queued and last and last["status"] == "running":      # started by the schedule or by its own retry: nobody asked, but it is running
            queued = [{"request_id": None, "status": "running", "run_id": last["run_id"], "requested_at": last["started_at"], "taken_at": last["started_at"], "options": {}, "scheduled": True, "progress": last.get("progress"), "progress_pct": last.get("progress_pct"), "stage": last.get("stage")}]
        return {"feed": name, "kind": info["kind"], "title": info["title"], "description": info["description"], "schedule": sched.describe(feed.schedule) if feed is not None else info["schedule"], "schedule_chosen": ledger.get_schedule(name) is not None,
                "options": opt.spec_for(info.get("options")), "time_limit_s": info["time_limit_s"],
                "configured": why is None, "reason": why, "paused": ledger.is_paused(name), "next_run": nxt,
                "last_success": ledger.last_success(name), "failure_streak": streak, "retry_at": retry_at,
                "last_run": ({k: last[k] for k in ("run_id", "status", "started_at", "finished_at", "rows_in", "rows_out", "error", "progress", "progress_pct", "stage")} if last else None),
                "active_request": queued[0] if queued else None}

    def view_request(r: dict[str, Any]) -> dict[str, Any]:
        run = ledger.run(r["run_id"]) if r.get("run_id") else None
        state = r["status"] if r["status"] in ("queued", "cancelled") else (run["status"] if run else "running")
        return {**r, "state": state, "run": ({k: run[k] for k in ("run_id", "status", "started_at", "finished_at", "rows_in", "rows_out", "error", "stages", "cancel_requested")} if run else None)}

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready", dependencies=[Depends(authed)])
    def ready():
        feeds = {}
        for f in FEED_NAMES:
            d = describe(f)
            feeds[f] = {"configured": d["configured"], "reason": d["reason"], "paused": d["paused"], "last_success": d["last_success"],
                        "last_status": d["last_run"]["status"] if d["last_run"] else None}
        return {"status": "ok", "feeds": feeds}

    @app.get("/feeds", dependencies=[Depends(authed)])
    def feeds():
        return {"feeds": [describe(f) for f in FEED_NAMES]}

    @app.post("/feeds/{feed}/run", status_code=202, dependencies=[Depends(authed)])
    def run(feed: str, body: dict[str, Any] = Body(default_factory=dict), by: str = Header(default="", alias="x-requested-by")):
        known(feed)
        try:
            options = opt.validate(opt.spec_for(FEED_INFO[feed].get("options")), body.get("options") if isinstance(body, dict) else None)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        _f, why = safe_build(feed, settings)
        if why is not None:
            raise HTTPException(409, f"{feed} is not configured: {why}")
        req, already = ledger.create_request(feed, options, by[:120])
        return {**view_request(req), "already_active": already}

    @app.post("/feeds/{feed}/backfill", status_code=202, dependencies=[Depends(authed)])
    def backfill_now(feed: str, days: float = Query(30, gt=0, le=366), quiet: bool = True):
        """Read this many days back; `quiet` (default) stores the history and raises no alerts."""
        known(feed)
        _f, why = safe_build(feed, settings)
        if why is not None:
            raise HTTPException(409, f"{feed} is not configured: {why}")
        req, already = ledger.create_request(feed, {"hours": days * 24, "quiet": quiet})
        return {"queued": True, "days": days, "quiet": quiet, "already_active": already, "request_id": req["request_id"]}

    @app.post("/feeds/{feed}/run-now", status_code=202, dependencies=[Depends(authed)])
    def run_now(feed: str):
        return run(feed, {}, "")

    @app.get("/feeds/{feed}/schedule", dependencies=[Depends(authed)])
    def get_schedule(feed: str):
        """What the schedule is now: the one chosen on the Settings tab, or the default (INGEST_OSM_RUN_AT)."""
        known(feed)
        f, why = safe_build(feed, settings)
        chosen = ledger.get_schedule(feed)
        default_text = sched.describe(f.schedule) if f is not None else FEED_INFO[feed]["schedule"]
        spec = chosen or (settings.osm_run_at if feed == "osm_sync" else None)
        try:
            shown = sched.to_settings(spec) if spec else {"mode": "manual", "times": [], "every_hours": None}
            text = sched.describe(sched.parse_schedule(spec)) if spec else default_text
        except ValueError:
            shown, text = {"mode": "manual", "times": [], "every_hours": None}, default_text
        return {**shown, "chosen": chosen is not None, "text": text, "default_text": default_text, "paused": ledger.is_paused(feed)}

    @app.put("/feeds/{feed}/schedule", dependencies=[Depends(authed)])
    def put_schedule(feed: str, body: dict[str, Any] = Body(...), by: str = Header(default="", alias="x-requested-by")):
        """Choose when the feed runs by itself: {mode: manual | daily | interval, times: ["02:30","14:30"], every_hours: 6}. {mode: "default"} returns to the built-in schedule."""
        known(feed)
        if body.get("mode") == "default":
            ledger.set_schedule(feed, None, by[:120])
            return get_schedule(feed)
        try:
            spec = sched.from_settings(str(body.get("mode", "")), body.get("times"), body.get("every_hours"))
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc))
        ledger.set_schedule(feed, spec, by[:120])
        return get_schedule(feed)

    @app.post("/feeds/{feed}/pause", dependencies=[Depends(authed)])
    def pause(feed: str):
        ledger.set_paused(known(feed), True); return {"paused": True}

    @app.post("/feeds/{feed}/resume", dependencies=[Depends(authed)])
    def resume(feed: str):
        ledger.set_paused(known(feed), False); return {"paused": False}

    @app.get("/requests/{request_id}", dependencies=[Depends(authed)])
    def get_request(request_id: int):
        r = ledger.request(request_id)
        if not r:
            raise HTTPException(404, "unknown request")
        return view_request(r)

    @app.post("/requests/{request_id}/cancel", dependencies=[Depends(authed)])
    def cancel_request(request_id: int):
        what = ledger.cancel_request(request_id)
        if what == "unknown":
            raise HTTPException(404, "unknown request")
        return {"result": what}

    @app.get("/runs", dependencies=[Depends(authed)])
    def runs(feed: str | None = None, limit: int = 50):
        return {"runs": ledger.runs(known(feed) if feed else None, min(max(limit, 1), 500))}

    @app.get("/runs/{run_id}", dependencies=[Depends(authed)])
    def get_run(run_id: int):
        r = ledger.run(run_id)
        if not r:
            raise HTTPException(404, "unknown run")
        return r

    @app.post("/runs/{run_id}/cancel", dependencies=[Depends(authed)])
    def cancel_run(run_id: int):
        what = ledger.cancel_run(run_id)
        if what == "unknown":
            raise HTTPException(404, "unknown run")
        return {"result": what}

    @app.get("/dead-letters", dependencies=[Depends(authed)])
    def dead(feed: str | None = None):
        return {"dead_letters": ledger.dead_letters(feed if feed else None)}

    @app.post("/dead-letters/{dl_id}/retry", dependencies=[Depends(authed)])
    def retry_dead(dl_id: int):
        dl = ledger.dead_letter_by_id(dl_id)
        if not dl:
            raise HTTPException(404, "unknown dead letter")
        if dl["resolved_at"]:
            return {"result": "already resolved"}
        base = dl["feed"].split(":")[0]
        try:
            sink = sinks_of(known(base), settings).get(dl["feed"])
        except NotConfigured as exc:
            raise HTTPException(409, str(exc))
        if sink is None:
            raise HTTPException(409, f"no delivery target is known for {dl['feed']}")
        try:
            sink.send([{"key": dl["unit_key"], "payload": _json.loads(dl["payload_json"])}])
        except DeliveryError as exc:
            raise HTTPException(502, f"still refused: {exc}")
        ledger.mark_delivered(dl["feed"], dl["unit_key"], 0)
        ledger.resolve_dead_letter(dl_id)
        return {"result": "delivered"}

    @app.get("/nightlight/download", dependencies=[Depends(authed)])
    def nightlight_download():
        """What the NASA download did and can do: the switch, active pipeline (primary/secondary), token/login status (never secret values), data folder, and archive/manifest tables."""
        import os

        data = jpss_download.read_tables(settings.nightlight_data_dir or None)
        cred = jpss_download.credentials_status({**dict(os.environ), "INGEST_NIGHTLIGHT_PIPELINE": settings.nightlight_pipeline})
        return {"acquire_enabled": settings.nightlight_acquire, **cred, **data,
                "defaults": {"pipeline": cred["pipeline"], "aoi": list(jpss_download.DEFAULT_AOI), "mode": "all_data", "products": ["dnb", "cld", "img", "mod"], "satellites": ["NOAA20", "NOAA21"]}}

    @app.get("/nightlight/retention", dependencies=[Depends(authed)])
    def nightlight_retention(retention_days: int = Query(nl_retention.RETENTION_DAYS, ge=1, le=3650)):
        """Scan downloaded granules and processed nights by date for 90-day retention review. Never deletes anything by itself."""
        return nl_retention.scan(settings.nightlight_data_dir or None, root_dir=settings.nightlight_root or None, retention_days=retention_days)

    def _auto() -> "nl_auto.AutoState":
        return nl_auto.AutoState(settings.nightlight_state_dir or settings.nightlight_data_dir or None)

    @app.get("/nightlight/auto-pipeline", dependencies=[Depends(authed)])
    def nightlight_auto_status():
        """The scheduler of the night-light pipeline (same fields as NightLight_Live's auto-pipeline status): on / off, daily hour, per-night state, stopped nights, download history."""
        return _auto().status()

    @app.get("/nightlight/pipeline-health", dependencies=[Depends(authed)])
    def nightlight_pipeline_health():
        """Per night: files downloaded, rasters on the NAS, registered in the database, state (processed / ready / waiting / pending) and whether the scheduler would act on it (Live's pipeline health)."""
        from pathlib import Path as _P
        from ..workers import nightlight as _nl
        from ..infrastructure.nightlight.auto_state import AutoState
        data = _P(settings.nightlight_data_dir or ".")
        root = _P(settings.nightlight_root or settings.nightlight_data_dir or ".")
        try:
            known = (_nl.DuckDbKnownNights(settings.nightlight_db).get() if settings.nightlight_db else {"nights": {}})["nights"]
        except Exception:                                                  # noqa: BLE001 - the database being busy only blanks the column
            known = {}
        return _nl.pipeline_health(data, root, AutoState(settings.nightlight_state_dir or settings.nightlight_data_dir), known)

    @app.post("/nightlight/auto-pipeline/toggle", dependencies=[Depends(authed)])
    def nightlight_auto_toggle(body: dict[str, Any] = Body(...)):
        """Switch the scheduler on or off ({"enabled": true|false}). It is OFF until someone turns it on."""
        return _auto().toggle(bool(body.get("enabled")))

    @app.post("/nightlight/auto-pipeline/config", dependencies=[Depends(authed)])
    def nightlight_auto_config(body: dict[str, Any] = Body(...)):
        try:
            return _auto().configure(body.get("schedule_hour_ist"), body.get("retention_threshold_days"))
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/nightlight/auto-pipeline/stop", dependencies=[Depends(authed)])
    def nightlight_auto_stop(body: dict[str, Any] = Body(...)):
        """Leave one night alone ({"night": "YYYY-MM-DD"}) until it is resumed."""
        night = str(body.get("night") or "")
        try:
            nl_auto.datetime.strptime(night, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(422, "night must be YYYY-MM-DD")
        return _auto().stop(night)

    @app.post("/nightlight/auto-pipeline/resume", dependencies=[Depends(authed)])
    def nightlight_auto_resume(body: dict[str, Any] = Body(...)):
        return _auto().resume(str(body.get("night") or ""))

    @app.post("/nightlight/retention/decision", dependencies=[Depends(authed)])
    def nightlight_retention_decide(body: dict[str, Any] = Body(...)):
        """Record Keep or execute Delete of raw granules for one validated date."""
        try:
            return nl_retention.decide(
                settings.nightlight_data_dir or None,
                str(body.get("date") or ""),
                str(body.get("action") or ""),
                actor=str(body.get("actor") or "operator"),
                retention_days=int(body.get("retention_days") or nl_retention.RETENTION_DAYS),
                root_dir=settings.nightlight_root or None,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/nightlight/retention/decision-all", dependencies=[Depends(authed)])
    def nightlight_retention_decide_all(body: dict[str, Any] = Body(...)):
        """Apply Keep or Delete across all dates currently pending (> retention_days old)."""
        try:
            return nl_retention.decide_all(
                settings.nightlight_data_dir or None,
                str(body.get("action") or ""),
                actor=str(body.get("actor") or "operator"),
                retention_days=int(body.get("retention_days") or nl_retention.RETENTION_DAYS),
                root_dir=settings.nightlight_root or None,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/nightlight/download/test-login", dependencies=[Depends(authed)])
    def nightlight_test_login(body: "dict[str, Any] | None" = Body(default=None)):
        """Verify NASA Earthdata connectivity (Primary Bearer token CMR+NRT or Secondary earthaccess login). Downloads nothing."""
        if not settings.nightlight_acquire:
            raise HTTPException(409, "The NASA download is switched off (INGEST_NIGHTLIGHT_ACQUIRE).")
        pipe = jpss_download.normalize_pipeline(str((body or {}).get("pipeline") or settings.nightlight_pipeline or jpss_download.DEFAULT_PIPELINE))
        try:
            src = jpss_download.make_source(pipe)
            if isinstance(src, jpss_download.PrimaryTokenSource):
                ok, msg = src.test_connection()
                return {"ok": ok, "message": msg, "pipeline": pipe}
            src.login()
        except PermissionError as exc:
            return {"ok": False, "message": str(exc), "pipeline": pipe}
        except Exception as exc:  # noqa: BLE001 - the library's own errors may name the account: say only the kind of failure
            return {"ok": False, "message": f"NASA Earthdata could not be reached or refused the login ({type(exc).__name__}).", "pipeline": pipe}
        return {"ok": True, "message": "NASA Earthdata login works (Secondary earthaccess).", "pipeline": pipe}

    egress_box: dict[str, Egress] = {}

    def egress() -> Egress:
        if "e" not in egress_box:           # built on first use: a service that never answers a history question never opens this client
            egress_box["e"] = Egress(settings.egress_hosts(), settings.user_agent, settings.egress_min_interval_s, settings.egress_max_response_mb * 1024 * 1024)
        return egress_box["e"]

    @app.get("/osm/{kind}/{osm_id}/history", dependencies=[Depends(authed)])
    def osm_history_of(kind: str, osm_id: int, limit: int = Query(60, ge=1, le=200)):
        """Every version of one OSM object (newest `limit`), with tags before/after and how far a point moved. Reads OpenStreetMap through the egress allow-list."""
        try:
            return osm_history.object_history(egress(), settings.osm_api_url, kind, osm_id, limit, settings.osm_history_max_mb * 1024 * 1024)
        except osm_history.BadObject as exc:
            raise HTTPException(422, str(exc))
        except EgressFailed as exc:
            raise HTTPException(502, f"OpenStreetMap did not answer: {exc}")

    @app.get("/osm/changeset/{cs_id}", dependencies=[Depends(authed)])
    def osm_changeset_of(cs_id: int):
        """One changeset: who, editor, comment, size, discussion, and its raw osmChange XML. Reads the OSM API through the egress allow-list."""
        try:
            return osm_changeset.changeset(egress(), settings.osm_api_url, cs_id)
        except osm_history.BadObject as exc:
            raise HTTPException(422, str(exc))
        except EgressFailed as exc:
            raise HTTPException(502, f"OpenStreetMap did not answer: {exc}")

    @app.get("/osm/{kind}/{osm_id}/version/{version}", dependencies=[Depends(authed)])
    def osm_version_of(kind: str, osm_id: int, version: int):
        """The raw XML of one exact version of an object, from the OSM API (fast; no Overpass)."""
        try:
            return osm_snapshot.version_xml(egress(), settings.osm_api_url, kind, osm_id, version)
        except osm_history.BadObject as exc:
            raise HTTPException(422, str(exc))
        except EgressFailed as exc:
            raise HTTPException(502, f"OpenStreetMap did not answer: {exc}")

    @app.get("/osm/relation/{osm_id}/outline", dependencies=[Depends(authed)])
    def osm_outline_of(osm_id: int):
        """The outline + bounding box of a watched relation (one OSM API request, no Overpass)."""
        try:
            return osm_snapshot.outline(egress(), settings.osm_api_url, osm_id)
        except osm_history.BadObject as exc:
            raise HTTPException(422, str(exc))
        except EgressFailed as exc:
            raise HTTPException(502, f"OpenStreetMap did not answer: {exc}")

    @app.get("/osm/{kind}/{osm_id}/snapshot", dependencies=[Depends(authed)])
    def osm_snapshot_of(kind: str, osm_id: int, at: Optional[str] = Query(None, max_length=20), v: Optional[int] = Query(None, ge=1, le=10_000_000)):
        """One object as it was at `at` (UTC, e.g. 2025-01-31T12:00:00Z; omitted = now): its raw XML and its shape. Reads Overpass through the egress allow-list."""
        try:
            return osm_snapshot.snapshot(egress(), settings.overpass_all, kind, osm_id, at, api=settings.osm_api_url, version=v)
        except osm_history.BadObject as exc:
            raise HTTPException(422, str(exc))
        except EgressFailed as exc:
            raise HTTPException(502, f"OpenStreetMap did not answer: {exc}")

    return app
