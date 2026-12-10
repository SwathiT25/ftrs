"""Unit tests for the unified assistant: temporal helpers, SQL guard, number
guard, date-resolver hotfixes, deterministic live report and the agent loop.

No database file, LLM or change-detection service is needed: the resolver's DB
lookups are monkeypatched and the agent runs against an in-memory snapshot and
a scripted fake LLM client.
"""
from __future__ import annotations

import json
import time
from datetime import date, timedelta
from types import SimpleNamespace

import duckdb
import pytest

from geoint.modules.assistant.application import agent as agent_mod
from geoint.modules.assistant.application import live_resolver
from geoint.modules.assistant.application.live_pipeline import render_live_report
from geoint.modules.assistant.domain.semantic_layer import ALLOWED_TABLES, Snapshot
from geoint.modules.assistant.domain.sql_guard import SQLGuardError, execute_sql, validate_sql
from geoint.modules.assistant.domain.temporal import TemporalError, expand_to_distinct_pair, parse_iso


# ------------------------------------------------------------------ temporal

def test_parse_iso_is_strict():
    assert parse_iso("2026-05-26") == date(2026, 5, 26)
    for bad in ("26-05-2026", "May 26", "2026/05/26", "", None):
        with pytest.raises(TemporalError):
            parse_iso(bad)


def test_expand_steps_start_backward_over_cloud_gap():
    # Asaphila-style: no passes between 28 Apr and 5 Jul; both ends snapped to 5 Jul.
    available = [date(2026, 4, 28), date(2026, 7, 5), date(2026, 8, 30)]
    pre, post, note = expand_to_distinct_pair(
        date(2026, 7, 5), date(2026, 7, 5), date(2026, 5, 26), date(2026, 6, 26), available)
    assert (pre, post) == (date(2026, 4, 28), date(2026, 7, 5))
    assert note and "28-04-2026" in note and "05-07-2026" in note


def test_expand_steps_end_forward_when_that_is_closer():
    available = [date(2026, 1, 1), date(2026, 5, 30), date(2026, 7, 2)]
    pre, post, _ = expand_to_distinct_pair(
        date(2026, 5, 30), date(2026, 5, 30), date(2026, 5, 26), date(2026, 6, 26), available)
    assert (pre, post) == (date(2026, 5, 30), date(2026, 7, 2))


def test_expand_is_bounded():
    available = [date(2025, 1, 1), date(2026, 7, 5), date(2027, 1, 1)]
    pre, post, note = expand_to_distinct_pair(
        date(2026, 7, 5), date(2026, 7, 5), date(2026, 5, 26), date(2026, 6, 26), available,
        max_expand_days=60)
    assert pre == post and note is None


# ----------------------------------------------------------------- SQL guard

@pytest.mark.parametrize("sql", [
    "SELECT location_name, SUM(changed_area_km2) FROM v_change_events GROUP BY 1",
    "WITH m AS (SELECT * FROM v_locations) SELECT location_name FROM m",
    "SELECT l.location_name FROM v_locations l JOIN v_region_groups g ON l.center_lat BETWEEN g.min_lat AND g.max_lat",
    "SELECT COUNT(*) FROM v_acquisitions WHERE acquisition_date > DATE '2026-01-01';",
])
def test_guard_allows_analytics_selects(sql):
    assert validate_sql(sql, ALLOWED_TABLES)


@pytest.mark.parametrize("sql", [
    "DROP TABLE v_locations",
    "DELETE FROM v_locations",
    "INSERT INTO v_locations VALUES (1)",
    "ATTACH '/app/db/geoint_master.duckdb' AS m",
    "COPY v_locations TO '/tmp/x.csv'",
    "PRAGMA database_list",
    "SET threads = 1",
    "SELECT 1; SELECT 2",
    "SELECT * FROM locations",
    "SELECT * FROM change_runs",
    "SELECT * FROM main.v_locations",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM 'data.csv'",
    "SELECT * FROM duckdb_tables()",
    "SELECT * FROM information_schema.tables",
    "SELECT getenv('HOME')",
    "SELECT current_setting('threads')",
    "SELECT 1",
    "",
])
def test_guard_blocks_everything_else(sql):
    with pytest.raises(SQLGuardError):
        validate_sql(sql, ALLOWED_TABLES)


