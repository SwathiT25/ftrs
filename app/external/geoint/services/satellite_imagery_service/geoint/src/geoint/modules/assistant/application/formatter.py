"""Deterministic, code-only formatting of analytics rows -> markdown.

Source of truth for the values the user sees -- NO LLM. Adds:
  - display rounding (km2 -> 2 dp, percent -> 1 dp),
  - a labelled detail block for single-region / single-event answers,
  - a real markdown table for multi-row results,
  - a "summed over the period" disclosure whenever the answer aggregates across
    events (so users don't misread a period total as a single measurement),
  - a coordinate/approximate-date transparency line when the location was matched
    from coordinates or the date was snapped to the nearest available.

The pipeline uses this as the answer; the LLM summarizer only rephrases it and a
value check discards any drift.
"""
from __future__ import annotations

from typing import Any, Dict, List

from geoint.platform.dates import dmy


def _km2(v: Any) -> str:
    return f"{float(v):.2f}" if v is not None else "n/a"


def _pct(v: Any) -> str:
    return f"{float(v):.1f}" if v is not None else "n/a"


def _int(v: Any) -> str:
    return str(int(v)) if v is not None else "n/a"


def _place(name: Any, lat: Any = None, lon: Any = None) -> str:
    """A place name, bolded, with its coordinates appended when known -- e.g.
    `**Chuti Chang La Nearby_1** (34.5678°, 78.1234°)`. Every branch below that
    names a specific region uses this instead of a bare `**{name}**` so a
    place is never mentioned without its location. Silently drops the
    coordinate suffix (not a placeholder like "n/a") when either is missing,
    since a name-only answer already reads fine on its own -- unlike the
    numeric fields elsewhere in this module, there's no reading of "no
    coordinates" that's itself useful information to the user."""
    label = name or "The region"
    if lat is None or lon is None:
        return f"**{label}**"
    try:
        return f"**{label}** ({float(lat):.4f}°, {float(lon):.4f}°)"
    except (TypeError, ValueError):
        return f"**{label}**"


def _date(v: Any) -> str:
    """dd-mm-yyyy everywhere -- the users' convention, never the DB's ISO order.
    Accepts a date/datetime object or an ISO 'YYYY-MM-DD' string (both of which
    this module receives depending on the caller)."""
    if v is None:
        return "n/a"
    formatted = dmy(v)
    return formatted or str(v)


_RANK_COLS = [
    ("location_name", "Region", str),
    ("total_changed_km2", "Changed Area (km²)", _km2),
    ("total_area_km2", "Total Area (km²)", _km2),
    ("changed_pct", "Change %", _pct),
    ("event_count", "Events", _int),
    ("first_before_date", "First Before", _date),
    ("last_after_date", "Last After", _date),
]
_EVENT_COLS = [
    ("location_name", "Region", str),
    ("changed_km2", "Changed Area (km²)", _km2),
    ("total_area_km2", "Monitored Area (km²)", _km2),
    ("changed_pct", "Change %", _pct),
    ("before_date", "Before", _date),
    ("after_date", "After", _date),
]
_COVERAGE_COLS = [
    ("location_name", "Region", str),
    ("coverage_km2", "Coverage (km²)", _km2),
    ("shape_count", "Shapes", _int),
]
_YEAR_COLS = [
    ("year", "Year", _int),
    ("total_changed_km2", "Changed Area (km²)", _km2),
    ("changed_pct", "Change %", _pct),
    ("event_count", "Events", _int),
]
_COMPARE_COLS = [
    ("location_name", "Region", str),
    ("total_changed_km2", "Changed Area (km²)", _km2),
    ("total_area_km2", "Monitored Area (km²)", _km2),
    ("changed_pct", "Change %", _pct),
    ("event_count", "Events", _int),
]


def _table(rows: List[Dict[str, Any]], cols) -> str:
    present = [(k, h, f) for (k, h, f) in cols if any(k in r for r in rows)]
    header = "| " + " | ".join(h for _, h, _ in present) + " |"
    sep = "| " + " | ".join("---" for _ in present) + " |"
    body = ["| " + " | ".join(f(r.get(k)) for k, _, f in present) + " |" for r in rows]
    return "\n".join([header, sep] + body)


