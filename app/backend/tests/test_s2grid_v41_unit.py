"""Offline tests for the taxonomy v4.1 read path (service_v41.py) and its routing.

No Postgres: ``service_v41.q_v41`` is monkeypatched with a recorder that returns canned rows, and the two per-build
lookups (``_build_info``, ``_bounds``) are replaced, so these run the real filter / SQL-building / folding code.
The thematic path is covered by test_s2grid_tiering.py and test_s2grid_thematic_snapshot.py.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import config, main, service, service_v41 as v  # noqa: E402

UTC = timezone.utc
DMIN = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
DMAX = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
WS = re.compile(r"\s+")
SWAPPED = ("m_event_base", "m_event_map", "m_event_metrics", "m_geo_metrics", "m_situation_metrics", "m_geo_taxonomy_metrics")
FORBIDDEN = ("filtered_ecv2_prod_metrics", "filtered.", "mention_cache", "m_mention_src")


class _Row(dict):
    """A canned row where any column not set reads as 0, so endpoints that index rows[0] get past their first query."""
    def __missing__(self, key):
        return 0


@pytest.fixture
def db(monkeypatch):
    """Record every statement v41 issues; `db.rows` maps a substring of the SQL to the rows to return."""
    class DB:
        calls = []
        rows = {}
        default_row = True

    d = DB()
    d.calls = []
    d.rows = {}

    def fake(sql, params=(), **_kw):
        norm = WS.sub(" ", sql).strip()
        d.calls.append((norm, params))
        for needle, rows in d.rows.items():
            if needle in norm:
                if isinstance(rows, Exception):
                    raise rows
                return rows
        return [_Row()] if d.default_row else []

    monkeypatch.setattr(v, "q_v41", fake)
    monkeypatch.setattr(v, "_build_info", lambda force=False: {
        "build_id": "b1", "built_at": datetime(2026, 10, 9, 14, 30, tzinfo=UTC), "horizon": DMAX,
        "window_start": DMIN, "days": 14})
    monkeypatch.setattr(v, "_bounds", lambda: (DMIN, DMAX, 523553))
    monkeypatch.setattr(v, "_cache", {})
    return d


# --- taxonomy tree + taxa filter ---------------------------------------------------------

def test_tree_has_9_domains_37_topics_103_categories_and_no_d00():
    nodes = v._tree()["nodes"]
    counts = {t: sum(1 for n in nodes.values() if n["tier"] == t) for t in ("domain", "topic", "category")}
    assert counts == {"domain": 9, "topic": 37, "category": 103}
    assert "D00" not in nodes


def test_taxa_expand_and_reject():
    cats, ignored, given = v.parse_taxa({"taxa": ["D01", "D02.T01.C01,D00", "nonsense", "D01.T01.C01.S01", "D09.T99"]})
    assert given
    assert set(cats) >= set(v._categories_under("D01")) | {"D02.T01.C01"}
    assert ignored == ["D00", "nonsense", "D01.T01.C01.S01", "D09.T99"]
    # a topic expands to its categories, a category stands for itself
    assert v.parse_taxa({"taxa": ["D01.T01"]})[0] == v._categories_under("D01.T01")
    assert v.parse_taxa({"taxa": ["D01.T01.C02"]})[0] == ["D01.T01.C02"]
    assert v.parse_taxa({}) == ([], [], False)


def test_taxa_given_but_nothing_valid_matches_nothing():
    where, params = v._filter({"taxa": ["D00", "bogus"], "all": ["1"], "quality": ["off"]})
    assert where == ["false"] and params == []
    # not given: no category predicate at all (everything), unlike the case above
    assert v._filter({"all": ["1"], "quality": ["off"]}) == ([], [])


def test_taxa_filter_uses_category_id_any():
    where, params = v._filter({"taxa": ["D01.T01"], "countries": ["IN"], "date": ["2026-10-08"], "quality": ["off"]})
    assert where[0] == "b.category_id = ANY(%s)"
    assert params[0] == v._categories_under("D01.T01")
    assert "b.countrycode = ANY(%s)" in where


# --- severity: hybrid cuts ---------------------------------------------------------------

def test_hybrid_bounds_parse_and_fall_back():
    assert v._hybrid_bounds({}) == (0.12, 0.67)
    assert v._hybrid_bounds({"hybrid_yellow": ["0.2"], "hybrid_red": ["0.5"]}) == (0.2, 0.5)
    assert v._hybrid_bounds({"hybrid_yellow": ["0.6"], "hybrid_red": ["0.5"]}) == (0.12, 0.67)   # inverted
    assert v._hybrid_bounds({"hybrid_yellow": ["0.5"], "hybrid_red": ["0.5"]}) == (0.12, 0.67)   # equal
    assert v._hybrid_bounds({"hybrid_yellow": ["-1"], "hybrid_red": ["2"]}) == (0.12, 0.67)      # out of range
    assert v._hybrid_bounds({"hybrid_yellow": ["x"], "hybrid_red": [""]}) == (0.12, 0.67)


def test_color_mode_and_cuts():
    assert v._color_mode({"color_mode": ["hybrid"]}) == "hybrid"
    assert v._color_mode({"color_mode": ["goldstein"]}) == "goldstein"
    assert v._color_mode({"color_mode": ["nope"]}) == "weighted"
    assert v._cuts("hybrid", {"hybrid_yellow": ["0.3"], "hybrid_red": ["0.9"]}) == (0.3, 0.9)
    assert v._cuts("weighted", {}) == (0.34, 0.67)
    assert v.SEV_EXPR_BY_MODE["hybrid"] == "coalesce(b.w, 0.0)"


def test_hybrid_mode_scores_on_w_with_its_own_cuts(db):
    v.api_map({"zoom": ["4"], "all": ["1"], "color_mode": ["hybrid"], "hybrid_yellow": ["0.2"], "hybrid_red": ["0.5"]})
    sql = next(s for s, _ in db.calls if "array_agg" in s)
    assert "coalesce(b.w, 0.0) AS sev" in sql
    assert "r.sev >= 0.5" in sql and "r.sev >= 0.2" in sql


# --- From-To range -----------------------------------------------------------------------

import datetime as _dt  # noqa: E402


def test_range_parsing():
    d = _dt.date
    assert v._range({}) is None
    assert v._range({"date_from": ["nope"], "date_to": ["2026-13-40"]}) is None
    assert v._range({"date_from": ["2026-10-01"], "date_to": ["2026-10-08"]}) == (d(2026, 10, 1), d(2026, 10, 8))
    assert v._range({"date_from": ["2026-10-08"], "date_to": ["2026-10-01"]}) == (d(2026, 10, 1), d(2026, 10, 8))   # swapped
    assert v._range({"date_from": ["2026-10-03"]}) == (d(2026, 10, 3), d(2026, 10, 3))                              # one end = one day
    assert v._range({"date_to": ["2026-10-03"]}) == (d(2026, 10, 3), d(2026, 10, 3))
    lo, hi = v._range({"date_from": ["2025-01-01"], "date_to": ["2026-10-08"]})                                      # capped
    assert hi == d(2026, 10, 8) and (hi - lo).days + 1 == v.MAX_RANGE_DAYS


def test_range_bucket_steps():
    assert v._range_bucket(1) == ("1 hour", 1) and v._range_bucket(7) == ("1 hour", 1)
    assert v._range_bucket(8) == ("3 hours", 3) and v._range_bucket(21) == ("3 hours", 3)
    assert v._range_bucket(30) == ("6 hours", 6) and v._range_bucket(60) == ("12 hours", 12)
    assert v._range_bucket(61) == ("1 day", 24) and v._range_bucket(92) == ("1 day", 24)


def test_date_filter_range_wins_over_all_span_and_date(db):
    rng = {"date_from": ["2026-10-01"], "date_to": ["2026-10-08"]}
    want = (["b.hour_bucket >= %s::date", "b.hour_bucket < %s::date + 1"], ["2026-10-01", "2026-10-08"])
    assert v._date_filter(rng) == want
    assert v._date_filter({**rng, "all": ["1"], "span": ["7d"], "date": ["2026-10-09"]}) == want
    # no range: the old behaviour is untouched
    assert v._date_filter({"date": ["2026-10-08"]}) == (
        ["b.hour_bucket >= %s::date", "b.hour_bucket < %s::date + 1"], ["2026-10-08", "2026-10-08"])
    assert v._date_filter({"all": ["1"]}) == ([], [])


def test_single_day_range_is_the_old_single_day(db):
    assert v._date_filter({"date_from": ["2026-10-08"], "date_to": ["2026-10-08"]}) == v._date_filter({"date": ["2026-10-08"]})


def test_window_for_a_range(db):
    key, days, bucket, hours, t0, t1, clamped = v._window({"date_from": ["2026-10-01"], "date_to": ["2026-10-05"]})
    assert (key, days, bucket, hours) == ("range", 5, "1 hour", 1)
    assert t0 == datetime(2026, 10, 1, tzinfo=UTC) and t1 == datetime(2026, 10, 6, tzinfo=UTC) and not clamped
    # a range that starts before the data and ends after the horizon is clamped at both ends
    *_, t0b, t1b, clamped_b = v._window({"date_from": ["2026-09-01"], "date_to": ["2026-10-30"]})
    assert t0b == DMIN and t1b == DMAX + timedelta(hours=1) and clamped_b
    # a 10-day range gets 3-hour buckets
    assert v._window({"date_from": ["2026-09-29"], "date_to": ["2026-10-08"]})[2:4] == ("3 hours", 3)


def test_series_for_a_range_ignores_span_and_date(db):
    db.rows["generate_series"] = [_series_row(datetime(2026, 10, 1, h, tzinfo=UTC), 1) for h in range(3)]
    out = v.api_series({"date_from": ["2026-10-01"], "date_to": ["2026-10-05"], "span": ["3m"], "date": ["2026-10-09"]})
    assert out["span"] == "range" and out["days"] == 5
    sql, params = next((s, p) for s, p in db.calls if "generate_series" in s)
    assert datetime(2026, 10, 1, tzinfo=UTC) in params and datetime(2026, 10, 6, tzinfo=UTC) in params
    assert "::date" not in sql      # the series filters by explicit timestamps only, never by the range's day filter


# --- per-account priority sources --------------------------------------------------------

class _Prefs:
    """A fake of the v4.1 schema's `aq`: a dict keyed by user id, executing only the three statements the handlers send."""
    def __init__(self):
        self.rows, self.calls = {}, []

    def __call__(self, sql, params=()):
        norm = WS.sub(" ", sql).strip()
        self.calls.append((norm, params))
        if norm.startswith("SELECT"):
            r = self.rows.get(params[0])
            return [dict(r)] if r else []
        if norm.startswith("DELETE"):
            self.rows.pop(params[0], None)
            return []
        if norm.startswith("INSERT"):
            uid, hosts = params
            self.rows[uid] = {"sources": hosts, "updated_at": "now"}
            return [dict(self.rows[uid])]
        raise AssertionError(norm)


