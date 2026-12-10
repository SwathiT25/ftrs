"""Measure a place on a night, judge it against its own normal, and record what it finds: the part of Fotress's night-light monitoring that the ui did not have.

  measure   the cells whose centre is inside the place (windowed read of the night's GeoTIFF; the whole 21600 x 37200 grid is never loaded): mean, median, p90, peak, sum, Low / Average / High
            counts, and "seen %" = cells with usable light / all cells of the place
  judge     the night's mean against the median of the place's earlier observed nights (watch_rules.judge / evaluate): outage or surge
  run       every watched place for one night, idempotent (one run per night and version, one event per place, night and rule); a night older than `alert_recent_days` is history:
            its numbers and events are stored but nothing is raised
Nights come from the night-light database (filled from the files on disk by index.py); the satellite that saw more cells represents a night (a tie goes to NOAA-21, the Fotress rule).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from . import bridge, index, repository, watch_rules as rules, watch_store as store

log = logging.getLogger(__name__)
MAX_SERIES_NIGHTS = 400


def zonal_stat(path: Path, geometry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Statistics of the cells inside a GeoJSON Polygon / MultiPolygon / Point; None when the shape does not touch the raster. A shape smaller than one cell is measured by the cell under its centre."""
    import numpy as np
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.windows import Window, from_bounds
    from shapely.geometry import shape

    shp = shape(geometry)
    if shp.is_empty:
        return None
    data = inside = None
    with rasterio.open(path) as src:
        b = src.bounds
        west, south, east, north = shp.bounds
        if east < b.left or west > b.right or north < b.bottom or south > b.top:
            return None
        full = Window(0, 0, src.width, src.height)
        if shp.geom_type not in ("Point", "MultiPoint"):
            w = from_bounds(max(west, b.left), max(south, b.bottom), min(east, b.right), min(north, b.top), transform=src.transform)
            win = Window(int(np.floor(w.col_off)), int(np.floor(w.row_off)), max(1, int(np.ceil(w.width))) + 1, max(1, int(np.ceil(w.height))) + 1).intersection(full)
            data = src.read(1, window=win, masked=False).astype("float64")
            inside = ~geometry_mask([geometry], out_shape=data.shape, transform=src.window_transform(win), all_touched=False)
        if inside is None or not inside.any():                     # a point, or a shape smaller than one cell
            c = shp.representative_point()
            row, col = src.index(c.x, c.y)
            if not (0 <= row < src.height and 0 <= col < src.width):
                return None
            data = src.read(1, window=Window(col, row, 1, 1), masked=False).astype("float64")
            inside = np.ones_like(data, dtype=bool)
    total = int(inside.sum())
    vals = data[inside]
    ok = vals[np.isfinite(vals) & (vals >= rules.VALID_MIN)]
    if ok.size == 0:
        return {"observed_cells": 0, "total_cells": total, "mean": None, "median": None, "p90": None, "max": None, "sum": None, "low": 0, "average": 0, "high": 0}
    return {"observed_cells": int(ok.size), "total_cells": total, "mean": float(ok.mean()), "median": float(np.median(ok)), "p90": float(np.percentile(ok, 90)), "max": float(ok.max()),
            "sum": float(ok.sum()), "low": int((ok < rules.LOW_MAX).sum()), "average": int(((ok >= rules.LOW_MAX) & (ok < rules.AVERAGE_MAX)).sum()), "high": int((ok >= rules.AVERAGE_MAX).sum())}


def _best(day: date) -> Optional[dict[str, Any]]:
    return repository.best_product(repository.get_night(day))


def stat_row(place: dict[str, Any], day: date, outputs_dir: Path, refresh: bool = False) -> Optional[dict[str, Any]]:
    """The place's numbers on a night: from the table when measured before (same satellite and file version), otherwise measured now and kept. None when the night is not registered,
    its file is gone, or the place is outside the raster."""
    best = _best(day)
    if not best:
        return None
    if not refresh:
        for r in store.stats_of(place["id"], day, day):
            if r["satellite"] == best["satellite"] and r["version"] == best["version"]:
                return r
    f = index.resolve_stored(best["tif"], outputs_dir)
    if not f.is_file() or f.stat().st_size == 0:
        return None
    s = zonal_stat(f, place["geometry"])
    if s is None:
        return None
    store.put_stat(place["id"], day, best["satellite"], best["version"], s)
    return next((r for r in store.stats_of(place["id"], day, day) if r["satellite"] == best["satellite"]), None)


