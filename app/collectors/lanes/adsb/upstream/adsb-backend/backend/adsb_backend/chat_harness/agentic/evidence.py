"""Structured evidence tools for the ADS-B Yukta harness.

The language model chooses a registered tool and supplies arguments; it never
chooses whether a question is eligible for the legacy classifier. Fixed tools
are invoked with explicit ``classifier.Plan`` values. Flexible SQL is treated
as untrusted input and passes through the existing AST guard and restricted
reader executor before it can reach the database.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Optional

from ..classifier import Entity, Plan
from .. import tools as certified


_ENTITY_KINDS = {"hex", "hex_or_callsign", "callsign", "registration"}
_STORED_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,32}", re.ASCII)
_SOURCES = {
    "get_adsb_catalog": ["adsb_chat semantic catalog"],
    "get_live_fleet_summary": ["tactical_flights"],
    "get_aircraft_status": ["tactical_flights", "tactical_flight_history"],
    "get_aircraft_history": ["tactical_flight_history"],
    "list_recorded_anomalies": ["flight_anomalies"],
    "get_pattern_of_life": ["pol_aircraft_profiles"],
    "get_aircraft_prediction": ["tactical_flight_predictions"],
    "get_emergency_squawks": ["tactical_flights"],
    "get_airport_activity": ["tactical_flight_history", "master_airport_locations"],
    "query_analytics": ["adsb_chat views (guarded SQL)"],
    "query_geographic_activity": ["adsb_chat views (guarded SQL)"],
}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime,)):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, (Decimal,)):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _as_datetime(value: Any, name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}_required")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{name}_invalid") from None
    if parsed.tzinfo is None:
        raise ValueError(f"{name}_timezone_required")
    return parsed.astimezone(timezone.utc)


def _validate_window(start: Any, end: Any, as_of: datetime) -> tuple[datetime, datetime, str]:
    lo, hi = _as_datetime(start, "start"), _as_datetime(end, "end")
    if hi <= lo:
        raise ValueError("window_invalid")
    if hi > as_of:
        raise ValueError("window_after_as_of")
    return lo, hi, f"[{lo.isoformat()}, {hi.isoformat()})"


def _deadline_seconds(deadline: Any) -> float:
    if isinstance(deadline, datetime):
        now = datetime.now(deadline.tzinfo or timezone.utc)
        return (deadline - now).total_seconds()
    try:
        return float(deadline) - time.monotonic()
    except (TypeError, ValueError):
        raise ValueError("deadline_invalid") from None


def _tool_result(result: Any) -> dict:
    if result is None:
        return {"status": "empty", "text": "The selected evidence source did not return a result.",
                "rows": 0, "truncated": False}
    text = getattr(result, "text", str(result))
    source_tool = getattr(result, "tool", "")
    state = "ambiguous" if source_tool == "resolve_aircraft_reference" else \
            "empty" if getattr(result, "rows", 0) == 0 else "ok"
    freshness = {"status": "stale", "note": "The returned position observation is marked stale by the fixed source tool; this does not establish overall source coverage."} \
        if "stale, not live" in text.lower() or "live feed looks stale" in text.lower() else None
    return {"status": state,
            "text": text,
            "rows": int(getattr(result, "rows", 0)),
            "truncated": bool(getattr(result, "truncated", False)),
            "freshness": freshness}


class EvidenceProvider:
    """Request-scoped evidence provider.

    ``deadline`` is an absolute ``time.monotonic()`` deadline, matching the
    agentic runtime contract. A timezone-aware datetime deadline is accepted
    for focused callers/tests. ``records`` is the append-only evidence ledger
    consumed by the orchestrator.
    """

    def __init__(self, app_pool, reader_pool, as_of, deadline):
        if not isinstance(as_of, datetime):
            raise TypeError("as_of must be a datetime")
        self.app_pool = app_pool
        self.reader_pool = reader_pool
        self.as_of = as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc)
        self.deadline = deadline
        self.records: list[dict] = []

    def definitions(self) -> list[dict]:
        """Yukta-native tool definitions: list parameters and async callables."""
        return [
            self._definition("get_adsb_catalog", "Return the bounded authoritative ADS-B query catalog: registered views/columns/types/grains, time-window requirements, allowed SQL constructs, and bind semantics.", []),
            self._definition("get_live_fleet_summary", "Current aircraft counts. Returns stored counts and source timestamp caveats.", []),
            self._definition("get_aircraft_status", "Look up current/last recorded aircraft status by an explicit identifier.", [
                self._param("entity_kind", "string", "hex, hex_or_callsign, callsign, or registration. For a nonstandard stored identifier, use hex and pass its exact value; it is not thereby validated as ICAO24.", True, enum=sorted(_ENTITY_KINDS)),
                self._param("entity", "string", "Standard six-character ICAO24 hex, or exact bounded stored identifier (not necessarily ICAO24)", True)]),
            self._definition("get_aircraft_history", "Daily summaries of stored telemetry observations for a six-character ICAO24 hex or an exact bounded stored identifier (which is not necessarily ICAO24); maximum supported window is 14 days.", [
                self._param("hex", "string", "Six-character ICAO24 hex or exact bounded stored identifier; nonstandard values are not validated as ICAO24", True),
                self._param("start", "string", "Timezone-aware ISO 8601 start, inclusive", True),
                self._param("end", "string", "Timezone-aware ISO 8601 end, exclusive", True)]),
            self._definition("list_recorded_anomalies", "Read stored anomaly records for a requested time window; records are not confirmed incidents. Nonstandard identifiers are supported only by aircraft status/history, not this tool.", [
                self._param("start", "string", "Timezone-aware ISO 8601 start, inclusive", True),
                self._param("end", "string", "Timezone-aware ISO 8601 end, exclusive", True),
                self._param("entity_kind", "string", "Optional aircraft identifier kind; hex must be a standard six-character ICAO24 value here", False, enum=sorted(_ENTITY_KINDS)),
                self._param("entity", "string", "Optional identifier; nonstandard stored identifiers are not supported by this tool", False)]),
            self._definition("get_pattern_of_life", "Read the stored pattern-of-life baseline for an ICAO hex.", [
                self._param("hex", "string", "Six-character ICAO hex", True)]),
            self._definition("get_aircraft_prediction", "Read stored model predictions for an ICAO hex. Predictions are not observed positions.", [
                self._param("hex", "string", "Six-character ICAO hex", True)]),
            self._definition("get_emergency_squawks", "Read aircraft updated within the fixed 15-minute source window with emergency transponder squawks.", []),
            self._definition("get_airport_activity", "Summarize stored departure/arrival activity for an airport or top airports; requested windows over 3 hours are unsupported and never shortened.", [
                self._param("direction", "string", "departures or arrivals", True, enum=["departures", "arrivals"]),
                self._param("start", "string", "Timezone-aware ISO 8601 start, inclusive", True),
                self._param("end", "string", "Timezone-aware ISO 8601 end, exclusive", True),
                self._param("airport_kind", "string", "Optional airport_code, airport_iata, or airport_name", False, enum=["airport_code", "airport_iata", "airport_name"]),
                self._param("airport", "string", "Optional airport identifier/name", False)]),
            self._definition("query_analytics", "Before generating SQL, call get_adsb_catalog for authoritative columns, grain, joins, functions, limits, and bind rules. Then execute aggregate SQL over the registered ADS-B catalog. SQL is AST-guarded and runs on a restricted read-only reader. Supply the intended metric and exact time window; no period is widened.", self._sql_parameters()),
            self._definition("query_geographic_activity", "Before generating SQL, call get_adsb_catalog for authoritative geographic/activity columns and allowed joins. Registration country, current_airspace, airport fields, and telemetry coordinates are queryable. Polygon/boundary geometry is not exposed; stored country/airspace labels are not polygon verification. SQL uses the same AST-guarded read-only path.", self._sql_parameters()),
        ]

    @staticmethod
    def _param(name, kind, description, required=False, enum=None):
        out = {"name": name, "type": kind, "description": description, "required": required}
        if enum is not None:
            out["enum"] = enum
        return out

    def _definition(self, name, description, parameters):
        async def function(**arguments):
            return await self.execute(name, arguments)
        return {"name": name, "description": description, "parameters": parameters, "function": function}

    @classmethod
    def _sql_parameters(cls):
        return [cls._param("sql", "string", "One SELECT over catalog views; never include policy statements", True),
                cls._param("binds", "array", "Values for $3 and later SQL parameters only; never include the start/end window, which the server binds to $1/$2", False),
                cls._param("start", "string", "Timezone-aware ISO 8601 window start", True),
                cls._param("end", "string", "Timezone-aware ISO 8601 window end", True),
                cls._param("metric", "string", "Metric meaning/unit, including whether counts are observations or aircraft", True)]

    async def execute(self, name: str, arguments: dict) -> dict:
        """Execute one registered tool and append its structured result to ``records``."""
        started = time.monotonic()
        if not isinstance(arguments, dict):
            arguments = {}
        if name not in _SOURCES:
            return self._record(name, arguments, {"status": "error", "error": "tool_not_found"}, started)
        try:
            remaining = _deadline_seconds(self.deadline)
            if remaining <= 0:
                raise asyncio.TimeoutError
            if name == "get_adsb_catalog":
                return self._record(name, arguments, self._catalog_result(), started)
            if name in ("query_analytics", "query_geographic_activity"):
                outcome = await asyncio.wait_for(self._query_sql(name, arguments), timeout=remaining)
            else:
                outcome = await asyncio.wait_for(self._query_fixed(name, arguments), timeout=remaining)
        except asyncio.TimeoutError:
            outcome = {"status": "error", "error": "deadline_exceeded", "rows": 0, "truncated": False}
        except ValueError as exc:
            outcome = {"status": "unsupported", "error": str(exc), "rows": 0, "truncated": False}
        except Exception as exc:
            outcome = {"status": "error", "error": f"provider_error:{type(exc).__name__}", "rows": 0, "truncated": False}
        return self._record(name, arguments, outcome, started)

    def _record(self, name, arguments, outcome, started):
        metadata = outcome.pop("_metadata", {})
        freshness = outcome.get("freshness") or metadata.get("freshness", {
            "status": "not_assessed",
            "note": "Stored timestamps describe source records; they do not establish source coverage or authoritative freshness."})
        status = outcome.get("status", "error")
        if status == "ok" and freshness.get("status") == "stale":
            status = "stale"
        record = {
            "id": f"evidence-{len(self.records) + 1:04d}",
            "tool": name,
            "status": status,
            "sources": metadata.get("sources", _SOURCES.get(name, [])),
            "query": _json_safe(metadata.get("query", {k: v for k, v in arguments.items() if k not in ("sql", "binds")})),
            "metric": metadata.get("metric"),
            "time": _json_safe(metadata.get("time")),
            "freshness": freshness,
            "rows": outcome.get("rows", 0),
            "text": outcome.get("text"),
            "data": _json_safe(outcome.get("data")),
            "truncated": bool(outcome.get("truncated", False)),
            "error": outcome.get("error"),
            "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
        }
        if "guard_code" in outcome:
            record["guard_code"] = outcome["guard_code"]
        record = _json_safe(record)
        self.records.append(record)
        return record

    async def _query_fixed(self, name: str, args: dict) -> dict:
        if self.app_pool is None:
            raise ValueError("app_pool_unavailable")
        entity = None
        start = end = None
        label = "current state as of request time"
        if name in ("get_aircraft_status", "get_aircraft_history", "get_pattern_of_life", "get_aircraft_prediction"):
            if name == "get_aircraft_status":
                kind, value = args.get("entity_kind"), args.get("entity")
            else:
                kind, value = "hex", args.get("hex")
            entity = self._entity(kind, value, allow_stored_identifier=name in ("get_aircraft_status", "get_aircraft_history"))
        if name in ("get_aircraft_history", "list_recorded_anomalies", "get_airport_activity"):
            start, end, label = _validate_window(args.get("start"), args.get("end"), self.as_of)
        if name == "get_aircraft_history" and end - start > timedelta(days=certified.MAX_HISTORY_DAYS):
            raise ValueError("history_window_exceeds_14_day_tool_limit")
        if name == "list_recorded_anomalies" and end - start > timedelta(days=366):
            raise ValueError("anomaly_window_exceeds_366_day_catalog_limit")
        if name == "get_airport_activity" and end - start > timedelta(hours=certified.ACTIVITY_MAX_HOURS):
            raise ValueError("airport_activity_window_exceeds_3_hour_tool_limit")
        intent = {
            "get_live_fleet_summary": "fleet_summary", "get_aircraft_status": "status",
            "get_aircraft_history": "history", "list_recorded_anomalies": "anomalies",
            "get_pattern_of_life": "pol", "get_aircraft_prediction": "prediction",
            "get_emergency_squawks": "emergency_squawks", "get_airport_activity": "airport_activity",
        }[name]
        plan = Plan(intent=intent, entity=entity, start=start, end=end, window_label=label)
        if name == "get_airport_activity":
            direction = args.get("direction")
            if direction not in ("departures", "arrivals"):
                raise ValueError("direction_invalid")
            airport_kind, airport = args.get("airport_kind"), args.get("airport")
            if (airport_kind is None) != (airport is None):
                raise ValueError("airport_kind_and_airport_required_together")
            if airport_kind is not None:
                if airport_kind not in ("airport_code", "airport_iata", "airport_name") or not isinstance(airport, str) or not airport.strip():
                    raise ValueError("airport_invalid")
                plan = Plan(intent=intent, entity=Entity(airport_kind, airport.strip()), start=start, end=end,
                            window_label=label, direction=direction)
            else:
                plan = Plan(intent=intent, start=start, end=end, window_label=label, direction=direction)
        elif name == "list_recorded_anomalies":
            kind, value = args.get("entity_kind"), args.get("entity")
            if kind is not None or value is not None:
                plan = Plan(intent=intent, entity=self._entity(kind, value), start=start, end=end, window_label=label)
        async with self.app_pool.acquire(timeout=2) as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                await conn.execute("SET LOCAL statement_timeout = '3s'")
                result = await certified.TOOLS[intent](conn, plan, self.as_of)
        if result is None:
            if name == "get_airport_activity" and args.get("airport"):
                return {"status": "unresolved", "error": "airport_reference_unresolved",
                        "text": "The airport reference did not resolve to one unambiguous airport; no activity query was run.",
                        "rows": 0, "truncated": False,
                        "_metadata": {"sources": _SOURCES[name], "query": {"airport": args.get("airport")},
                                      "metric": self._fixed_metric(name),
                                      "time": {"start": start, "end": end, "label": label}}}
            return {"status": "empty", "error": "source_returned_no_result",
                    "text": "The source tool returned no result; no evidence is available for this query.",
                    "rows": 0, "truncated": False,
                    "_metadata": {"sources": _SOURCES[name], "query": {}, "metric": self._fixed_metric(name),
                                  "time": {"start": start, "end": end, "label": label} if start else {"as_of": self.as_of}}}
        out = _tool_result(result)
        query = {"entity_kind": entity.kind, "entity": entity.value} if entity else {}
        if entity is not None and entity.kind == "stored_identifier":
            query["identifier_class"] = "stored_nonstandard_not_icao24"
        out["_metadata"] = {"sources": _SOURCES[name], "query": query,
                            "metric": self._fixed_metric(name),
                            "time": {"start": start, "end": end, "label": label} if start else {"as_of": self.as_of}}
        return out

    @staticmethod
    def _catalog_result() -> dict:
        """Expose the complete small catalog, not a heuristic subset of schema fields."""
        from ..nl2sql import catalog as cat
        from ..nl2sql.guard import MAX_BINDS, MAX_BIND_STR, MAX_DEPTH, MAX_JOINS, MAX_SQL_CHARS

        allowed_joins = []
        for pair in sorted(cat.JOIN_KEYS, key=lambda value: tuple(sorted(value))):
            (left_view, left_col), (right_view, right_col) = sorted(pair)
            allowed_joins.append({"left": f"{left_view}.{left_col}", "right": f"{right_view}.{right_col}"})
        views = []
        for view in cat.VIEWS.values():
            views.append({
                "name": view.name,
                "meaning": view.meaning,
                "grain": "one row per aircraft" if view.name == "live_aircraft" else
                         "one row per stored telemetry observation" if view.name == "history_observation" else
                         "one row per stored record/profile/reference row",
                "fact": view.fact,
                "time_column": view.time_col,
                "max_window_days": view.max_span_days,
                "required_key": view.require_key,
                "columns": [{"name": col.name, "type": col.type, "meaning": col.meaning,
                             "allowed_values": list(col.values)} for col in view.columns],
                "caveats": list(view.caveats),
            })
        return {
            "status": "ok",
            "text": "Authoritative bounded catalog for the registered adsb_chat views. Fact-view time windows are mandatory; use the listed time column and half-open bounds. Polygon/boundary geometry is not present in this catalog.",
            "data": {
                "schema": cat.SCHEMA,
                "version": cat.CATALOG_VERSION,
                "views": views,
                "sql_constraints": {
                    "allowed_aggregates": list(cat.AGGREGATES),
                    "allowed_scalar_functions": list(cat.SCALAR_FUNCTIONS),
                    "allowed_operators": list(cat.OPERATORS),
                    "allowed_joins": allowed_joins,
                    "allowed_timezones": list(cat.TIMEZONES),
                    "allowed_date_trunc_units": list(cat.DATE_TRUNC_UNITS),
                    "allowed_extract_fields": list(cat.EXTRACT_FIELDS),
                    "max_result_limit": cat.MAX_LIMIT,
                    "max_sql_chars": MAX_SQL_CHARS,
                    "max_model_binds": MAX_BINDS,
                    "max_bind_string_chars": MAX_BIND_STR,
                    "max_subquery_depth": MAX_DEPTH,
                    "max_joins": MAX_JOINS,
                    "read_only": "single SELECT only; all relations/columns/functions/operators are catalog-validated",
                    "binds": {
                        "$1": "server-supplied inclusive window start, only in required fact-view time predicates",
                        "$2": "server-supplied exclusive window end, only in required fact-view time predicates",
                        "$3_and_later": "model_binds in order; literals compared with text columns are lifted into binds",
                        "inline_strings": "only documented date_trunc/extract units and UTC/Asia-Kolkata timezones are allowed",
                    },
                    "time_windows": "Every fact view must use its listed time_column >= $1 AND time_column < $2; each view enforces its max_window_days. The provider rejects future/empty windows and never shortens a requested period.",
                },
            },
            "rows": len(views),
            "truncated": False,
            "_metadata": {
                "sources": ["adsb_chat semantic catalog"],
                "query": {"catalog_version": cat.CATALOG_VERSION},
                "metric": "Catalog metadata, not aircraft evidence.",
                "time": {"status": "not_applicable"},
                "freshness": {"status": "not_applicable", "note": "Static query catalog; not a live data source."},
            },
        }

    @staticmethod
    def _entity(kind, value, *, allow_stored_identifier=False) -> Entity:
        if kind not in _ENTITY_KINDS or not isinstance(value, str) or not value.strip():
            raise ValueError("entity_invalid")
        value = value.strip()
        if len(value) > 32 or any(ord(c) < 32 for c in value):
            raise ValueError("entity_invalid")
        if kind == "hex":
            if len(value) == 6 and all(c in "0123456789abcdefABCDEF" for c in value):
                return Entity("hex", value.lower())
            if allow_stored_identifier and _STORED_IDENTIFIER.fullmatch(value):
                return Entity("stored_identifier", value)
            raise ValueError("hex_invalid")
        return Entity(kind, value.lower() if kind == "hex" else value.upper())

    @staticmethod
    def _fixed_metric(name):
        return {
            "get_live_fleet_summary": "Current tactical_flights rows and category counts; not flight sessions.",
            "get_aircraft_status": "Latest live row or latest stored observation for the identifier.",
            "get_aircraft_history": "Daily telemetry observation counts and ranges; not flight counts.",
            "list_recorded_anomalies": "Stored anomaly records; not verified incidents.",
            "get_pattern_of_life": "Stored baseline fields; coverage/method are not stored.",
            "get_aircraft_prediction": "Stored model predictions; not observed positions.",
            "get_emergency_squawks": "Current rows with emergency squawk codes; a code is not a confirmed incident.",
            "get_airport_activity": "Distinct aircraft and observation rows with recorded airport fields; derived activity, not verified takeoff/landing events.",
        }[name]

    async def _query_sql(self, name: str, args: dict) -> dict:
        if self.reader_pool is None:
            raise ValueError("reader_pool_unavailable")
        start, end, label = _validate_window(args.get("start"), args.get("end"), self.as_of)
        sql = args.get("sql")
        binds = args.get("binds", [])
        metric = args.get("metric")
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("sql_required")
        if not isinstance(binds, list):
            raise ValueError("binds_invalid")
        if not isinstance(metric, str) or not metric.strip():
            raise ValueError("metric_required")
        from ..nl2sql.guard import GuardError, validate
        from ..nl2sql.executor import ExecError, LongRunNeeded, TurnBudget, execute, execute_long

        binds = _strip_window_binds(sql, binds, start, end)
        try:
            guarded = validate(sql, window=(start, end), model_binds=binds)
        except GuardError as exc:
            code = getattr(exc, "code", "guard_rejected")
            note = ""
            if name == "query_geographic_activity":
                note = " Registered country/airspace/airport fields are available, but polygon geometry is not exposed."
            return {"status": "unsupported", "error": "sql_guard_rejected", "guard_code": code,
                    "text": f"Query rejected by the SQL safety guard ({code}).{note}", "rows": 0,
                    "truncated": False,
                    "_metadata": {"sources": _SOURCES[name],
                                  "query": {"status": "rejected", "guard_code": code}, "metric": metric,
                                  "time": {"start": start, "end": end, "label": label}}}
        try:
            try:
                result = await _with_lock_retry(lambda: execute(self.reader_pool, guarded, TurnBudget()), ExecError)
            except LongRunNeeded:
                from . import progress

                # Leave the request time to draft and check the answer after the query.
                cap = _deadline_seconds(self.deadline) - 45
                result = await execute_long(
                    self.reader_pool, guarded, time_cap_s=cap,
                    on_wait=lambda: progress.emit("note", text="Waiting for the long-query slot: another heavy query is running"),
                )
        except ExecError as exc:
            return {"status": "error", "error": "query_execution_failed", "guard_code": exc.code,
                    "text": f"Guarded query did not complete ({exc.code}); no result is available.", "rows": 0,
                    "truncated": False, "_metadata": {"sources": [f"adsb_chat.{v}" for v in guarded.views],
                        "query": {"sql": guarded.sql, "binds": guarded.binds}, "metric": metric,
                        "time": {"start": start, "end": end, "label": label}}}
        rows = [dict(zip(result.columns, row)) for row in result.rows]
        return {"status": "empty" if not rows else "ok", "text": "", "data": rows,
                "rows": len(rows), "truncated": bool(result.truncated),
                "_metadata": {"sources": [f"adsb_chat.{v}" for v in guarded.views],
                              "query": {"sql": guarded.sql, "binds": guarded.binds}, "metric": metric,
                              "time": {"start": start, "end": end, "label": label},
                              "freshness": {"status": "not_assessed",
                                            "note": "The guarded views do not provide a universal ingestion watermark; stored timestamps are not proof of source coverage."}}}



def _strip_window_binds(sql: str, binds: list, start: datetime, end: datetime) -> list:
    """Drop window values the model repeated as the first two binds.

    The server binds $1/$2 to the resolved window itself and the tool contract says ``binds`` start
    at $3, but models sometimes pass the full list ($1..$n). Shifted by two, every filter compares
    against the wrong value (aircraft_category = '2026-10-02T00:00:00Z') and the query silently
    returns nothing. Only stripped when the list covers $1..$n and its first two items are the
    window's own instants, so a genuine $3/$4 timestamp filter is never touched."""
    import re

    if len(binds) < 2:
        return binds
    indexes = [int(n) for n in re.findall(r"\$(\d+)", sql)]
    if not indexes or len(binds) != max(indexes):
        return binds

    def same(value, instant):
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError:
                return False
        else:
            return False
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return abs((parsed - instant).total_seconds()) <= 1

    return list(binds[2:]) if same(binds[0], start) and same(binds[1], end) else binds


async def _with_lock_retry(run, exec_error, attempts: int = 3):
    """Retry a query that lost a lock wait (reader role lock_timeout = 500 ms) -- a writer's brief
    exclusive lock, e.g. the ingester's startup ALTER TABLE, is transient, not a real failure."""
    for attempt in range(attempts):
        try:
            return await run()
        except exec_error as exc:
            if "LockNotAvailable" not in str(getattr(exc, "code", "")) or attempt == attempts - 1:
                raise
            await asyncio.sleep(2.0 * (attempt + 1))
