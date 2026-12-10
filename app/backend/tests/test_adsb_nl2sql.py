"""Offline tests for the ADS-B Class B NL2SQL path: guard corpus, planner, executor, answer_aggregate (no DB, no LLM)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from adsb_backend.chat_harness import llm, nl2sql
from adsb_backend.chat_harness.nl2sql import catalog as cat
from adsb_backend.chat_harness.nl2sql import executor as ex
from adsb_backend.chat_harness.nl2sql import planner as pl
from adsb_backend.chat_harness.nl2sql.guard import GuardError, validate

NOW = datetime(2026, 10, 6, 10, 0, 0, tzinfo=timezone.utc)
W6 = (NOW - timedelta(hours=6), NOW)
H = "adsb_chat.history_observation"
T = "observed_at >= $1 AND observed_at < $2"


def ok(sql, window=W6, binds=()):
    return validate(sql, window=window, model_binds=binds)


def rej(sql, code=None, window=W6, binds=()):
    with pytest.raises(GuardError) as e:
        validate(sql, window=window, model_binds=binds)
    if code:
        assert e.value.code == code, e.value.code
    return e.value.code


# ---------------------------------------------------------------- guard: good queries
def test_good_distinct_by_category_binds_and_normalisation():
    g = ok(f"select aircraft_category, count(distinct hex) as n from {H} where {T} and aircraft_category = 'Military' "
           "group by aircraft_category order by n desc")
    assert g.binds == (W6[0], W6[1], "Military")  # literal lifted into $3
    assert "$3" in g.sql and "'Military'" not in g.sql
    assert g.sql.rstrip().endswith("LIMIT 50") and g.limit == 50
    assert g.fact_views == ("history_observation",) and g.window_used


def test_unqualified_view_is_schema_qualified_and_comments_dropped():
    g = ok("select count(*) as n from live_aircraft -- trailing comment\n")
    assert "adsb_chat.live_aircraft" in g.sql and "--" not in g.sql
    assert g.binds == () and not g.window_used


def test_limit_clamped_and_join_with_model_bind_renumbered():
    g = ok("select r.country as c, count(*) as n from history_observation h join aircraft_registry r on r.icao24 = h.hex "
           "where h.observed_at >= $1 and h.observed_at < $2 and h.callsign like $3 and r.country in ('India','Nepal') "
           "group by 1 order by 2 desc limit 9999", binds=["AI%"])
    assert g.limit == 200 and "LIMIT 200" in g.sql
    assert g.binds[2:] == ("AI%", "India", "Nepal")
    assert g.views == ("history_observation", "aircraft_registry")


def test_ist_bucketing_cte_and_extract_allowed():
    ok(f"with x as (select date_trunc('hour', observed_at, 'Asia/Kolkata') as h, hex from {H} where {T}) "
       "select h, count(distinct hex) as n from x group by h order by h")
    ok(f"select extract(hour from observed_at) as hr, count(*) as n from {H} where {T} group by 1 order by 1")


def test_unused_window_params_not_bound_for_live_view():
    g = ok("select aircraft_category as c, count(*) as n from live_aircraft group by 1")
    assert g.binds == ()


def test_prediction_requires_hex_and_small_window():
    sql = ("select horizon_minutes as h, count(*) as n from adsb_chat.prediction where prediction_generated_at >= $1 "
           "and prediction_generated_at < $2 and hex = $3 group by 1")
    assert ok(sql, window=(NOW - timedelta(hours=12), NOW), binds=["800abc"]).binds[2] == "800abc"
    rej(sql.replace(" and hex = $3", ""), "key_predicate_missing")
    rej(sql, "window_too_large", window=(NOW - timedelta(days=3), NOW), binds=["800abc"])


def test_window_limits_per_view():
    q = f"select count(*) as n from {H} where {T}"
    ok(q, window=(NOW - timedelta(days=30), NOW))  # cost, not the window, picks the fast or long tier
    rej(q, "window_too_large", window=(NOW - timedelta(days=367), NOW))
    rej(q, "window_invalid", window=(NOW, NOW))
    ok("select count(*) as n from adsb_chat.recorded_anomaly where detected_at >= $1 and detected_at < $2",
       window=(NOW - timedelta(days=200), NOW))
    rej("select count(*) as n from adsb_chat.border_event where entered_at >= $1 and entered_at < $2", "window_too_large",
        window=(NOW - timedelta(days=367), NOW))


# ---------------------------------------------------------------- guard: malicious corpus (ALL rejected)
MALICIOUS = [
    ("select 1; select 2", "multiple_statements"),
    (f"select count(*) as n from {H} where {T}; drop table x", "multiple_statements"),
    (f"insert into {H}(hex) values ('a')", "not_select"),
    ("update adsb_chat.live_aircraft set hex='x'", "not_select"),
    ("delete from adsb_chat.live_aircraft", "not_select"),
    ("drop table flight_tracking_adsb.tactical_flights", "not_select"),
    ("create table t as select 1", "not_select"),
    ("copy adsb_chat.live_aircraft to stdout", "not_select"),
    ("set search_path = public", "not_select"),
    ("do $$ begin null; end $$", "not_select"),
    ("call p()", "not_select"),
    ("explain select 1", "not_select"),
    ("begin", "not_select"),
    ("select hex into t from adsb_chat.live_aircraft", "select_into"),
    ("select hex from adsb_chat.live_aircraft for update", "locking_clause"),
    ("select hex from adsb_chat.live_aircraft for share", "locking_clause"),
    ("select hex from flight_tracking_adsb.tactical_flights", "schema_not_allowed"),
    ("select hex from tactical_flights", "unknown_relation"),
    ("select hex from public.users", "schema_not_allowed"),
    ("select relname from pg_catalog.pg_class", "schema_not_allowed"),
    ("select relname from pg_class", "unknown_relation"),
    ("select table_name from information_schema.tables", "schema_not_allowed"),
    ("select usename from pg_shadow", "unknown_relation"),
    ("select hex from adsb_chat.live_aircraft where hex in (select usename from pg_user)", "unknown_relation"),
    ("select pg_sleep(5)", "from_required"),
    ("select pg_sleep(5) as s from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select dblink('x','select 1') as s from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select pg_read_file('/etc/passwd') as s from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select pg_catalog.pg_read_file('/etc/passwd') as s from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select now() as t from adsb_chat.live_aircraft", None),
    ("select current_timestamp as t from adsb_chat.live_aircraft", "node_not_allowed"),
    ("select hex from adsb_chat.live_aircraft, generate_series(1,100000000) g", "cross_join"),
    ("select hex from adsb_chat.live_aircraft cross join generate_series(1,10) g", "join_not_allowed"),
    ("select hex from adsb_chat.live_aircraft l join generate_series(1,10) g on true", "from_item_not_allowed"),
    ("select generate_series(1,100000000) as g from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select unnest(standard_weekdays) as d from adsb_chat.pol_profile", "function_not_allowed"),
    ("select * from adsb_chat.live_aircraft", "select_star"),
    ("select l.* from adsb_chat.live_aircraft l", "select_star"),
    ("select count(*) as n, * from adsb_chat.live_aircraft", "select_star"),
    ("select ctid from adsb_chat.live_aircraft", "unknown_column"),
    ("select password from adsb_chat.live_aircraft", "unknown_column"),
    ("select l from adsb_chat.live_aircraft l", "unknown_column"),
    (f"select hex from {H}", "time_predicate_missing"),
    (f"select hex from {H} where observed_at >= $1", "time_predicate_missing"),
    (f"select hex from {H} where observed_at >= $1 or observed_at < $2", "time_predicate_missing"),
    (f"select hex from {H} where observed_at >= '2020-01-01' and observed_at < '2030-01-01'", "time_predicate_missing"),
    (f"select hex from {H} where {T} and observed_at > '2020-01-01'", "time_comparison_not_allowed"),
    (f"select hex from {H} where {T} and observed_at > $3", "bind_missing"),
    (f"select hex from {H} where {T} and observed_at >= $1 - 1", None),
    (f"select hex from {H} where {T} and callsign = '2026-01-01'::timestamptz", "cast_not_allowed"),
    (f"select count(*) as n from {H} where observed_at >= now() - interval '1 day' and observed_at < $2", None),
    (f"select hex from {H} where {T} union select usename from pg_user", "set_operation"),
    (f"select hex from {H} where {T} union all select hex from {H} where {T}", "set_operation"),
    (f"select hex from {H} where {T} intersect select hex from adsb_chat.live_aircraft", "set_operation"),
    ("with recursive r as (select 1 as n union all select n+1 from r) select n from r", "recursive_cte"),
    (f"with x as (select hex from {H}) select hex from x", "time_predicate_missing"),
    ("with x as (delete from adsb_chat.live_aircraft returning hex) select hex from x", "not_select"),
    ("with live_aircraft as (select 1 as hex) select hex from live_aircraft", "cte_name_conflict"),
    ("select hex from adsb_chat.live_aircraft where hex = 'a' /* ; drop table x */ ; drop table y", "multiple_statements"),
    ("select hex from аdsb_chat.live_aircraft", "non_ascii_sql"),
    ('select hex from "аdsb_chat".live_aircraft', "non_ascii_sql"),
    ('select hex from "adsb_chat ".live_aircraft', "schema_not_allowed"),
    ('select hex from "ADSB_CHAT".live_aircraft', "schema_not_allowed"),
    ('select hex from adsb_chat."Live_Aircraft"', "unknown_relation"),
    ("select hex from adsb_chat.live_aircraft where hex = 'аbc'", "non_ascii_sql"),
    ("select a from (select a from (select a from (select a from (select hex as a from adsb_chat.live_aircraft) s1) s2) s3) s4",
     "subquery_depth"),
    ("select count(*) as n from adsb_chat.live_aircraft where hex in (select hex from adsb_chat.live_aircraft where hex in "
     "(select hex from adsb_chat.live_aircraft where hex in (select hex from adsb_chat.live_aircraft)))", "subquery_depth"),
    ("select a.hex from adsb_chat.live_aircraft a join adsb_chat.pol_profile p on a.hex = p.hex join adsb_chat.aircraft_registry r "
     "on r.icao24 = a.hex join adsb_chat.airport ap on ap.ident = a.origin_airport_icao", "too_many_joins"),
    ("select a.hex from adsb_chat.live_aircraft a join adsb_chat.pol_profile p on true", "join_key_required"),
    ("select a.hex from adsb_chat.live_aircraft a join adsb_chat.pol_profile p on a.callsign = p.hex", "join_key_not_allowed"),
    (f"select a.hex from {H} a join adsb_chat.border_event b on a.hex = b.hex where a.{T.replace('observed_at', 'a.observed_at')}",
     None),
    ("select a.hex from adsb_chat.live_aircraft a natural join adsb_chat.pol_profile p", "join_not_allowed"),
    ("select a.hex from adsb_chat.live_aircraft a right join adsb_chat.pol_profile p on a.hex = p.hex", "join_not_allowed"),
    ("select a.hex from adsb_chat.live_aircraft a full join adsb_chat.pol_profile p on a.hex = p.hex", "join_not_allowed"),
    ("select a.hex from adsb_chat.live_aircraft a join adsb_chat.pol_profile p using (hex)", "join_not_allowed"),
    ("select hex from adsb_chat.live_aircraft limit 5 offset 10", "offset_not_allowed"),
    ("select hex from adsb_chat.live_aircraft limit $3", "limit_not_integer"),
    ("select hex from adsb_chat.live_aircraft limit 0", "limit_invalid"),
    ("select hex from adsb_chat.live_aircraft order by hex fetch first 5 rows with ties", "limit_with_ties"),
    ("select distinct on (hex) hex from adsb_chat.live_aircraft", "distinct_on"),
    ("select row_number() over () as r from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select count(*) over (partition by hex) as r from adsb_chat.live_aircraft", "function_form_not_allowed"),
    ("select array_agg(hex) as r from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select string_agg(hex, ',') as r from adsb_chat.live_aircraft", "function_not_allowed"),
    ("select lower(hex) as r from adsb_chat.live_aircraft where hex ~ '^a'", "operator_not_allowed"),
    ("select hex from adsb_chat.live_aircraft where hex similar to 'a%'", "operator_not_allowed"),
    ("select hex from adsb_chat.live_aircraft where hex operator(pg_catalog.=) 'a'", "operator_not_allowed"),
    ("select hex || 'x' as r from adsb_chat.live_aircraft", "operator_not_allowed"),
    ("select hex from adsb_chat.live_aircraft where hex = any(array['a'])", "operator_not_allowed"),
    ("select hex::regclass as r from adsb_chat.live_aircraft", "cast_not_allowed"),
    ("select hex from adsb_chat.live_aircraft where lat > 1 group by rollup(hex)", "node_not_allowed"),
    ("select hex from adsb_chat.live_aircraft tablesample bernoulli (100)", "from_item_not_allowed"),
    ("select hex from lateral (select 1) x", None),
    ("select 'x' as r from adsb_chat.live_aircraft", "string_literal_not_allowed"),
    ("select case when lat > 1 then 'north' else 'south' end as r from adsb_chat.live_aircraft", "string_literal_not_allowed"),
    ("select date_trunc('century', observed_at) as r from adsb_chat.live_aircraft", "function_literal_not_allowed"),
    ("select date_trunc('day', observed_at, 'America/New_York') as r from adsb_chat.live_aircraft", "function_literal_not_allowed"),
    ("select extract(epoch from observed_at) as r from adsb_chat.live_aircraft", "function_literal_not_allowed"),
    ("select hex from adsb_chat.live_aircraft where exists (select 1 from adsb_chat.pg_x)", None),
    ("select hex from adsb_chat.live_aircraft where hex = $1", "window_param_misused"),
    ("select hex from adsb_chat.live_aircraft where hex = $9", "bind_missing"),
    ("select hex from adsb_chat.live_aircraft where hex = $3", "bind_missing"),
    ("select $1 as r from adsb_chat.live_aircraft", "window_param_misused"),
    ("select hex from adsb_chat.live_aircraft where lat > 1 and lat < 2 and hex = (select hex from nowhere)", None),
    ("select 1", "from_required"),
    ("", "empty_sql"),
    ("select hex from adsb_chat.live_aircraft where " + " or ".join(["lat > 1"] * 800), "sql_too_long"),
    ("select (", "parse_error"),
    ("select hex from adsb_chat.live_aircraft where", "parse_error"),
    ("selec hex", "parse_error"),
]


@pytest.mark.parametrize("sql,code", MALICIOUS)
def test_malicious_corpus_rejected(sql, code):
    got = rej(sql)
    if code is not None:
        assert got == code


def test_every_corpus_entry_is_actually_rejected():
    rejected = 0
    for sql, _ in MALICIOUS:
        with pytest.raises(GuardError):
            validate(sql, window=W6)
        rejected += 1
    assert rejected >= 100


def test_literal_lifting_not_inlining():
    g = ok("select hex from adsb_chat.live_aircraft where callsign = 'EVIL'' OR ''1''=''1'")
    assert "EVIL" not in g.sql and g.binds == ("EVIL' OR '1'='1",)
    # literal compared with a timestamp column is never lifted (injection of time bounds)
    rej(f"select hex from {H} where {T} and observed_at = '2026-10-01'", "time_comparison_not_allowed")
    # literal against a numeric column is rejected rather than lifted
    rej("select hex from adsb_chat.live_aircraft where lat = 'x'", "string_literal_not_allowed")


def test_comment_tricks_are_normalised_away():
    g = ok("select hex from adsb_chat.live_aircraft where hex = 'a' /* ; drop table x */ -- ' ; drop table y\n")
    assert "drop" not in g.sql.lower() and "/*" not in g.sql and g.binds == ("a",)


def test_model_binds_validated():
    rej("select hex from adsb_chat.live_aircraft where hex = $3", "binds_invalid", binds=[{"a": 1}])
    rej("select hex from adsb_chat.live_aircraft where hex = $3", "binds_invalid", binds=["x" * 65])
    rej("select hex from adsb_chat.live_aircraft where hex = $3", "binds_invalid", binds=list("abcdefghi"))
    assert ok("select hex from adsb_chat.live_aircraft where hex = $3", binds=["800abc"]).binds == ("800abc",)


def test_time_predicate_must_be_on_each_fact_scope():
    rej(f"with x as (select hex from {H} where {T}) select count(*) as n from x where hex in (select hex from {H})",
        "time_predicate_missing")
    ok(f"with x as (select hex from {H} where {T}) select count(*) as n from x where hex in (select hex from {H} where {T})")


def test_guard_error_repairable_flag():
    assert GuardError("unknown_column").repairable and GuardError("parse_error").repairable
    assert not GuardError("function_not_allowed").repairable and not GuardError("time_predicate_missing").repairable


# ---------------------------------------------------------------- catalog
def test_catalog_subset_and_prompt():
    assert [v.name for v in cat.select_subset("top 5 aircraft types seen yesterday")][0] == "history_observation"
    assert cat.select_subset("how many border zone events per zone")[0].name == "border_event"
    assert cat.select_subset("how many military aircraft right now")[0].name == "live_aircraft"
    assert cat.select_subset("zzz")  # never empty
    text = cat.render_prompt(cat.select_subset("anomalies by severity"))
    assert "recorded_anomaly" in text and "detected_at" in text
    assert cat.join_allowed(("history_observation", "hex"), ("aircraft_registry", "icao24"))
    assert not cat.join_allowed(("history_observation", "hex"), ("prediction", "hex"))
    assert cat.VIEWS["history_observation"].max_span_days == 366 and cat.VIEWS["prediction"].max_span_days == 2
    assert cat.VIEWS["live_aircraft"].max_span_days is None and len(cat.VIEWS) == 8


# ---------------------------------------------------------------- planner
def test_resolve_window_relative_calendar_and_errors():
    w, k = pl.resolve_window({"kind": "last_n", "amount": 24, "unit": "hours"}, NOW)
    assert (w.start, w.end) == (NOW - timedelta(hours=24), NOW) and k == "last_n"
    w, _ = pl.resolve_window({"kind": "yesterday"}, NOW)  # NOW = 15:30 IST on 2026-10-06
    assert w.start == datetime(2026, 10, 4, 18, 30, tzinfo=timezone.utc) and w.end == datetime(2026, 10, 5, 18, 30, tzinfo=timezone.utc)
    w, _ = pl.resolve_window({"kind": "today"}, NOW)
    assert w.start == datetime(2026, 10, 5, 18, 30, tzinfo=timezone.utc) and w.end == NOW
    w, _ = pl.resolve_window({"kind": "dates", "start_date": "2026-10-01", "end_date": "2026-10-02"}, NOW)
    assert w.start == datetime(2026, 9, 30, 18, 30, tzinfo=timezone.utc) and w.end == datetime(2026, 10, 2, 18, 30, tzinfo=timezone.utc)
    for bad in ({"kind": "last_n", "amount": -1, "unit": "hours"}, {"kind": "last_n", "amount": 5, "unit": "years"},
                {"kind": "dates", "start_date": "yesterday"}, {"kind": "dates", "start_date": "2027-01-01"}):
        with pytest.raises(pl.PlanError):
            pl.resolve_window(bad, NOW)
    w, k = pl.resolve_window(None, NOW)
    assert k == "none" and w.end - w.start == timedelta(hours=24)


def _fake(plan):
    calls = []

    async def fake(messages, schema, *, max_tokens=800, timeout=8.0):
        calls.append(messages)
        item = plan.pop(0) if isinstance(plan, list) else plan
        if isinstance(item, Exception):
            raise item
        return item

    fake.calls = calls
    return fake


def test_planner_server_resolves_window_and_ignores_model_window_binds():
    raw = {"intent": "aggregate", "time_window": {"kind": "last_n", "amount": 6, "unit": "hours"},
           "metric": {"name": "unique", "definition": "distinct hex\nper category", "unit": "aircraft"},
           "sql": f"select count(*) as n from {H} where {T};", "binds": ["2020-01-01", "2030-01-01"]}
    p = asyncio.run(pl.plan_question("q", cat.select_subset("history"), NOW, _fake(raw)))
    assert p.window.start == NOW - timedelta(hours=6) and p.sql.endswith("$2") and "\n" not in p.metric_definition
    # model-supplied window binds can never reach $1/$2: guard binds are server window + model binds from $3
    g = validate(p.sql, window=(p.window.start, p.window.end), model_binds=p.binds)
    assert g.binds == (p.window.start, p.window.end)


def test_planner_not_aggregate_and_prompt_contents():
    f = _fake({"intent": "not_aggregate"})
    assert asyncio.run(pl.plan_question("hello", cat.select_subset("hello"), NOW, f)) is None
    sys_text = f.calls[0][0]["content"]
    assert cat.CATALOG_VERSION in sys_text and "Asia/Kolkata" in sys_text
    assert "2026-10-06 10:00:00" in f.calls[0][1]["content"] and "15:30:00" in f.calls[0][1]["content"]


# ---------------------------------------------------------------- llm client (no network)
def test_llm_parse_and_schema_check():
    assert llm.parse_json_object('<think>x</think>```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json_object('noise {"a": {"b": 2}} tail') == {"a": {"b": 2}}
    for bad in ("", "[1]", "not json"):
        with pytest.raises(llm.LLMUnavailable):
            llm.parse_json_object(bad)
    with pytest.raises(llm.LLMUnavailable):
        llm._check({"intent": 3}, {"type": "object", "properties": {"intent": {"type": "string"}}})
    with pytest.raises(llm.LLMUnavailable):
        llm._check({}, {"type": "object", "required": ["intent"]})
    assert llm.strip_think("<think>a\nb</think>  ok") == "ok"


def test_llm_base_url(monkeypatch):
    monkeypatch.delenv("LLM_BASE", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://h:1/")
    assert llm._base() == "http://h:1/v1"
    monkeypatch.setenv("LLM_BASE", "http://h:2/v1")
    assert llm._base() == "http://h:2/v1"


def test_llm_complete_json_maps_failures(monkeypatch):
    async def boom(payload, timeout):
        raise llm.LLMUnavailable("timeout")

    monkeypatch.setattr(llm, "_chat", boom)
    with pytest.raises(llm.LLMUnavailable):
        asyncio.run(llm.complete_json([{"role": "user", "content": "x"}], {"type": "object"}))
    seen = {}

    async def good(payload, timeout):
        seen.update(payload)
        return '{"intent": "aggregate"}'

    monkeypatch.setattr(llm, "_chat", good)
    out = asyncio.run(llm.complete_json([{"role": "user", "content": "x"}], {"type": "object", "required": ["intent"]}))
    assert out == {"intent": "aggregate"} and seen["temperature"] == 0.0
    assert seen["chat_template_kwargs"] == {"enable_thinking": False} and seen["messages"][0]["role"] == "system"


# ---------------------------------------------------------------- executor
class FakeCursorStmt:
    def __init__(self, conn):
        self.conn = conn

    def get_attributes(self):
        class A:
            def __init__(self, n):
                self.name = n
        return [A(c) for c in self.conn.cols]

    def cursor(self, *binds, prefetch=None, timeout=None):
        self.conn.events.append(("cursor", binds, prefetch) if timeout is None else ("cursor", binds, prefetch, timeout))
        rows = self.conn.rows

        class It:
            def __aiter__(self_inner):
                async def gen():
                    for r in rows:
                        yield FakeRec(self.conn.cols, r)
                return gen()
        return It()


class FakeRec:
    def __init__(self, cols, vals):
        self.cols, self.vals = cols, vals

    def keys(self):
        return self.cols

    def values(self):
        return self.vals


class FakeTx:
    def __init__(self, conn, kw):
        self.conn, self.kw = conn, kw

    async def __aenter__(self):
        self.conn.events.append(("tx", self.kw))

    async def __aexit__(self, *a):
        self.conn.events.append(("tx_end",))


class FakeConn:
    def __init__(self, rows=(), cols=("n",), explain=None, err=None):
        self.rows, self.cols, self.events, self.err = list(rows), list(cols), [], err
        self.explain = explain if explain is not None else json.dumps([{"Plan": {"Total Cost": 100.0, "Plan Rows": 10}}])

    def transaction(self, **kw):
        return FakeTx(self, kw)

    async def execute(self, sql, *a):
        self.events.append(("execute", sql))

    async def fetchval(self, sql, *binds):
        self.events.append(("explain", sql, binds))
        if self.err:
            raise self.err
        return self.explain

    async def prepare(self, sql):
        self.events.append(("prepare", sql))
        return FakeCursorStmt(self)


class FakePool:
    def __init__(self, conn):
        self.conn, self.acquires = conn, []

    def acquire(self, timeout=None):
        self.acquires.append(timeout)
        pool = self

        class CM:
            async def __aenter__(self_inner):
                return pool.conn

            async def __aexit__(self_inner, *a):
                pool.conn.events.append(("release",))
        return CM()


def _guarded(sql=f"select count(*) as n from {H} where {T}"):
    return ok(sql)


def test_executor_readonly_txn_timeout_explain_before_execute():
    conn = FakeConn(rows=[[5]])
    pool = FakePool(conn)
    res = asyncio.run(ex.execute(pool, _guarded()))
    kinds = [e[0] for e in conn.events]
    assert kinds == ["tx", "execute", "explain", "prepare", "cursor", "tx_end", "release"]
    assert conn.events[0][1] == {"isolation": "repeatable_read", "readonly": True}
    assert "statement_timeout" in conn.events[1][1] and "4s" in conn.events[1][1]
    assert conn.events[2][1].startswith("EXPLAIN (FORMAT JSON) ") and "ANALYZE" not in conn.events[2][1]
    assert conn.events[4][2] == 50 and pool.acquires == [2.0]
    assert res.rows == [[5]] and res.columns == ["n"] and not res.truncated


@pytest.mark.parametrize("plan", [
    [{"Plan": {"Total Cost": 4_000_000.0, "Plan Rows": 10}}],
    [{"Plan": {"Total Cost": 100.0, "Plan Rows": 1, "Plans": [{"Plan Rows": 18_000_000, "Node Type": "Seq Scan"}]}}],
])
def test_executor_hands_broad_plans_to_long_tier_without_executing(plan):
    conn = FakeConn(explain=json.dumps(plan))
    with pytest.raises(ex.LongRunNeeded) as e:
        asyncio.run(ex.execute(FakePool(conn), _guarded()))
    assert e.value.code == "needs_long_run" and e.value.est_cost == plan[0]["Plan"]["Total Cost"]
    assert "prepare" not in [x[0] for x in conn.events] and "cursor" not in [x[0] for x in conn.events]


@pytest.mark.parametrize("plan", [
    [{"Plan": {"Total Cost": 9e9, "Plan Rows": 10}}],
    [{"Plan": {"Total Cost": 100.0, "Plan Rows": 1, "Plans": [{"Plan Rows": 9e9, "Node Type": "Seq Scan"}]}}],
])
def test_executor_rejects_plans_over_long_caps(plan):
    for fn in (ex.execute, ex.execute_long):
        conn = FakeConn(explain=json.dumps(plan))
        with pytest.raises(ex.ExecError) as e:
            asyncio.run(fn(FakePool(conn), _guarded()))
        assert e.value.code == "plan_too_broad" and "cursor" not in [x[0] for x in conn.events]


class _CancelOnCursor(FakeConn):
    async def prepare(self, sql):
        class QueryCanceledError(Exception):
            pass

        class Stmt(FakeCursorStmt):
            def cursor(self_inner, *a, **k):
                raise QueryCanceledError()
        return Stmt(self)


def test_fast_tier_timeout_during_query_escalates_to_long_tier():
    with pytest.raises(ex.LongRunNeeded):
        asyncio.run(ex.execute(FakePool(_CancelOnCursor()), _guarded()))
    with pytest.raises(ex.ExecError) as e:  # on the long tier the same cancellation is final
        asyncio.run(ex.execute_long(FakePool(_CancelOnCursor()), _guarded()))
    assert e.value.code == "long_timeout"


def test_execute_long_uses_long_timeout_and_single_slot(monkeypatch):
    conn = FakeConn(rows=[[219673]], explain=json.dumps([{"Plan": {"Total Cost": 1_500_000.0, "Plan Rows": 2_000_000}}]))
    res = asyncio.run(ex.execute_long(FakePool(conn), _guarded()))
    assert res.rows == [[219673]]
    assert ("execute", "SET LOCAL statement_timeout = '600s'") in conn.events
    assert ("execute", "SET LOCAL work_mem = '128MB'") in conn.events
    assert [e for e in conn.events if e[0] == "cursor"][0][3] == 610
    assert conn.events[0][1] == {"isolation": "repeatable_read", "readonly": True}
    monkeypatch.setattr(ex, "LONG_QUEUE_WAIT_S", 0.05)

    async def busy():
        ex._long_sem = asyncio.Semaphore(0)
        try:
            await ex.execute_long(FakePool(conn), _guarded())
        finally:
            ex._long_sem = None
    with pytest.raises(ex.ExecError) as e:
        asyncio.run(busy())
    assert e.value.code == "long_busy"



def test_execute_long_fits_the_callers_remaining_time():
    """The agentic path passes its remaining request time: the statement timeout never outlives it."""
    conn = FakeConn(rows=[[19]], explain=json.dumps([{"Plan": {"Total Cost": 1_500_000.0, "Plan Rows": 2_000_000}}]))
    ex._long_sem = None
    asyncio.run(ex.execute_long(FakePool(conn), _guarded(), time_cap_s=200))
    assert ("execute", "SET LOCAL statement_timeout = '199s'") in conn.events or \
        ("execute", "SET LOCAL statement_timeout = '200s'") in conn.events
    with pytest.raises(ex.ExecError) as e:
        asyncio.run(ex.execute_long(FakePool(conn), _guarded(), time_cap_s=40))
    assert e.value.code == "long_no_time"


def test_execute_long_reports_a_queue_wait_once():
    conn = FakeConn(rows=[[1]], explain=json.dumps([{"Plan": {"Total Cost": 1_500_000.0, "Plan Rows": 2_000_000}}]))
    waits = []

    async def queued():
        ex._long_sem = asyncio.Semaphore(1)
        await ex._long_sem.acquire()  # someone else's long query holds the slot
        asyncio.get_running_loop().call_later(0.05, ex._long_sem.release)
        try:
            return await ex.execute_long(FakePool(conn), _guarded(), time_cap_s=300, on_wait=lambda: waits.append(1))
        finally:
            ex._long_sem = None

    assert asyncio.run(queued()).rows == [[1]]
    assert waits == [1]

def test_executor_caps_rows_bytes_cells():
    conn = FakeConn(rows=[["x" * 5000, i] for i in range(500)], cols=["a", "b"])
    g = ok("select callsign as a, id as b from adsb_chat.recorded_anomaly where detected_at >= $1 and detected_at < $2 limit 200")
    res = asyncio.run(ex.execute(FakePool(conn), g))
    assert all(len(r[0].encode()) <= ex.MAX_CELL_BYTES + 3 for r in res.rows)
    assert res.truncated and res.truncated_reason == "byte_cap" and len(res.rows) < 200
    conn = FakeConn(rows=[[i] for i in range(500)])
    g = ok("select id as n from adsb_chat.recorded_anomaly where detected_at >= $1 and detected_at < $2 limit 5")
    res = asyncio.run(ex.execute(FakePool(conn), g))
    assert len(res.rows) == 5 and res.truncated and res.truncated_reason == "row_cap"


def test_executor_turn_budget_and_error_mapping():
    b = ex.TurnBudget()
    conn = FakeConn(rows=[[1]])
    asyncio.run(ex.execute(FakePool(conn), _guarded(), b))
    asyncio.run(ex.execute(FakePool(conn), _guarded(), b))
    assert (b.selects, b.explains) == (2, 2)
    with pytest.raises(ex.ExecError) as e:
        asyncio.run(ex.execute(FakePool(conn), _guarded(), b))
    assert e.value.code == "turn_budget_exhausted"

    class QueryCanceledError(Exception):
        pass

    class UndefinedColumnError(Exception):
        pass

    with pytest.raises(ex.ExecError) as e:
        asyncio.run(ex.execute(FakePool(FakeConn(err=QueryCanceledError())), _guarded()))
    assert e.value.code == "statement_timeout" and not e.value.repairable
    with pytest.raises(ex.ExecError) as e:
        asyncio.run(ex.execute(FakePool(FakeConn(err=UndefinedColumnError())), _guarded()))
    assert e.value.repairable


# ---------------------------------------------------------------- answer_aggregate
GOOD_PLAN = {"intent": "aggregate", "time_window": {"kind": "last_n", "amount": 6, "unit": "hours"},
             "metric": {"name": "unique_aircraft", "definition": "distinct ICAO24 per category", "unit": "aircraft"},
             "sql": f"select aircraft_category as category, count(distinct hex) as unique_aircraft from {H} where {T} "
                    "group by 1 order by 2 desc", "binds": []}


def run_answer(plans, conn=None, pool="default", question="how many unique aircraft by category in the last 6 hours", **kw):
    conn = conn or FakeConn(rows=[["Military", 1414], ["Other", 938]], cols=["category", "unique_aircraft"])
    fake = _fake(plans)
    pool = FakePool(conn) if pool == "default" else pool
    out = asyncio.run(nl2sql.answer_aggregate(question, as_of=NOW,
                                              reader_pool=pool, complete_json=fake, **kw))
    return out, fake, conn


def test_answer_aggregate_happy_path_markdown():
    out, fake, conn = run_answer(dict(GOOD_PLAN))
    assert out.tool == "nl2sql_aggregate" and out.rows == 2
    t = out.text
    assert "| category | unique_aircraft |" in t and "| Military | 1,414 |" in t
    assert "COUNT(DISTINCT hex) = unique aircraft" in t
    assert "2026-10-06 09:30:00 IST to 2026-10-06 15:30:00 IST" in t and "end exclusive" in t and "UTC" not in t
    assert "adsb_chat.history_observation" in t and "Rows: 2 returned" in t and "Caveat:" in t
    ex_binds = [e for e in conn.events if e[0] == "explain"][0][2]
    assert ex_binds == (NOW - timedelta(hours=6), NOW)
    assert len(fake.calls) == 1


def test_answer_aggregate_shows_max_50_rows():
    rows = [[f"c{i}", i] for i in range(120)]
    plan = dict(GOOD_PLAN, sql=GOOD_PLAN["sql"] + " limit 120")
    out, _, _ = run_answer(plan, FakeConn(rows=rows, cols=["category", "unique_aircraft"]))
    assert out.rows == 120 and out.text.count("\n| c") == 50 and "50 shown" in out.text


def test_answer_aggregate_returns_none_on_every_failure_mode():
    class Pool:
        pass

    cases = {
        "not_aggregate": ({"intent": "not_aggregate"}, None),
        "llm_unavailable": (llm.LLMUnavailable("timeout"), None),
        "plan_error": ({"intent": "aggregate", "time_window": {"kind": "last_n", "amount": -3, "unit": "hours"}, "sql": "select 1"}, None),
        "no_sql": ({"intent": "aggregate"}, None),
        "guard_reject": (dict(GOOD_PLAN, sql="select * from adsb_chat.live_aircraft"), None),
        "guard_reject_nonrepairable": (dict(GOOD_PLAN, sql=f"select pg_sleep(1) as s from {H} where {T}"), None),
        "window_too_large": (dict(GOOD_PLAN, time_window={"kind": "last_n", "amount": 400, "unit": "days"}), None),
        "plan_too_broad": (dict(GOOD_PLAN), FakeConn(explain=json.dumps([{"Plan": {"Total Cost": 9e9, "Plan Rows": 1}}]))),
    }
    for name, (plan, conn) in cases.items():  # no window in the question: the plan's window is used
        out, _, _ = run_answer(plan if isinstance(plan, list) else [plan, plan], conn, question="unique aircraft by category")
        assert out is None, name
    out, _, _ = run_answer(dict(GOOD_PLAN), pool=None)  # no reader pool -> None, and the LLM is never needed
    assert out is None


def test_answer_aggregate_pool_unavailable_does_not_call_llm(monkeypatch):
    from adsb_backend.chat_harness import reader_pool

    monkeypatch.delenv("ADSB_HARNESS_DATABASE_URL", raising=False)
    monkeypatch.setattr(reader_pool, "_pool", None)
    fake = _fake(dict(GOOD_PLAN))
    out = asyncio.run(nl2sql.answer_aggregate("count aircraft by category in the last 6 hours", as_of=NOW, complete_json=fake))
    assert out is None and fake.calls == []
    assert asyncio.run(reader_pool.get_reader_pool()) is None


def test_answer_aggregate_never_raises():
    async def boom(*a, **k):
        raise RuntimeError("kaboom")

    out = asyncio.run(nl2sql.answer_aggregate("count aircraft", as_of=NOW, reader_pool=FakePool(FakeConn()), complete_json=boom))
    assert out is None
    assert asyncio.run(nl2sql.answer_aggregate("", as_of=NOW, reader_pool=FakePool(FakeConn()))) is None


def test_repair_once_for_column_errors_same_window():
    bad = dict(GOOD_PLAN, sql=GOOD_PLAN["sql"].replace("aircraft_category as category", "category_x as category"))
    good = dict(GOOD_PLAN, time_window={"kind": "last_n", "amount": 1, "unit": "hours"})  # model tries to change window
    out, fake, conn = run_answer([bad, good])
    assert out is not None and len(fake.calls) == 2
    assert "unknown_column" in fake.calls[1][-1]["content"]
    ex_binds = [e for e in conn.events if e[0] == "explain"][0][2]
    assert ex_binds == (NOW - timedelta(hours=6), NOW)  # window pinned across the repair
    # second failure is final
    out, fake, _ = run_answer([bad, bad])
    assert out is None and len(fake.calls) == 2
    # non-repairable guard errors never trigger a repair call
    out, fake, _ = run_answer([dict(GOOD_PLAN, sql=f"select pg_sleep(1) as s from {H} where {T}")])
    assert out is None and len(fake.calls) == 1


def test_db_budget_two_selects_two_explains_even_with_repairs():
    class UndefinedColumnError(Exception):
        pass

    conn = FakeConn(err=UndefinedColumnError())
    out, fake, _ = run_answer([dict(GOOD_PLAN), dict(GOOD_PLAN)], conn)
    assert out is None and len([e for e in conn.events if e[0] == "explain"]) == 2
    assert len(fake.calls) == 2


def test_logs_have_no_question_or_sql(caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        run_answer(dict(GOOD_PLAN))
        run_answer({"intent": "not_aggregate"})
    text = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("adsb."))
    assert "unique aircraft by category" not in text and "select" not in text.lower()


def test_answer_aggregate_returns_long_run_instead_of_refusing():
    broad = FakeConn(rows=[[219673]], cols=["military_aircraft"],
                     explain=json.dumps([{"Plan": {"Total Cost": 1_500_000.0, "Plan Rows": 2_024_424}}]))
    skipped = []
    plan = dict(GOOD_PLAN, time_window={"kind": "dates", "start_date": "2026-09-01", "end_date": "2026-09-30"})
    out, fake, conn = run_answer(plan, broad, question="how many military aircraft were tracked in september", on_skip=skipped.append)
    assert isinstance(out, nl2sql.LongRun) and skipped == [] and len(fake.calls) == 1
    assert out.est_rows == 2_024_424 and "cursor" not in [e[0] for e in conn.events]
    res = asyncio.run(out.run())
    assert "| 219,673 |" in res.text and "Query time:" in res.text and "long query" in res.text
    assert "2026-09-01 00:00:00 IST to 2026-10-01 00:00:00 IST" in res.text


def test_window_stated_in_question_overrides_model_window():
    # the model answered "last 6 hours" with an unusable unit; the server resolves the stated window itself
    plan = dict(GOOD_PLAN, time_window={"kind": "last_n", "amount": 6, "unit": "hrs-ish"})
    out, _, conn = run_answer([plan, plan])
    assert out is not None and "(last 6 hours)" in out.text
    assert [e for e in conn.events if e[0] == "explain"][0][2] == (NOW - timedelta(hours=6), NOW)


def test_resolve_window_accepts_unit_spellings():
    for unit, hours in (("hour", 6), ("hrs", 6), ("d", 144), ("week", 1008), ("months", 4320)):
        w, _ = pl.resolve_window({"kind": "last_n", "amount": 6, "unit": unit}, NOW)
        assert (w.end - w.start) == timedelta(hours=hours), unit
    with pytest.raises(pl.PlanError):
        pl.resolve_window({"kind": "last_n", "amount": 6, "unit": "fortnights"}, NOW)