def _period_label(desc: str) -> str:
    """Extract a human period phrase from the plan description for the sum note."""
    # descriptions carry "... in 2021." / "... during 2020-2025." / "across all data."
    # or, for the ranking templates, "..., year=2021, ...".
    for marker in (" in ", " during "):
        if marker in desc:
            tail = desc.split(marker, 1)[1].rstrip(".")
            return tail
    if "year=" in desc:
        tail = desc.split("year=", 1)[1]
        # stop at the next comma/paren/period
        for stop in (",", ")", "."):
            if stop in tail:
                tail = tail.split(stop, 1)[0]
        return tail.strip()
    if "across all data" in desc:
        return "the entire record"
    return "the selected period"


def _sum_note(desc: str) -> str:
    period = _period_label(desc)
    return (f"\n\n_Note: this figure is the **sum of all detected change area** over "
            f"{period} (every change-detection event in that period added together), "
            f"not a single measurement._")


def _coord_note(notes: Dict[str, Any]) -> str:
    if not notes.get("resolved_from_coordinates"):
        return ""
    name_hint = ""
    match = notes.get("coordinate_match")
    dist = notes.get("coordinate_distance_km")
    if match == "nearest":
        return (f"\n\n_Note: the coordinates didn't fall inside a monitored area, so "
                f"the nearest one ({dist} km away) was used._")
    if match == "within-radius" and dist is not None:
        return f"\n\n_Matched to the monitored area containing that coordinate ({dist} km from its center)._"
    return name_hint


def _date_note(notes: Dict[str, Any]) -> str:
    if notes.get("date_was_snapped"):
        days = notes.get("snap_days_away")
        dist = f" ({days} day{'s' if days != 1 else ''} away)" if days is not None else ""
        # date_as_typed is the user's own words (echoed verbatim); requested_date
        # is our internal ISO parse, so it goes through _date() like any other date.
        asked = notes.get("date_as_typed") or _date(notes.get("requested_date"))
        return (f"\n\n_Note: there is no data for {asked} exactly. "
                f"The nearest available date, {_date(notes.get('snapped_date'))}{dist}, was used instead._")
    # Not snapped, but the user typed a non-ISO date we parsed -- confirm our reading
    # so an ambiguous DD-MM/MM-DD input can't silently be misunderstood.
    if notes.get("date_as_typed") and notes.get("parsed_date"):
        return (f"\n\n_(Interpreted \"{notes['date_as_typed']}\" as "
                f"{_date(notes['parsed_date'])}, day-month-year.)_")
    return ""


