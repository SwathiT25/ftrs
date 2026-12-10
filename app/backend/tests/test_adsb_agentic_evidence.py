"""Focused offline tests for the agentic ADS-B evidence provider."""
import asyncio
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from types import ModuleType
from types import SimpleNamespace

import pytest

from adsb_backend.chat_harness.agentic.evidence import EvidenceProvider


AS_OF = datetime(2026, 10, 7, 12, 0, tzinfo=timezone.utc)
START = (AS_OF - timedelta(hours=1)).isoformat()
END = AS_OF.isoformat()


class _Acquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, *args):
        return False


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Connection:
    def __init__(self):
        self.executed = []

    def transaction(self, **kwargs):
        return _Transaction()

    async def execute(self, sql):
        self.executed.append(sql)


class _Pool:
    def __init__(self):
        self.conn = _Connection()

    def acquire(self, **kwargs):
        return _Acquire(self.conn)


def provider(app=None, reader=None, deadline=None):
    return EvidenceProvider(app, reader, AS_OF, deadline or time.monotonic() + 5)


def test_definitions_are_yukta_async_callables_with_parameter_lists():
    p = provider()
    defs = p.definitions()
    assert all(isinstance(d["parameters"], list) and asyncio.iscoroutinefunction(d["function"]) for d in defs)
    names = {d["name"] for d in defs}
    assert {"get_aircraft_status", "query_analytics", "query_geographic_activity"} <= names
    geo = next(d for d in defs if d["name"] == "query_geographic_activity")
    assert "Polygon/boundary geometry is not exposed" in geo["description"]


def test_explicit_plan_tool_returns_structured_record_without_classifier(monkeypatch):
    from adsb_backend.chat_harness import tools

    seen = {}

    async def fake_status(conn, plan, as_of):
        seen["plan"] = plan
        return tools.ToolResult("get_aircraft_status", "latest stored row", rows=1)

    monkeypatch.setitem(tools.TOOLS, "status", fake_status)
    p = provider(_Pool())
    result = asyncio.run(p.execute("get_aircraft_status", {"entity_kind": "hex", "entity": "ABC123"}))
    assert seen["plan"].entity.value == "abc123"
    assert seen["plan"].intent == "status"
    assert result["sources"] == ["tactical_flights", "tactical_flight_history"]
    assert result["status"] == "ok" and result["text"] == "latest stored row"
    assert result["freshness"]["status"] == "not_assessed"
    assert result["id"] == "evidence-0001"
    json.dumps(result)


def test_nonstandard_status_identifier_is_preserved_and_typed_in_evidence(monkeypatch):
    from adsb_backend.chat_harness import tools

    seen = {}

    async def fake_status(conn, plan, as_of):
        seen["entity"] = plan.entity
        return tools.ToolResult("get_aircraft_status", "stored identifier result", rows=1)

    monkeypatch.setitem(tools.TOOLS, "status", fake_status)
    p = provider(_Pool())
    result = asyncio.run(p.execute("get_aircraft_status", {
        "entity_kind": "hex", "entity": "41E19DB3"}))

    assert seen["entity"].kind == "stored_identifier"
    assert seen["entity"].value == "41E19DB3"
    assert seen["entity"].variants() == ["41E19DB3"]
    assert result["query"] == {
        "entity_kind": "stored_identifier",
        "entity": "41E19DB3",
        "identifier_class": "stored_nonstandard_not_icao24",
    }
    assert result["status"] == "ok"


def test_nonstandard_history_identifier_survives_provider_normalization(monkeypatch):
    from adsb_backend.chat_harness import tools

    seen = {}

    async def fake_history(conn, plan, as_of):
        seen["entity"] = plan.entity
        seen["window"] = (plan.start, plan.end)
        return tools.ToolResult("get_aircraft_history_summary", "stored history", rows=1)

    monkeypatch.setitem(tools.TOOLS, "history", fake_history)
    result = asyncio.run(provider(_Pool()).execute("get_aircraft_history", {
        "hex": "41E19DB3", "start": START, "end": END}))

    assert seen["entity"].kind == "stored_identifier"
    assert seen["entity"].value == "41E19DB3"
    assert seen["entity"].variants() == ["41E19DB3"]
    assert seen["window"] == (AS_OF - timedelta(hours=1), AS_OF)
    assert result["query"] == {
        "entity_kind": "stored_identifier",
        "entity": "41E19DB3",
        "identifier_class": "stored_nonstandard_not_icao24",
    }
    assert result["status"] == "ok"


def test_nonstandard_validation_failure_is_not_reported_as_empty(monkeypatch):
    from adsb_backend.chat_harness import tools

    async def unexpected_status(*args):
        raise AssertionError("invalid identifier must not reach the certified tool")

    monkeypatch.setitem(tools.TOOLS, "status", unexpected_status)
    result = asyncio.run(provider(_Pool()).execute("get_aircraft_status", {
        "entity_kind": "hex", "entity": "41E19DB3!"}))
    assert result["status"] == "unsupported"
    assert result["error"] == "hex_invalid"
    assert result["rows"] == 0