@pytest.fixture
def prefs(monkeypatch):
    fake = _Prefs()
    monkeypatch.setattr(v, "aq", fake)
    return fake


def test_normalise_priority_cleans_dedupes_and_reports():
    hosts, ignored = v.normalise_priority(["WWW.TheHindu.com", "thehindu.com:443", "m.bbc.co.uk", "bad host!", "", 7, "bbc.co.uk"])
    assert hosts == ["thehindu.com", "bbc.co.uk"] and ignored == ["bad host!"]
    assert v.normalise_priority("a.com, b.org") == (["a.com", "b.org"], [])
    assert v.normalise_priority(None) == ([], []) and v.normalise_priority({"x": 1}) == ([], [])
    assert len(v.normalise_priority([f"h{i}.com" for i in range(v.MAX_PRIORITY_SOURCES + 50)])[0]) == v.MAX_PRIORITY_SOURCES


def test_priority_uses_the_same_host_rules_as_the_request_filter():
    raw = ["WWW.TheHindu.com:443", "m.bbc.co.uk"]
    assert v.normalise_priority(raw)[0] == v.source_selection({"sources": raw})[0]


def test_priority_is_per_account(prefs):
    a, b = {"id": 1, "role": "user"}, {"id": 2, "role": "admin"}
    assert v.api_source_priority_get({}, a)["sources"] == []
    v.api_source_priority_post({"sources": ["x.com"]}, a)
    assert v.api_source_priority_get({}, a)["sources"] == ["x.com"]
    assert v.api_source_priority_get({}, b)["sources"] == []                     # B does not see A's list
    v.api_source_priority_post({"sources": ["y.com", "z.com"]}, b)
    assert v.api_source_priority_get({}, a)["sources"] == ["x.com"]              # and saving B's did not touch A's
    assert v.api_source_priority_get({}, b)["sources"] == ["y.com", "z.com"]
    v.api_source_priority_post({"sources": []}, a)                               # clearing A leaves B alone
    assert v.api_source_priority_get({}, a)["sources"] == []
    assert v.api_source_priority_get({}, b)["sources"] == ["y.com", "z.com"]
    assert 1 not in prefs.rows and 2 in prefs.rows


def test_priority_account_comes_only_from_the_session(prefs):
    # a body or query naming another account is ignored: the handlers have no parameter for it
    me = {"id": 5}
    v.api_source_priority_post({"sources": ["x.com"], "user_id": 99, "owner_id": 99}, me)
    assert list(prefs.rows) == [5]
    assert v.api_source_priority_get({"user_id": ["99"]}, me)["sources"] == ["x.com"]
    for sql, params in prefs.calls:
        assert "user_id = %s" in sql or "(%s, %s, now())" in sql and params[0] == 5
    # a session with no usable account id never reads or writes a shared row
    n = len(prefs.calls)
    assert "error" in v.api_source_priority_get({}, {"id": None})
    assert "error" in v.api_source_priority_post({"sources": ["x.com"]}, {})
    assert len(prefs.calls) == n


def test_priority_reports_ignored_hosts(prefs):
    out = v.api_source_priority_post({"sources": ["ok.com", "no good"]}, {"id": 3})
    assert out["sources"] == ["ok.com"] and out["ignored"] == ["no good"]
    assert "ignored" not in v.api_source_priority_post({"sources": ["ok.com"]}, {"id": 3})


def test_priority_routes_exist_for_v41_only_and_take_the_user():
    get_v41, post_v41 = main._select_routes("v41")
    assert "/api/prefs/source-priority" in get_v41 and "/api/prefs/source-priority" in post_v41
    get_th, post_th = main._select_routes("thematic")
    assert "/api/prefs/source-priority" not in get_th and "/api/prefs/source-priority" not in post_th
    paths = {(r.path, tuple(sorted(r.methods))) for r in main.router.routes if "prefs" in r.path}
    assert ("/api/s2/prefs/source-priority", ("GET",)) in paths or not main.config.s2_source() == "v41"


# --- captured SQL rules ------------------------------------------------------------------

REQUESTS = [
    ("api_meta", {}),
    ("api_taxa", {"date": ["2026-10-08"], "countries": ["IN"]}),
    ("api_countries", {"span": ["7d"]}),
    ("api_sources", {"date": ["2026-10-08"], "countries": ["IN"]}),
    ("api_map", {"zoom": ["4"], "date": ["2026-10-08"], "sources": ["thehindu.com"], "source_mode": ["out"]}),
    ("api_map", {"zoom": ["5"], "n": ["35"], "s": ["20"], "e": ["80"], "w": ["60"], "date": ["2026-10-08"],
                 "taxa": ["D01"], "countries": ["IN"]}),
    ("api_map", {"zoom": ["3"], "all": ["1"], "color_mode": ["hybrid"]}),
    ("api_events", {"lat": ["28.6"], "lon": ["77.2"], "date": ["2026-10-08"], "taxa": ["D05.T01"]}),
    ("api_events", {"ctoken": ["3a1b"], "clevel": ["8"], "cn": ["30"], "cs": ["20"], "ce": ["80"], "cw": ["70"],
                    "all": ["1"]}),
    ("api_series", {"span": ["1m"], "date": ["2026-10-08"], "taxa": ["D01"]}),
    ("api_series", {"span": ["7d"], "lat": ["28.6"], "lon": ["77.2"]}),
    ("api_map", {"zoom": ["3"], "date_from": ["2026-10-01"], "date_to": ["2026-10-08"]}),
    ("api_taxa", {"date_from": ["2026-10-01"], "date_to": ["2026-10-08"]}),
    ("api_series", {"date_from": ["2026-10-01"], "date_to": ["2026-10-08"], "taxa": ["D01"]}),
    ("api_location", {"lat": ["28.6"], "lon": ["77.2"]}),
    ("api_event", {"gid": ["1327028643"]}),
    ("api_news", {"gid": ["1327028643"]}),
    ("api_news", {"lat": ["28.6"], "lon": ["77.2"], "date": ["2026-10-08"]}),
]


def _run_all(db):
    for fname, params in REQUESTS:
        try:
            getattr(v, fname)(params)
        except Exception:      # canned rows are thin; only the statements matter here
            pass
    return db.calls


def test_captured_sql_never_touches_legacy_or_mention_tables(db):
    calls = _run_all(db)
    assert len(calls) > 20
    for sql, _ in calls:
        for bad in FORBIDDEN:
            assert bad not in sql, f"{bad!r} in: {sql[:160]}"


