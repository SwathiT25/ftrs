"""Deterministic router: (validated intent + params) -> a SQLPlan (+ context).

Where "the model doesn't decide anything" is enforced. The extractor proposes an
intent and params; this code:
  - resolves the location, by NAME or by COORDINATES (coords.py: DMS->decimal,
    then nearest-AOI) -- the LLM's text is never a DB key,
  - snaps a requested specific `date` to the nearest real change-event date
    (either direction),
  - chooses per-event (date) vs summed (period) templates,
  - validates params, rejecting nonsense rather than guessing.

No LLM. No SQL string building -- only calls into templates.py.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from geoint.modules.assistant.domain import templates
from geoint.modules.assistant.infrastructure.config import DBConfig
from geoint.modules.assistant.domain.coords import CoordinateParseError, parse_latlon, resolve_nearest_location
from geoint.modules.assistant.infrastructure.db import LocationNotFoundError, available_change_event_dates, resolve_location, resolve_nearest_after_date, resolve_nearest_mosaic_date
from geoint.modules.assistant.domain.regions import resolve_region_group
from geoint.modules.assistant.domain.templates import SQLPlan

logger = logging.getLogger(__name__)


class RoutingError(ValueError):
    """User-facing 'understood the shape but something's missing/uninterpretable'."""


@dataclass
class Route:
    plan: SQLPlan
    resolved_location_name: Optional[str] = None
    # So formatter.py can show a place's coordinates next to its name wherever
    # it's only known via resolved_location_name (region_trend, coverage_detail) --
    # region_detail/rank_regions/etc. get theirs straight from `rows` instead
    # (see templates.py's own center_lat/center_lon columns).
    resolved_location_lat: Optional[float] = None
    resolved_location_lon: Optional[float] = None
    # Extra context the formatter/answer can use to be transparent with the user:
    notes: Dict[str, Any] = field(default_factory=dict)


def _int(v: Any) -> Optional[int]:
    return int(v) if v is not None else None


def _float(v: Any) -> Optional[float]:
    return float(v) if v is not None else None


def _resolve_location_any(db_config: DBConfig, params: Dict[str, Any], notes: Dict[str, Any]):
    """Resolve a location from params by NAME or COORDINATES. Returns the locations
    row (dict) or raises RoutingError/LocationNotFoundError. Records a coordinate
    note (which AOI, exact vs nearest, distance) when coords were used."""
    name = (params.get("location_name") or "").strip()
    lat_raw, lon_raw = params.get("latitude"), params.get("longitude")
    if name:
        return resolve_location(db_config, name)  # may raise LocationNotFoundError
    if lat_raw is not None and lon_raw is not None:
        try:
            lat, lon = parse_latlon(lat_raw, lon_raw)
        except CoordinateParseError as exc:
            raise RoutingError(f"I couldn't read those coordinates: {exc}")
        row = resolve_nearest_location(db_config, lat, lon)
        notes["coordinate_input"] = {"lat": lat, "lon": lon}
        notes["coordinate_match"] = row.get("_match")
        notes["coordinate_distance_km"] = row.get("_distance_km")
        notes["resolved_from_coordinates"] = True
        return row
    raise RoutingError("Please name a region or give coordinates (lat/long).")