def test_fixed_status_preserves_ambiguous_and_stale_markers(monkeypatch):
    from adsb_backend.chat_harness import tools

    async def fake_ambiguous(conn, plan, as_of):
        return tools.ToolResult("resolve_aircraft_reference", "Two candidates; position stale, not live.", rows=2)

    monkeypatch.setitem(tools.TOOLS, "status", fake_ambiguous)
    result = asyncio.run(provider(_Pool()).execute("get_aircraft_status", {
        "entity_kind": "callsign", "entity": "ABC123"}))
    assert result["status"] == "ambiguous"
    assert result["rows"] == 2
    assert result["freshness"]["status"] == "stale"


def test_fixed_status_marks_stale_without_claiming_freshness(monkeypatch):
    from adsb_backend.chat_harness import tools

    async def fake_stale(conn, plan, as_of):
        return tools.ToolResult("get_aircraft_status", "Position marked stale, not live.", rows=1)

    monkeypatch.setitem(tools.TOOLS, "status", fake_stale)
    result = asyncio.run(provider(_Pool()).execute("get_aircraft_status", {
        "entity_kind": "hex", "entity": "abc123"}))
    assert result["status"] == "stale"
    assert result["freshness"]["status"] == "stale"


def test_authoritative_catalog_exposes_grain_columns_constraints_and_binds():
    result = asyncio.run(provider().execute("get_adsb_catalog", {}))
    data = result["data"]
    views = {view["name"]: view for view in data["views"]}
    assert len(views) == 8
    live = {column["name"] for column in views["live_aircraft"]["columns"]}
    assert {"reg_country", "current_airspace", "origin_airport_icao"} <= live
    assert views["history_observation"]["time_column"] == "observed_at"
    constraints = data["sql_constraints"]
    binds = constraints["binds"]
    assert "$1" in binds and "$2" in binds and "$3_and_later" in binds
    assert any({join["left"], join["right"]} == {"history_observation.origin_airport_icao", "airport.ident"}
               for join in constraints["allowed_joins"])
    assert "Asia/Kolkata" in constraints["allowed_timezones"]
    assert "day" in constraints["allowed_date_trunc_units"]
    assert "hour" in constraints["allowed_extract_fields"]
    assert constraints["max_result_limit"] == 200
    assert result["id"] == "evidence-0001"
    assert result["freshness"]["status"] == "not_applicable"
    assert not result["truncated"]
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) <= 24_000


@pytest.mark.parametrize(("tool", "args", "expected"), [
    ("get_aircraft_history", {"hex": "abc123", "start": (AS_OF - timedelta(days=15)).isoformat(), "end": END}, "history_window_exceeds_14_day_tool_limit"),
    ("get_airport_activity", {"direction": "departures", "start": (AS_OF - timedelta(hours=4)).isoformat(), "end": END}, "airport_activity_window_exceeds_3_hour_tool_limit"),
])
def test_fixed_tool_period_is_rejected_instead_of_silently_shortened(tool, args, expected):
    p = provider(_Pool())
    result = asyncio.run(p.execute(tool, args))
    assert result["status"] == "unsupported"
    assert result["error"] == expected
    assert not p.app_pool.conn.executed


def test_expired_deadline_prevents_database_access():
    app = _Pool()
    p = provider(app, deadline=time.monotonic() - 1)
    result = asyncio.run(p.execute("get_live_fleet_summary", {}))
    assert result["error"] == "deadline_exceeded"
    assert not app.conn.executed


def test_unresolved_airport_is_not_reported_as_generic_unsupported(monkeypatch):
    from adsb_backend.chat_harness import tools

    async def no_airport(conn, plan, as_of):
        return None

    monkeypatch.setitem(tools.TOOLS, "airport_activity", no_airport)
    result = asyncio.run(provider(_Pool()).execute("get_airport_activity", {
        "direction": "departures", "airport_kind": "airport_name", "airport": "unknown field",
        "start": START, "end": END}))
    assert result["status"] == "unresolved"
    assert result["error"] == "airport_reference_unresolved"