def _fixture_snapshot() -> Snapshot:
    conn = duckdb.connect(":memory:")
    conn.execute("""CREATE TABLE v_change_events AS SELECT * FROM (VALUES
        ('c1', 1, 'Khurnak_2', DATE '2024-03-01', DATE '2024-03-20', 2024, 3, 19, 1.25, 2.5, 50.0, 49.0,
         0.0, 1.0, 1.0, 0.0, 4, TRUE, 'mccanet', 'live'),
        ('c2', 2, 'Asaphila', DATE '2024-05-01', DATE '2024-06-01', 2024, 6, 31, 0.5, 1.0, 50.0, 48.0,
         5.0, 3.0, 6.0, 0.1, 2, TRUE, 'mccanet', 'live'),
        ('c3', 2, 'Asaphila', DATE '2023-05-01', DATE '2023-06-01', 2023, 6, 31, 0.0, 0.0, 50.0, 48.0,
         5.0, 3.0, 6.0, 0.1, 0, FALSE, 'mccanet', 'live')
    ) t(change_id, location_id, location_name, before_date, after_date, after_year, after_month,
        interval_days, changed_area_km2, changed_area_pct, total_area_km2, valid_area_km2,
        cloud_before_pct, cloud_after_pct, cloud_union_pct, cloud_area_km2, feature_count,
        has_change, model_name, source)""")
    conn.execute("""CREATE TABLE v_locations AS SELECT * FROM (VALUES
        (1, 'Khurnak_2', 33.7, 79.0, 3.0, 400, DATE '2016-01-01', DATE '2026-09-27', 50.0, 1, 1.25, 0.0),
        (2, 'Asaphila', 28.4, 93.2, 3.0, 513, DATE '2016-01-01', DATE '2026-09-27', 23.0, 2, 0.5, 0.2)
    ) t(location_id, location_name, center_lat, center_lon, radius_km, acquisition_count,
        first_acquisition, latest_acquisition, monitored_area_km2, change_event_count,
        total_changed_km2, total_cloud_area_km2)""")
    conn.execute("""CREATE TABLE v_acquisitions AS SELECT 2 AS location_id, 'Asaphila' AS location_name,
        DATE '2026-04-28' + INTERVAL (i * 7) DAY AS acquisition_date, 2026 AS acq_year, 4 AS acq_month,
        1 AS mosaic_count, 23.0 AS area_km2 FROM range(0, 5) r(i)""")
    conn.execute("CREATE TABLE v_region_groups (region_group VARCHAR, min_lat DOUBLE, max_lat DOUBLE, "
                 "min_lon DOUBLE, max_lon DOUBLE)")
    conn.execute("SET enable_external_access = false")
    conn.execute("SET lock_configuration = true")
    return Snapshot(conn=conn, built_at=time.time(), as_of="2026-09-30 10:00",
                    catalog_min=date(2016, 1, 1), catalog_max=date(2026, 9, 27),
                    location_names=["Asaphila", "Khurnak_2"],
                    row_counts={"v_change_events": 3, "v_locations": 2, "v_acquisitions": 5, "v_region_groups": 0})


def test_execute_sql_returns_rows_and_caps():
    snap = _fixture_snapshot()
    res = execute_sql(snap.cursor(), "SELECT location_name, changed_area_km2 FROM v_change_events ORDER BY 2 DESC",
                      ALLOWED_TABLES, max_rows=2)
    assert res.columns == ["location_name", "changed_area_km2"]
    assert res.row_count == 2 and res.truncated
    assert res.rows[0] == {"location_name": "Khurnak_2", "changed_area_km2": 1.25}


def test_snapshot_connection_cannot_touch_files():
    snap = _fixture_snapshot()
    with pytest.raises(duckdb.Error):
        snap.cursor().execute("SELECT * FROM read_csv('/etc/passwd')")
    with pytest.raises(duckdb.Error):
        snap.cursor().execute("SET enable_external_access = true")


# --------------------------------------------------------------- number guard

def test_number_guard_accepts_traceable_and_rounded_values():
    evidence = ['{"rows": [{"location_name": "Khurnak_2", "t": 3.551975, "after_date": "2024-03-20"}]}']
    ans = "Khurnak_2 changed the most: **3.55 km²** (3.5520 km²), last on 20-03-2024. Top 3 in 2024."
    assert agent_mod.unsupported_values(ans, evidence) == []