def test_no_statement_joins_two_swapped_tables(db):
    for sql, _ in _run_all(db):
        touched = {m for m in re.findall(r"tmc\.(m_\w+)", sql) if m in SWAPPED}
        assert len(touched) <= 1, f"{touched} in one statement: {sql[:160]}"


def test_location_comes_only_from_the_event_base_table(db):
    """Each event is mapped at its OWN GDELT place (m_event_base: fullname, lat, lon). tmc.m_event_map, which put an
    article at every place of every event next to one representative event's columns, is never read."""
    _run_all(db)
    assert db.calls
    for sql, _ in db.calls:
        assert "m_event_map" not in sql, sql[:160]
        assert "place_role" not in sql and "n_places" not in sql, sql[:160]
        assert "least(coalesce(b.actor1code" not in sql and "date_trunc('minute', b.dateadded_ts)" not in sql


def test_counts_are_distinct_articles_per_place_with_the_most_severe_event(db):
    """The map aggregate takes one row per ARTICLE per PLACE, the article's most severe event at that place, so an
    article with nine events at one place counts once there; lists and series take one row per article."""
    _run_all(db)
    map_sql = next(s for s, _ in db.calls if "array_agg" in s)
    assert "FROM tmc.m_event_base b" in map_sql
    assert "SELECT DISTINCT ON (b.primary_doc, b.loc_key)" in map_sql
    assert "ORDER BY b.primary_doc, b.loc_key, b.w DESC NULLS LAST, b.n_mentions DESC NULLS LAST, b.globaleventid" in map_sql
    scoped = [s for s, _ in db.calls if "DISTINCT ON (b.primary_doc)" in s]
    assert len(scoped) >= 4                       # events x2 (cell + point), series x2 (+ news)
    for sql in scoped:
        assert "FROM tmc.m_event_base b" in sql
        assert "ORDER BY b.primary_doc, b.w DESC NULLS LAST, b.n_mentions DESC NULLS LAST, b.globaleventid" in sql


def test_event_rows_are_the_events_own_row(db):
    """The popup row's place and its event columns come from the same m_event_base row."""
    v.api_events({"lat": ["1"], "lon": ["2"], "all": ["1"]})
    sql = next(s for s, _ in db.calls if "WITH raw_ev AS" in s)
    assert "b.globaleventid, b.dateadded_ts, b.fullname, b.lat, b.lon," in sql
    assert "FROM tmc.m_event_base b" in sql


def test_halo_uses_decay_state_on_the_base_table(db):
    v.api_map({"zoom": ["4"], "all": ["1"]})
    sql = next(s for s, _ in db.calls if "array_agg" in s)
    assert "count(*) FILTER (WHERE r.decay_state = 'growing') AS n_growing" in sql
    assert "count(*) FILTER (WHERE r.decay_state IS NOT NULL) AS n_fitted" in sql
    assert "event_decay" not in sql


def test_event_sql_has_explicit_columns(db):
    v.api_event({"gid": ["1327028643"]})
    sql = next(s for s, _ in db.calls if "FROM tmc.m_event_base b WHERE b.globaleventid" in s)
    assert "b.*" not in sql and "SELECT *" not in sql
    assert "b.severity_tier AS evidence_tier" in sql
    # decay comes from its own statement on its own table
    assert any("FROM tmc.m_event_metrics" in s for s, _ in db.calls)


def test_v41_does_not_touch_the_thematic_cache(db, monkeypatch):
    monkeypatch.setattr(service, "_cache", {})
    _run_all(db)
    assert service._cache == {}
    assert v._cache          # but it did cache in its own


def test_cache_is_keyed_by_build_id(db, monkeypatch):
    first = v.api_taxa({"all": ["1"]})
    n = len(db.calls)
    assert v.api_taxa({"all": ["1"]}) is first and len(db.calls) == n           # same build: served from cache
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"build_id": "b2"})
    v.api_taxa({"all": ["1"]})
    assert len(db.calls) > n                                                     # new build: recomputed


def test_missing_tmc_relation_is_an_error_dict(db):
    db.rows["FROM tmc.m_event_base"] = v.TaxonomyUnavailable("relation does not exist")
    assert v.api_taxa({"all": ["1"]}) == {"error": "taxonomy data unavailable"}
    assert "error" in v.api_roots({}) and "error" in v.api_codes({})


# --- routing -----------------------------------------------------------------------------

def test_route_table_follows_s2_source():
    get_t, post_t = main._select_routes("thematic")
    assert get_t == service.ROUTES and post_t == service.POST_ROUTES
    assert "/api/taxa" not in get_t

    get_v, post_v = main._select_routes("v41")
    # v4.1 adds exactly the per-account preference route to the legacy POST table (alerts41 only with S2_ALERTS_V41)
    assert {k: x for k, x in post_v.items() if k not in v.PREF_POST_ROUTES} == service.POST_ROUTES
    assert post_v["/api/prefs/source-priority"] is v.api_source_priority_post
    for path in ("/api/meta", "/api/taxa", "/api/countries", "/api/map", "/api/events", "/api/event",
                 "/api/location", "/api/series", "/api/news"):
        assert get_v[path] is v.ROUTES[path]
    assert get_v["/api/grid"] is service.api_grid
    for path in service.ROUTES:
        if path.startswith("/api/alerts/"):
            assert get_v[path] is service.ROUTES[path]
    assert get_v["/api/roots"] is v.api_roots


def test_s2_source_reader(monkeypatch):
    """The thematic source is retired: v41 is the default and the only source; a stale value is served as v41."""
    monkeypatch.delenv("S2_SOURCE", raising=False)
    assert config.s2_source() == "v41"
    monkeypatch.setenv("S2_SOURCE", " V41 ")
    assert config.s2_source() == "v41"
    monkeypatch.setenv("S2_SOURCE", "garbage")
    assert config.s2_source() == "v41"
    monkeypatch.setenv("S2_SOURCE", "thematic")
    assert config.s2_source() == "v41"


# --- meta / taxa -------------------------------------------------------------------------

def test_meta_fields(db):
    m = v.api_meta({})
    assert m["source"] == "v41" and m["taxonomy_version"]
    assert m["hybrid_defaults"] == {"yellow": 0.12, "red": 0.67}
    assert m["date_min"] == "2026-09-25" and m["date_max"] == "2026-10-09"
    assert m["n_events"] == 523553
    assert m["stale"] is (datetime.now(UTC) - DMAX > timedelta(hours=6))
    assert m["known_limits"] and m["tiers"] == {"yellow": 0.34, "red": 0.67}
    assert v.api_meta({"color_mode": ["hybrid"]})["tiers"] == {"yellow": 0.12, "red": 0.67}


def test_taxa_tree_rolls_up_and_keeps_zero_nodes(db):
    db.rows["GROUP BY 1"] = [{"code": "D01.T01.C01", "n": 5, "n_all": 5}, {"code": "D01.T01.C02", "n": 2, "n_all": 2},
                             {"code": "D02.T01.C01", "n": 3, "n_all": 3}]
    t = v.api_taxa({"date": ["2026-10-08"]})
    assert t["n_events"] == 10
    d1 = t["domains"][0]
    assert (d1["code"], d1["n_events"]) == ("D01", 7)
    assert d1["topics"][0]["n_events"] == 7
    assert [c["n_events"] for c in d1["topics"][0]["categories"]][:3] == [5, 2, 0]      # zero-count included
    assert [d["code"] for d in t["domains"]] == sorted(d["code"] for d in t["domains"])
    assert sum(len(tp["categories"]) for d in t["domains"] for tp in d["topics"]) == 103
    # the tree ignores taxa= so it can show what could be ticked
    v.api_taxa({"date": ["2026-10-08"], "taxa": ["D03"]})
    sql, params = db.calls[-1]
    assert "category_id = ANY" not in sql


# --- series ------------------------------------------------------------------------------

def _series_row(t, n, **kw):
    r = {"t": t, "n": n, "n_mentions": n * 2, "sev_mean": 0.2 if n else None, "n_red": 0, "n_yellow": 0, "n_green": n,
         "tone_mean": -1.0 if n else None, "n1": n, "n2": 0, "n3": 0, "n4": 0, "n_cas": 0}
    r.update({f"d{i}": 0 for i in range(1, 10)})
    r.update(kw)
    return r


def test_window_clamps_to_data_start(db):
    key, days, bucket, hours, t0, t1, clamped = v._window({"span": ["1m"], "date": ["2026-10-08"]})
    assert t0 == DMIN and clamped                 # 30-day span, only ~13.5 days of data
    assert t1 == datetime(2026, 10, 9, 0, 0, tzinfo=UTC)
    *_, t0b, _t1b, clamped_b = v._window({"span": ["1d"], "date": ["2026-10-08"]})
    assert t0b == datetime(2026, 10, 8, 0, 0, tzinfo=UTC) and not clamped_b
    # the newest day is cut at the data horizon (+1 h), which also counts as clamped
    *_, t1c, clamped_c = v._window({"span": ["1d"], "date": ["2026-10-09"]})
    assert t1c == DMAX + timedelta(hours=1) and clamped_c


