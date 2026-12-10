"""HTTP routes of watching, mounted by api.py under /api/v1/watch (new routes only; nothing existing changes).

  GET  /status                        database path, nights / places / watched / events, last runs
  GET|PUT /settings                   thresholds (outage %, surge %, seen %, baseline days ...), validated
  GET|POST /places                    list / create a place: {name, kind: circle|bbox|point|polygon, lat, lon, radius_km | geometry, watched}
  PUT|DELETE /places/{id}             rename / switch watching on or off / delete
  GET  /places/{id}/series            the place's light night by night (mean, median, peak, Low/Average/High, seen %)
  POST /run                           judge one night ({date}) or every recent night not judged yet ({}), idempotent; {force: true} repeats
  GET  /events                        what was found (outage / surge, threat level, reviewer label)
  POST /events/{event_id}/feedback    {label: confirmed|rejected, reason, note}
  GET  /accuracy                      precision / false-alarm rate from the labels + a threshold recommendation
"""
from __future__ import annotations

import functools
from datetime import date
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db, repository, watch_engine as engine, watch_rules as rules, watch_store as store


class PlaceIn(BaseModel):
    name: str
    kind: str = "bbox"
    lat: Optional[float] = None
    lon: Optional[float] = None
    radius_km: Optional[float] = Field(default=10.0)
    geometry: Optional[dict[str, Any]] = None
    watched: bool = False


class PlacePatch(BaseModel):
    name: Optional[str] = None
    watched: Optional[bool] = None


class RunIn(BaseModel):
    date: Optional[str] = None
    force: bool = False


class FeedbackIn(BaseModel):
    label: str
    reason: Optional[str] = None
    note: Optional[str] = None
    reviewed_by: Optional[str] = None


def _day(text: Optional[str], name: str = "date") -> Optional[date]:
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise HTTPException(400, f"{name} must be YYYY-MM-DD")


def make_router(outputs_dir: Path) -> APIRouter:
    r = APIRouter(prefix="/api/v1/watch", tags=["watch"])

    def guard(fn):                                    # a missing duckdb package or a bad value gives a plain sentence, not a stack trace
        @functools.wraps(fn)
        def wrapped(*a, **k):
            try:
                return fn(*a, **k)
            except ImportError as exc:
                raise HTTPException(503, str(exc))
            except rules.BadSetting as exc:
                raise HTTPException(400, str(exc))
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        return wrapped

    def need_place(pid: int) -> dict[str, Any]:
        p = store.get_place(pid)
        if not p:
            raise HTTPException(404, f"no place {pid}")
        return p

    @r.get("/status")
    @guard
    def status() -> dict[str, Any]:
        nights = repository.list_nights()
        places = store.list_places()
        return {"database": str(db.nightlight_db_path()), "nights": len({n["date"] for n in nights}), "places": len(places), "watched": sum(p["watched"] for p in places),
                "events": len(store.list_events(limit=1000)), "settings": store.get_settings(), "recent_runs": store.recent_runs(10)}

    @r.get("/settings")
    @guard
    def get_settings() -> dict[str, Any]:
        return {"settings": store.get_settings(), "defaults": rules.DEFAULTS}

    @r.put("/settings")
    @guard
    def put_settings(patch: dict[str, Any]) -> dict[str, Any]:
        return {"settings": store.set_settings(patch)}

    @r.get("/places")
    @guard
    def places(watched_only: bool = False) -> dict[str, Any]:
        return {"places": store.list_places(watched_only)}

    @r.post("/places")
    @guard
    def create_place(body: PlaceIn) -> dict[str, Any]:
        geometry, lat, lon = store.shape_geometry(body.kind, body.lat, body.lon, body.radius_km, body.geometry)
        return store.add_place(body.name, body.kind, geometry, lat, lon, body.watched)

    @r.put("/places/{place_id}")
    @guard
    def patch_place(place_id: int, body: PlacePatch) -> dict[str, Any]:
        need_place(place_id)
        return store.update_place(place_id, body.name, body.watched)  # type: ignore[return-value]

    @r.delete("/places/{place_id}")
    @guard
    def remove_place(place_id: int) -> dict[str, Any]:
        need_place(place_id)
        return {"deleted": store.delete_place(place_id)}

    @r.get("/places/{place_id}/series")
    @guard
    def series(place_id: int, since: Optional[str] = None, until: Optional[str] = None) -> dict[str, Any]:
        p = need_place(place_id)
        return {"place": p["name"], "series": engine.place_series(p, outputs_dir, _day(since, "since"), _day(until, "until"))}

    @r.post("/run")
    @guard
    def run(body: RunIn) -> dict[str, Any]:
        d = _day(body.date)
        return engine.run_night(d, outputs_dir, body.force) if d else {"runs": engine.run_recent(outputs_dir, body.force)}

    @r.get("/events")
    @guard
    def events(place_id: Optional[int] = None, since: Optional[str] = None, limit: int = 200) -> dict[str, Any]:
        return {"events": store.list_events(place_id, _day(since, "since"), limit)}

    @r.post("/events/{event_id}/feedback")
    @guard
    def feedback(event_id: str, body: FeedbackIn) -> dict[str, Any]:
        ev = store.label_event(event_id, body.label, body.reason, body.note, body.reviewed_by)
        if not ev:
            raise HTTPException(404, f"no event {event_id}")
        return ev

    @r.get("/accuracy")
    @guard
    def accuracy() -> dict[str, Any]:
        return engine.accuracy()

    return r