def test_number_guard_rejects_invented_values_and_dates():
    evidence = ['{"rows": [{"t": 3.551975, "after_date": "2024-03-20"}]}']
    assert "4.2" in agent_mod.unsupported_values("It was 4.2 km².", evidence)
    assert "21-03-2024" in agent_mod.unsupported_values("On 21-03-2024.", evidence)


def test_number_guard_rejects_rounding_nonzero_to_zero():
    evidence = ['{"changed_area_pct": 0.04}']
    assert agent_mod.unsupported_values("That is 0.0% of the area.", evidence) == ["0.0"]


# ------------------------------------------------------ date resolver hotfixes

@pytest.fixture
def fake_catalog(monkeypatch):
    def install(dates):
        monkeypatch.setattr(live_resolver, "resolve_location", lambda cfg, name: {
            "location_id": 2, "location_name": "Asaphila", "center_lat": 28.4, "center_lon": 93.2, "radius_m": 3000})
        monkeypatch.setattr(live_resolver, "get_available_dates",
                            lambda cfg, lid: sorted(dates, reverse=True))
    return install


def test_yearless_date_never_resolves_to_sentinel_year(fake_catalog):
    fake_catalog([date(2026, 5, 20), date(2026, 6, 20)])
    res = live_resolver.resolve_dates(SimpleNamespace(), "Asaphila", "explicit_range",
                                      {"date_from": "26th May", "date_to": "26th June"},
                                      today=date(2026, 9, 30))
    assert (res.pre_date, res.post_date) == (date(2026, 5, 20), date(2026, 6, 20))
    assert any("interpreted as 2026" in n for n in res.notes)


def test_cloud_gap_expands_instead_of_failing(fake_catalog):
    # Nothing between 28 Apr and 5 Jul: both endpoints used to collapse onto 5 Jul.
    fake_catalog([date(2026, 4, 28), date(2026, 7, 5), date(2026, 9, 1)])
    res = live_resolver.resolve_dates(SimpleNamespace(), "Asaphila", "explicit_range",
                                      {"date_from": "2026-06-10", "date_to": "2026-06-26"},
                                      today=date(2026, 9, 30))
    assert res.pre_date < res.post_date
    assert res.notes, "an expanded or widened window must be disclosed"


def test_errors_never_mention_sentinel_year(fake_catalog):
    fake_catalog([date(2020, 1, 1), date(2020, 1, 8)])
    with pytest.raises(live_resolver.DateResolutionError) as exc:
        live_resolver.resolve_dates(SimpleNamespace(), "Asaphila", "explicit_range",
                                    {"date_from": "May 26", "date_to": "June 26"}, today=date(2026, 9, 30))
    assert "4001" not in str(exc.value)


# ------------------------------------------------------------- live report

def test_live_report_is_deterministic_and_keeps_notes_out_of_the_body():
    fact = {"location_name": "Asaphila", "pre_date_human": "30-05-2026", "post_date_human": "04-07-2026",
            "duration_human": "35 days", "total_region_area_sqkm": 23.0244, "area_changed_sqkm": 0.172,
            "change_percentage": 1.2576, "cloud_before_percentage": 13.93, "cloud_after_percentage": 0,
            "notes": ["Requested 26-05-2026 -> 26-06-2026; nearest clear acquisitions used."]}
    text = render_live_report(fact)
    assert "detected 0.172 sq km of changed area" in text and "1.26%" in text and "30-05-2026" in text
    assert "This represents a minor change in the region." in text
    assert text.startswith("# Change Detection Summary") and "Note" not in text and "Timeline" not in text


def test_timeline_only_when_asked_and_compact_when_long():
    from geoint.modules.assistant.application.live_pipeline import render_timeline
    base = {"location_name": "Shakatoe Western Bhutan", "pre_date_human": "12-12-2020",
            "post_date_human": "08-06-2025", "duration_human": "roughly 54 months",
            "area_changed_sqkm": 0.1646, "change_percentage": 1.26}
    acq = [(date(2020, 12, 12) + timedelta(days=6 * i)).isoformat() for i in range(298)]
    passes = [{"before": acq[i], "after": acq[i + 1], "changed_km2": 0.001 * (i + 1), "changed_pct": 0.01}
              for i in range(38)]
    tl = {"acquisitions": acq, "passes": passes}
    assert "Timeline" not in render_live_report({**base, "timeline": tl})
    text = render_timeline(tl)
    assert "298 clear images between 12-12-2020" in text and "38 pass-by-pass changes" in text
    assert text.count("\n| ") == 12          # header + separator + 10 largest rows
    assert "## Timeline" in render_live_report({**base, "timeline": tl, "show_timeline": True})