def test_series_vel_mean_uses_effective_days_and_domain_counts(db):
    base = datetime(2026, 10, 8, 0, 0, tzinfo=UTC)
    db.rows["WITH grid AS"] = [
        _series_row(base, 10, d1=6, d2=4),
        _series_row(base + timedelta(hours=1), 0),
        _series_row(base + timedelta(hours=2), 14, d1=1, d9=13, n_red=2, n_green=12),
    ]
    out = v.api_series({"span": ["1d"], "date": ["2026-10-08"]})
    s = out["summary"]
    assert out["days"] == 1 and out["days_effective"] == 1.0 and out["window_clamped"] is False
    assert s["n_events"] == 24 and s["vel_mean"] == round(24 / 24, 3)
    assert s["domain_counts"]["D01"] == 7 and s["domain_counts"]["D09"] == 13 and len(s["domain_counts"]) == 9
    assert s["red"] == 2 and s["n_quiet_buckets"] == 1

    db.rows["WITH grid AS"] = [_series_row(DMIN, 5)]
    out = v.api_series({"span": ["1m"], "date": ["2026-10-08"]})
    assert out["window_clamped"] is True
    assert out["days_effective"] == pytest.approx(13.5, abs=0.01)           # not 30
    assert out["summary"]["vel_mean"] == round(5 / (out["days_effective"] * 24), 3)


def test_series_grid_start_is_aligned_to_the_bucket(db, monkeypatch):
    db.rows["WITH grid AS"] = [_series_row(DMIN, 1)]
    v.api_series({"span": ["1m"], "date": ["2026-10-08"]})                  # 6 h buckets, data starts 12:00
    sql, params = next(c for c in db.calls if "WITH grid AS" in c[0])
    assert params[0].hour % 6 == 0
    # and a start that is not on a bucket edge is moved back onto one
    db.calls.clear()
    v._cache.clear()
    odd = datetime(2026, 9, 25, 13, 0, tzinfo=UTC)
    monkeypatch.setattr(v, "_bounds", lambda: (odd, DMAX, 1))
    v.api_series({"span": ["1m"], "date": ["2026-10-08"]})
    _, params = next(c for c in db.calls if "WITH grid AS" in c[0])
    assert params[0].hour == 12


# --- events ------------------------------------------------------------------------------

def _event_row(gid, cat="D01.T01.C01", url="https://a.example/x", **kw):
    r = {"globaleventid": gid, "dateadded_ts": DMAX, "fullname": "Somewhere", "lat": 1.0, "lon": 2.0,
         "actor1code": "USA", "actor2code": None, "quadclass": 4, "goldsteinscale": -5.0, "n_mentions": 3,
         "tone_mean": -2.0, "cas_kill": None, "cas_wound": None, "cas_arrest": None, "cas_affect": None,
         "sev": 0.8, "decay_state": None, "half_life_hours": None, "eventcode": "190", "eventrootcode": "19",
         "category_id": cat, "topic_id": cat[:7], "domain_id": cat[:3], "label_confidence": 1.0, "n_articles": 2,
         "url": url, "hybrid_w": 0.9, "hybrid_band": "red", "evidence_tier": "B", "total_events": 17,
         "distinct_url_count": 11}
    r.update(kw)
    return r


def test_events_rows_carry_class_fields_and_totals(db):
    db.rows["capped AS"] = [_event_row(1), _event_row(2, cat="D05.T01.C01", url="https://b.example/y")]
    db.rows["gdelt_gkg"] = [{"url": "https://a.example/x", "title": "Headline &amp; more"}]
    out = v.api_events({"lat": ["1.0"], "lon": ["2.0"], "date": ["2026-10-08"]})
    assert (out["total_events"], out["distinct_url_count"]) == (17, 11)
    e = out["events"][0]
    assert "total_events" not in e and "url_key" not in e
    assert e["class_code"] == "D01.T01.C01" and e["class_name"] == v._name("D01.T01.C01")
    assert e["class_path"].count(" > ") == 2 and e["description"] == e["class_name"]
    assert e["eventcode"] == "190"                       # raw CAMEO stays informational
    assert e["tier"] == "red" and e["classification_method"] == "taxonomy-v4.1-a0r"
    assert e["evidence_tier"] == "B" and "tier" in e
    assert e["title"] == "Headline & more" and out["events"][1]["title"] is None


def test_events_survive_a_failing_title_lookup(db):
    db.rows["capped AS"] = [_event_row(1)]
    db.rows["gdelt_gkg"] = RuntimeError("gkg down")
    out = v.api_events({"lat": ["1.0"], "lon": ["2.0"], "all": ["1"]})
    assert out["events"][0]["title"] is None and out["total_events"] == 17


def test_events_empty_scope_and_world(db):
    assert v.api_events({"all": ["1"]})["scope"] == "world" and not db.calls
    db.default_row = False
    out = v.api_events({"lat": ["1.0"], "lon": ["2.0"], "all": ["1"]})
    assert out["events"] == [] and out["total_events"] == 0 and out["distinct_url_count"] == 0


def test_events_limit_is_clamped(db):
    db.default_row = False
    v.api_events({"lat": ["1.0"], "lon": ["2.0"], "all": ["1"], "limit": ["999999"]})
    assert f"LIMIT {v.EVENTS_MAX_LIMIT}" in db.calls[-1][0]
    v.api_events({"lat": ["1.0"], "lon": ["2.0"], "all": ["1"], "limit": ["abc"]})
    assert "LIMIT 1000" in db.calls[-1][0]


# --- map fold parity with the legacy api_map ---------------------------------------------

def _loc(lat, lon, n, sev, crit, elev, keys, growing=0, fitted=0, cas=False):
    return {"lat": lat, "lon": lon, "n_events": len(keys), "n_raw": n, "url_keys": set(keys), "sev_mean": sev,
            "sev_max": min(1.0, sev + 0.2), "n_mentions": n * 3, "tone_mean": -1.5, "n_growing": growing,
            "n_fitted": fitted, "last_seen": DMAX, "place": f"P{lat}", "critical_count": crit,
            "elevated_count": elev, "casualty_flag": cas}


ROWS = [
    _loc(28.6, 77.2, 5, 0.8, 3, 1, {1, 2, 3}, growing=2, fitted=3, cas=True),
    _loc(28.61, 77.21, 4, 0.2, 0, 1, {3, 4}, growing=0, fitted=2),           # shares url 3 with the row above
    _loc(-33.9, 151.2, 2, 0.45, 0, 2, {7, 8}),
    _loc(51.5, -0.1, 1, 0.05, 0, 0, {9}),
]


@pytest.mark.parametrize("params", [
    {"zoom": ["4"]},
    {"zoom": ["9"], "agg_mode": ["count"]},
    {"zoom": ["6"], "agg_mode": ["count"], "agg_critical_min": ["3"], "agg_elevated_min": ["2"]},
    {"zoom": ["3"], "color_mode": ["weighted"], "weighted_yellow": ["0.2"], "weighted_red": ["0.5"]},
])
def test_map_fold_matches_legacy_api_map_on_identical_rows(monkeypatch, params):
    monkeypatch.setattr(service, "_cache", {})
    monkeypatch.setattr(service, "_locations", lambda p: [dict(r, url_keys=set(r["url_keys"])) for r in ROWS])
    legacy = service.api_map(params)
    level = legacy["level"]
    cells, points = v.fold_map([dict(r, url_keys=set(r["url_keys"])) for r in ROWS], params, level)
    assert cells == legacy["cells"]
    assert points[:service.MAX_POINTS] == legacy["points"]
    assert sum(c["n"] for c in cells) == legacy["n_events"]


def test_map_cell_count_is_the_union_of_url_keys(monkeypatch):
    cells, _ = v.fold_map([dict(r, url_keys=set(r["url_keys"])) for r in ROWS[:2]], {}, 3)
    assert sum(c["n"] for c in cells) == 4                      # {1,2,3} ∪ {3,4}, not 3 + 2


def test_map_locations_sql_hashes_the_url_key(db):
    db.rows["array_agg"] = [{**_loc(1.0, 2.0, 2, 0.5, 0, 0, {1, 2}), "url_hashes": [11, 22, 22]}]
    rows = v._locations({"zoom": ["4"], "all": ["1"]})
    assert rows[0]["url_keys"] == {11, 22} and rows[0]["n_events"] == 2 and rows[0]["n_raw"] == 2
    sql = db.calls[-1][0]
    assert "primary_doc" in sql and "md5(" in sql


# --- location / event / news -------------------------------------------------------------