def _parse_user_date(raw: str) -> str:
    """Parse a user-typed date to ISO 'YYYY-MM-DD', deterministically (never the
    LLM). Numeric dates are read as DAY-MONTH-YEAR (the convention these users
    use), so '11-01-2021' -> 2021-01-11 (11 January), NOT 1 November. Also accepts
    already-ISO 'YYYY-MM-DD' and common textual forms ('9 Jan 2021', '9 January
    2021'). Raises RoutingError if it can't be parsed unambiguously."""
    from datetime import datetime
    s = (raw or "").strip()
    if not s:
        raise RoutingError("No date was provided.")

    # Already ISO (YYYY-MM-DD): accept as-is.
    try:
        return datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    except ValueError:
        pass

    # Numeric with separators - / . : treat as DAY-MONTH-YEAR (users' convention).
    import re
    m = re.match(r"^\s*(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\s*$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        # If the first field can't be a day (>12) but the second can, it's clearly
        # DD-MM; if the FIRST is >12 we already know it's the day. If BOTH <=12 we
        # assume DD-MM per the users' convention. If the SECOND >12 (impossible as a
        # month) the input was MM-DD-ish, so swap.
        if mo > 12 and d <= 12:
            d, mo = mo, d
        try:
            return datetime(y, mo, d).date().isoformat()
        except ValueError as exc:
            raise RoutingError(f"Invalid date {raw!r}: {exc}")

    # Textual forms: try a few explicit patterns (day-first).
    for fmt in ("%d %b %Y", "%d %B %Y", "%d %b, %Y", "%d %B, %Y",
                "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise RoutingError(
        f"I couldn't read the date {raw!r}. Please give it as dd-mm-yyyy "
        "(e.g. 11-01-2021).")


def _snap_date(db_config: DBConfig, raw_date: str, notes: Dict[str, Any],
               location_id: Optional[int] = None) -> str:
    """Parse the user's date (deterministically, dd-mm-yyyy) then snap to the
    nearest real change-event date (either direction). Records notes for both the
    parse (what the user asked, normalized) and any snap."""
    iso_date = _parse_user_date(raw_date)          # deterministic, never the LLM
    notes["parsed_date"] = iso_date
    if iso_date != raw_date:
        notes["date_as_typed"] = raw_date          # so the answer can echo the user's input
    snapped = resolve_nearest_after_date(db_config, iso_date, location_id=location_id)
    if snapped is None:
        available = available_change_event_dates(db_config, location_id=location_id)
        available_preview = ", ".join(available[:8]) if available else "none"
        raise RoutingError(
            f"No change-detection event is recorded on the requested date "
            f"{iso_date} for this region. Available event dates include: "
            f"{available_preview}."
        )
    if snapped != iso_date:
        notes["requested_date"] = iso_date
        notes["snapped_date"] = snapped
        notes["date_was_snapped"] = True
        try:
            from datetime import date
            y1, m1, d1 = map(int, iso_date.split("-"))
            y2, m2, d2 = map(int, snapped.split("-"))
            notes["snap_days_away"] = abs((date(y2, m2, d2) - date(y1, m1, d1)).days)
        except (ValueError, AttributeError):
            pass
    return snapped


def build_route(db_config: DBConfig, intent: str, params: Dict[str, Any]) -> Route:
    intent = (intent or "unknown").strip()
    notes: Dict[str, Any] = {}
    logger.debug("build_route: intent=%s params=%s", intent, params)
    date_raw = params.get("date")

    # ---- location_lookup: which AOI is at these coordinates? ----------------
    if intent == "location_lookup":
        loc = _resolve_location_any(db_config, params, notes)
        plan = templates.location_by_name(
            loc["location_id"], loc["location_name"], loc.get("center_lat"), loc.get("center_lon"))
        return Route(plan, resolved_location_name=loc["location_name"], resolved_location_lat=loc.get("center_lat"), resolved_location_lon=loc.get("center_lon"), notes=notes)

    # ---- rank_regions: per-event on a date, else summed over period ---------
    if intent == "rank_regions":
        order = params.get("order") or "desc"
        limit = _int(params.get("limit"))
        min_area = _float(params.get("min_area_km2"))
        min_pct = _float(params.get("min_pct"))
        superlative = bool(params.get("superlative"))
        has_threshold = min_area is not None or min_pct is not None

        if date_raw:  # per-event (individual rows) on a specific date
            snapped = _snap_date(db_config, date_raw, notes)
            # A singular superlative ON A DATE = the single biggest event that day.
            eff_limit = 1 if (superlative and limit is None and not has_threshold) else limit
            plan = templates.rank_regions_on_date(
                snapped, order=order, limit=eff_limit, min_area_km2=min_area, min_pct=min_pct)
            notes["aggregation"] = "individual"
            return Route(plan, notes=notes)

        year = _int(params.get("year"))
        month = _int(params.get("month"))
        group = resolve_region_group(params.get("region_group"))
        if params.get("region_group") and group is None:
            raise RoutingError(
                f"I don't have a configured geographic group named {params.get('region_group')!r}."
            )
        # Superlative rule (period mode):
        #   - with a YEAR/period  -> region with the biggest SUMMED total (rank_regions,
        #     limit=1), WITH the sum-disclosure note.
        #   - with NO time qualifier at all -> the single biggest change EVENT
        #     (max_change_event), which is one real row, not a sum.
        if superlative and limit is None and not has_threshold:
            if year is not None or month is not None or group is not None:
                plan = templates.rank_regions(
                    order=order, limit=1, year=year, month=month, bbox=group
                )
                notes["aggregation"] = "sum"
                return Route(plan, notes=notes)
            plan = templates.max_change_event(order=order)
            notes["aggregation"] = "individual"  # single event, not a sum
            return Route(plan, notes=notes)

        # A ranking request without an explicit N is still a ranking, not an
        # instruction to send the entire catalog to the summarizer.  Keep the
        # result useful and bounded; superlatives above remain one row.
        if limit is None:
            limit = 5
        plan = templates.rank_regions(
            order=order, limit=limit, year=year, month=month,
            min_area_km2=min_area, min_pct=min_pct, bbox=group,
        )
        notes["aggregation"] = "sum"
        return Route(plan, notes=notes)

    if intent == "time_aggregate":
        plan = templates.time_aggregate(year=_int(params.get("year")),
                                        group_by_year=bool(params.get("group_by_year")))
        notes["aggregation"] = "sum"
        return Route(plan, notes=notes)

    if intent == "total_monitored_area":
        return Route(templates.total_monitored_area(), notes=notes)

    if intent == "compare_locations":
        name_a = (params.get("location_a") or "").strip()
        name_b = (params.get("location_b") or "").strip()
        if not name_a or not name_b:
            raise RoutingError("Please name both regions to compare.")
        loc_a = resolve_location(db_config, name_a)
        loc_b = resolve_location(db_config, name_b)
        if int(loc_a["location_id"]) == int(loc_b["location_id"]):
            raise RoutingError("The two comparison regions resolved to the same location. Please name two distinct regions.")
        plan = templates.compare_locations(
            loc_a["location_id"], loc_a["location_name"],
            loc_b["location_id"], loc_b["location_name"],
            year=_int(params.get("year")),
        )
        notes["aggregation"] = "sum"
        return Route(plan, notes=notes)

    if intent == "region_detail":
        loc = _resolve_location_any(db_config, params, notes)
        if date_raw:
            snapped = _snap_date(db_config, date_raw, notes, location_id=loc["location_id"])
            plan = templates.rank_regions_on_date(snapped, order="desc")
            # scope to this one region by wrapping: reuse per-event on date but the
            # generic template ranks all; instead use a region+date via coverage-free path.
            plan = templates.region_detail_on_date(loc["location_id"], loc["location_name"], snapped)
            notes["aggregation"] = "individual"
            return Route(plan, resolved_location_name=loc["location_name"], resolved_location_lat=loc.get("center_lat"), resolved_location_lon=loc.get("center_lon"), notes=notes)
        plan = templates.region_detail(loc["location_id"], loc["location_name"],
                                       year=_int(params.get("year")))
        notes["aggregation"] = "sum"
        return Route(plan, resolved_location_name=loc["location_name"], resolved_location_lat=loc.get("center_lat"), resolved_location_lon=loc.get("center_lon"), notes=notes)

    if intent == "region_trend":
        loc = _resolve_location_any(db_config, params, notes)
        plan = templates.region_trend(loc["location_id"], loc["location_name"],
                                       year_from=_int(params.get("year_from")),
                                       year_to=_int(params.get("year_to")))
        notes["aggregation"] = "sum"
        return Route(plan, resolved_location_name=loc["location_name"], resolved_location_lat=loc.get("center_lat"), resolved_location_lon=loc.get("center_lon"), notes=notes)

    if intent == "no_change":
        plan = templates.no_change(year=_int(params.get("year")),
                                   year_from=_int(params.get("year_from")),
                                   year_to=_int(params.get("year_to")))
        notes["aggregation"] = "sum"
        return Route(plan, notes=notes)

    if intent == "zero_on_date":
        if not date_raw:
            raise RoutingError("Which date? e.g. 'zero detected change on 11-01-2021'.")
        snapped = _snap_date(db_config, date_raw, notes)
        plan = templates.zero_change_on_date(snapped)
        notes["aggregation"] = "individual"
        return Route(plan, notes=notes)

    if intent == "compare_periods":
        ya, yb = _int(params.get("year_a")), _int(params.get("year_b"))
        if ya is None or yb is None:
            raise RoutingError(
                "To compare, I need two specific years, e.g. 'compare change between 2021 and 2025'.")
        plan = templates.compare_periods(ya, yb)
        notes["aggregation"] = "sum"
        return Route(plan, notes=notes)

    if intent == "coverage_rank":
        limit = _int(params.get("limit"))
        if limit is None:
            limit = 5
        plan = templates.coverage_rank(order=params.get("order") or "desc",
                                       limit=limit)
        return Route(plan, notes=notes)

    if intent == "coverage_detail":
        loc = _resolve_location_any(db_config, params, notes)
        if not date_raw:
            raise RoutingError("Which date? e.g. 'cloud/snow coverage on 09-01-2026 for Rudok Camp'.")
        # Coverage is tied to mosaics, so snap against that region's mosaic dates.
        iso_date = _parse_user_date(date_raw)
        notes["parsed_date"] = iso_date
        if iso_date != date_raw:
            notes["date_as_typed"] = date_raw
        snapped = resolve_nearest_mosaic_date(db_config, iso_date, loc["location_id"])
        if snapped is None:
            raise RoutingError(f"No imagery for {loc['location_name']!r} to match {date_raw!r}.")
        if snapped != iso_date:
            notes["requested_date"] = iso_date
            notes["snapped_date"] = snapped
            notes["date_was_snapped"] = True
            try:
                from datetime import date as _d
                y1, m1, d1 = map(int, iso_date.split("-"))
                y2, m2, d2 = map(int, snapped.split("-"))
                notes["snap_days_away"] = abs((_d(y2, m2, d2) - _d(y1, m1, d1)).days)
            except (ValueError, AttributeError):
                pass
        plan = templates.coverage_detail(loc["location_id"], loc["location_name"], snapped)
        return Route(plan, resolved_location_name=loc["location_name"], resolved_location_lat=loc.get("center_lat"), resolved_location_lon=loc.get("center_lon"), notes=notes)

    raise RoutingError(
        "I couldn't map that to a supported analytics question. I can rank regions "
        "by change (over a period or on a date), total change over a year, a single "
        "region's change or trend, regions with no change, compare two years, rank or "
        "look up cloud/snow coverage, or find the location at a coordinate.")
