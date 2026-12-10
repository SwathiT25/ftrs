"""osm_sync: watch OpenStreetMap for edits inside the areas people draw in the app, and hand them to the owner.

Stages of one run:
  [update stages, later]  fetch_diff -> apply -> rebuild_tiles       (Part B: the OSM Live Server daily diff; `update` is None today)
   1 fetch_areas      ask the owner which areas are watched (read through its internal endpoint; this service has no database)
   2 fetch_changes    Overpass + OSM history for each area (through the egress allow-list); one failing area does not stop the others
   3 deliver_events   one unit per edited version, idempotent by key (a re-run never doubles rows)
   4 deliver_status   one unit that closes the run; the owner raises alerts from it
   5 health           optional: ends the run `partial` when an area failed or a unit could not be delivered
A back-fill (`ctx.options["quiet"]`) stores the history and raises no alerts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Protocol

from ..infrastructure.delivery.base import Deliverer, Sink
from ..platform.errors import NotConfigured
from ..runner.feed import RunContext, Stage
from ..runner.schedule import DailyAt, Schedule

NAME = "osm_sync"
# where each step sits on the 0-100 bar of one run (reading from OpenStreetMap is by far the longest step)
STAGE_START = {"fetch_diff": 0, "apply": 0, "rebuild_tiles": 0, "fetch_areas": 0, "fetch_changes": 2, "deliver_events": 86, "deliver_status": 98, "health": 99}
FETCH_FROM, FETCH_TO, DELIVER_FROM, DELIVER_TO = 2.0, 86.0, 86.0, 98.0


class WatchedAreas(Protocol):
    def areas(self) -> "list[dict[str, Any]]": ...     # [{"area_id","name","relation_id"|None,"geometry"|None,"bbox":[s,w,n,e]}]


class ChangeSource(Protocol):
    def fetch_changes(self, areas: "list[dict[str, Any]]", since: datetime, cutoff: Optional[datetime] = None) -> "tuple[list[dict[str, Any]], list[dict[str, Any]]]": ...


class UpdatePipeline(Protocol):
    """Part B (not built): apply the daily OSM diff to the Live Server data and rebuild the changed tiles."""
    def fetch_diff(self, ctx: RunContext) -> Any: ...
    def apply(self, diff: Any) -> None: ...
    def rebuild_tiles(self, diff: Any) -> None: ...


class NoAreas:
    def areas(self):
        raise NotConfigured("osm_sync cannot read the watched areas (INGEST_DELIVERY_BASE_URL is not set)")


class NoSource:
    def fetch_changes(self, areas, since, cutoff=None):
        raise NotConfigured("osm_sync has no OSM source configured")


def window_start(ctx: RunContext, last_success: Optional[str], lookback_h: float, overlap_h: float, now: Optional[datetime] = None) -> datetime:
    """From where to read. An explicit window (back-fill) wins; otherwise a little before the last success; otherwise the look-back."""
    now = now or datetime.now(timezone.utc)
    if ctx.window[0] is not None:
        return ctx.window[0]
    if last_success:
        t = datetime.fromisoformat(last_success)
        t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        return min(t - timedelta(hours=overlap_h), now)
    return now - timedelta(hours=lookback_h)


def area_window_start(ctx: RunContext, area: "dict[str, Any]", last_success: Optional[str], lookback_h: float, overlap_h: float, now: Optional[datetime] = None) -> datetime:
    """Per-area start time: an explicit window wins; otherwise that area's own `last_read` minus overlap (so a failed area in a partial run never loses its gap, and a newly added area gets the full lookback); otherwise `last_success` / look-back."""
    now = now or datetime.now(timezone.utc)
    if ctx.window[0] is not None:
        return ctx.window[0]
    if "last_read" in area:
        lr = area["last_read"]
        if lr:
            t = datetime.fromisoformat(str(lr).replace("Z", "+00:00"))
            t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
            return min(t - timedelta(hours=overlap_h), now)
        return now - timedelta(hours=lookback_h)
    return window_start(ctx, last_success, lookback_h, overlap_h, now)


def event_units(edits: "list[dict[str, Any]]", run_id: int, quiet: bool) -> "list[dict[str, Any]]":
    """One unit per (edited version, set of areas): a newly drawn area re-sends the old edits that fall inside it, once."""
    units = []
    for e in edits:
        areas = ",".join(sorted(e["area_ids"]))
        units.append({"key": f"osm:{e['type']}:{e['osm_id']}:v{e['version']}:{areas}", "payload": {**e, "run_id": run_id, "quiet": quiet}})
    return units


