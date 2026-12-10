"""Certified, parameterised, bounded read-only SQL tools (Class A, zero LLM).

Every tool issues at most 2 data SELECTs through ``conn.fetch`` using ``$n`` bind
parameters only (column names come from fixed constants, never from user text).
Tools return a ``ToolResult`` with Markdown text; they never raise for "no rows".
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .classifier import IST, MAX_HISTORY_DAYS, Entity, Plan

LIVE_WINDOW = timedelta(minutes=15)  # freshness threshold (plan §13)
ANOMALY_LIMIT = 50
HISTORY_LIMIT = 50
PRED_LIMIT = 20
CANDIDATE_LIMIT = 5
EMERGENCY_SQUAWKS = ["7500", "7600", "7700"]

# --- certified SQL -----------------------------------------------------------
_WM_CTE = "WITH w AS (SELECT max(updated_at) AS wm FROM tactical_flights)"

SQL_FLEET = """
SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm,
  count(*) FILTER (WHERE updated_at >= $1) AS live_total,
  count(*) FILTER (WHERE updated_at >= $1 AND aircraft_category = 'Military') AS live_military,
  count(*) FILTER (WHERE updated_at >= $1 AND aircraft_category = 'Private') AS live_private,
  count(*) FILTER (WHERE updated_at >= $1 AND aircraft_category = 'UAV') AS live_uav,
  count(*) FILTER (WHERE updated_at >= $1 AND aircraft_category = 'Other') AS live_other,
  count(*) FILTER (WHERE updated_at >= $1 AND (aircraft_category IS NULL OR aircraft_category IN ('', 'Unknown'))) AS live_unknown,
  count(*) FILTER (WHERE updated_at >= $1 AND aircraft_subcategory = 'Helicopter') AS live_helicopter,
  count(*) FILTER (WHERE updated_at >= $1 AND "timestamp" >= $1) AS live_obs_fresh,
  count(*) AS rows_24h
FROM tactical_flights
WHERE updated_at >= $2
"""

_STATUS_COLS = """hex, callsign, registration, aircraft_type, aircraft_model, aircraft_category, aircraft_subcategory,
       category, reg_country, lat, lon, alt_baro, alt_geom, ground_speed, heading, vertical_rate, squawk, emergency,
       origin_airport_icao, destination_airport_icao, "timestamp", updated_at"""
# fixed (column, SQL) pairs: the column name is a constant selected by entity.kind
_LIVE_LOOKUP = {
    "hex": f"SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm, {_STATUS_COLS} FROM tactical_flights WHERE hex = ANY($1::text[]) ORDER BY updated_at DESC LIMIT {CANDIDATE_LIMIT}",
    "stored_identifier": f"SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm, {_STATUS_COLS} FROM tactical_flights WHERE hex = ANY($1::text[]) ORDER BY updated_at DESC LIMIT {CANDIDATE_LIMIT}",
    "hex_or_callsign": f"SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm, {_STATUS_COLS} FROM tactical_flights WHERE hex = ANY($1::text[]) OR callsign = ANY($1::text[]) ORDER BY updated_at DESC LIMIT {CANDIDATE_LIMIT}",
    "callsign": f"SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm, {_STATUS_COLS} FROM tactical_flights WHERE callsign = ANY($1::text[]) ORDER BY updated_at DESC LIMIT {CANDIDATE_LIMIT}",
    "registration": f"SELECT (SELECT max(updated_at) FROM tactical_flights) AS wm, {_STATUS_COLS} FROM tactical_flights WHERE registration = ANY($1::text[]) ORDER BY updated_at DESC LIMIT {CANDIDATE_LIMIT}",
}
_HIST_COLS = _STATUS_COLS.replace("updated_at", "NULL::timestamptz AS updated_at")
_HIST_CS = "SELECT " + _HIST_COLS + ' FROM tactical_flight_history WHERE callsign = {c} ORDER BY "timestamp" DESC LIMIT 1'
_HIST_LAST = {
    "hex": f'SELECT {_HIST_COLS} FROM tactical_flight_history WHERE hex = ANY($1::text[]) ORDER BY "timestamp" DESC LIMIT 1',
    "stored_identifier": f'SELECT {_HIST_COLS} FROM tactical_flight_history WHERE hex = ANY($1::text[]) ORDER BY "timestamp" DESC LIMIT 1',
    "hex_or_callsign": None,
    "callsign": "SELECT * FROM ((" + _HIST_CS.format(c="$1") + ") UNION ALL (" + _HIST_CS.format(c="$2") + ")) u ORDER BY \"timestamp\" DESC LIMIT 1",
    "registration": None,  # no index on history.registration: never scan it
}

SQL_HISTORY = f"""
SELECT ("timestamp" AT TIME ZONE 'Asia/Kolkata')::date AS day_ist,
       count(*) AS observations, min("timestamp") AS first_seen, max("timestamp") AS last_seen,
       min(NULLIF(alt_geom, 0)) AS min_alt_ft, max(alt_geom) AS max_alt_ft, max(ground_speed) AS max_speed_kts,
       (array_agg(DISTINCT callsign) FILTER (WHERE callsign IS NOT NULL AND callsign <> ''))[1:5] AS callsigns,
       count(*) OVER () AS total_days