# --------------------------------------------------------------- agent loop

class _ScriptedClient:
    """Stands in for the yukta LLM client: returns scripted replies in order."""
    model_name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def generate(self, messages, tools=None, **kwargs):
        self.seen.append([dict(m) for m in messages])
        content, calls = self.replies.pop(0)
        return SimpleNamespace(content=content, tool_calls=calls)


def _call(name, **args):
    return {"id": f"call_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _agent(monkeypatch, replies):
    client = _ScriptedClient(replies)
    monkeypatch.setattr(agent_mod, "build_llm_client", lambda cfg, temperature=None: client)
    snap = _fixture_snapshot()
    agent = agent_mod.GeoIntAgent.__new__(agent_mod.GeoIntAgent)
    agent.config = SimpleNamespace(llm=SimpleNamespace(backend="fake"), db=None)
    agent._live_factory = None
    agent._live = None
    agent.snapshots = SimpleNamespace(get=lambda: snap, get_for_scope=lambda: snap)
    return agent, client


def test_agent_answers_analytics_with_one_sql_call(monkeypatch):
    agent, client = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT location_name, changed_area_km2 FROM v_change_events "
                                              "WHERE after_year = 2024 ORDER BY 2 DESC LIMIT 1")]),
        ("Khurnak_2 had the most change in 2024: 1.25 km².", []),
    ])
    out = agent.run("which location changed most in 2024?")
    assert out["flow"] == "analytics"
    assert out["answer"] == "Khurnak_2 had the most change in 2024: 1.25 km²."
    assert out["rows"] == [{"location_name": "Khurnak_2", "changed_area_km2": 1.25}]
    assert out["intent"]["llm_calls"] == 2 and out["answer_deterministic"] is None
    tool_msg = client.seen[1][-1]
    assert tool_msg["role"] == "tool" and "Khurnak_2" in tool_msg["content"]


def test_agent_replaces_hallucinated_numbers_with_table(monkeypatch):
    agent, _ = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT location_name, changed_area_km2 FROM v_change_events "
                                              "WHERE after_year = 2024 ORDER BY 2 DESC")]),
        ("Khurnak_2 changed 9.87 km².", []),
    ])
    out = agent.run("change in 2024?")
    assert out["intent"]["guard"]["replaced"] is True
    assert "9.87" not in out["answer"] and "| Khurnak_2 | 1.25 |" in out["answer"]
    assert out["answer_deterministic"] == out["answer"]


def test_agent_feeds_sql_errors_back_for_self_correction(monkeypatch):
    agent, client = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT total_change FROM v_change_events")]),
        ("", [_call("query_analytics_sql", sql="SELECT SUM(changed_area_km2) AS total FROM v_change_events")]),
        ("Total change is 1.75 km².", []),
    ])
    out = agent.run("total change?")
    assert "error" in json.loads(client.seen[1][-1]["content"])
    assert out["answer"] == "Total change is 1.75 km²."
    assert [t["ok"] for t in out["intent"]["tools"]] == [False, True]


def test_agent_greeting_needs_no_llm(monkeypatch):
    agent, client = _agent(monkeypatch, [])
    out = agent.run("hi!")
    assert out["flow"] == "greeting" and client.seen == []


def test_agent_general_answer_skips_number_guard(monkeypatch):
    agent, _ = _agent(monkeypatch, [("NDVI ranges from -1 to 1.", [])])
    out = agent.run("what is NDVI?")
    assert out["flow"] == "general" and out["answer"] == "NDVI ranges from -1 to 1."


def test_agent_includes_history(monkeypatch):
    agent, client = _agent(monkeypatch, [("Sure.", [])])
    agent.run("and in 2023?", history=[{"role": "user", "content": "top location in 2024"},
                                       {"role": "assistant", "content": "Khurnak_2"}])
    roles = [m["role"] for m in client.seen[0]]
    assert roles == ["system", "user", "assistant", "user"]


def test_live_report_never_shows_small_nonzero_as_zero():
    from geoint.modules.assistant.application.live_pipeline import _fmt_num
    assert _fmt_num(0.00003) == "0.00003"
    assert _fmt_num(0.0) == "0"
    assert _fmt_num(12.345678) == "12.3457"