@dataclass
class OsmSyncFeed:
    watched: WatchedAreas
    source: ChangeSource
    events_sink: Sink            # owner: Fortress osm (stores the edits, applies the rules, raises the alerts)
    status_sink: Sink            # owner: closes the run (alerts are raised from it)
    update: Optional[UpdatePipeline] = None
    lookback_hours: float = 26.0
    overlap_hours: float = 2.0
    attempts: int = 5
    base: float = 2.0
    cap: float = 900.0
    name: str = NAME
    stage_start: "dict[str, float]" = field(default_factory=lambda: dict(STAGE_START))
    schedule: Schedule = field(default_factory=lambda: DailyAt(2, 30, 330))      # 02:30 IST

    def sinks(self) -> "dict[str, Sink]":
        return {self.name: self.events_sink, self.name + ":status": self.status_sink}

    def stages(self) -> list[Stage]:
        def fetch_areas(ctx):
            areas = self.watched.areas()
            only = ctx.options.get("area_ids")
            if only:                                  # a run for one or a few areas (a newly added area loading its own history)
                areas = [a for a in areas if a["area_id"] in set(only)]
            ctx.state["areas"] = areas
            ctx.state["failures"] = []

        def fetch_changes(ctx):
            areas = ctx.state["areas"]
            if not areas:
                ctx.state.update(edits=[], results=[])
                ctx.idle = True          # nothing is watched: this must not count as a successful read, or the next real run would start from here and skip the days in between
                return
            read_at = datetime.now(timezone.utc)
            last_succ = ctx.ledger.last_success(self.name)
            areas_with_since = [{**a, "since": area_window_start(ctx, a, last_succ, self.lookback_hours, self.overlap_hours, read_at)} for a in areas]
            since = min(a["since"] for a in areas_with_since)
            cutoff = since
            say = lambda text, frac=None: ctx.progress(text, FETCH_FROM + (FETCH_TO - FETCH_FROM) * frac if frac is not None else None)
            edits, results = (self.source.fetch_changes(areas_with_since, since, cutoff, check=ctx.check, progress=say) if getattr(self.source, "supports_check", False)
                              else self.source.fetch_changes(areas_with_since, since, cutoff))
            ctx.state.update(edits=edits, results=results, since=since, read_at=read_at)
            ctx.rows_in = len(edits)
            ctx.state["failures"] += [f"{r['area_id']}: {r['error']}" for r in results if not r["ok"]]

        def deliver_events(ctx):
            if ctx.dry_run:                          # read and report only: nothing is sent, nothing is marked delivered
                ctx.state["dry_run"] = True
                return
            quiet = bool(ctx.options.get("quiet"))
            d = Deliverer(self.name, ctx.ledger, self.events_sink, ctx.run_id, self.attempts, self.base, self.cap)
            delivered, _skipped, dead = d.deliver(event_units(ctx.state["edits"], ctx.run_id, quiet), batch_size=500,
                                                  progress=lambda done, total: ctx.progress(f"storing {done:,} of {total:,} edits", DELIVER_FROM + (DELIVER_TO - DELIVER_FROM) * done / max(1, total)))
            ctx.rows_out = delivered
            if dead:
                ctx.state["failures"].append(f"{dead} events could not be delivered (dead letters)")

        def deliver_status(ctx):
            if ctx.dry_run:
                return
            since = ctx.state.get("since")
            read_at = ctx.state.get("read_at")
            payload = {"run_id": ctx.run_id, "changes": len(ctx.state["edits"]), "quiet": bool(ctx.options.get("quiet")),
                       "since": since.isoformat() if since else None, "read_at": read_at.isoformat() if read_at else None,
                       "areas": ctx.state["results"], "failures": list(ctx.state["failures"])}
            Deliverer(self.name + ":status", ctx.ledger, self.status_sink, ctx.run_id, self.attempts, self.base, self.cap).deliver(
                [{"key": f"osm-status:{ctx.run_id}", "payload": payload}])

        def health(ctx):
            if ctx.state["failures"]:
                raise RuntimeError("; ".join(ctx.state["failures"])[:500])

        pre = []
        if self.update is not None:           # Part B: runs first and may fail without stopping the monitor
            u = self.update
            pre = [Stage("fetch_diff", lambda ctx: ctx.state.__setitem__("diff", u.fetch_diff(ctx)), required=False),
                   Stage("apply", lambda ctx: u.apply(ctx.state["diff"]), required=False),
                   Stage("rebuild_tiles", lambda ctx: u.rebuild_tiles(ctx.state["diff"]), required=False)]
        return [*pre, Stage("fetch_areas", fetch_areas), Stage("fetch_changes", fetch_changes), Stage("deliver_events", deliver_events),
                Stage("deliver_status", deliver_status), Stage("health", health, required=False)]