FROM tactical_flight_history
WHERE hex = ANY($1::text[]) AND "timestamp" >= $2 AND "timestamp" < $3
GROUP BY 1 ORDER BY 1 DESC LIMIT {HISTORY_LIMIT}
"""

_ANOM_COLS = "id, hex, callsign, registration, anomaly_type, severity_level, description, rule_triggered, detected_at, alert_status"
_ANOM_FILTER = {
    None: "",
    "hex": "AND hex = ANY($3::text[])",
    "callsign": "AND callsign = ANY($3::text[])",
    "registration": "AND registration = ANY($3::text[])",
}


def sql_anomalies(kind: Optional[str]) -> str:
    return f"""
WITH w AS (SELECT max(detected_at) AS wm FROM flight_anomalies)
SELECT w.wm, a.* FROM w LEFT JOIN LATERAL (
  SELECT {_ANOM_COLS}, count(*) OVER () AS total
  FROM flight_anomalies
  WHERE detected_at >= $1 AND detected_at < $2 {_ANOM_FILTER[kind]}
  ORDER BY detected_at DESC LIMIT {ANOMALY_LIMIT}) a ON true
"""


SQL_POL = """
SELECT hex, standard_weekdays, typical_departure_hours, min_cruise_altitude, max_cruise_altitude,
       frequent_routes, spatial_corridors, last_profiled_at
FROM pol_aircraft_profiles WHERE hex = ANY($1::text[]) LIMIT 1
"""
SQL_PRED = f"""
SELECT hex, callsign, prediction_generated_at, model_run_tag, horizon_minutes, source_timestamp,
       current_lat, current_lon, predicted_lat, predicted_lon
FROM tactical_flight_predictions WHERE hex = ANY($1::text[])
ORDER BY prediction_generated_at DESC NULLS LAST LIMIT {PRED_LIMIT}
"""
SQL_ANOMALY_CONTEXT = """
SELECT (SELECT count(*) FROM flight_anomalies) AS stored_total,
       (SELECT count(*) FROM tactical_flights
         WHERE updated_at >= $1 AND updated_at < $2 AND squawk = ANY($3::text[])) AS live_squawks
"""

SQL_EMERGENCY = f"""
{_WM_CTE}
SELECT w.wm, a.* FROM w LEFT JOIN LATERAL (
  SELECT hex, callsign, registration, aircraft_category, squawk, emergency, lat, lon, alt_baro, alt_geom,
         ground_speed, updated_at, count(*) OVER () AS total
  FROM tactical_flights WHERE updated_at >= $1 AND squawk = ANY($2::text[])
  ORDER BY updated_at DESC LIMIT {ANOMALY_LIMIT}) a ON true
"""


@dataclass
class ToolResult:
    tool: str
    text: str
    rows: int = 0
    truncated: bool = False


# --- formatting helpers ------------------------------------------------------
_CTRL = re.compile(r"[\x00-\x1f\x7f|`*_<>\[\]]")


def md(v: Any, limit: int = 120) -> str:
    """Render untrusted DB text safely inside Markdown tables/lines."""
    if v is None or v == "":
        return "-"
    s = _CTRL.sub(" ", str(v)).strip()
    return (s[:limit] + "...") if len(s) > limit else (s or "-")


def ts(dt: Optional[datetime]) -> str:
    """Display time in IST (the product's display zone); every chatbot answer shows IST only."""
    if dt is None:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def ago(dt: datetime, as_of: datetime) -> str:
    secs = int((as_of - (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))).total_seconds())
    if secs < 0:
        secs = 0
    if secs < 90:
        return f"{secs}s"
    if secs < 5400:
        return f"{secs // 60} min"
    if secs < 172800:
        return f"{secs // 3600} h"
    return f"{secs // 86400} d"


def category_of(row: Any) -> str:
    c = row["aircraft_category"] if row["aircraft_category"] not in (None, "") else None
    return md(c) if c else "Unknown"


def feed_line(wm: Optional[datetime], as_of: datetime, source: str = "tactical_flights") -> str:
    if wm is None:
        return f"Source `{source}` as of {ts(as_of)}: no rows, the live source is empty or unavailable."
    base = f"Source `{source}` as of {ts(as_of)} (newest row updated {ts(wm)}, {ago(wm, as_of)} ago)."
    if as_of - wm > LIVE_WINDOW:
        base += f" **The live feed looks stale** (newest update older than {int(LIVE_WINDOW.total_seconds() // 60)} minutes); treat values as last-known, not live."
    return base