def test_location_merges_one_table_per_statement(db):
    db.rows["GROUP BY 1, 2, 3"] = [{"loc_key": "L1", "countrycode": "IN", "adm1code": "IN07", "fullname": "Delhi"}]
    db.rows["FROM tmc.m_geo_metrics WHERE grain = 'loc'"] = [{"name": "Delhi", "full_name": "Delhi, India",
                                                              "country_name": "India", "adm1_name": "Delhi",
                                                              "n_events": 9, "harm_score": 40.0}]
    db.rows["FROM tmc.m_situation_metrics"] = [{"harm_k_score": 77.5, "phase": "growing"}]
    db.rows["FROM tmc.m_geo_taxonomy_metrics"] = [
        {"taxon_id": "D01.T06.C02", "share": 0.3, "n_stories": 12}, {"taxon_id": "D05.T03.C04", "share": 0.1, "n_stories": 4}]
    out = v.api_location({"lat": ["28.6"], "lon": ["77.2"]})
    assert out["situation"]["harm_k_score"] == 77.5
    assert out["top_categories"][0] == {"code": "D01.T06.C02", "name": v._name("D01.T06.C02"), "share": 0.3, "n_stories": 12}
    assert out["location"]["loc_key"] == "L1" and out["location"]["full_name"] == "Delhi, India"
    taxonomy_sql = next(s for s, _ in db.calls if "m_geo_taxonomy_metrics" in s)
    assert "level = 'category'" in taxonomy_sql and "LIMIT 5" in taxonomy_sql


def test_location_unknown_point(db):
    db.default_row = False
    assert v.api_location({"lat": ["1"], "lon": ["2"]}) == {"location": None}
    assert v.api_location({}) == {"location": None}


def test_event_payload_shape(db):
    ev = _event_row(5, total_events=None)
    ev.update({"event_day": "2026-10-09", "hybrid_w": 1.0, "primary_doc": ev["url"]})
    db.rows["FROM tmc.m_event_base b WHERE b.globaleventid"] = [ev]
    db.rows["FROM tmc.m_event_metrics"] = [{"lambda": 0.1, "half_life_hours": 7.0, "fit_r2": 0.5, "n_buckets": 6,
                                            "mention_count": 9, "decay_state": "decaying"}]
    db.rows["FROM tmc.article_event_map"] = [{"url": "https://a.example/x", "category_id": "D01.T01.C01",
                                              "category_confidence": 0.9, "in_scope": True, "published_at": DMAX}]
    db.rows["FROM raw.gdelt_mentions"] = [{"h": "2026100910", "n": 3}, {"h": "bad", "n": 1}]
    out = v.api_event({"gid": ["5"]})
    e = out["event"]
    assert e["half_life_hours"] == 7.0 and e["decay_state"] == "decaying"
    assert e["hybrid_w"] == 1.0 and e["hybrid_band"] == "red" and e["evidence_tier"] == "B"
    assert e["tier"] in {"green", "yellow", "red"} and e["url"] == "https://a.example/x"
    assert out["articles"][0]["category_confidence"] == 0.9
    assert out["curve"] == [{"t": "2026-10-09T10:00:00+00:00", "n": 3}]         # the unparsable hour is dropped
    art_sql, art_params = next(c for c in db.calls if "article_event_map" in c[0])
    assert "LIMIT 20" in art_sql and "event_label" in art_sql and art_params == (5, 5)
    assert v.api_event({"gid": ["abc"]}) == {"event": None}


def test_news_by_location_takes_top_12_then_resolves(db):
    db.rows["ORDER BY x.n_mentions DESC NULLS LAST LIMIT 12"] = [{"globaleventid": 11}, {"globaleventid": 12}]
    db.rows["FROM raw.gdelt_mentions m"] = [
        {"globaleventid": "11", "url": "https://x.example/a", "mentiontimedate": "20261009101500", "mentiondoctone": "-3.2",
         "title": "Big story happens"},
        {"globaleventid": "12", "url": "https://y.example/b", "mentiontimedate": "20261009111500", "mentiondoctone": None,
         "title": "Big story happens"},          # syndicated copy: collapsed
    ]
    out = v.api_news({"lat": ["1"], "lon": ["2"], "date": ["2026-10-08"]})
    assert out["gids"] == ["11", "12"]
    assert len(out["news"]) == 1 and out["news"][0]["n_copies"] == 2
    assert out["news"][0]["when"] == "2026-10-09 10:15" and out["news"][0]["tone"] == -3.2
    assert v.api_news({})["news"] == []


def test_countries_merge_names_in_python(db):
    db.rows["GROUP BY 1"] = [{"code": "IN", "n_events": 5}, {"code": "XX", "n_events": 2}]
    db.rows["FROM tmc.m_geo_metrics WHERE grain = 'country'"] = [{"geo_key": "IN", "name": "India"}]
    out = v.api_countries({"span": ["7d"]})["countries"]
    assert [(c["code"], c["description"]) for c in out] == [("IN", "India"), ("XX", "XX")]
    assert not any("JOIN" in s for s, _ in db.calls)


def test_meta_stale_flag_follows_the_horizon(db, monkeypatch):
    def info(horizon):
        return lambda force=False: {"build_id": f"h{horizon}", "built_at": DMAX, "horizon": horizon,
                                    "window_start": DMIN, "days": 14}
    now = datetime.now(UTC)
    monkeypatch.setattr(v, "_build_info", info(now - timedelta(hours=1)))
    assert v.api_meta({})["stale"] is False
    monkeypatch.setattr(v, "_build_info", info(now - timedelta(hours=7)))
    assert v.api_meta({})["stale"] is True


# --- label quality -----------------------------------------------------------------------

QUALITY_PREDICATES = {
    "default": "b.label_confidence >= %s::real",
    "corroborated": "(b.n_articles >= 2 OR b.n_sources >= 3)",
}


def test_quality_mode_parsing_defaults_and_ignores_junk():
    assert v.quality_mode({}) == "default"
    assert v.quality_mode({"quality": [""]}) == "default"
    assert v.quality_mode({"quality": ["bogus"]}) == "default"
    assert v.quality_mode({"quality": [" CORROBORATED "]}) == "corroborated"
    assert v.quality_mode({"quality": ["strict"]}) == "default"            # retired 0.6/0.8 split: old links get the 0.8 default
    for m in ("default", "corroborated", "off"):
        assert v.quality_mode({"quality": [m]}) == m
    assert v.QUALITY_DEFAULT == "default" and v.QUALITY_DEFAULT != "corroborated"


def test_quality_thresholds_at_the_boundaries():
    frag, params = v.quality_filter({"quality": ["default"]})
    assert frag == QUALITY_PREDICATES["default"] and params == [0.8]       # >=, so 0.8 itself is kept
    assert v.quality_filter({"quality": ["strict"]}) == (frag, params)     # retired mode name -> the default
    assert v.quality_filter({}) == v.quality_filter({"quality": ["default"]})


def test_default_has_no_article_minimum_so_single_article_events_pass():
    for m in ("default",):
        frag, _ = v.quality_filter({"quality": [m]})
        assert "n_articles" not in frag and "n_sources" not in frag


def test_corroborated_is_articles_or_sources_and_has_no_agreement_bar():
    frag, params = v.quality_filter({"quality": ["corroborated"]})
    assert frag == "(b.n_articles >= 2 OR b.n_sources >= 3)" and params == []
    assert "label_confidence" not in frag


def test_off_adds_no_predicate():
    assert v.quality_filter({"quality": ["off"]}) == (None, [])
    assert v._filter({"all": ["1"], "quality": ["off"]}) == ([], [])


def test_filter_applies_quality_by_default_and_can_leave_it_out():
    where, params = v._filter({"all": ["1"]})
    assert where == [QUALITY_PREDICATES["default"]] and params == [0.8]
    assert v._filter({"all": ["1"]}, quality=False) == ([], [])


@pytest.mark.parametrize("mode", ["default", "corroborated", "off"])
def test_combined_filters_keep_placeholders_and_params_aligned(mode):
    where, params = v._filter({"taxa": ["D01.T01"], "countries": ["IN", "PK"], "date": ["2026-10-08"], "quality": [mode]})
    assert sum(w.count("%s") for w in where) == len(params)
    assert "b.category_id = ANY(%s)" in where and "b.countrycode = ANY(%s)" in where
    assert any("hour_bucket" in w for w in where)
    qf, _ = v.quality_filter({"quality": [mode]})
    assert (qf in where) if qf else not any("label_confidence" in w or "n_sources" in w for w in where)


def test_invalid_taxa_still_match_nothing_under_every_quality_mode():
    for m in ("default", "corroborated", "off"):
        where, _ = v._filter({"taxa": ["D00"], "all": ["1"], "quality": [m]})
        assert "false" in where