# ------------------------------------------------- window snapping (inside-out)

def test_window_uses_first_and_last_acquisition_inside():
    from geoint.modules.assistant.domain.temporal import pick_pair_in_window
    # Real Asaphila passes around the reported query "May 26 and June 26".
    available = [date(2026, 5, 15), date(2026, 5, 19), date(2026, 5, 20), date(2026, 5, 30),
                 date(2026, 6, 2), date(2026, 7, 4), date(2026, 7, 5)]
    pre, post, notes = pick_pair_in_window(date(2026, 5, 26), date(2026, 6, 26), available)
    note = " ".join(notes)
    assert (pre, post) == (date(2026, 5, 30), date(2026, 6, 2))
    assert "the first clear image in the window" in note and "the last clear image in the window" in note


def test_window_steps_outside_only_when_needed():
    from geoint.modules.assistant.domain.temporal import pick_pair_in_window
    available = [date(2026, 5, 20), date(2026, 6, 10), date(2026, 7, 4)]
    pre, post, notes = pick_pair_in_window(date(2026, 6, 1), date(2026, 6, 26), available)
    note = " ".join(notes)
    assert pre == date(2026, 6, 10) or post == date(2026, 6, 10)
    assert "only one clear image" in note
    assert pick_pair_in_window(date(2020, 1, 1), date(2020, 2, 1), available) == (None, None, [])


def test_exact_window_needs_no_note():
    from geoint.modules.assistant.domain.temporal import pick_pair_in_window
    available = [date(2026, 5, 26), date(2026, 6, 1), date(2026, 6, 26)]
    assert pick_pair_in_window(date(2026, 5, 26), date(2026, 6, 26), available) == (
        date(2026, 5, 26), date(2026, 6, 26), [])


def test_month_only_range_covers_whole_months(fake_catalog):
    fake_catalog([date(2026, 5, 2), date(2026, 5, 30), date(2026, 6, 29), date(2026, 7, 3)])
    res = live_resolver.resolve_dates(SimpleNamespace(), "Asaphila", "explicit_range",
                                      {"date_from": "May 2026", "date_to": "June 2026"}, today=date(2026, 9, 30))
    assert (res.pre_date, res.post_date) == (date(2026, 5, 2), date(2026, 6, 29))


# ---------------------------------------------------- conversation memory

def test_agent_passes_conversation_memory_and_returns_context(monkeypatch):
    agent, client = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT SUM(changed_area_km2) AS total FROM v_change_events "
                                              "WHERE location_name = 'Asaphila' AND after_year = 2023")]),
        ("Asaphila recorded 0 km² in 2023.", []),
    ])
    out = agent.run("and in 2023?", history=[
        {"role": "user", "content": "total change in Asaphila in 2024"},
        {"role": "assistant", "content": "Asaphila recorded 0.5 km² in 2024.",
         "context": "analytics SQL: SELECT ... WHERE location_name = 'Asaphila' AND after_year = 2024"}])
    memory = [m for m in client.seen[0] if m["role"] == "system" and m["content"].startswith("Conversation memory")]
    assert memory and "Asaphila" in memory[0]["content"]
    assert "after_year = 2023" in out["context"]


def test_numbers_restated_from_history_pass_the_guard(monkeypatch):
    agent, _ = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT SUM(changed_area_km2) AS total FROM v_change_events "
                                              "WHERE after_year = 2024")]),
        ("2024: 1.75 km², versus 3.25 km² in 2023 (from before).", []),
    ])
    out = agent.run("and 2024?", history=[{"role": "assistant", "content": "2023 total was 3.25 km²."}])
    assert out["intent"]["guard"].get("replaced") is not True


def test_ungrounded_location_figures_force_a_tool_call(monkeypatch):
    agent, client = _agent(monkeypatch, [
        ("Khurnak_2 changed 9.99 km² in 2023.", []),              # invented, no tool
        ("", [_call("query_analytics_sql", sql="SELECT SUM(changed_area_km2) AS t FROM v_change_events "
                                              "WHERE location_name = 'Khurnak_2'")]),
        ("Khurnak_2 changed 1.25 km² in total.", []),
    ])
    out = agent.run("and Khurnak_2?")
    assert out["answer"] == "Khurnak_2 changed 1.25 km² in total."
    assert any(m["role"] == "system" and "did not come from a tool" in m["content"] for m in client.seen[1])