def _entity_label(e: Entity) -> str:
    value = e.value if e.kind == "stored_identifier" else e.value.upper()
    return {"hex": "ICAO hex", "stored_identifier": "stored identifier (not validated as ICAO24)",
            "hex_or_callsign": "hex/callsign", "callsign": "callsign",
            "registration": "registration"}[e.kind] + f" `{md(value)}`"


def _num(value: Any, digits: int) -> str:
    """Round a numeric DB value for display; non-numbers pass through md()."""
    try:
        return f"{round(float(value), digits):.{digits}f}" if digits else str(round(float(value)))
    except (TypeError, ValueError):
        return md(value)


def _model_suffix(row: Any) -> str:
    model = row["aircraft_model"] or row["aircraft_type"]
    return "" if model is None or str(model).strip().lower() in ("", "unknown", "-") else f" - {md(model)}"


def _fmt_alt(row: Any) -> str:
    b, g = row["alt_baro"], row["alt_geom"]
    if b not in (None, ""):
        return f"{_num(b, 0)} ft (baro)" if str(b).lower() != "ground" else "on ground"
    return f"{_num(g, 0)} ft (geom)" if g is not None else "-"


def _json(v: Any) -> Any:
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except Exception:
            return None
    return v


# --- tools -------------------------------------------------------------------
async def get_live_fleet_summary(conn, plan: Plan, as_of: datetime) -> ToolResult:
    r = await conn.fetch(SQL_FLEET, as_of - LIVE_WINDOW, as_of - timedelta(hours=24))
    row = r[0] if r else None
    if row is None:
        return ToolResult("get_live_fleet_summary", feed_line(None, as_of))
    keymap = {"Military": "live_military", "Private": "live_private", "UAV": "live_uav",
              "Helicopter": "live_helicopter", "Unknown": "live_unknown"}
    lines = [feed_line(row["wm"], as_of), ""]
    win = "updated within the last 15 minutes"
    if plan.category:
        lines.append(f"**{row[keymap[plan.category]]}** {plan.category.lower()} aircraft {win} "
                     f"(of {row['live_total']} live; `aircraft_category` classification"
                     + (", `aircraft_subcategory` = Helicopter" if plan.category == "Helicopter" else "") + ").")
    else:
        lines.append(f"**{row['live_total']}** aircraft {win} ({row['rows_24h']} distinct aircraft updated in the last 24 hours).")
    lines.append(f"Of the {row['live_total']}, {row['live_obs_fresh']} also have a position observation timestamp within the last 15 minutes (the rest were refreshed by the ingest cycle without a newer position).")
    lines += ["", "| Category | Live now |", "|---|---|"]
    for label, k in [("Military", "live_military"), ("Private", "live_private"), ("UAV", "live_uav"),
                     ("Other", "live_other"), ("Unknown", "live_unknown")]:
        lines.append(f"| {label} | {row[k]} |")
    lines.append(f"\nHelicopters (subcategory, overlaps the above): {row['live_helicopter']}. "
                 "Counts are rows in the live table, not flight sessions; Unknown means the category is not classified.")
    return ToolResult("get_live_fleet_summary", "\n".join(lines), rows=1)


def _status_block(row: Any, as_of: datetime, live: bool, entity: Optional[Entity] = None) -> list[str]:
    identity_label = ("stored identifier (not validated as ICAO24)"
                      if entity is not None and entity.kind == "stored_identifier" else "hex")
    out = [
        f"**{md(row['callsign'])}** / {md(row['registration'])} / {identity_label} `{md(row['hex'])}`"
        + _model_suffix(row),
        f"- Category: {category_of(row)}" + (f" ({md(row['aircraft_subcategory'])})" if row["aircraft_subcategory"] else "")
        + f" | Country: {md(row['reg_country'])}",
        f"- Position: {_num(row['lat'], 5)}, {_num(row['lon'], 5)} | Altitude: {_fmt_alt(row)} | Speed: {_num(row['ground_speed'], 0)} kts"
        f" | Heading: {row['heading']} | V/S: {row['vertical_rate']}",
        f"- Squawk: {md(row['squawk'])} | Emergency flag: {md(row['emergency'])}",
        f"- Route (recorded): {md(row['origin_airport_icao'])} -> {md(row['destination_airport_icao'])}",
    ]
    t = row["timestamp"]
    if t is not None:
        age = as_of - (t if t.tzinfo else t.replace(tzinfo=timezone.utc))
        fresh = "live" if live and age <= LIVE_WINDOW else "**stale, not live**"
        upd = f", row refreshed {ts(row['updated_at'])}" if row["updated_at"] else ""
        out.append(f"- Last seen (position observation): {ts(t)}, {ago(t, as_of)} ago, {fresh}{upd}")
    else:
        out.append(f"- Last seen: {ts(row['timestamp'])} (historical observation)")
    return out