def _registered_days(since: date, until: date) -> list[date]:
    return sorted({date.fromisoformat(r["date"]) for r in repository.list_nights(since, until)})


def judge_place(place: dict[str, Any], day: date, outputs_dir: Path, s: dict[str, Any]) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """(today's stat row, judgement). The earlier nights of the baseline window are measured on demand (and kept), so a first run has history to compare against."""
    today = stat_row(place, day, outputs_dir)
    earlier = [r for d in _registered_days(day - timedelta(days=int(s["baseline_days"])), day - timedelta(days=1)) if (r := stat_row(place, d, outputs_dir))]
    return today, rules.judge(today, earlier, s)


def run_night(day: date, outputs_dir: Path, force: bool = False, today: Optional[date] = None) -> dict[str, Any]:
    """Judge every watched place for one night. Safe to repeat (see the module note). Returns {date, status, quiet, places_checked, new_events, events: [...], skipped: reason}."""
    outputs_dir = Path(outputs_dir)
    bridge.refresh(outputs_dir, force=True)                           # register what is new on disk first
    s = store.get_settings()
    out: dict[str, Any] = {"date": day.isoformat(), "status": "skipped", "quiet": False, "places_checked": 0, "new_events": 0, "events": []}
    if not s["enabled"]:
        return {**out, "reason": "monitoring is switched off (settings.enabled)"}
    best = _best(day)
    if not best:
        return {**out, "reason": f"no night {day.isoformat()} is registered"}
    quiet = ((today or date.today()) - day).days > int(s["alert_recent_days"])
    run_id, created = store.begin_run(day, best["version"], quiet, force)
    if not created:
        return {**out, "reason": "this night was already judged (use force to repeat it)", "run_id": run_id}
    places = store.list_places(watched_only=True)
    raised, checked = 0, 0
    try:
        for p in places:
            try:
                row, j = judge_place(p, day, outputs_dir, s)
            except Exception:  # noqa: BLE001 - one unreadable place must not stop the others
                log.exception("watch: could not judge place %s on %s", p["id"], day)
                continue
            checked += 1
            for v in rules.evaluate(j, s):
                level = rules.classify_level(v.rule, j["mean"], j["baseline"], j.get("max"), j["change_percent"], store.prior_alerts(p["id"], day, v.rule))
                if store.add_event(run_id, p["id"], day, v.rule, j, level, v.text):
                    out["events"].append({"place": p["name"], "place_id": p["id"], "rule": v.rule, "level": level, "change_percent": j["change_percent"], "message": v.text})
        raised = 0 if quiet else len(out["events"])
        store.finish_run(run_id, "completed", checked, raised)
    except Exception as exc:  # noqa: BLE001
        store.finish_run(run_id, "failed", checked, 0, f"{type(exc).__name__}: {exc}"[:300])
        raise
    return {**out, "status": "completed", "quiet": quiet, "places_checked": checked, "new_events": len(out["events"]), "alerts_raised": raised, "run_id": run_id}


def run_recent(outputs_dir: Path, force: bool = False, today: Optional[date] = None) -> list[dict[str, Any]]:
    """Judge every registered night inside the alert window that was not judged yet, oldest first (what a scheduled job calls after new nights arrive)."""
    s = store.get_settings()
    t = today or date.today()
    bridge.refresh(Path(outputs_dir), force=True)
    days = _registered_days(t - timedelta(days=int(s["alert_recent_days"])), t)
    return [run_night(d, outputs_dir, force, t) for d in days]


def place_series(place: dict[str, Any], outputs_dir: Path, since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    """Light history of a place over the registered nights, oldest first (measured on first ask, kept after). A night the place was barely seen on is returned with its seen % so a gap is never read as darkness."""
    bridge.refresh(Path(outputs_dir))
    days = _registered_days(since or date(2000, 1, 1), until or date(2100, 1, 1))[-MAX_SERIES_NIGHTS:]
    out = []
    for d in days:
        try:
            r = stat_row(place, d, Path(outputs_dir))
        except Exception:  # noqa: BLE001
            log.exception("watch: could not measure place %s on %s", place["id"], d)
            continue
        if r:
            out.append(r)
    return out


def accuracy() -> dict[str, Any]:
    """How well the raised events held up under review, plus a threshold recommendation (see watch_rules.accuracy_review)."""
    return rules.accuracy_review(store.list_events(limit=1000), store.labelled_events(), store.get_settings())