def test_persistently_ungrounded_answer_is_withheld(monkeypatch):
    agent, _ = _agent(monkeypatch, [("Asaphila had 7.77 km².", []), ("Asaphila had 7.77 km².", [])])
    out = agent.run("asaphila?")
    assert "7.77" not in out["answer"] and out["intent"]["guard"]["ungrounded"] is True


# ------------------------------------------------ "May 26 and June 26" = months

@pytest.mark.parametrize("query,expected", [
    ("Highlights changes in Asaphila area between May 26 and June 26", (date(2026, 5, 1), date(2026, 6, 30))),
    ("change in Galwan from Jan 25 to March 25", (date(2025, 1, 1), date(2025, 3, 31))),
    ("what changed in Khurnak_2 in Aug '26", (date(2026, 8, 1), date(2026, 8, 31))),
])
def test_repeated_two_digit_number_after_months_is_a_year(monkeypatch, query, expected):
    from geoint.modules.assistant.domain.temporal import month_year_reading
    monkeypatch.setenv("ASSISTANT_TODAY", "2026-09-30")
    r = month_year_reading(query, date(2016, 1, 1))
    assert (r["start"], r["end"]) == expected and "Dates read as" in r["note"]


@pytest.mark.parametrize("query", [
    "between May 5 and June 20",          # different numbers -> days
    "between May 26th and June 26th",     # ordinals -> days
    "between May 29 and June 29",         # 2029 is in the future -> days
    "top 5 locations in 2024",            # no month-number pairs
    "change between 2026-05-26 and 2026-06-26",
])
def test_day_readings_are_left_alone(monkeypatch, query):
    from geoint.modules.assistant.domain.temporal import month_year_reading
    monkeypatch.setenv("ASSISTANT_TODAY", "2026-09-30")
    assert month_year_reading(query, date(2016, 1, 1)) is None


def test_month_range_uses_first_in_first_month_and_last_in_last_month():
    from geoint.modules.assistant.domain.temporal import pick_pair_in_window
    asaphila = [date(2026, 4, 24), date(2026, 5, 15), date(2026, 5, 19), date(2026, 5, 20), date(2026, 5, 30),
                date(2026, 6, 2), date(2026, 7, 4), date(2026, 7, 5)]
    pre, post, _ = pick_pair_in_window(date(2026, 5, 1), date(2026, 6, 30), asaphila)
    assert (pre, post) == (date(2026, 5, 15), date(2026, 6, 2))


def test_agent_asks_when_month_or_day_reading_is_ambiguous(monkeypatch):
    monkeypatch.setenv("ASSISTANT_TODAY", "2026-09-30")
    agent, client = _agent(monkeypatch, [("Do you mean May-June 2026 or 26-05-2026 to 26-06-2026?", [])])
    out = agent.run("total change between May 26 and June 26")
    hint = [m for m in client.seen[0] if m["role"] == "system" and m["content"].startswith("Date ambiguity")]
    assert hint
    assert "start_date=2026-05-01" in hint[0]["content"] and "end_date=2026-06-30" in hint[0]["content"]
    assert "start_date=2026-05-26" in hint[0]["content"] and "end_date=2026-06-26" in hint[0]["content"]
    assert out["flow"] == "general" and "?" in out["answer"]


def test_reading_is_remembered_when_user_answers_the_question(monkeypatch):
    monkeypatch.setenv("ASSISTANT_TODAY", "2026-09-30")
    agent, client = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT SUM(changed_area_km2) AS t FROM v_change_events "
                                              "WHERE after_date BETWEEN DATE '2026-05-01' AND DATE '2026-06-30'")]),
        ("Total: 0 km².", []),
    ])
    out = agent.run("the months", history=[
        {"role": "user", "content": "total change between May 26 and June 26"},
        {"role": "assistant", "content": "Do you mean the months May-June 2026, or 26 May to 26 June 2026?"}])
    assert any("May 2026" in n and "June 2026" in n for n in out["notes"])


def test_window_note_explains_gap_to_window_end():
    from geoint.modules.assistant.domain.temporal import pick_pair_in_window
    asaphila = [date(2026, 5, 15), date(2026, 5, 30), date(2026, 6, 2), date(2026, 7, 4)]
    pre, post, notes = pick_pair_in_window(date(2026, 5, 1), date(2026, 6, 30), asaphila)
    assert (pre, post) == (date(2026, 5, 15), date(2026, 6, 2))
    t1 = next(n for n in notes if n.startswith("**Before (T1)"))
    t2 = next(n for n in notes if n.startswith("**After (T2)"))
    assert "no clear image from 01-05-2026 to 14-05-2026" in t1
    assert "You asked up to 30-06-2026" in t2 and "03-06-2026 to 30-06-2026" in t2 and "04-07-2026" in t2