async def get_aircraft_status(conn, plan: Plan, as_of: datetime) -> Optional[ToolResult]:
    e = plan.entity
    rows = await conn.fetch(_LIVE_LOOKUP[e.kind], e.variants())
    wm = rows[0]["wm"] if rows else None
    if len(rows) > 1:  # ambiguous reference: ask, never guess (plan §13)
        lines = [feed_line(wm, as_of), "", f"{_entity_label(e)} matches {len(rows)} aircraft in the live table. Which one do you mean?", "",
                 "| Hex | Callsign | Registration | Type | Last updated |", "|---|---|---|---|---|"]
        for r in rows[:CANDIDATE_LIMIT]:
            lines.append(f"| `{md(r['hex'])}` | {md(r['callsign'])} | {md(r['registration'])} | {md(r['aircraft_type'])} | {ts(r['updated_at'])} |")
        return ToolResult("resolve_aircraft_reference", "\n".join(lines), rows=len(rows))
    if rows:
        lines = [feed_line(wm, as_of), ""] + _status_block(rows[0], as_of, True, e)
        return ToolResult("get_aircraft_status", "\n".join(lines), rows=1)
    hist_sql = _HIST_LAST[e.kind]
    if hist_sql is not None:
        v = e.variants()
        h = await conn.fetch(hist_sql, *([v] if e.kind in ("hex", "stored_identifier") else v[:2]))
        if h:
            lines = ["No row in the live table `tactical_flights`; latest recorded observation in `tactical_flight_history`:", ""]
            lines += _status_block(h[0], as_of, False, e)
            return ToolResult("get_aircraft_status", "\n".join(lines), rows=1)
        return ToolResult("get_aircraft_status",
                          f"No rows for {_entity_label(e)} in `tactical_flights` or `tactical_flight_history` as of {ts(as_of)}. "
                          "This only means nothing is recorded under that identifier in those tables.", rows=0)
    return ToolResult("get_aircraft_status",
                      f"No row for {_entity_label(e)} in the live table `tactical_flights` as of {ts(as_of)} "
                      "(history is not searched for this kind of identifier).", rows=0)


def _single_hex(e: Entity) -> Optional[Entity]:
    # A token like ABD417 is both a valid ICAO24 hex and callsign-shaped; history is
    # keyed/indexed by hex, so try it as hex. Nonstandard stored identifiers remain
    # a distinct kind and retain their exact spelling.
    if e.kind == "stored_identifier":
        return e
    if e.kind == "hex_or_callsign":
        return Entity("hex", e.value.lower())
    return e if e.kind == "hex" else None


async def get_aircraft_history_summary(conn, plan: Plan, as_of: datetime) -> Optional[ToolResult]:
    e = _single_hex(plan.entity)
    if e is None:
        return None  # history needs a resolved hex; legacy path resolves callsigns/registrations
    end = plan.end or as_of
    start = plan.start or (end - timedelta(days=7))
    label = plan.window_label or "last 7 days (default)"
    if end - start > timedelta(days=MAX_HISTORY_DAYS):
        return None
    rows = await conn.fetch(SQL_HISTORY, e.variants(), start, end)
    if not rows and plan.entity.kind == "hex_or_callsign":
        return None  # maybe a callsign: let the legacy path resolve it
    identity_label = "stored identifier (not validated as ICAO24)" if e.kind == "stored_identifier" else "hex"
    display_identifier = e.value if e.kind == "stored_identifier" else e.value.upper()
    head = f"Daily observation summaries (IST calendar days, **not flight sessions**) for {identity_label} `{md(display_identifier)}` in `tactical_flight_history`, {label}: [{ts(start)}, {ts(end)})."
    if not rows:
        return ToolResult("get_aircraft_history_summary", f"No recorded observations for {identity_label} `{md(display_identifier)}` in `tactical_flight_history` for {label} ([{ts(start)}, {ts(end)})). This does not establish that the aircraft did not fly.", rows=0)
    total = rows[0]["total_days"]
    lines = [head, "", "| Day (IST) | Observations | First seen (IST) | Last seen (IST) | Alt ft min/max | Max speed kts | Callsigns |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['day_ist']} | {r['observations']} | {ts(r['first_seen'])} | {ts(r['last_seen'])} | "
                     f"{_num(r['min_alt_ft'], 0) if r['min_alt_ft'] is not None else '-'}/{_num(r['max_alt_ft'], 0) if r['max_alt_ft'] is not None else '-'} | "
                     f"{round(r['max_speed_kts']) if r['max_speed_kts'] is not None else '-'} | {md(', '.join(r['callsigns'] or []))} |")
    trunc = total > len(rows)
    lines.append(f"\nShowing {len(rows)} day(s)" + (f" of {total}." if trunc else "; that is every day with recorded observations in the window.")
                 + " Observation counts depend on polling and are not flight counts.")
    return ToolResult("get_aircraft_history_summary", "\n".join(lines), rows=len(rows), truncated=trunc)