@pytest.mark.parametrize("mode", ["default", "corroborated", "off"])
def test_every_view_applies_the_same_quality_predicate(db, mode):
    """map, events, series, news, countries and the cell lookup all read quality through _filter / quality_filter."""
    qf, qp = v.quality_filter({"quality": [mode]})
    base = {"date": ["2026-10-08"], "quality": [mode], "lat": ["10"], "lon": ["20"]}
    calls = {
        "map": lambda: v.api_map({**base, "zoom": ["4"], "all": ["1"]}),
        "events": lambda: v.api_events(base),
        "series": lambda: v.api_series({**base, "span": ["7d"]}),
        "news": lambda: v.api_news(base),
        "countries": lambda: v.api_countries({"date": ["2026-10-08"], "quality": [mode]}),
    }
    for name, fn in calls.items():
        db.calls.clear()
        db.rows.clear()
        db.rows["WITH grid AS"] = [_series_row(DMAX - timedelta(hours=1), 1)]
        fn()
        stmts = [(sql, prm) for sql, prm in db.calls if "FROM tmc.m_event_base" in sql]
        assert stmts, name
        for sql, prm in stmts:
            if qf:
                assert qf in sql, (name, mode)
                assert qp[0] in prm if qp else True, (name, mode)
            else:
                assert "label_confidence >=" not in sql and "n_sources >=" not in sql, (name, mode)


def test_cell_location_lookup_uses_the_same_filter(db, monkeypatch):
    monkeypatch.setattr(v, "_cell_bbox_filter", lambda p: (["b.lat >= %s"], [0.0]))
    db.default_row = False
    v._cell_locations({"ctoken": ["89c25"], "clevel": ["8"], "date": ["2026-10-08"], "quality": ["default"]})
    sql, prm = db.calls[-1]
    assert QUALITY_PREDICATES["default"] in sql and 0.8 in prm
    db.calls.clear()
    v._cell_locations({"ctoken": ["89c25"], "clevel": ["8"], "date": ["2026-10-08"], "quality": ["off"]})
    assert "label_confidence" not in db.calls[-1][0]


def test_responses_echo_the_active_quality_mode(db):
    assert v.api_map({"all": ["1"], "quality": ["corroborated"]})["quality"] == "corroborated"
    assert v.api_map({"all": ["1"]})["quality"] == "default"
    assert v.api_events({"lat": ["1"], "lon": ["2"], "quality": ["off"]})["quality"] == "off"
    assert v.api_events({"lat": ["1"], "lon": ["2"]})["quality"] == "default"
    db.rows["WITH grid AS"] = [_series_row(DMAX - timedelta(hours=1), 1)]
    assert v.api_series({"span": ["1d"], "quality": ["corroborated"]})["quality"] == "corroborated"


def test_cache_is_keyed_by_quality(db):
    v.api_map({"all": ["1"], "quality": ["corroborated"]})
    n = len(db.calls)
    v.api_map({"all": ["1"], "quality": ["corroborated"]})
    assert len(db.calls) == n                      # cache hit
    v.api_map({"all": ["1"], "quality": ["off"]})
    assert len(db.calls) > n                       # different quality, different entry


def test_meta_advertises_quality_modes_and_default_is_not_corroborated(db):
    m = v.api_meta({})
    assert m["quality_modes"] == ["default", "corroborated", "off"]
    assert m["quality_default"] == "default"
    assert set(m["quality_rules"]) == set(m["quality_modes"])
    assert any("hides events from the current view only" in s for s in m["known_limits"])


def test_taxa_counts_shown_hidden_and_eligible_consistently(db):
    db.rows["GROUP BY 1"] = [
        {"code": "D01.T01.C01", "n": 5, "n_all": 8},
        {"code": "D01.T01.C02", "n": 2, "n_all": 2},
        {"code": "D02.T01.C01", "n": 0, "n_all": 4},          # every event hidden
    ]
    t = v.api_taxa({"date": ["2026-10-08"], "quality": ["default"]})
    assert (t["n_events"], t["n_hidden"], t["n_eligible"]) == (7, 7, 14)
    assert t["n_events"] + t["n_hidden"] == t["n_eligible"]
    d1, d2 = t["domains"][0], t["domains"][1]
    assert (d1["n_events"], d1["n_hidden"]) == (7, 3) and (d2["n_events"], d2["n_hidden"]) == (0, 4)
    assert d1["topics"][0]["categories"][0] == {"code": "D01.T01.C01", "name": v._name("D01.T01.C01"),
                                                "n_events": 5, "n_hidden": 3}
    # domain totals are the sums of their topics, topics of their categories
    for d in t["domains"]:
        assert d["n_events"] == sum(tp["n_events"] for tp in d["topics"])
        assert d["n_hidden"] == sum(tp["n_hidden"] for tp in d["topics"])
    assert t["quality"] == "default" and "0.8" in t["quality_rule"]


def test_taxa_query_counts_all_and_passing_events_in_one_pass(db):
    v.api_taxa({"date": ["2026-10-08"], "countries": ["IN"], "taxa": ["D03"], "quality": ["default"]})
    sql, params = db.calls[-1]
    assert "FILTER (WHERE b.label_confidence >= %s::real)" in sql
    where_part = sql.split(" WHERE ", 1)[1]
    assert "label_confidence" not in where_part            # n_all must see the hidden events too
    assert "category_id = ANY" not in sql                  # taxa itself is ignored by the tree
    assert params[0] == 0.8                                # FILTER's placeholder comes first in the statement
    assert sql.count("%s") == len(params)


def test_taxa_off_hides_nothing(db):
    db.rows["GROUP BY 1"] = [{"code": "D01.T01.C01", "n": 5, "n_all": 5}]
    t = v.api_taxa({"date": ["2026-10-08"], "quality": ["off"]})
    assert (t["n_events"], t["n_hidden"], t["n_eligible"]) == (5, 0, 5)
    assert "FILTER (WHERE true)" in db.calls[-1][0]


def test_taxa_empty_scope_returns_zeroes_not_errors(db):
    db.default_row = False
    db.rows.clear()
    t = v.api_taxa({"date": ["2026-10-08"], "countries": ["ZZ"]})
    assert (t["n_events"], t["n_hidden"], t["n_eligible"]) == (0, 0, 0)
    assert len(t["domains"]) == 9


def test_empty_results_keep_the_quality_echo(db):
    db.default_row = False
    m = v.api_map({"all": ["1"], "quality": ["default"]})
    assert m["cells"] == [] and m["points"] == [] and m["n_events"] == 0 and m["quality"] == "default"
    e = v.api_events({"lat": ["1"], "lon": ["2"], "quality": ["default"]})
    assert e["events"] == [] and e["total_events"] == 0 and e["quality"] == "default"


# --- live-processing additions: label fields, two-database merge, titles, pipeline status -----

@pytest.fixture
def cameo(monkeypatch):
    """the gdelt-database CAMEO lookup (service.q); starts empty and answers like ref.cameo_event_code"""
    monkeypatch.setattr(v, "_cameo_cache", {})
    calls = []
    names = {"190": "Use conventional military force, not specified below", "19": "FIGHT"}

    def fake_q(sql, params=()):
        if "cameo_event_code" not in sql:       # actor-name reference tables: none in this fixture (names are optional)
            return []
        calls.append((WS.sub(" ", sql).strip(), params))
        return [{"code": c, "description": names[c]} for c in params[0] if c in names]
    monkeypatch.setattr(service, "q", fake_q)
    fake_q.calls = calls
    return fake_q


def _event_db(db, **extra):
    ev = _event_row(5, total_events=None)
    ev.update({"event_day": "2026-10-09", "hybrid_w": 1.0, "primary_doc": ev["url"], "label_agreement": 0.8,
               "label_support_articles": 2, "labelled_at": datetime(2026, 10, 10, 9, 8, tzinfo=UTC), **extra})
    db.rows["FROM tmc.m_event_base b WHERE b.globaleventid"] = [ev]
    db.rows["FROM tmc.m_event_metrics"] = []
    db.rows["FROM tmc.article_event_map"] = [{"url": "https://a.example/x", "category_id": "D01.T01.C01",
                                              "category_confidence": 0.9, "in_scope": True, "published_at": DMAX}]
    db.rows["FROM raw.gdelt_mentions"] = []
    db.rows["gdelt_gkg"] = [{"url": "https://a.example/x", "title": "Headline &amp; more"}]


def test_event_detail_has_label_fields_with_an_honest_note(db, cameo):
    _event_db(db)
    e = v.api_event({"gid": ["5"]})["event"]
    assert (e["label_agreement"], e["label_support_articles"]) == (0.8, 2)
    assert e["labelled_at"] == "2026-10-10T09:08:00+00:00"
    assert "classifier probability or classifier provenance" in e["label_fields_note"] and "not when the event happened" in e["label_fields_note"]
    sql = next(s for s, _ in db.calls if "FROM tmc.m_event_base b WHERE b.globaleventid" in s)
    assert all(c in sql for c in ("b.label_agreement", "b.label_support_articles", "b.labelled_at"))


