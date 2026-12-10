"""Night-light use cases: register a delivered night, list nights, serve the picture, measure a place. Customer-neutral; the customer decides which places and what is an alert."""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Optional

from ..anomaly_detection import baseline, change_percent
from ..domain import BadNight, Night, ZonalStat, parse_night
from ..infrastructure import geotiff_reader, nas_paths, repository
from ..trend_analysis import series

logger = logging.getLogger("geoint.nightlight")
MAX_SERIES_NIGHTS = 800
KINDS = {"display": "display_png", "cloud": "cloud_png", "quality": "quality_png"}


def known() -> dict[str, Any]:
    """What is already registered, so the collector sends only what is new."""
    return {"nights": repository.known_versions()}


def register(units: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Validate and store delivered nights. Every unit is checked by the owner (shape, safe paths, files really there); a bad unit is reported and the rest go on."""
    stored: list[str] = []
    skipped = 0
    rejected: list[dict[str, str]] = []
    have = repository.known_versions()
    for unit in units:
        key = str((unit or {}).get("key", "?"))
        try:
            night = parse_night(unit)
            if all(have.get(night.day.isoformat(), {}).get(p.satellite) == night.version for p in night.products):
                skipped += 1
                continue
            bounds: dict[str, tuple[float, float, float, float]] = {}
            for p in night.products:
                f = nas_paths.resolve(p.tif)
                if not f.is_file():
                    raise BadNight(f"{p.tif} is not on the night-light volume")
                bounds[p.satellite] = geotiff_reader.bounds_of(f)
            for rel in (night.display_png, night.cloud_png, night.quality_png):
                if rel and not nas_paths.exists(rel):
                    raise BadNight(f"{rel} is not on the night-light volume")
            repository.upsert_night(night, bounds)
            stored.append(night.day.isoformat())
        except (BadNight, nas_paths.NotConfigured) as exc:
            rejected.append({"key": key, "error": str(exc)[:300]})
        except Exception as exc:  # noqa: BLE001 - one unreadable raster must not stop the other nights
            logger.exception("nightlight: could not register %s", key)
            rejected.append({"key": key, "error": f"{type(exc).__name__}: {exc}"[:300]})
    if stored:
        _warm_pictures(sorted(set(stored), reverse=True))
    return {"stored": sorted(set(stored)), "skipped": skipped, "rejected": rejected}


def _warm_pictures(days: list[str]) -> None:
    """Pre-build the map pictures of these nights in the background (a failure here never affects the caller)."""
    try:
        from . import raster
        raster.warm([date.fromisoformat(d) for d in days])
    except Exception:  # noqa: BLE001
        logger.exception("nightlight: could not start the picture pre-build")


def best_product(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The satellite whose picture of this night is used: the one that saw more cells; a tie goes to NOAA-21."""
    return max(rows, key=lambda r: (r["valid_cells"], r["satellite"] == "noaa21"), default=None)


def pick_product(rows: list[dict[str, Any]], satellite: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Return the requested satellite product for a night, or fall back to best_product when unspecified."""
    if satellite:
        wanted = satellite.strip().lower()
        hit = next((r for r in rows if r["satellite"].lower() == wanted), None)
        if hit is not None:
            return hit
    return best_product(rows)


def _pass_folder_complete(folder_path: Path) -> bool:
    """Return True only when a pass folder has at least one DNB and one GEO NetCDF file."""
    return any(folder_path.glob("*_dnb.nc")) and any(folder_path.glob("*_geo.nc"))


def _orbital_passes_for(day: str) -> list[dict[str, Any]]:
    """List raw orbital pass folders (`pass_XX_<date>_<HHMM>IST_<sat>`) for a night if present on NAS.

    Incomplete folders (missing either *_dnb.nc or *_geo.nc) are excluded so the UI never
    exposes unrenderable passes.
    """
    import os
    import re
    try:
        pdir = nas_paths.root() / "nights" / day[:4] / day / "passes"
        if not pdir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        pat = re.compile(r"^pass_(\d+)_(\d{4}-\d{2}-\d{2})_(\d{4})IST_([a-z0-9]+)$")
        with os.scandir(pdir) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                m = pat.match(entry.name)
                if m:
                    pno, pdate, hhmm, sat = m.groups()
                    if not _pass_folder_complete(pdir / entry.name):
                        continue
                    out.append({
                        "folder": entry.name,
                        "pass_no": int(pno),
                        "date": pdate,
                        "ist_time": f"{hhmm[:2]}:{hhmm[2:]} IST",
                        "satellite": sat.lower(),
                        "available": True,
                    })
        return sorted(out, key=lambda x: (x["date"], x["ist_time"], x["satellite"]))
    except (nas_paths.NotConfigured, OSError):
        return []


def dates(since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    """One entry per night, latest first. 'no_light' = a source night with no accepted light (cloud, moon, bad geometry), shown so a gap is never mistaken for darkness."""
    by_day: dict[str, list[dict[str, Any]]] = {}
    for r in repository.list_nights(since, until):
        by_day.setdefault(r["date"], []).append(r)
    out = []
    for day, rows in by_day.items():
        best = best_product(rows)
        has_display = any(bool(r["display_png"] and nas_paths.exists(r["display_png"])) for r in rows) or bool(best and best["valid_cells"] > 0 and nas_paths.exists(best["tif"]))
        has_cloud = any(bool(r["cloud_png"] and nas_paths.exists(r["cloud_png"])) for r in rows)
        has_quality = any(bool(r["quality_png"] and nas_paths.exists(r["quality_png"])) for r in rows)
        out.append({"date": day, "state": "accepted" if best and best["valid_cells"] > 0 else "no_light", "satellites": sorted(r["satellite"] for r in rows),
                    "used_satellite": best["satellite"] if best else None, "valid_cells": best["valid_cells"] if best else 0, "mean_radiance": best["mean_radiance"] if best else 0.0,
                    "registered_at": max((r["registered_at"] for r in rows), default=None),
                    "passes": [{"satellite": r["satellite"], "registered_at": r["registered_at"], "valid_cells": r["valid_cells"], "mean_radiance": r["mean_radiance"]} for r in sorted(rows, key=lambda r: r["registered_at"] or "")],
                    "orbital_passes": _orbital_passes_for(day),
                    "has_display": has_display, "has_cloud": has_cloud, "has_quality": has_quality})
    result = sorted(out, key=lambda d: d["date"], reverse=True)
    global _warmed_once
    if not _warmed_once and since is None and until is None:
        _warmed_once = True                                                   # once per server process: the nights already registered get their map picture built in the background
        _warm_pictures([d["date"] for d in result if d["state"] == "accepted"])
    return result


_warmed_once = False


def _first(rows: list[dict[str, Any]], key: str) -> Optional[str]:
    return next((r[key] for r in rows if r[key]), None)


def image_file(
    day: date,
    kind: str = "display",
    satellite: Optional[str] = None,
    *,
    pass_folder: Optional[str] = None,
    min_rad: float = 2.0,
    max_rad: float = 100.0,
    gamma: float = 1.0,
    pct_stretch: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
) -> Path:
    """The picture of a night or orbital pass as a file (never writes to the NAS folder)."""
    if kind not in KINDS:
        raise LookupError(f"unknown picture kind {kind!r}")
    if kind == "display" and pass_folder:
        from . import pass_product

        return pass_product.pass_display_png(
            day,
            pass_folder,
            min_rad=min_rad,
            max_rad=max_rad,
            gamma=gamma,
            pct_stretch=pct_stretch,
            cloud_mask=cloud_mask,
            moon_filter=moon_filter,
            sza_filter=sza_filter,
            vza_filter=vza_filter,
            median_filter=median_filter,
            min_neighbors=min_neighbors,
        )
    rows = repository.get_night(day)
    if not rows:
        raise LookupError(f"no night {day.isoformat()}")
    custom_render = (
        abs(min_rad - 2.0) > 1e-4
        or abs(max_rad - 100.0) > 1e-4
        or abs(gamma - 1.0) > 1e-4
        or pct_stretch
        or median_filter
        or int(min_neighbors) > 1
    )
    if satellite or (kind == "display" and custom_render):
        from . import intensity

        if kind == "display":
            return intensity.display_png(
                day,
                satellite=satellite,
                min_rad=min_rad,
                max_rad=max_rad,
                gamma=gamma,
                pct_stretch=pct_stretch,
                median_filter=median_filter,
                min_neighbors=min_neighbors,
            )
        return nas_paths.resolve(_first([r for r in rows if r["satellite"] == (satellite or "").lower()], KINDS[kind]) or "")
    rel = _first(rows, KINDS[kind])
    if rel:
        f = nas_paths.resolve(rel)
        if f.is_file():
            return f
    if kind == "display":
        from . import intensity

        return intensity.display_png(
            day,
            min_rad=min_rad,
            max_rad=max_rad,
            gamma=gamma,
            pct_stretch=pct_stretch,
            median_filter=median_filter,
            min_neighbors=min_neighbors,
        )
    raise LookupError(f"no {kind} picture for {day.isoformat()}")


def bbox(day: date, satellite: Optional[str] = None, pass_folder: Optional[str] = None) -> dict[str, Any]:
    """Footprint of the night's (or orbital pass's) picture."""
    if pass_folder:
        from . import pass_product

        return pass_product.pass_bbox(day, pass_folder)
    rows = [r for r in repository.get_night(day) if r["bounds"]]
    best = pick_product(rows, satellite)
    if not best:
        raise LookupError(f"no night {day.isoformat()}")
    b = best["bounds"]
    return {"date": day.isoformat(), "bounds": b, "coordinates": [[b["west"], b["north"]], [b["east"], b["north"]], [b["east"], b["south"]], [b["west"], b["south"]]]}


def stats_for(
    day: date,
    satellite: Optional[str] = None,
    low_max: float = 5.0,
    avg_max: float = 30.0,
    median_filter: bool = False,
    min_neighbors: int = 1,
    *,
    pass_folder: Optional[str] = None,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
) -> dict[str, Any]:
    """Return night or orbital pass statistics."""
    if pass_folder:
        from . import pass_product

        return pass_product.pass_stats(
            day,
            pass_folder,
            low_max=low_max,
            avg_max=avg_max,
            cloud_mask=cloud_mask,
            moon_filter=moon_filter,
            sza_filter=sza_filter,
            vza_filter=vza_filter,
            median_filter=median_filter,
            min_neighbors=min_neighbors,
        )
    from . import intensity

    return intensity.night_stats(day, satellite, low_max, avg_max, median_filter, min_neighbors)


def _stat_json(s: Optional[ZonalStat]) -> Optional[dict[str, Any]]:
    if s is None:
        return None
    return {"observed_cells": s.observed_cells, "total_cells": s.total_cells, "observed_percent": s.observed_percent, "mean": s.mean, "median": s.median, "p90": s.p90,
            "max": s.maximum, "sum": s.total, "low": s.low, "average": s.average, "high": s.high}


def aoi_stats(day: date, geometry: dict[str, Any], *, median_filter: bool = False, min_neighbors: int = 1) -> dict[str, Any]:
    """Measure any drawn shape on one night (nothing is stored)."""
    best = best_product(repository.get_night(day))
    if not best:
        raise LookupError(f"no night {day.isoformat()}")
    s = geotiff_reader.zonal_stat(nas_paths.resolve(best["tif"]), geometry, median_filter=median_filter, min_neighbors=min_neighbors)
    return {"date": day.isoformat(), "satellite": best["satellite"], "stat": _stat_json(s)}


def aoi_timeline(
    geometry: dict[str, Any],
    since: Optional[date] = None,
    until: Optional[date] = None,
    limit: int = 200,
    *,
    median_filter: bool = False,
    min_neighbors: int = 1,
    min_valid_percent: float = 0.0,
) -> list[dict[str, Any]]:
    """Light history of any drawn shape (nothing is stored): one point per registered night, oldest first, the newest `limit` nights."""
    out = []
    min_obs = max(0.0, min(100.0, float(min_valid_percent)))
    for d in reversed(dates(since, until)[:limit]):
        try:
            r = aoi_stats(date.fromisoformat(d["date"]), geometry, median_filter=median_filter, min_neighbors=min_neighbors)
        except Exception:  # noqa: BLE001
            logger.exception("nightlight: could not measure the shape on %s", d["date"])
            continue
        stat = r["stat"]
        if stat:
            if min_obs > 0 and float(stat.get("observed_percent") or 0.0) < min_obs:
                stat = {**stat, "mean": None, "median": None, "p90": None, "max": None, "sum": None, "below_threshold": True}
            out.append({"date": d["date"], "satellite": r["satellite"], "state": d["state"], **stat, "mean_radiance_all": d["mean_radiance"]})
    return series(out)


def stat_for_place(location_id: int, geometry: dict[str, Any], day: date, *, refresh: bool = False) -> Optional[dict[str, Any]]:
    """The numbers of one place on one night: from the table when measured before, otherwise measured now and kept (a place the raster does not cover gives None)."""
    best = best_product(repository.get_night(day))
    if not best:
        return None
    if not refresh:
        for row in repository.stats_of(location_id, day, day):
            if row["satellite"] == best["satellite"] and row["version"] == best["version"]:
                return row
    s = geotiff_reader.zonal_stat(nas_paths.resolve(best["tif"]), geometry)
    if s is None:
        return None
    repository.put_stat(location_id, day, best["satellite"], best["version"], s)
    rows = repository.stats_of(location_id, day, day)
    return next((r for r in rows if r["satellite"] == best["satellite"]), None)


def place_series(location_id: int, geometry: dict[str, Any], since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    """Light history of a place over the registered nights (measured on first ask, kept after). Nights the raster does not cover are left out; the newest MAX_SERIES_NIGHTS only."""
    days = [d for d in dates(since, until)][:MAX_SERIES_NIGHTS]
    points = []
    for d in reversed(days):
        try:
            row = stat_for_place(location_id, geometry, date.fromisoformat(d["date"]))
        except Exception:  # noqa: BLE001 - one unreadable night must not hide the others
            logger.exception("nightlight: could not measure place %s on %s", location_id, d["date"])
            continue
        if row:
            points.append({**row, "state": d["state"]})
    return series(points)


def judge(location_id: int, day: date, history_days: int = 14, minimum_nights: int = 3, min_observed_percent: float = 0.0) -> Optional[dict[str, Any]]:
    """How this night compares with the place's own recent normal (median of its earlier observed nights). None when there is not enough history or the night is not trustworthy."""
    today = next((r for r in repository.stats_of(location_id, day, day)), None)
    if not today or today["mean"] is None or today["observed_percent"] < min_observed_percent:
        return None
    from datetime import timedelta

    earlier = [r for r in repository.stats_of(location_id, day - timedelta(days=history_days), day - timedelta(days=1))
               if r["mean"] is not None and r["observed_percent"] >= min_observed_percent]
    base = baseline([r["mean"] for r in earlier], minimum_nights)
    if not base:
        return None
    return {"date": day.isoformat(), "mean": today["mean"], "baseline": round(base.value, 4), "baseline_nights": base.nights, "change_percent": change_percent(today["mean"], base.value),
            "observed_percent": today["observed_percent"]}


def storage_report() -> dict[str, Any]:
    """What the night-light volume holds, night by night: files and sizes, how old each night is. Read-only: it never deletes (retention is a decision for a person, not a job)."""
    today = date.today()
    nights: dict[str, dict[str, Any]] = {}
    for r in repository.list_nights():
        n = nights.setdefault(r["date"], {"date": r["date"], "satellites": [], "bytes": 0, "files": 0, "missing": 0, "state": "accepted"})
        n["satellites"].append(r["satellite"])
        for rel in (r["tif"], r["display_png"], r["cloud_png"], r["quality_png"], r["qa"]):
            if not rel:
                continue
            try:
                n["bytes"] += nas_paths.resolve(rel).stat().st_size
                n["files"] += 1
            except (OSError, BadNight, nas_paths.NotConfigured):
                n["missing"] += 1
        if r["valid_cells"] <= 0 and n["state"] == "accepted" and len(n["satellites"]) == 1:
            n["state"] = "no_light"
        elif r["valid_cells"] > 0:
            n["state"] = "accepted"
    rows = sorted(nights.values(), key=lambda x: x["date"], reverse=True)
    for n in rows:
        n["age_days"] = (today - date.fromisoformat(n["date"])).days
    return {"nights": rows, "total_bytes": sum(n["bytes"] for n in rows), "total_files": sum(n["files"] for n in rows), "missing_files": sum(n["missing"] for n in rows),
            "oldest": rows[-1]["date"] if rows else None, "newest": rows[0]["date"] if rows else None}