async def list_recorded_anomalies(conn, plan: Plan, as_of: datetime) -> ToolResult:
    e = plan.entity
    end = plan.end or as_of
    start = plan.start or (end - timedelta(hours=24 if e is None else 24 * 7))
    label = plan.window_label or ("last 24 hours (default)" if e is None else "last 7 days (default)")
    if e is None:
        rows = await conn.fetch(sql_anomalies(None), start, end)
    else:
        rows = await conn.fetch(sql_anomalies(e.kind if e.kind in ("hex", "callsign", "registration") else "hex"),
                                start, end, e.variants())
    wm = rows[0]["wm"] if rows else None
    who = f" for {_entity_label(e)}" if e else ""
    win = f"{label} ([{ts(start)}, {ts(end)}))"
    src = f"`flight_anomalies` (latest recorded detection {ts(wm)})" if wm else "`flight_anomalies`"
    real = [r for r in rows if r["id"] is not None]
    if not real:
        text = f"No recorded anomalies in {src}{who} for the {win}. This reflects stored records only, not whether events occurred."
        if e is None:
            # Second (and last) SELECT of the turn: say how much is stored at all, and report live
            # emergency squawks separately so a quiet anomaly table is not read as a quiet sky.
            extra_rows = await conn.fetch(SQL_ANOMALY_CONTEXT, as_of - LIVE_WINDOW, as_of, EMERGENCY_SQUAWKS)
            extra = extra_rows[0] if extra_rows else None
            if extra is not None:
                text += (f"\n\n`flight_anomalies` holds {extra['stored_total']} stored record(s) in total."
                         f"\n\nSeparately, **live emergency squawks now** (`tactical_flights`, squawk 7500/7600/7700, "
                         f"updated in the last {int(LIVE_WINDOW.total_seconds() // 60)} minutes; a transponder code, not a stored "
                         f"anomaly): **{extra['live_squawks']}**.")
        return ToolResult("list_recorded_anomalies", text, rows=0)
    total = real[0]["total"]
    lines = [f"Recorded anomalies{who} in {src}, {win}:", "", "| Detected (IST) | Hex | Callsign | Type | Severity | Status | Description |", "|---|---|---|---|---|---|---|"]
    for r in real:
        lines.append(f"| {ts(r['detected_at'])} | `{md(r['hex'])}` | {md(r['callsign'])} | {md(r['anomaly_type'])} | {md(r['severity_level'])} | {md(r['alert_status'])} | {md(r['description'], 160)} |")
    trunc = total > len(real)
    lines.append(f"\nShowing {len(real)}" + (f" of {total} matching records (newest first)." if trunc else f" record(s); total matching: {total}."))
    return ToolResult("list_recorded_anomalies", "\n".join(lines), rows=len(real), truncated=trunc)


async def get_pol_profile(conn, plan: Plan, as_of: datetime) -> Optional[ToolResult]:
    e = _single_hex(plan.entity)
    if e is None:
        return None
    rows = await conn.fetch(SQL_POL, [e.value.upper(), e.value.lower()])
    if not rows and plan.entity.kind == "hex_or_callsign":
        return None  # maybe a callsign: let the legacy path resolve it
    if not rows:
        return ToolResult("get_pol_profile", f"PoL baseline unavailable (no profile on record) for hex `{e.value.upper()}` in `pol_aircraft_profiles`. This is not evidence that its behaviour is normal.", rows=0)
    r = rows[0]
    routes = _json(r["frequent_routes"])
    corridors = _json(r["spatial_corridors"])
    lines = [f"Pattern-of-Life profile for hex `{e.value.upper()}` (`pol_aircraft_profiles`, last profiled {ts(r['last_profiled_at'])}, {ago(r['last_profiled_at'], as_of) if r['last_profiled_at'] else '?'} ago):", "",
             f"- Standard weekdays (as stored): {md(r['standard_weekdays'])}",
             f"- Typical departure hours (as stored): {md(r['typical_departure_hours'])}",
             f"- Cruise altitude range: {r['min_cruise_altitude'] if r['min_cruise_altitude'] is not None else '-'} - {r['max_cruise_altitude'] if r['max_cruise_altitude'] is not None else '-'} ft"]
    if isinstance(routes, (list, dict)) and routes:
        items = list(routes.items())[:5] if isinstance(routes, dict) else routes[:5]
        lines.append(f"- Frequent routes (first {len(items)} of {len(routes)}): {md(json.dumps(items, default=str), 300)}")
    else:
        lines.append("- Frequent routes: none recorded")
    n = len(corridors) if isinstance(corridors, (list, dict)) else None
    lines.append(f"- Spatial corridors: {n if n is not None else 'not parseable'} stored cells")
    lines.append("\nThe profile is a stored baseline; its coverage window and method are not recorded in this table.")
    return ToolResult("get_pol_profile", "\n".join(lines), rows=1)


