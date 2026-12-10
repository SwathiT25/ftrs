"""Versioned semantic catalog of the eight ``adsb_chat`` views (plan §6). Pure data, no I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

CATALOG_VERSION = "adsb-semantic-catalog-v1"
SCHEMA = "adsb_chat"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

AGGREGATES = ("count", "sum", "avg", "min", "max")
SCALAR_FUNCTIONS = ("date_trunc", "lower", "upper", "round", "abs", "extract", "date_part", "timezone")
# plus COALESCE / CASE / NULL tests, which are syntax nodes rather than function calls
OPERATORS = ("=", "<>", "!=", "<", "<=", ">", ">=", "+", "-", "*", "/", "%", "~~", "~~*", "!~~", "!~~*")
DATE_TRUNC_UNITS = ("minute", "hour", "day", "week", "month")
EXTRACT_FIELDS = ("hour", "dow", "isodow", "day", "month", "year", "minute")
TIMEZONES = ("Asia/Kolkata", "UTC")


@dataclass(frozen=True)
class Column:
    view: str
    name: str
    type: str  # text | int | float | bool | ts | int[]
    meaning: str = ""
    values: tuple = ()  # known values (hint only; guard never trusts them)


@dataclass(frozen=True)
class View:
    name: str
    meaning: str
    columns: tuple
    fact: bool = False
    time_col: Optional[str] = None
    max_span_days: Optional[int] = None
    caveats: tuple = ()
    keywords: tuple = ()
    require_key: Optional[str] = None  # an equality/IN on this column is mandatory (only (hex, time) is indexed)

    def col(self, name: str) -> Optional[Column]:
        for c in self.columns:
            if c.name == name:
                return c
        return None


def _c(view, spec, **meanings):
    out = []
    for item in spec.split():
        name, _, typ = item.partition(":")
        out.append(Column(view, name, typ, meanings.get(name, "")))
    return out


def _with_values(cols, **vals):
    return tuple(Column(c.view, c.name, c.type, c.meaning, tuple(vals.get(c.name, ()))) for c in cols)


_AIRCRAFT_TEXT = ("hex:text callsign:text registration:text flight_number:text aircraft_type:text icao_type_code:text "
                  "aircraft_model:text manufacturer:text operator_code:text aircraft_category:text aircraft_subcategory:text "
                  "is_foreign_military:bool reg_country:text")
_CATEGORY_VALUES = ("Military", "Private", "UAV", "Other", "Unknown")
_SUBCATEGORY_VALUES = ("Helicopter", "Transport", "Police", "Air Ambulance", "Utility", "Trainer", "Small", "Fighter",
                       "Tanker", "ISR", "Tactical", "Warbird", "Unknown")

_LIVE = _c("live_aircraft", _AIRCRAFT_TEXT + " is_country_predicted:bool lat:float lon:float alt_baro:text alt_geom:int "
           "ground_speed:float heading:int vertical_rate:int squawk:text emergency:text origin_airport_icao:text "
           "destination_airport_icao:text origin_country_code:text destination_country_code:text border_zone:text "
           "border_proximity_km:float nearest_border_country:text current_airspace:text in_inner_zone:bool "
           "in_restricted_zone:bool observed_at:ts updated_at:ts",
           hex="ICAO24 hex, one row per aircraft", observed_at="time of the last position report",
           updated_at="time the row was last refreshed by ingestion", alt_geom="geometric altitude, feet",
           alt_baro="barometric altitude as stored TEXT (may be 'ground'); do not do arithmetic on it",
           ground_speed="knots", aircraft_category="source classification; Unknown means unclassified, not benign")
_HIST = _c("history_observation", _AIRCRAFT_TEXT + " lat:float lon:float alt_geom:int ground_speed:float heading:int "
           "vertical_rate:int squawk:text emergency:text origin_airport_icao:text destination_airport_icao:text "
           "border_zone:text border_proximity_km:float nearest_border_country:text current_airspace:text "
           "in_inner_zone:bool observed_at:ts",
           hex="ICAO24 hex (an aircraft; many rows each)", observed_at="time of this stored telemetry sample (REQUIRED time column)",
           alt_geom="feet", ground_speed="knots", aircraft_category="source classification; Unknown means unclassified")
_ANOM = _c("recorded_anomaly", "id:int hex:text callsign:text registration:text aircraft_type:text reg_country:text "
           "anomaly_type:text severity_level:text description:text rule_triggered:text detected_lat:float "
           "detected_lon:float in_india_airspace:bool altitude_ft:int ground_speed:float origin_airport:text "
           "destination_airport:text detected_at:ts anomaly_start_time:ts anomaly_end_time:ts duration_seconds:int "
           "alert_status:text",
           detected_at="when the anomaly was recorded (REQUIRED time column)", id="one row per recorded anomaly")
_BORDER = _c("border_event", "id:int hex:text zone:text distance_km:float entered_at:ts exited_at:ts status:text",
             entered_at="when the aircraft entered the zone (REQUIRED time column)",
             zone="stored zone label (e.g. BREACH); not geometric proof of a border crossing",
             exited_at="NULL while the event is still open")
_POL = _c("pol_profile", "hex:text standard_weekdays:int[] typical_departure_hours:int[] min_cruise_altitude:int "
          "max_cruise_altitude:int last_profiled_at:ts", last_profiled_at="when the baseline was computed")
_PRED = _c("prediction", "hex:text callsign:text source_timestamp:ts prediction_generated_at:ts model_run_tag:text "
           "horizon_minutes:int current_lat:float current_lon:float predicted_lat:float predicted_lon:float",
           prediction_generated_at="when the prediction was produced (REQUIRED time column)")
_AIRPORT = _c("airport", "ident:text name:text type:text iata_code:text gps_code:text iso_country:text iso_region:text "
              "municipality:text is_military:bool latitude_deg:float longitude_deg:float", ident="ICAO/ident code")
_REG = _c("aircraft_registry", "icao24:text registration:text manufacturer:text model:text typecode:text "
          "icao_aircraft_type:text operator:text country:text category:text", icao24="hex key; one row per aircraft",
          country="registry country (not necessarily operator or current location)")

VIEWS: dict[str, View] = {v.name: v for v in (
    View("live_aircraft",
         "Current-state row per aircraft (~8k rows). Presence does not prove continuous live tracking; judge freshness by updated_at/observed_at.",
         _with_values(_LIVE, aircraft_category=_CATEGORY_VALUES, aircraft_subcategory=_SUBCATEGORY_VALUES),
         caveats=("Current snapshot, not history; 'now' means the latest ingestion, subject to the freshness of updated_at.",
                  "A count of rows here counts aircraft (one row per aircraft), not flights.",
                  "Unknown classification is not evidence an aircraft is civil or benign."),
         keywords=("live", "now", "currently", "current", "right now", "airborne", "fleet", "snapshot")),
    View("history_observation",
         "Stored telemetry/history samples. One row is an OBSERVATION, not a distinct flight or session. Very large: a time window is mandatory.",
         _with_values(_HIST, aircraft_category=_CATEGORY_VALUES, aircraft_subcategory=_SUBCATEGORY_VALUES),
         fact=True, time_col="observed_at", max_span_days=366,
         caveats=("Counts of rows are observations; use COUNT(DISTINCT hex) for unique aircraft. These are not flights or sessions.",
                  "Coverage depends on ingestion; no rows in the window does not mean no aircraft were present.",
                  "Unknown classification is not evidence an aircraft is civil or benign."),
         keywords=("history", "historical", "observed", "observation", "seen", "yesterday", "last", "hours", "days",
                   "unique", "distinct", "per day", "daily", "hourly", "trend", "military", "category", "types", "altitude", "speed")),
    View("recorded_anomaly",
         "Anomalies recorded by the rule engine (~100 rows). A recorded anomaly is a stored alert, not a verified incident.",
         _ANOM, fact=True, time_col="detected_at", max_span_days=366,
         caveats=("Counts are recorded anomaly rows, not distinct aircraft or confirmed incidents.",),
         keywords=("anomaly", "anomalies", "alert", "alerts", "squawk", "emergency", "severity", "vip", "rule")),
    View("border_event",
         "Recorded border-zone events (aircraft entering/exiting a stored zone). A recorded event is not by itself proof of a geometric border crossing.",
         _BORDER, fact=True, time_col="entered_at", max_span_days=366,
         caveats=("Counts are stored zone events; never describe them as confirmed border breaches.",),
         keywords=("border", "zone", "breach", "boundary")),
    View("pol_profile",
         "Pattern-of-life baseline per aircraft. Missing or stale profiles mean 'unavailable', not 'normal'.",
         _POL, caveats=("Check last_profiled_at before treating a baseline as current.",),
         keywords=("pattern of life", "pol", "baseline", "profile", "typical")),
    View("prediction",
         "Model trajectory predictions (very large). A prediction is not an observed position.",
         _PRED, fact=True, time_col="prediction_generated_at", max_span_days=2, require_key="hex",
         caveats=("Predictions are model output with a horizon, not ground truth.",
                  "Only per-aircraft lookups are supported: the table is indexed on (hex, time), so a hex filter is mandatory."),
         keywords=("prediction", "predicted", "forecast", "horizon")),
    View("airport", "Airport reference (ident = ICAO code).", _AIRPORT,
         caveats=("Reference data; stored airport labels on flights can be incomplete or inferred.",),
         keywords=("airport", "airports", "airfield", "origin", "destination", "departure", "arrival", "route")),
    View("aircraft_registry", "Aircraft registry reference (~870k rows, icao24 = hex).", _REG,
         caveats=("Registry country/category are source fields, not operator or current location.",),
         keywords=("registry", "registered", "registration", "operator", "manufacturer", "model", "type", "types", "typecode")),
)}
FACT_VIEWS = tuple(n for n, v in VIEWS.items() if v.fact)


def _build_join_keys() -> frozenset:
    keys = set()

    def add(a, ac, b, bc):
        keys.add(frozenset({(a, ac), (b, bc)}))

    hexcol = {"live_aircraft": "hex", "history_observation": "hex", "recorded_anomaly": "hex", "border_event": "hex",
              "pol_profile": "hex", "prediction": "hex", "aircraft_registry": "icao24"}
    dims = ("live_aircraft", "pol_profile", "aircraft_registry")
    for v, col in hexcol.items():
        for d in dims:
            if v != d:
                add(v, col, d, hexcol[d])
    for v, cols in {"live_aircraft": ("origin_airport_icao", "destination_airport_icao"),
                    "history_observation": ("origin_airport_icao", "destination_airport_icao"),
                    "recorded_anomaly": ("origin_airport", "destination_airport")}.items():
        for c in cols:
            add(v, c, "airport", "ident")
    return frozenset(keys)


# fact<->fact joins are deliberately absent (they multiply counts); join keys are fact/dimension only.
JOIN_KEYS = _build_join_keys()


def join_allowed(a: tuple, b: tuple) -> bool:
    return frozenset({a, b}) in JOIN_KEYS


def select_subset(question: str, *, max_views: int = 3) -> list:
    """Pick the views relevant to ``question`` (keyword score); always at least one, at most ``max_views``."""
    q = " " + re.sub(r"[^a-z0-9 ]+", " ", (question or "").lower()) + " "
    scored = []
    for i, v in enumerate(VIEWS.values()):
        score = sum(len(k.split()) for k in v.keywords if f" {k} " in q or (len(k) > 4 and f" {k}" in q))
        if v.name in q.replace(" ", "_"):
            score += 3
        scored.append((score, -i, v))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    picked = [v for s, _, v in scored if s > 0][:max_views]
    if not picked:
        picked = [VIEWS["history_observation"], VIEWS["live_aircraft"]]
    # live-flavoured question without any explicit past window -> keep the live view first
    names = [v.name for v in picked]
    if "history_observation" in names and "live_aircraft" in names and any(w in q for w in (" now ", " currently ", " right now ", " live ")) \
            and not any(w in q for w in (" last ", " yesterday ", " past ", " ago ")):
        picked = [VIEWS["live_aircraft"]] + [v for v in picked if v.name != "live_aircraft"]
    return picked


def render_prompt(views: list) -> str:
    """Compact text of the subset for the planner prompt (columns carry their types; hints only)."""
    lines = []
    for v in views:
        lines.append(f"VIEW {SCHEMA}.{v.name} - {v.meaning}")
        if v.require_key:
            lines.append(f"  MUST ALSO filter {v.require_key} = $n (or IN list) of specific aircraft; whole-table aggregates are unsupported.")
        if v.fact:
            lines.append(f"  TIME COLUMN {v.time_col} (timestamptz) is required: WHERE {v.time_col} >= $1 AND {v.time_col} < $2 "
                         f"(max window {v.max_span_days} days; $1/$2 are filled in by the server).")
        else:
            lines.append("  no time column required.")
        cols = []
        for c in v.columns:
            s = f"{c.name}:{c.type}"
            if c.meaning:
                s += f" ({c.meaning})"
            if c.values:
                s += " values=" + "/".join(c.values)
            cols.append(s)
        lines.append("  columns: " + ", ".join(cols))
    keys = []
    names = {v.name for v in views}
    for k in sorted(tuple(sorted(p)) for p in JOIN_KEYS):
        if k[0][0] in names and k[1][0] in names:
            keys.append(f"{k[0][0]}.{k[0][1]} = {k[1][0]}.{k[1][1]}")
    if keys:
        lines.append("ALLOWED JOINS (INNER/LEFT, max 2 joins, ON equality only): " + "; ".join(keys))
    return "\n".join(lines)


def caveats_for(view_names) -> list:
    out = []
    for n in view_names:
        for c in VIEWS[n].caveats:
            if c not in out:
                out.append(c)
    return out