def test_corrupted_output_is_detected_and_replaced(monkeypatch):
    assert agent_mod.corrupted("| 2020 | 1.10\uc11c0 |", "Show the yearly change trend for Galwan Valley")
    assert not agent_mod.corrupted("0.5 km² · 12 µm → Δ 3%", "trend?")
    assert not agent_mod.corrupted("कुल परिवर्तन 1.25 km²", "कुल परिवर्तन कितना है?")
    agent, _ = _agent(monkeypatch, [
        ("", [_call("query_analytics_sql", sql="SELECT location_name, changed_area_km2 FROM v_change_events "
                                              "WHERE after_year = 2024 ORDER BY 2 DESC")]),
        ("Khurnak_2: 1.2\uc11c5 km².", []),
    ])
    out = agent.run("change in 2024?")
    assert out["intent"]["guard"]["replaced"] is True and "\uc11c" not in out["answer"]


# ------------------------------------------------------------------------------------------------ missing exact days
def test_questions_that_name_exact_days_are_recognised():
    from geoint.modules.assistant.application.agent import names_exact_days

    for q in ("what changed in Mugu between 26-09-2026 and 27-09-2026", "from 2026-09-26 to 2026-09-27", "between 26th May and 26th June",
              "changes between May 26 and June 26", "on 5 July", "26/09/2026"):
        assert names_exact_days(q), q
    for q in ("top 5 locations in 2024", "change in Asaphila in May 2026", "last 3 months in Khurnak", "between April and July 2026"):
        assert not names_exact_days(q), q


def test_a_missing_day_gets_two_earlier_and_two_later_options():
    from datetime import date

    from geoint.modules.assistant.application.agent import missing_day_offer

    have = [date(2026, 9, d) for d in (23, 24, 25, 27, 28, 30)]
    text = missing_day_offer("Mugu", have, [("before", date(2026, 9, 26)), ("after", date(2026, 9, 27))])
    assert "26-09-2026" in text and "(the before date) has no picture" in text
    assert "25-09-2026, 24-09-2026" in text and "27-09-2026, 28-09-2026" in text
    assert "27-09-2026) has no picture" not in text                     # the day that exists is not reported
    assert missing_day_offer("Mugu", have, [("before", date(2026, 9, 25)), ("after", date(2026, 9, 27))]) is None
    none_later = missing_day_offer("Mugu", have, [("before", date(2026, 9, 25)), ("after", date(2026, 10, 9))])
    assert "Nearest later pictures: none" in none_later


def test_a_day_with_no_picture_gets_two_earlier_and_two_later_options_and_no_comparison(monkeypatch):
    """Mugu has pictures on 24, 25, 27, 28 September but none on the 26th: say so, offer options, and do not run anything."""
    from geoint.modules.assistant.infrastructure import live_db

    monkeypatch.setenv("ASSISTANT_TODAY", "2026-09-30")
    agent, client = _agent(monkeypatch, [("", [_call("run_live_change_detection", location_name="Mugu", mode="range", start_date="2026-09-26", end_date="2026-09-27")])])
    monkeypatch.setattr(agent, "_resolve_name", lambda name: {"location_id": 48, "location_name": "Mugu"})
    monkeypatch.setattr(agent, "_live_pipeline", lambda: SimpleNamespace(config=SimpleNamespace(db=None), execute_intent=lambda *a, **k: pytest.fail("no comparison may run")))
    monkeypatch.setattr(live_db, "get_available_dates", lambda cfg, lid: [date(2026, 9, d) for d in (28, 27, 25, 24, 23)])
    out = agent.run("What changed in Mugu between 26-09-2026 and 27-09-2026?")
    assert out["flow"] == "general" and len(client.seen) == 1                       # one model call, then the fixed reply
    text = out["answer"]
    assert "26-09-2026" in text and "(the before date) has no picture" in text
    assert "25-09-2026, 24-09-2026" in text and "27-09-2026, 28-09-2026" in text and "Tell me which two dates" in text
    assert "Change Detection Summary" not in text