async def get_prediction(conn, plan: Plan, as_of: datetime) -> Optional[ToolResult]:
    e = _single_hex(plan.entity)
    if e is None:
        return None
    rows = await conn.fetch(SQL_PRED, e.variants())
    if not rows and plan.entity.kind == "hex_or_callsign":
        return None  # maybe a callsign: let the legacy path resolve it
    if not rows:
        return ToolResult("get_prediction", f"No stored predictions for hex `{e.value.upper()}` in `tactical_flight_predictions`. No prediction is shown; this says nothing about the aircraft's actual position.", rows=0)
    gen = rows[0]["prediction_generated_at"]
    latest = [r for r in rows if r["prediction_generated_at"] == gen]
    latest.sort(key=lambda r: (r["horizon_minutes"] is None, r["horizon_minutes"] or 0))
    lines = [f"**PREDICTION, not observed positions** - hex `{e.value.upper()}`, generated {ts(gen)} ({ago(gen, as_of) if gen else '?'} before this answer), model run `{md(latest[0]['model_run_tag'])}`:", "",
             "| Horizon (min) | Predicted lat | Predicted lon | Position at prediction time (lat, lon) | Source obs (IST) |", "|---|---|---|---|---|"]
    for r in latest:
        lines.append(f"| {r['horizon_minutes']} | {_num(r['predicted_lat'], 4)} | {_num(r['predicted_lon'], 4)} | "
                     f"{_num(r['current_lat'], 4)}, {_num(r['current_lon'], 4)} | {ts(r['source_timestamp'])} |")
    trunc = len(rows) == PRED_LIMIT
    lines.append(f"\nShowing {len(latest)} record(s) from the latest generation. Predictions are model output and can be wrong.")
    return ToolResult("get_prediction", "\n".join(lines), rows=len(latest), truncated=trunc)


async def get_emergency_squawks(conn, plan: Plan, as_of: datetime) -> ToolResult:
    rows = await conn.fetch(SQL_EMERGENCY, as_of - LIVE_WINDOW, EMERGENCY_SQUAWKS)
    wm = rows[0]["wm"] if rows else None
    real = [r for r in rows if r["hex"] is not None]
    head = feed_line(wm, as_of)
    if not real:
        return ToolResult("get_emergency_squawks", f"{head}\n\nNo aircraft in `tactical_flights` updated within the last 15 minutes are squawking 7500, 7600 or 7700.", rows=0)
    total = real[0]["total"]
    lines = [head, "", f"Aircraft squawking 7500/7600/7700 (updated within the last 15 minutes): **{total}**", "", "| Squawk | Hex | Callsign | Reg | Category | Position | Alt | Updated (IST) |", "|---|---|---|---|---|---|---|---|"]
    for r in real:
        lines.append(f"| {md(r['squawk'])} | `{md(r['hex'])}` | {md(r['callsign'])} | {md(r['registration'])} | {category_of(r)} | {_num(r['lat'], 5)}, {_num(r['lon'], 5)} | {_fmt_alt(r)} | {ts(r['updated_at'])} |")
    lines.append("\n7500 = unlawful interference, 7600 = radio failure, 7700 = general emergency. A squawk is a transponder code, not a confirmed incident.")
    return ToolResult("get_emergency_squawks", "\n".join(lines), rows=len(real), truncated=total > len(real))


# --- airport activity (derived; no departure/arrival event table exists) --------
ACTIVITY_MAX_HOURS = 3  # measured: 3 h scans ~0.2 s warm; 6 h exceeded the 3 s budget on a cold cache (2026-10-06)
ACTIVITY_TOP = 10
ACTIVITY_COL = {"departures": "origin_airport_icao", "arrivals": "destination_airport_icao"}  # fixed constants, never user text
ACTIVITY_WORD = {"departures": "origin", "arrivals": "destination"}
# feed placeholders ('----', 'EN ROUTE', '') are "missing"; real idents look like VIDP / IN-0394
_CODE_EXPR = "CASE WHEN upper(btrim({c})) ~ '^[A-Z0-9][A-Z0-9-]{{2,7}}$' THEN upper(btrim({c})) ELSE NULL END"