def test_event_detail_merges_cameo_names_and_titles_from_the_other_sources(db, cameo):
    _event_db(db)
    out = v.api_event({"gid": ["5"]})
    e = out["event"]
    assert e["cameo_event_name"].startswith("Use conventional military force") and e["cameo_root_name"] == "FIGHT"
    assert e["cameo_source"] == "ok"
    assert e["title"] == "Headline & more" and out["articles"][0]["title"] == "Headline & more"
    # one statement per database: the CAMEO lookup never goes through the tmc connection
    assert not any("cameo" in s for s, _ in db.calls) and len(cameo.calls) == 1


def test_event_detail_survives_the_gdelt_database_being_down(db, monkeypatch):
    _event_db(db)
    monkeypatch.setattr(v, "_cameo_cache", {})
    monkeypatch.setattr(service, "q", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("gdelt db down")))
    e = v.api_event({"gid": ["5"]})["event"]
    assert e["cameo_source"] == "unavailable" and e["cameo_event_name"] is None
    assert e["category_id"] == "D01.T01.C01" and e["title"] == "Headline & more"      # tmc data is unaffected


def test_cameo_names_are_cached_for_the_process(cameo):
    assert v._cameo_names(["190"]) == {"190": "Use conventional military force, not specified below"}
    assert v._cameo_names(["190", "19"])["19"] == "FIGHT"
    assert len(cameo.calls) == 2 and cameo.calls[1][1] == (["19"],)                       # only the missing code is asked for
    assert v._cameo_names([None, ""]) == {}


def test_events_list_carries_cameo_names_and_titles(db, cameo):
    db.rows["capped AS"] = [_event_row(1)]
    db.rows["gdelt_gkg"] = [{"url": "https://a.example/x", "title": "Headline"}]
    e = v.api_events({"lat": ["1.0"], "lon": ["2.0"], "date": ["2026-10-08"]})["events"][0]
    assert e["title"] == "Headline" and e["cameo_event_name"].startswith("Use conventional")


def _cycle_rows(db, *, last_status="ok", finished_minutes_ago=20, wm=None):
    now = datetime.now(UTC)
    fin = now - timedelta(minutes=finished_minutes_ago)
    last = {"run_id": 90, "status": last_status, "started_at": fin - timedelta(minutes=5), "finished_at": fin, "counts": {"new_articles": 321}, "note": ""}
    db.rows["AND status = 'ok' ORDER BY run_id DESC LIMIT 1"] = [dict(last, status="ok")]
    db.rows["WHERE stage = 'cycle' ORDER BY run_id DESC LIMIT 1"] = [last]
    db.rows["FILTER (WHERE status = 'ok') AS ok_cycles"] = [{"ok_cycles": 22, "failed_cycles": 1, "new_articles": 5000}]
    db.rows["FROM tmc.pipeline_watermark"] = [{"stage": k, "value": x} for k, x in (wm or {"cycle_ingested_until": "2026-10-10T11:50:00+00:00"}).items()]
    db.rows["FROM tmc.m_build_log"] = [{"built_at": now - timedelta(minutes=12), "horizon": now - timedelta(minutes=70),
                                        "window_start": now - timedelta(days=43), "days": 43}]


def test_pipeline_status_ok(db):
    _cycle_rows(db)
    out = v.api_pipeline({})
    assert out["status"] == "ok" and out["halted"] is False
    assert out["last_success"]["new_articles"] == 321 and out["last_success"]["minutes_ago"] == pytest.approx(20, abs=0.5)
    assert out["last_24h"] == {"ok_cycles": 22, "failed_cycles": 1, "new_articles": 5000}
    assert out["data_freshness"]["metrics_built_minutes_ago"] == pytest.approx(12, abs=0.5)
    assert out["data_freshness"]["newest_event_minutes_ago"] == pytest.approx(70, abs=0.5)
    nxt = datetime.fromisoformat(out["next_run"])
    assert nxt > datetime.now(UTC) and nxt.minute == v.PIPELINE_SCHEDULE_MINUTE and nxt - datetime.now(UTC) <= timedelta(hours=1)
    assert not any(t in s for s, _ in db.calls for t in SWAPPED)                       # bookkeeping tables only


def test_pipeline_status_late_halted_and_never_run(db):
    _cycle_rows(db, finished_minutes_ago=200)
    assert v.api_pipeline({})["status"] == "late"
    _cycle_rows(db, wm={"cycle_halt": "x" * 900, "cycle_last_error": "e" * 900, "cycle_consecutive_failures": "3"})
    out = v.api_pipeline({})
    assert out["status"] == "halted" and out["consecutive_failures"] == 3
    assert len(out["halt_reason"]) == 300 and len(out["last_error"]) == 300             # bounded, nothing large leaks
    db.rows["WHERE stage = 'cycle' ORDER BY run_id DESC LIMIT 1"] = []
    db.rows["AND status = 'ok' ORDER BY run_id DESC LIMIT 1"] = []
    db.rows["FROM tmc.pipeline_watermark"] = []
    assert v.api_pipeline({})["status"] == "never run"


def test_pipeline_route_is_registered_for_v41_only():
    assert "/api/pipeline" in main._select_routes("v41")[0]
    assert "/api/pipeline" not in main._select_routes("thematic")[0]


def test_next_run_is_strictly_in_the_future():
    assert v._next_run(datetime(2026, 10, 10, 14, 3, 30, tzinfo=UTC), 5) == datetime(2026, 10, 10, 14, 5, tzinfo=UTC)
    assert v._next_run(datetime(2026, 10, 10, 14, 5, tzinfo=UTC), 5) == datetime(2026, 10, 10, 15, 5, tzinfo=UTC)
    assert v.PIPELINE_SCHEDULE_MINUTE == 35                       # crontab "5 * * * *" on the IST host (+05:30) fires at :35 UTC


# --- actor names ---------------------------------------------------------------------------

ACTOR_REF = {"country": {"USA": "United States", "IND": "India"}, "type": {"GOV": "Government", "EDU": "Education", "COP": "Police forces"},
             "religion": {"HIN": "Hinduism"}, "ethnic": {"TIB": "Tibetan"}, "knowngroup": {"UNO": "United Nations", "AQ": "Al-Qaeda"}}


def test_decode_actor_names_single_and_composite_codes():
    assert v.decode_actor("EDU", ACTOR_REF) == "Education"
    assert v.decode_actor("USAGOV", ACTOR_REF) == "United States · Government"
    assert v.decode_actor("indcop", ACTOR_REF) == "India · Police forces"
    assert v.decode_actor("INDHINGOV", ACTOR_REF) == "India · Hinduism · Government"
    assert v.decode_actor("UNO", ACTOR_REF) == "United Nations"                 # a known group wins over a type of the same code
    assert v.decode_actor("AQ", ACTOR_REF) == "Al-Qaeda"


def test_decode_actor_never_guesses():
    assert v.decode_actor("ZZZ", ACTOR_REF) is None
    assert v.decode_actor("USAZZZ", ACTOR_REF) is None                          # one unknown component -> no name at all
    assert v.decode_actor("USAG", ACTOR_REF) is None                            # not a multiple of three
    assert v.decode_actor("", ACTOR_REF) is None and v.decode_actor(None, ACTOR_REF) is None
    assert v.decode_actor("EDU", {}) is None


def test_actor_names_are_loaded_once_and_failures_are_silent(monkeypatch):
    calls = []

    def fake_q(sql, params=()):
        calls.append(sql)
        table = sql.rsplit(".", 1)[1]
        rows = {"cameo_country": [{"code": "USA", "label": "United States"}], "cameo_type": [{"code": "GOV", "label": "Government"}]}
        return rows.get(table, [])
    monkeypatch.setattr(v, "_actor_ref", {})
    monkeypatch.setattr(v.service, "q", fake_q)
    assert v._actor_names(["USAGOV", "GOV", "ZZZ", None]) == {"USAGOV": "United States · Government", "GOV": "Government"}
    assert len(calls) == 5
    v._actor_names(["USA"])
    assert len(calls) == 5                                                       # cached for the process
    monkeypatch.setattr(v, "_actor_ref", {})
    monkeypatch.setattr(v.service, "q", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no db")))
    assert v._actor_names(["USA"]) == {}


def test_aq_calls_reuse_one_pooled_connection(monkeypatch):
    made = []

    class Cur:
        description = None
        def __init__(self, c): self.c = c
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params=None): self.c.sql.append(sql)
        def fetchall(self): return []

    class Info:
        transaction_status = v.psycopg.pq.TransactionStatus.IDLE

    class Conn:
        closed = False
        info = Info()
        autocommit = False
        def __init__(self): self.sql = []; made.append(self)
        def cursor(self): return Cur(self)
        def commit(self): pass
        def rollback(self): pass
        def close(self): self.closed = True

    monkeypatch.setattr(v, "_new_alert_conn", Conn)
    v.close_alert_pool()
    v.aq("SELECT 1"); v.aq("SELECT 2"); v.aq("SELECT 3")
    assert len(made) == 1 and len(made[0].sql) == 3 and made[0].autocommit is False
    # an error inside a block discards a broken connection, and the pool opens a fresh one
    with pytest.raises(RuntimeError):
        with v._alert_conn() as c:
            c.closed = True
            raise RuntimeError("boom")
    v.aq("SELECT 4")
    assert len(made) == 2 and v._pool_out == 0
    v.close_alert_pool()
    assert not v._pool_idle