# ------------------------------------------------- "what changed in the last 7 days?" (no place named)
from geoint.modules.assistant.application import portfolio as portfolio_mod  # noqa: E402

_NAMES = ["Asaphila", "Khurnak_2"]


def test_a_change_question_with_no_place_is_a_question_about_all_places():
    now = date(2024, 6, 5)
    req = portfolio_mod.portfolio_request("show me the changes in the last 7 days", _NAMES, None, now)
    assert req and req["start"] == date(2024, 5, 29) and req["end"] == now and req["limit"] == 10
    assert portfolio_mod.portfolio_request("what changed recently?", _NAMES, None, now)["start"] == date(2024, 5, 29)
    assert portfolio_mod.portfolio_request("top 5 locations with change in the last 30 days", _NAMES, None, now)["limit"] == 5


@pytest.mark.parametrize("query", [
    "what changed in Khurnak_2 in the last 7 days?",          # a place is named
    "compare the last 7 days with the last 30 days",           # another kind of question
    "change at 33.70, 79.00 in the last week",                 # coordinates are a place
    "show the changes",                                       # no time at all: left to the assistant
    "hello",
])
def test_other_questions_are_not_taken_over(query):
    assert portfolio_mod.portfolio_request(query, _NAMES, None, date(2024, 6, 5)) is None


def test_a_follow_up_about_the_place_just_discussed_is_not_taken_over():
    history = [{"role": "user", "content": "change in Asaphila last month"}, {"role": "assistant", "content": "..."}]
    assert portfolio_mod.portfolio_request("and there in the last 7 days?", _NAMES, history, date(2024, 6, 5)) is None
    assert portfolio_mod.portfolio_request("show the changes in the last 7 days", _NAMES, history, date(2024, 6, 5)) is not None


def test_the_agent_lists_the_places_with_change_without_asking_for_a_place(monkeypatch):
    monkeypatch.setattr(portfolio_mod, "today", lambda: date(2024, 6, 5))
    agent, client = _agent(monkeypatch, [])
    out = agent.run("show me changes in the last 7 days")
    assert out["flow"] == "analytics" and out["intent"]["llm_calls"] == 0 and not client.seen
    assert [r["location_name"] for r in out["rows"]] == ["Asaphila"]
    assert "1 location showed change" in out["answer"] and "| 1 | Asaphila | 0.5 |" in out["answer"] and "01-06-2024" in out["answer"]
    assert "which location" not in out["answer"].lower() and "“show change at Asaphila”" in out["answer"]


def test_when_nothing_is_stored_for_the_period_the_answer_says_so_and_shows_the_latest_results(monkeypatch):
    monkeypatch.setattr(portfolio_mod, "today", lambda: date(2026, 10, 27))
    agent, _ = _agent(monkeypatch, [])
    out = agent.run("what changed in the last 7 days?")
    assert out["answer"].startswith("No change was recorded between 20-10-2026 → 27-10-2026: the stored results end on 01-06-2024")
    assert [r["location_name"] for r in out["rows"]] == ["Asaphila"]
    assert any("Results end on 01-06-2024" in n for n in out["notes"])


# ------------------------------------------------- "when was the change highest at <place>?"
def test_a_peak_question_about_one_place_is_read_with_typos_and_a_period():
    now = date(2024, 6, 5)
    req = portfolio_mod.place_peak_request("when we can see highest changes in Asaphila in last 2 monhts", _NAMES, now)
    assert req["location"] == "Asaphila" and req["start"] == date(2024, 4, 5) and req["end"] == now
    assert portfolio_mod.place_peak_request("when was the highest change at Asaphila", _NAMES, now)["start"] is None
    assert portfolio_mod.place_peak_request("highest change in the last 2 months", _NAMES, now) is None      # no place: the portfolio answer
    assert portfolio_mod.place_peak_request("show change at Asaphila last month", _NAMES, now) is None        # not a peak question


def test_the_agent_names_the_dates_of_the_highest_change_without_the_model(monkeypatch):
    monkeypatch.setattr(portfolio_mod, "today", lambda: date(2024, 6, 5))
    agent, client = _agent(monkeypatch, [])
    out = agent.run("when can we see the highest changes in Asaphila in the last 2 months")
    assert out["flow"] == "analytics" and out["intent"]["llm_calls"] == 0 and not client.seen
    assert "highest change at Asaphila" in out["answer"] and "| 1 |" in out["answer"]