def sql_activity_top(direction: str) -> str:
    c = ACTIVITY_COL[direction]
    return f"""
WITH g AS (
  SELECT {_CODE_EXPR.format(c=c)} AS code, count(*) AS n_rows, count(DISTINCT hex) AS n_hex, max("timestamp") AS newest
  FROM tactical_flight_history WHERE "timestamp" >= $1 AND "timestamp" < $2 GROUP BY 1),
tot AS (SELECT coalesce(sum(n_rows), 0)::bigint AS rows_total, coalesce(sum(n_rows) FILTER (WHERE code IS NULL), 0)::bigint AS rows_missing,
               count(*) FILTER (WHERE code IS NOT NULL) AS n_airports, max(newest) AS newest FROM g)
SELECT tot.*, t.code, t.n_hex, t.n_rows, t.name, t.iata_code, t.municipality FROM tot LEFT JOIN (
  SELECT g.code, g.n_hex, g.n_rows, m.name, m.iata_code, m.municipality
  FROM g LEFT JOIN master_airport_locations m ON m.ident = g.code
  WHERE g.code IS NOT NULL ORDER BY g.n_hex DESC, g.code LIMIT {ACTIVITY_TOP}) t ON true
ORDER BY t.n_hex DESC NULLS LAST, t.code
"""


def sql_activity_one(direction: str) -> str:
    c = ACTIVITY_COL[direction]
    return f"""
WITH b AS (SELECT hex, {_CODE_EXPR.format(c=c)} AS code, "timestamp" AS t
           FROM tactical_flight_history WHERE "timestamp" >= $1 AND "timestamp" < $2)
SELECT count(*) AS rows_total, count(*) FILTER (WHERE code IS NULL) AS rows_missing, max(t) AS newest,
       count(DISTINCT hex) FILTER (WHERE code = $3) AS n_hex, count(*) FILTER (WHERE code = $3) AS n_rows,
       min(t) FILTER (WHERE code = $3) AS first_seen, max(t) FILTER (WHERE code = $3) AS last_seen,
       (SELECT name FROM master_airport_locations WHERE ident = $3) AS name,
       (SELECT iata_code FROM master_airport_locations WHERE ident = $3) AS iata_code,
       (SELECT municipality FROM master_airport_locations WHERE ident = $3) AS municipality
FROM b
"""


_AIRPORT_TYPES = "('large_airport', 'medium_airport', 'small_airport', 'military_airbase')"
SQL_AIRPORT_BY_NAME = f"""
SELECT ident, name, iata_code, municipality, type FROM master_airport_locations
WHERE type IN {_AIRPORT_TYPES}
  AND (lower(municipality) = $1 OR lower(name) LIKE '%' || $1 || '%' OR lower(municipality) LIKE '%' || $1 || '%')
ORDER BY ident LIMIT 8
"""
SQL_AIRPORT_BY_IATA = f"""
SELECT ident, name, iata_code, municipality, type FROM master_airport_locations
WHERE type IN {_AIRPORT_TYPES} AND upper(iata_code) = $1 ORDER BY ident LIMIT 3
"""


def _like_safe(s: str) -> str:
    return re.sub(r"[%_\\]", " ", s)


def _pick_airport(rows) -> Optional[Any]:
    """Unique candidate, else the unique large_airport among several; otherwise ambiguous (None)."""
    if len(rows) == 1:
        return rows[0]
    large = [r for r in rows if r["type"] == "large_airport"]
    return large[0] if len(large) == 1 and len(rows) < 8 else None


def _iata(v: Any) -> str:
    return "-" if v is None or str(v).strip().lower() in ("", "nan", "none") else md(v)


def _activity_foot(plan: Plan, rows_total: int, rows_missing: int, newest: Optional[datetime], as_of: datetime) -> str:
    word = ACTIVITY_WORD[plan.direction]
    pct = f"{100.0 * rows_missing / rows_total:.1f}" if rows_total else "0.0"
    out = (f"\nDefinition: counts are aircraft recorded with this {word} (distinct hex), **not take-off/landing events or scheduled flights**; "
           f"origin/destination are as reported by the feed and can be missing or inferred. "
           f"{rows_missing} of {rows_total} observation rows in the window ({pct}%) have no {word} recorded, so these counts are lower bounds.")
    if newest is not None and as_of - newest > LIVE_WINDOW:
        out += f" **The history feed looks stale** (newest row {ts(newest)}, {ago(newest, as_of)} ago)."
    return out