# --- source (publisher) filter ----------------------------------------------------------------

def test_source_selection_parses_normalises_and_drops_junk():
    hosts, mode = v.source_selection({"sources": ["TheHindu.com, www.aninews.in:443", "m.x.co.uk,thehindu.com"]})
    assert hosts == ["thehindu.com", "aninews.in", "x.co.uk"] and mode == "in"
    junk = {"sources": ["a b,c/d,e'f;drop table x,--,,.dot,ok-site.com"], "source_mode": ["OUT"]}
    assert v.source_selection(junk) == (["ok-site.com"], "out")
    assert v.source_selection({"source_mode": ["weird"]}) == ([], "in")
    many = ",".join(f"h{i}.com" for i in range(450))
    assert len(v.source_selection({"sources": [many]})[0]) == v.MAX_SOURCES


def test_source_filter_include_exclude_and_none():
    where, params = v._source_filter({"sources": ["thehindu.com", "aninews.in"]})
    assert where == [f"{v.SOURCE_EXPR} = ANY(%s)"] and params == [["thehindu.com", "aninews.in"]]
    where, params = v._source_filter({"sources": ["thehindu.com"], "source_mode": ["out"]})
    assert where == [f"NOT ({v.SOURCE_EXPR} = ANY(%s))"] and params == [["thehindu.com"]]
    assert v._source_filter({}) == ([], []) and v._source_filter({"sources": ["!!!"]}) == ([], [])
    assert "%" not in v.SOURCE_EXPR.replace("%s", "")             # nothing for psycopg to mis-bind


def test_filter_carries_the_source_fragment_in_parameter_order():
    where, params = v._filter({"all": ["1"], "countries": ["IN"], "sources": ["thehindu.com"], "quality": ["off"]})
    i_country = next(i for i, w in enumerate(where) if "countrycode" in w)
    i_source = next(i for i, w in enumerate(where) if "split_part" in w)
    assert i_country < i_source
    assert params == [["IN"], ["thehindu.com"]]
    assert sum(w.count("%s") for w in where) == len(params)       # every placeholder has its parameter


def test_every_endpoint_that_takes_filters_applies_the_source_filter(db):
    p = {"date": ["2026-10-08"], "sources": ["thehindu.com"], "source_mode": ["out"], "zoom": ["4"], "lat": ["1"], "lon": ["2"]}
    for fn in (v.api_map, v.api_events, v.api_series, v.api_taxa, v.api_countries, v.api_news):
        db.calls.clear()
        try:
            fn(p)
        except Exception:
            pass
        hits = [(s, prm) for s, prm in db.calls if "FROM tmc.m_event_base b" in s]
        assert hits, fn.__name__
        for sql, prm in hits:
            assert f"NOT ({v.SOURCE_EXPR} = ANY(%s))" in sql, fn.__name__
            assert ["thehindu.com"] in list(prm), fn.__name__


def test_api_sources_lists_hosts_for_the_day_and_ignores_its_own_filter(db):
    db.rows["GROUP BY 1 ORDER BY n_events DESC, code"] = [
        _Row(code="thehindu.com", n_events=12), _Row(code="aninews.in", n_events=7)]
    out = v.api_sources({"date": ["2026-10-08"], "countries": ["IN"], "sources": ["thehindu.com"], "source_mode": ["out"]})
    assert out == {"sources": [{"code": "thehindu.com", "description": "thehindu.com", "n_events": 12},
                               {"code": "aninews.in", "description": "aninews.in", "n_events": 7}],
                   "n_sources": 2, "truncated": False}
    sql, prm = next((s, p) for s, p in db.calls if "GROUP BY 1 ORDER BY n_events DESC, code" in s)
    assert "FROM tmc.m_event_base b" in sql and "b.hour_bucket >= %s::date" in sql          # the selected day
    assert "ANY(%s)" in sql and ["IN"] in list(prm)                                           # country scope only
    assert ["thehindu.com"] not in list(prm) and "NOT (" not in sql                           # its own filter is not applied


def test_api_sources_flags_truncation(db):
    db.rows["GROUP BY 1 ORDER BY n_events DESC, code"] = [_Row(code=f"h{i}.com", n_events=1) for i in range(v.MAX_SOURCE_LIST + 1)]
    out = v.api_sources({"all": ["1"]})
    assert out["truncated"] is True and out["n_sources"] == v.MAX_SOURCE_LIST


def test_sources_route_is_registered():
    assert v.ROUTES["/api/sources"] is v.api_sources


# --- country list mode ----------------------------------------------------------------------------

def _countries_db(db, rows):
    db.rows["FROM tmc.m_event_base b WHERE"] = rows
    db.rows["FROM tmc.m_geo_metrics WHERE grain = 'country'"] = [
        _Row(geo_key="IN", name="India"), _Row(geo_key="MV", name="Maldives"), _Row(geo_key="NR", name="Nauru")]


def test_country_list_defaults_to_countries_with_mappable_articles(db):
    _countries_db(db, [_Row(code="IN", n_events=5, n_unmapped=0), _Row(code="MV", n_events=0, n_unmapped=3)])
    out = v.api_countries({"date": ["2026-10-08"]})
    assert out == {"countries": [{"code": "IN", "description": "India", "n_events": 5}]}      # unchanged shape, MV hidden
    sql = next(s for s, _ in db.calls if "FROM tmc.m_event_base b WHERE" in s)
    assert "b.is_point_location" in sql.split("FROM tmc.m_event_base b WHERE", 1)[1]


def test_country_list_all_lists_every_known_country_with_counts(db):
    _countries_db(db, [_Row(code="IN", n_events=5, n_unmapped=2), _Row(code="MV", n_events=0, n_unmapped=3)])
    out = v.api_countries({"date": ["2026-10-08"], "country_list": ["ALL"]})
    assert out["list"] == "all"
    assert out["countries"] == [
        {"code": "IN", "description": "India", "n_events": 5, "n_unmapped": 2},
        {"code": "MV", "description": "Maldives", "n_events": 0, "n_unmapped": 3},     # country-level only: listed, 0 on the map
        {"code": "NR", "description": "Nauru", "n_events": 0, "n_unmapped": 0}]         # nothing in scope: still listed
    sql = next(s for s, _ in db.calls if "FROM tmc.m_event_base b WHERE" in s)
    outer = sql.split("FROM tmc.m_event_base b WHERE", 1)[1]
    assert "b.is_point_location" not in outer                                             # non-point rows are counted, not filtered
    assert "FILTER (WHERE b.is_point_location) AS n_events" in sql and "FILTER (WHERE NOT b.is_point_location) AS n_unmapped" in sql


def test_country_list_all_keeps_the_same_scope_filters(db):
    _countries_db(db, [])
    v.api_countries({"date": ["2026-10-08"], "country_list": ["all"], "quality": ["off"], "sources": ["thehindu.com"]})
    sql, prm = next((s, p) for s, p in db.calls if "FROM tmc.m_event_base b WHERE" in s)
    assert "b.hour_bucket >= %s::date" in sql and ["thehindu.com"] in list(prm)
    assert v._country_list_all({"country_list": ["events"]}) is False and v._country_list_all({}) is False


def test_country_list_names_is_every_country_without_scope_or_event_scan(db):
    _countries_db(db, [])
    out = v.api_countries({"date": ["2026-10-08"], "country_list": ["names"], "sources": ["thehindu.com"], "quality": ["off"]})
    assert out == {"countries": [{"code": "IN", "description": "India"}, {"code": "MV", "description": "Maldives"},
                                 {"code": "NR", "description": "Nauru"}], "list": "names"}
    assert len(db.calls) == 1                                                       # one statement: the name lookup
    sql, prm = db.calls[0]
    assert "m_geo_metrics" in sql and "m_event_base" not in sql and not prm         # no date, quality or source scope
    assert v._country_list_mode({"country_list": ["bogus"]}) == "events"