def render(result: Dict[str, Any], notes: Dict[str, Any] = None) -> str:
    notes = notes or {}
    intent = result.get("intent")
    rows: List[Dict[str, Any]] = result.get("rows") or []
    desc = result.get("description", "")
    is_sum = notes.get("aggregation") == "sum"
    suffix = _coord_note(notes) + _date_note(notes) + (_sum_note(desc) if is_sum else "")

    if not rows:
        base = "No matching records were found for that question."
        return base + _coord_note(notes) + _date_note(notes)

    # ---- location lookup ----
    if intent == "location_lookup":
        r = rows[0]
        return (f"The coordinate falls in **{r.get('location_name')}** "
                f"(center {r.get('center_lat')}°, {r.get('center_lon')}°)." + _coord_note(notes))

    # ---- single biggest/smallest EVENT (superlative over a period) ----
    if intent == "max_change_event":
        r = rows[0]
        sup = "largest" if "largest" in desc else "smallest"
        bits = [f"{_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))} "
                f"had the {sup} single detected change."]
        det = []
        if r.get("changed_km2") is not None:
            det.append(f"- Changed area: {_km2(r['changed_km2'])} km²")
        if r.get("event_area_km2") is not None:
            det.append(f"- Monitored area for this event: {_km2(r['event_area_km2'])} km²")
        if r.get("changed_pct") is not None:
            det.append(f"- Change percentage: {_pct(r['changed_pct'])}%")
        if r.get("before_date") is not None and r.get("after_date") is not None:
            det.append(f"- Comparison: {_date(r['before_date'])} → {_date(r['after_date'])}")
        if det:
            bits.append("\n".join(det))
        return "\n\n".join(bits) + _coord_note(notes)

    # ---- per-event ranking on a specific date (individual rows) ----
    if intent == "rank_regions_on_date":
        order_word = "highest" if "desc" in desc else "lowest"
        top = rows[0]
        lead = (f"On {_date(top.get('after_date'))}, "
                f"{_place(top.get('location_name'), top.get('center_lat'), top.get('center_lon'))} had the "
                f"{order_word} change ({_km2(top.get('changed_km2'))} km², "
                f"{_pct(top.get('changed_pct'))}%).")
        if len(rows) == 1:
            return lead + _date_note(notes) + _coord_note(notes)
        return lead + "\n\n" + _table(rows, _EVENT_COLS) + _date_note(notes) + _coord_note(notes)

    # ---- one region, one date (per-event) ----
    if intent == "region_detail_on_date":
        r = rows[0]
        s = (f"On {_date(r.get('after_date'))}, "
             f"{_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))} had "
             f"{_km2(r.get('changed_km2'))} km² of detected change "
             f"({_pct(r.get('changed_pct'))}% of {_km2(r.get('total_area_km2'))} km² monitored), "
             f"comparing {_date(r.get('before_date'))} → {_date(r.get('after_date'))}.")
        return s + _date_note(notes) + _coord_note(notes)

    # ---- zero change on a date ----
    if intent == "zero_change_on_date":
        lead = (f"{len(rows)} region{'s' if len(rows) != 1 else ''} had a comparison on "
                f"{_date(rows[0].get('after_date'))} with zero detected change:")
        items = "\n".join(f"- {_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))}" for r in rows)
        return lead + "\n\n" + items + _date_note(notes) + _coord_note(notes)

    # ---- coverage detail (one region, one date) ----
    if intent == "coverage_detail":
        r = rows[0]
        name = result.get("resolved_location_name") or r.get("location_name") or "the region"
        s = (f"{_place(name, r.get('center_lat'), r.get('center_lon'))} had "
             f"{_km2(r.get('coverage_km2'))} km² of cloud/snow coverage "
             f"on {_date(r.get('acquisition_date'))} "
             f"(across {_int(r.get('shape_count'))} preprocess shapes).")
        return s + _date_note(notes) + _coord_note(notes)

    # ---- region totals ranking (SUM over period) ----
    if intent == "rank_regions":
        order = "asc" if "(asc" in desc else "desc"
        if len(rows) == 1:
            r = rows[0]
            sup = "maximum" if order == "desc" else "least"
            bits = [f"{_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))} "
                    f"had the {sup} change."]
            det = []
            if r.get("total_changed_km2") is not None:
                det.append(f"- Changed area: {_km2(r['total_changed_km2'])} km²")
            if r.get("total_area_km2") is not None:
                det.append(f"- Total monitored area: {_km2(r['total_area_km2'])} km²")
            if r.get("changed_pct") is not None:
                det.append(f"- Change percentage: {_pct(r['changed_pct'])}%")
            if r.get("event_count") is not None:
                det.append(f"- Change-detection events: {_int(r['event_count'])}")
            if r.get("first_before_date") is not None and r.get("last_after_date") is not None:
                det.append(f"- Observed over: {_date(r['first_before_date'])} → {_date(r['last_after_date'])}")
            if det:
                bits.append("\n".join(det))
            return "\n\n".join(bits) + suffix
        top = rows[0]
        lead_word = "most" if order == "desc" else "least"
        lead = (f"{_place(top.get('location_name'), top.get('center_lat'), top.get('center_lon'))} "
                f"has the {lead_word} change "
                f"({_km2(top.get('total_changed_km2'))} km², {_pct(top.get('changed_pct'))}%).")
        return lead + "\n\n" + _table(rows, _RANK_COLS) + suffix

    if intent == "coverage_rank":
        order = "asc" if "(asc" in desc else "desc"
        top = rows[0]
        lead_word = "most" if order == "desc" else "least"
        lead = (f"{_place(top.get('location_name'), top.get('center_lat'), top.get('center_lon'))} "
                f"has the {lead_word} cloud/snow coverage "
                f"({_km2(top.get('coverage_km2'))} km²).")
        if len(rows) == 1:
            return lead
        return lead + "\n\n" + _table(rows, _COVERAGE_COLS)

    if intent == "time_aggregate":
        if rows and "year" in rows[0]:
            top = rows[0]
            lead = (f"**{_int(top.get('year'))}** had the highest change "
                    f"({_km2(top.get('total_changed_km2'))} km², {_pct(top.get('changed_pct'))}%).")
            return lead + "\n\n" + _table(rows, _YEAR_COLS) + suffix
        r = rows[0]
        base = (f"Total detected change: **{_km2(r.get('total_changed_km2'))} km²** "
                f"({_pct(r.get('changed_pct'))}%) across {_int(r.get('event_count'))} "
                f"change-detection events" + (f" over {_int(r.get('region_count'))} regions."
                if r.get('region_count') is not None else "."))
        return base + suffix

    if intent == "total_monitored_area":
        r = rows[0]
        return (
            f"The catalog contains **{_km2(r.get('total_monitored_km2'))} km²** of monitored area "
            f"across {_int(r.get('region_count'))} locations."
        )

    if intent == "compare_locations":
        if len(rows) == 1:
            r = rows[0]
            return f"Only one of the requested comparison regions has recorded change: {_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))}."
        top = rows[0]
        lead = (
            f"{_place(top.get('location_name'), top.get('center_lat'), top.get('center_lon'))} has the greater recorded change "
            f"({_km2(top.get('total_changed_km2'))} km², {_pct(top.get('changed_pct'))}%)."
        )
        return lead + "\n\n" + _table(rows, _COMPARE_COLS) + suffix

    if intent == "region_detail":
        r = rows[0]
        s = (f"{_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))} had "
             f"{_km2(r.get('total_changed_km2'))} km² of detected change "
             f"({_pct(r.get('changed_pct'))}% of {_km2(r.get('total_area_km2'))} km² monitored)")
        if r.get("event_count") is not None:
            s += f", across {_int(r.get('event_count'))} change-detection events"
        if r.get("first_before_date") is not None and r.get("last_after_date") is not None:
            s += f", observed {_date(r.get('first_before_date'))} → {_date(r.get('last_after_date'))}"
        return s + "." + suffix

    if intent == "region_trend":
        name = result.get("resolved_location_name") or "the region"
        place = _place(name, result.get("resolved_location_lat"), result.get("resolved_location_lon"))
        first, last = rows[0], rows[-1]
        direction = ("increased" if (last.get("total_changed_km2") or 0) >= (first.get("total_changed_km2") or 0)
                     else "decreased")
        lead = (f"Change in {place} {direction} from {_km2(first.get('total_changed_km2'))} km² "
                f"in {_int(first.get('year'))} to {_km2(last.get('total_changed_km2'))} km² "
                f"in {_int(last.get('year'))}.")
        note = ("\n\n_Note: each year's figure is the sum of all detected change area in that year._")
        return lead + "\n\n" + _table(rows, _YEAR_COLS) + note

    if intent == "no_change":
        lead = f"{len(rows)} region{'s' if len(rows) != 1 else ''} had no detected change:"
        items = "\n".join(f"- {_place(r.get('location_name'), r.get('center_lat'), r.get('center_lon'))}" for r in rows)
        return lead + "\n\n" + items + suffix

    if intent == "compare_periods":
        by_year = {int(r["year"]): r for r in rows if r.get("year") is not None}
        yrs = sorted(by_year)
        if len(yrs) < 2:
            lines = [f"- {y}: {_km2(by_year[y].get('total_changed_km2'))} km² "
                     f"({_pct(by_year[y].get('changed_pct'))}%)" for y in yrs]
            note = "one of the two years has no detected change on record."
            body = ("Comparison:\n" + "\n".join(lines) + f"\n\nNote: {note}") if lines else \
                   "Neither year has detected change on record."
            return body + suffix
        a, b = by_year[yrs[0]], by_year[yrs[1]]
        larger = yrs[0] if (a.get("total_changed_km2") or 0) >= (b.get("total_changed_km2") or 0) else yrs[1]
        body = (f"- **{yrs[0]}**: {_km2(a.get('total_changed_km2'))} km² ({_pct(a.get('changed_pct'))}%)\n"
                f"- **{yrs[1]}**: {_km2(b.get('total_changed_km2'))} km² ({_pct(b.get('changed_pct'))}%)\n\n"
                f"**{larger}** had the larger detected change.")
        return body + suffix

    cols = [(k, k.replace("_", " ").title(), str) for k in rows[0].keys()]
    return _table(rows, cols)