async def get_airport_activity(conn, plan: Plan, as_of: datetime) -> Optional[ToolResult]:
    direction = plan.direction
    if direction not in ACTIVITY_COL:
        return None
    end = min(plan.end or as_of, as_of)
    start = plan.start or (end - timedelta(hours=ACTIVITY_MAX_HOURS))
    label = plan.window_label or f"last {ACTIVITY_MAX_HOURS} hours (default)"
    notice = ""
    if end - start > timedelta(hours=ACTIVITY_MAX_HOURS):
        if end < as_of - timedelta(minutes=1):
            return None  # an old, long window cannot be scanned within the 3 s budget: legacy path
        notice = (f"**Window limited:** you asked for {label}; this tool scans at most the most recent {ACTIVITY_MAX_HOURS} hours "
                  f"of history (a longer scan exceeds the 3 s query budget), so the numbers below cover {ACTIVITY_MAX_HOURS} hours only.\n\n")
        start = end - timedelta(hours=ACTIVITY_MAX_HOURS)
        label = f"last {ACTIVITY_MAX_HOURS} hours (limited from: {label})"
    if plan.direction_defaulted:
        notice += "You did not say departures or arrivals; showing departures (origin). Ask for arrivals to see destinations.\n\n"
    word = ACTIVITY_WORD[direction]
    e = plan.entity
    if e is None:
        rows = await conn.fetch(sql_activity_top(direction), start, end)
        if not rows:
            return None
        r0 = rows[0]
        real = [r for r in rows if r["code"] is not None]
        head = (f"Airport activity (derived), `tactical_flight_history`, {label}: [{ts(start)}, {ts(end)}). "
                f"Top {min(ACTIVITY_TOP, r0['n_airports'])} of {r0['n_airports']} airports by distinct aircraft (hex) recorded with {word} airport")
        if r0["rows_total"] == 0:
            return ToolResult("get_airport_activity", f"{notice}No observation rows in `tactical_flight_history` for {label} ([{ts(start)}, {ts(end)})); "
                              "the history feed may have a gap. This is not evidence that no flights occurred.", rows=0)
        if not real:
            return ToolResult("get_airport_activity", f"{notice}No aircraft have a recorded {word} airport in `tactical_flight_history` for {label} "
                              f"([{ts(start)}, {ts(end)})): all {r0['rows_total']} observation rows have it missing. This reflects stored records, not whether flights occurred.", rows=0)
        lines = [notice + head + ".", "", f"| # | ICAO | IATA | Airport | Aircraft (distinct hex, {word}) | Observation rows |", "|---|---|---|---|---|---|"]
        for i, r in enumerate(real, 1):
            lines.append(f"| {i} | `{md(r['code'])}` | {_iata(r['iata_code'])} | {md(r['name'])} | {r['n_hex']} | {r['n_rows']} |")
        lines.append(_activity_foot(plan, r0["rows_total"], r0["rows_missing"], r0["newest"], as_of))
        return ToolResult("get_airport_activity", "\n".join(lines), rows=len(real), truncated=r0["n_airports"] > len(real))
    # one airport: resolve (<= 1 extra SELECT), then count
    resolved_note = ""
    if e.kind == "airport_code":
        code = e.value.upper()
    else:
        cands = await conn.fetch(SQL_AIRPORT_BY_IATA, e.value.upper()) if e.kind == "airport_iata" \
            else await conn.fetch(SQL_AIRPORT_BY_NAME, _like_safe(e.value.lower()).strip())
        pick = _pick_airport(cands) if cands else None
        if pick is None:
            return None  # unknown or ambiguous airport name: legacy path
        code = str(pick["ident"]).upper()
        resolved_note = f"Resolved \"{md(e.value)}\" to {md(pick['name'])} ({md(pick['ident'])}).\n\n"
    rows = await conn.fetch(sql_activity_one(direction), start, end, code)
    r = rows[0] if rows else None
    if r is None:
        return None
    nm = f" ({md(r['name'])}{', ' + _iata(r['iata_code']) if _iata(r['iata_code']) != '-' else ''})" if r["name"] else ""
    head = f"{notice}{resolved_note}Airport activity (derived), `tactical_flight_history`, {label}: [{ts(start)}, {ts(end)})."
    if r["rows_total"] == 0:
        return ToolResult("get_airport_activity", f"{head}\n\nNo observation rows in the window; the history feed may have a gap. This is not evidence that no flights occurred.", rows=0)
    if not r["n_hex"]:
        return ToolResult("get_airport_activity",
                          f"{head}\n\nNo aircraft recorded with {word} `{md(code)}`{nm} in the window ({r['rows_total']} observation rows, {r['rows_missing']} with no {word} recorded). "
                          "This reflects stored records only; it does not establish that no flights " + ("departed" if direction == "departures" else "arrived") + ".", rows=0)
    lines = [head, "", f"**{r['n_hex']}** distinct aircraft recorded with {word} `{md(code)}`{nm} ({r['n_rows']} observation rows; "
             f"first {ts(r['first_seen'])}, last {ts(r['last_seen'])})."]
    lines.append(_activity_foot(plan, r["rows_total"], r["rows_missing"], r["newest"], as_of))
    return ToolResult("get_airport_activity", "\n".join(lines), rows=1)


TOOLS = {
    "fleet_summary": get_live_fleet_summary,
    "status": get_aircraft_status,
    "history": get_aircraft_history_summary,
    "anomalies": list_recorded_anomalies,
    "pol": get_pol_profile,
    "prediction": get_prediction,
    "emergency_squawks": get_emergency_squawks,
    "airport_activity": get_airport_activity,
}