def test_guarded_sql_uses_reader_executor_and_keeps_geographic_fields(monkeypatch):
    guard = ModuleType("adsb_backend.chat_harness.nl2sql.guard")
    executor = ModuleType("adsb_backend.chat_harness.nl2sql.executor")

    class GuardError(Exception):
        def __init__(self, code):
            self.code = code

    def validate(sql, *, window, model_binds):
        assert window == (AS_OF - timedelta(hours=1), AS_OF)
        assert model_binds == []
        assert "current_airspace" in sql
        return SimpleNamespace(sql=sql, binds=(), views=("live_aircraft",))

    calls = {}

    async def fake_execute(pool, guarded, budget):
        calls["views"] = guarded.views
        return SimpleNamespace(columns=["airspace", "aircraft"], rows=[["India", 3]], truncated=False)

    guard.GuardError = GuardError
    guard.validate = validate
    executor.ExecError = type("ExecError", (Exception,), {})
    executor.LongRunNeeded = type("LongRunNeeded", (Exception,), {})
    executor.TurnBudget = lambda: object()
    executor.execute = fake_execute
    executor.execute_long = fake_execute
    monkeypatch.setitem(sys.modules, guard.__name__, guard)
    monkeypatch.setitem(sys.modules, executor.__name__, executor)
    p = provider(reader=object())
    result = asyncio.run(p.execute("query_geographic_activity", {
        "sql": "SELECT current_airspace AS airspace, count(*) AS aircraft FROM adsb_chat.live_aircraft GROUP BY current_airspace LIMIT 10",
        "start": START, "end": END, "metric": "aircraft rows grouped by stored current_airspace label"}))
    assert result["status"] == "ok"
    assert result["data"] == [{"airspace": "India", "aircraft": 3}]
    assert calls["views"] == ("live_aircraft",)
    assert result["freshness"]["status"] == "not_assessed"
    json.dumps(result)


def test_unsupported_polygon_function_is_reported_as_guarded_not_executed(monkeypatch):
    guard = ModuleType("adsb_backend.chat_harness.nl2sql.guard")
    executor = ModuleType("adsb_backend.chat_harness.nl2sql.executor")

    class GuardError(Exception):
        code = "function_not_allowed"

    def validate(*args, **kwargs):
        raise GuardError("function_not_allowed")

    guard.GuardError = GuardError
    guard.validate = validate
    executor.ExecError = type("ExecError", (Exception,), {})
    executor.LongRunNeeded = type("LongRunNeeded", (Exception,), {})
    executor.TurnBudget = lambda: object()
    executor.execute = lambda *args, **kwargs: None
    executor.execute_long = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, guard.__name__, guard)
    monkeypatch.setitem(sys.modules, executor.__name__, executor)
    p = provider(reader=object())
    result = asyncio.run(p.execute("query_geographic_activity", {
        "sql": "SELECT ST_Within(lat, lon) AS inside FROM adsb_chat.live_aircraft LIMIT 1",
        "start": START, "end": END, "metric": "polygon inclusion"}))
    assert result["status"] == "unsupported"
    assert result["error"] == "sql_guard_rejected"
    assert "polygon geometry is not exposed" in result["text"]
    assert result["guard_code"] == "function_not_allowed"


def test_window_values_repeated_as_binds_are_stripped():
    """The model sometimes passes $1/$2 too; shifted by two, every filter matched nothing (2026-10-09)."""
    from datetime import datetime, timezone
    from adsb_backend.chat_harness.agentic.evidence import _strip_window_binds

    start = datetime(2026, 10, 2, tzinfo=timezone.utc)
    end = datetime(2026, 10, 9, tzinfo=timezone.utc)
    sql = ("SELECT hex FROM adsb_chat.history_observation WHERE aircraft_category = $3 AND "
           "(current_airspace = $4 OR reg_country = $5) AND observed_at >= $1 AND observed_at < $2")
    full = ["2026-10-02T00:00:00Z", "2026-10-09T00:00:00Z", "Military", "China", "China"]
    assert _strip_window_binds(sql, full, start, end) == ["Military", "China", "China"]
    # Already correct: untouched.
    assert _strip_window_binds(sql, ["Military", "China", "China"], start, end) == ["Military", "China", "China"]
    # A genuine timestamp filter in $3/$4 that is not the window stays.
    sql2 = "SELECT 1 FROM t WHERE ts >= $1 AND ts < $2 AND a >= $3 AND a < $4"
    other = ["2026-10-05T00:00:00Z", "2026-10-06T00:00:00Z"]
    assert _strip_window_binds(sql2, other, start, end) == other


def test_lock_timeouts_are_retried_then_surface():
    import asyncio
    from adsb_backend.chat_harness.agentic import evidence
    from adsb_backend.chat_harness.nl2sql.executor import ExecError

    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ExecError("db_error:LockNotAvailableError")
        return "ok"

    async def run():
        orig = asyncio.sleep
        async def fast_sleep(_):
            await orig(0)
        evidence.asyncio.sleep = fast_sleep
        try:
            return await evidence._with_lock_retry(flaky, ExecError)
        finally:
            evidence.asyncio.sleep = orig

    assert asyncio.run(run()) == "ok" and len(calls) == 3

    async def other():
        raise ExecError("long_busy")

    try:
        asyncio.run(evidence._with_lock_retry(other, ExecError))
    except ExecError as exc:
        assert exc.code == "long_busy"
    else:
        raise AssertionError("non-lock errors must not be retried")
