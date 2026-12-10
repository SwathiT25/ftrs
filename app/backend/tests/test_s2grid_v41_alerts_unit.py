"""Offline tests for the taxonomy v4.1 alert backend (service_v41 "alerts" section).

No Postgres: the pure decision functions are called directly, and the DB layer runs against a recording fake
connection. The flag, the schema isolation (nothing is written outside the v4.1 alert schema; the legacy ``alerts``
schema is only ever SELECTed, and only for ``alerts.users``) and the transaction behaviour are asserted here; the live
map-versus-alert comparison and the real-Postgres lock/transaction checks are in the Phase 2 scripts.
"""

import os
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import config, main, region, service, service_v41 as v  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
HORIZON = NOW - timedelta(hours=1)
WS = re.compile(r"\s+")

LAT, LON, LEVEL = 28.61, 77.21, 6                      # Delhi
TOKEN = v._cell(LAT, LON, LEVEL).token
T2 = v._cell(19.07, 72.87, LEVEL).token                # Mumbai
T3 = v._cell(13.08, 80.27, LEVEL).token                # Chennai
SYDNEY = (-33.9, 151.2)


def rule(**kw):
    r = {"id": 1, "name": "r1", "active": True, "alert_type": "event", "taxa": [], "countries": [],
         "cell_level": LEVEL, "cell_tokens": [TOKEN], "min_band": "red", "min_agreement": 0.8,
         "hybrid_yellow": 0.12, "hybrid_red": 0.67, "cooldown_minutes": 360, "daily_cap": 50,
         "recipient_user_id": 7, "user_name": "A", "user_email": "a@example.org", "extra_emails": [],
         "created_at": NOW - timedelta(days=2), "watermark": NOW - timedelta(hours=3),
         "owner_id": 5, "owner_name": "Owner Five"}
    r.update(kw)
    return r


def cand(gid=1, **kw):
    c = {"globaleventid": gid, "hour_bucket": NOW - timedelta(hours=2), "dateadded_ts": NOW - timedelta(hours=2),
         "countrycode": "IN", "fullname": "Delhi", "lat": LAT, "lon": LON, "category_id": "D01.T01.C01", "w": 0.9,
         "map_agreement": 0.9, "label_agreement": 0.9, "primary_doc": f"https://example.org/{gid}",
         "labelled_at": NOW - timedelta(minutes=30), "n_articles": 3, "n_sources": 2, "n_mentions": 11,
         "tone_mean": -4.2}
    c.update(kw)
    return c


def match(r=None, cands=(), seen=(), now=NOW, **kw):
    return v.match_rule(r or rule(), list(cands), now, seen=seen, max_age_hours=48, overlap_hours=6, **kw)


USER5 = {"id": 5, "username": "five", "full_name": "Owner Five", "role": "user"}
USER6 = {"id": 6, "username": "six", "full_name": "Other Six", "role": "user"}
ADMIN = {"id": 1, "username": "root", "full_name": "Admin One", "role": "admin"}


# --- flags and routing ---------------------------------------------------------------------

def test_flags_default_off(monkeypatch):
    for k in ("S2_ALERTS_V41", "S2_ALERTS_V41_EMAIL", "S2_ALERTS_V41_SCHEMA"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("S2_PG_DSN", "x")
    assert config.alerts_v41_enabled() is False
    assert config.alerts_v41_email_enabled() is False
    assert config.alerts_v41_schema() == "alerts_v41"
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    assert config.alerts_v41_enabled() is True
    monkeypatch.delenv("S2_PG_DSN")
    assert config.alerts_v41_enabled() is False            # no DSN, no poller, whatever the flag says


@pytest.mark.parametrize("bad", ["alerts", "public", "tmc", "Alerts_V41", "a;drop table x", "", "1x", "x" * 60])
def test_schema_name_is_validated_and_never_the_legacy_one(monkeypatch, bad):
    monkeypatch.setenv("S2_ALERTS_V41_SCHEMA", bad)
    if bad == "":
        assert config.alerts_v41_schema() == "alerts_v41"
    else:
        with pytest.raises(config.ConfigError):
            config.alerts_v41_schema()


def test_alert_routes_only_with_flag_and_v41(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.delenv("S2_ALERTS_V41", raising=False)
    g, p = main._select_routes("v41")
    assert not [k for k in {**g, **p} if "alerts41" in k]
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    g, p = main._select_routes("v41")
    assert set(v.ALERT_ROUTES) <= set(g) and set(v.ALERT_POST_ROUTES) <= set(p)
    g, p = main._select_routes("thematic")                  # the thematic source never gets them
    assert not [k for k in {**g, **p} if "alerts41" in k]


def test_legacy_alert_routes_are_untouched_when_v41_alerts_are_on(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    g, p = main._select_routes("v41")
    for path, handler in service.ROUTES.items():
        if path.startswith("/api/alerts/"):
            assert g[path] is handler
    for path, handler in service.POST_ROUTES.items():
        assert p[path] is handler


def test_handlers_refuse_when_flag_off(monkeypatch):
    monkeypatch.delenv("S2_ALERTS_V41", raising=False)
    monkeypatch.setattr(v, "aq", lambda *a, **k: pytest.fail("touched the database with the flag off"))
    for h in (v.api_alerts41_rules_get, v.api_alerts41_log, v.api_alerts41_status, v.api_alerts41_unread_count):
        assert "disabled" in h({})["error"]
    for h in (v.api_alerts41_rules_post, v.api_alerts41_rules_delete, v.api_alerts41_test):
        assert "disabled" in h({})["error"]


# --- severity / quality semantics ------------------------------------------------------------

def test_band_edges_match_tmc_and_float32_boundaries():
    assert v.event_band(0.67) == "red" and v.event_band(0.6699) == "yellow"
    assert v.event_band(0.12) == "yellow" and v.event_band(0.1199) == "green"
    assert v.event_band(None) == "green"


def test_agreement_boundary_is_exact_in_real_precision():
    """0.8 stored as a real reads back as 0.800000011920929; the bar must agree with the map's ::real comparison."""
    r = rule()
    assert match(r, [cand(label_agreement=v._f32(0.8))])
    assert match(r, [cand(label_agreement=0.8)])
    assert not match(r, [cand(label_agreement=v._f32(0.7999))])


def test_rule_cannot_be_looser_than_the_map_default():
    low = rule(min_agreement=0.5)                            # clamped up to 0.8
    assert not match(low, [cand(label_agreement=0.7)])
    assert match(rule(min_agreement=0.95), [cand(label_agreement=0.9)]) == []
    assert match(rule(min_agreement=0.95), [cand(label_agreement=0.97)])


def test_alert_uses_label_agreement_not_the_map_alias_column():
    """label_confidence is the legacy name of label_agreement (identical values); the alert gates on label_agreement."""
    assert match(rule(), [cand(label_agreement=0.9, map_agreement=0.1)])
    assert not match(rule(), [cand(label_agreement=0.5, map_agreement=0.99)])


def test_severity_band_gate():
    red_only = rule(min_band="red")
    assert match(red_only, [cand(w=0.67)]) and not match(red_only, [cand(w=0.66)])
    yellow = rule(min_band="yellow")
    assert match(yellow, [cand(w=0.12)]) and not match(yellow, [cand(w=0.11)])
    assert match(yellow, [cand(w=0.9)])[0]["band"] == "red"


# --- scope ---------------------------------------------------------------------------------

def test_taxonomy_scope_domain_topic_category_and_unknown():
    cands = [cand(1, category_id="D01.T01.C01"), cand(2, category_id="D02.T01.C01")]
    assert [e["globaleventid"] for e in match(rule(taxa=["D01"]), cands)] == [1]
    assert [e["globaleventid"] for e in match(rule(taxa=["D02.T01"]), cands)] == [2]
    assert [e["globaleventid"] for e in match(rule(taxa=["D01.T01.C01"]), cands)] == [1]
    assert {e["globaleventid"] for e in match(rule(taxa=[]), cands)} == {1, 2}        # nothing ticked = any
    assert match(rule(taxa=["D00"]), cands) == []                                      # out of scope matches nothing
    assert match(rule(taxa=["nonsense"]), cands) == []


def ids(events):
    return {e["globaleventid"] for e in events}


def test_region_is_whole_countries_union_picked_cells():
    cands = [cand(1), cand(2, countrycode="PK"), cand(3, lat=SYDNEY[0], lon=SYDNEY[1], countrycode="AS")]
    assert ids(match(rule(), cands)) == {1, 2}                                         # cells only: Sydney is outside
    # a country adds its WHOLE area on top of the cells (union, not intersection): Sydney now alerts as well
    assert ids(match(rule(countries=["AS"]), cands)) == {1, 2, 3}
    # a country alone (no cells): every event of that country, wherever it lies, and nothing of the others
    assert ids(match(rule(countries=["PK"], cell_tokens=[]), cands)) == {2}
    assert ids(match(rule(countries=["AS"], cell_tokens=[]), cands)) == {3}
    assert match(rule(countries=[], cell_tokens=[]), cands) == []                       # no region, no alert
    assert match(rule(cell_tokens=[T3]), [cand(1)]) == []                               # a cell elsewhere does not match


def test_a_cell_inside_a_selected_country_adds_nothing_to_the_union():
    cands = [cand(1), cand(2, lat=19.07, lon=72.87)]                                    # Delhi, Mumbai (both IN)
    with_cell = match(rule(countries=["IN"], cell_tokens=[TOKEN]), cands)
    without = match(rule(countries=["IN"], cell_tokens=[]), cands)
    assert ids(with_cell) == ids(without) == {1, 2}


def test_an_event_without_a_country_code_still_matches_by_its_cell():
    assert ids(match(rule(countries=["PK"]), [cand(1, countrycode=None)])) == {1}
    assert match(rule(countries=["PK"], cell_tokens=[]), [cand(1, countrycode=None)]) == []


def test_event_with_several_places_alerts_once_at_the_place_inside_the_cells():
    far = cand(5, lat=-33.9, lon=151.2)
    near = cand(5)
    out = match(rule(), [far, near, dict(near)])
    assert len(out) == 1 and out[0]["cell_token"] == TOKEN


# --- "new": labelled_at watermark, late labels, relabelling, dedup ------------------------

def test_late_labelled_event_is_caught():
    """Dated 20 h ago but labelled 10 min ago: a dateadded/hour_bucket watermark would have skipped it."""
    late = cand(1, dateadded_ts=NOW - timedelta(hours=20), hour_bucket=NOW - timedelta(hours=20),
                labelled_at=NOW - timedelta(minutes=10))
    assert [e["globaleventid"] for e in match(rule(), [late])] == [1]


def test_events_labelled_before_the_rule_existed_or_before_the_watermark_window_are_ignored():
    r = rule(created_at=NOW - timedelta(hours=1), watermark=NOW - timedelta(hours=1))
    assert match(r, [cand(1, labelled_at=NOW - timedelta(hours=2))]) == []              # before creation
    r2 = rule(watermark=NOW - timedelta(hours=1))
    assert match(r2, [cand(1, labelled_at=NOW - timedelta(hours=8))]) == []             # older than watermark - 6 h
    assert match(r2, [cand(1, labelled_at=NOW - timedelta(hours=5))])                   # inside the swap-lag overlap


def test_stale_old_events_never_alert_even_if_just_labelled():
    backfilled = cand(1, dateadded_ts=NOW - timedelta(days=9), labelled_at=NOW - timedelta(minutes=5))
    assert match(rule(), [backfilled]) == []


def test_future_or_missing_labelled_at_is_skipped():
    assert match(rule(), [cand(1, labelled_at=NOW + timedelta(minutes=1)), cand(2, labelled_at=None)]) == []


def test_already_handled_event_is_not_alerted_again_even_after_relabelling():
    relabelled = cand(1, category_id="D02.T01.C01")
    assert match(rule(), [relabelled], seen={1}) == []
    assert match(rule(), [relabelled], seen=set())                                      # but a new event still alerts


def test_relabelled_into_scope_within_the_window_alerts_once():
    r = rule(taxa=["D01"])
    assert match(r, [cand(1, category_id="D02.T01.C01")]) == []
    assert [e["globaleventid"] for e in match(r, [cand(1, category_id="D01.T01.C01")])] == [1]
    assert match(r, [cand(1, category_id="D01.T01.C01")], seen={1}) == []


def test_ordering_is_most_severe_first_then_newest():
    out = match(rule(min_band="yellow"), [
        cand(1, w=0.3), cand(2, w=0.95), cand(3, w=0.95, labelled_at=NOW - timedelta(minutes=1)), cand(4, w=0.7)])
    assert [e["globaleventid"] for e in out] == [3, 2, 4, 1]


# --- cooldown, cap, digest ---------------------------------------------------------------------

def _events(n, cell=TOKEN):
    return [{**cand(i), "cell_token": cell, "band": "red"} for i in range(1, n + 1)]


def test_cooldown_suppresses_a_cooling_cell_and_groups_a_fresh_one():
    ev = _events(3)
    inc, sup, opened = v.plan_digest(rule(), ev, {}, 0, NOW)
    assert len(inc) == 3 and not sup and opened == [TOKEN]                              # one digest holds the cell's events
    inc, sup, opened = v.plan_digest(rule(), ev, {TOKEN: NOW - timedelta(hours=1)}, 0, NOW)
    assert not inc and [r for _, r in sup] == ["cooldown"] * 3 and opened == []
    inc, sup, opened = v.plan_digest(rule(), ev, {TOKEN: NOW - timedelta(hours=7)}, 0, NOW)
    assert len(inc) == 3 and opened == [TOKEN]                                           # expired cooldown
    inc, _, _ = v.plan_digest(rule(cooldown_minutes=0), ev, {TOKEN: NOW}, 0, NOW)
    assert len(inc) == 3


def test_daily_cap_counts_the_rolling_24h_and_keeps_the_most_severe():
    ev = sorted(_events(5), key=lambda e: e["globaleventid"])
    inc, sup, _ = v.plan_digest(rule(daily_cap=3), ev, {}, 1, NOW)                      # 1 already alerted today
    assert [e["globaleventid"] for e in inc] == [1, 2]
    assert [(e["globaleventid"], r) for e, r in sup] == [(3, "cap"), (4, "cap"), (5, "cap")]
    inc, sup, _ = v.plan_digest(rule(daily_cap=3), ev, {}, 3, NOW)
    assert not inc and len(sup) == 5


def test_digest_items_list_every_event_and_carry_url_domain_and_band():
    items = v.digest_items(_events(40))
    assert len(items) == 40                                  # nothing an alert covers is left out (no 25-item cut any more)
    first = items[0]
    assert first["url"].startswith("https://example.org/") and first["band"] == "red"
    assert first["domain_id"] == "D01" and first["domain"]
    assert not {"category", "category_id", "category_path"} & set(first)       # a notification shows the domain only
    assert first["labelled_at"].endswith("+00:00")
    assert len(v.digest_items(_events(v.DIGEST_MAX_ITEMS + 5))) == v.DIGEST_MAX_ITEMS   # the safety bound is the largest legal digest
    assert v.DIGEST_MAX_ITEMS >= 500 and 500 >= 1                                     # daily_cap is at most 500


def test_watermark_advances_only_over_evaluated_events_and_never_backwards():
    r = rule(watermark=NOW - timedelta(hours=3))
    cs = [cand(1, labelled_at=NOW - timedelta(hours=2)), cand(2, labelled_at=NOW - timedelta(minutes=10)),
          cand(3, labelled_at=NOW + timedelta(hours=1)), cand(4, labelled_at=None)]
    assert v.next_watermark(r, cs, NOW) == NOW - timedelta(minutes=10)
    assert v.next_watermark(r, [], NOW) == r["watermark"]
    assert v.next_watermark(r, [cand(1, labelled_at=NOW - timedelta(days=1))], NOW) == r["watermark"]


# --- rule validation -----------------------------------------------------------------------

BODY = {"name": "x", "taxa": ["D01"], "countries": ["IN"], "cell_level": 6, "cell_tokens": [TOKEN],
        "recipient_user_id": 3}


def test_validate_rule_defaults_and_rejections():
    clean, err = v.validate_rule(BODY)
    assert err is None and clean["min_band"] == "red" and clean["min_agreement"] == 0.8
    assert clean["cooldown_minutes"] == 360 and clean["daily_cap"] == 50
    for patch, text in [({"taxa": ["D00"]}, "unknown taxonomy"), ({"taxa": ["D09.T99"]}, "unknown taxonomy"),
                        ({"cell_level": 31}, "cell level"), ({"cell_level": True}, "cell level"),
                        ({"cell_tokens": ["ZZZ"], "countries": []}, "choose at least one"),
                        ({"cell_tokens": [], "countries": []}, "choose at least one"),
                        ({"cell_tokens": ["a"]}, "invalid grid cell"), ({"cell_level": 5}, "every cell must be at S2 level 5"),
                        ({"min_band": "blue"}, "min_band"), ({"min_agreement": 0.5}, "min_agreement"),
                        ({"daily_cap": 0}, "daily_cap"), ({"cooldown_minutes": -1}, "cooldown"),
                        ({"recipient_user_id": None}, "recipient"), ({"recipient_user_id": "3"}, "valid user"),
                        ({"extra_emails": ["not-an-email"], "recipient_user_id": None}, "valid email")]:
        assert text in (v.validate_rule({**BODY, **patch})[1] or ""), patch
    ok, _ = v.validate_rule({**BODY, "recipient_user_id": None, "extra_emails": ["A@X.org", "a@x.org"]})
    assert ok["extra_emails"] == ["a@x.org"]
    inverted, _ = v.validate_rule({**BODY, "hybrid_yellow": 0.9, "hybrid_red": 0.2})
    assert (inverted["hybrid_yellow"], inverted["hybrid_red"]) == (0.12, 0.67)


# --- the DB layer against a recording fake ---------------------------------------------------

class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class FakeConn:
    """Records every statement; `rows` maps a SQL substring to canned rows; `fail_on` raises on a substring."""
    def __init__(self, rows=None, fail_on=None):
        self.rows, self.fail_on = rows or {}, fail_on
        self.statements, self.commits, self.rollbacks, self.closed = [], 0, 0, False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        # psycopg: leaving the block commits on success and rolls back on an exception
        if exc_type is None:
            self.commits += 1
        else:
            self.rollbacks += 1
        self.closed = True

    def _norm(self, sql):
        return WS.sub(" ", sql).strip()

    def execute(self, sql, params=()):
        n = self._norm(sql)
        self.statements.append((n, params))
        if self.fail_on and self.fail_on in n:
            raise RuntimeError("boom")
        for needle, rows in self.rows.items():
            if needle in n:
                return FakeCursor(rows)
        return FakeCursor([])

    def cursor(self):
        conn = self

        class Cur:
            def __enter__(self_):
                return self_

            def __exit__(self_, *a):
                return False

            def executemany(self_, sql, rows):
                for r in rows:
                    conn.execute(sql, r)
        return Cur()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def env(monkeypatch):
    class E:
        pass
    e = E()
    e.conns, e.aq_calls = [], []
    e.fail_on, e.rows = None, {"count(*) AS n FROM alerts_v41.seen_events": [{"n": 0}],
                               "INSERT INTO alerts_v41.log": [{"id": 11}]}
    e.cands = [cand(1), cand(2, w=0.95)]
    e.rules = [rule()]

    def make_conn():
        c = FakeConn(dict(e.rows), e.fail_on)
        e.conns.append(c)
        return c

    monkeypatch.setattr(v, "_alert_conn", make_conn)
    monkeypatch.setattr(v, "aq", lambda sql, params=(): e.aq_calls.append((WS.sub(" ", v._S(sql)), params)) or [])
    monkeypatch.setattr(v, "_active_rules41", lambda conn=None: e.rules)
    monkeypatch.setattr(v, "_alert_candidates", lambda floor: e.cands)
    monkeypatch.setattr(v, "_fetch_titles", lambda urls: {u: "Headline for " + u.rsplit("/", 1)[-1] for u in urls if u})
    monkeypatch.setattr(v, "digest_context", lambda evs: {"titles": {e["primary_doc"]: "Headline for " + e["primary_doc"].rsplit("/", 1)[-1]
                                                                     for e in evs if e.get("primary_doc")}, "linked": {}, "cameo": {}, "actors": {}})
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": HORIZON, "built_at": HORIZON, "build_id": "b"})
    monkeypatch.setattr(v, "_deliver_digest", lambda *a, **k: e.aq_calls.append(("deliver", a[1])))
    monkeypatch.setattr(config, "alerts_v41_email_enabled", lambda: False)
    return e


def writes(statements):
    return [s for s, _ in statements if re.match(r"(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|TRUNCATE)", s)]


def test_dry_run_writes_nothing_and_reports_the_same_plan(env):
    out = v.alert_tick(NOW, dry_run=True)
    res = out["rules"][1]
    assert res["included"] == 2 and res["event_ids"] == [2, 1] and res["committed"] is False
    assert not [w for c in env.conns for w in writes(c.statements)]
    assert not env.aq_calls


def test_commit_is_one_transaction_with_digest_dedup_cooldown_and_watermark(env):
    out = v.alert_tick(NOW)
    res = out["rules"][1]
    assert res["committed"] and res["included"] == 2
    assert len(env.conns) == 1                                   # one connection / transaction for the rule
    c = env.conns[0]
    w = writes(c.statements)
    assert [re.match(r"(INSERT INTO|UPDATE) (\S+)", s).group(0) for s in w] == [
        "INSERT INTO alerts_v41.log", "INSERT INTO alerts_v41.seen_articles", "INSERT INTO alerts_v41.seen_articles",
        "INSERT INTO alerts_v41.seen_events", "INSERT INTO alerts_v41.seen_events",
        "INSERT INTO alerts_v41.cooldown", "UPDATE alerts_v41.rules"]
    assert c.rollbacks == 0
    assert ("deliver", 11) in env.aq_calls                       # one delivery per rule per tick, after the commit
    # the tick's own bookkeeping goes through aq, in the v4.1 schema
    assert any("UPDATE alerts_v41.state" in s for s, _ in env.aq_calls)


def test_one_digest_row_per_rule_per_tick_and_second_identical_tick_adds_nothing(env):
    env.rows = {"count(*) AS n FROM alerts_v41.seen_events": [{"n": 0}]}   # the log INSERT ... DO NOTHING returns no row
    out = v.alert_tick(NOW)
    assert out["rules"][1]["included"] == 0
    c = env.conns[0]
    assert c.rollbacks == 1
    assert not [s for s in writes(c.statements) if "seen_events" in s or "cooldown" in s]


def test_failure_mid_transaction_advances_nothing_and_records_the_error(env):
    env.fail_on = "INSERT INTO alerts_v41.cooldown"
    out = v.alert_tick(NOW)
    assert 1 in out["errors"] and 1 not in out["rules"]
    c = env.conns[0]
    assert c.rollbacks == 1 and c.commits == 0                   # rolled back; the commit never happened
    assert not any("UPDATE alerts_v41.rules SET watermark" in s for s, _ in c.statements)
    assert any("SET last_error" in s for s, _ in env.aq_calls)   # the failure is visible on the rule


def test_one_failing_rule_does_not_stop_the_next(env):
    env.rules = [rule(id=1), rule(id=2, name="r2")]
    calls = {"n": 0}
    real = v._run_rule

    def flaky(r, *a, **k):
        calls["n"] += 1
        if r["id"] == 1:
            raise RuntimeError("bad")
        return real(r, *a, **k)
    v._run_rule = flaky
    try:
        out = v.alert_tick(NOW)
    finally:
        v._run_rule = real
    assert set(out["errors"]) == {1} and 2 in out["rules"]


def test_stale_feed_alerts_nothing_and_notes_one_stall(env, monkeypatch):
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": NOW - timedelta(hours=23)})
    stalls = []
    monkeypatch.setattr(v, "_note_stall", lambda now, horizon: stalls.append(horizon))
    out = v.alert_tick(NOW)
    assert out["skipped"] == "stale feed" and not out["rules"] and not env.conns and len(stalls) == 1
    v.alert_tick(NOW, dry_run=True)
    assert len(stalls) == 1                                       # a dry run never writes the notice


def test_fresh_boundary_is_six_hours(env, monkeypatch):
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": NOW - timedelta(hours=5, minutes=59)})
    assert v.alert_tick(NOW, dry_run=True)["skipped"] is None
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": NOW - timedelta(hours=6, minutes=1)})
    assert v.alert_tick(NOW, dry_run=True)["skipped"] == "stale feed"


def test_truncated_candidate_read_refuses_to_advance(env, monkeypatch):
    def boom(floor):
        raise v.AlertTruncated("too many")
    monkeypatch.setattr(v, "_alert_candidates", boom)
    out = v.alert_tick(NOW)
    assert out["skipped"].startswith("truncated") and not env.conns and not env.aq_calls


def test_taxonomy_unavailable_and_no_rules_skip_quietly(env, monkeypatch):
    def gone(force=False):
        raise v.TaxonomyUnavailable("x")
    monkeypatch.setattr(v, "_build_info", gone)
    assert v.alert_tick(NOW)["skipped"] == "taxonomy data unavailable"
    env.rules = []
    assert v.alert_tick(NOW)["skipped"] == "no active rules"


def test_nothing_matching_still_advances_the_watermark_and_writes_no_digest(env):
    env.cands = [cand(1, w=0.01)]                                 # green: gated out
    out = v.alert_tick(NOW)
    res = out["rules"][1]
    assert res["included"] == 0 and res["committed"]
    w = writes(env.conns[0].statements)
    assert not any("INSERT INTO alerts_v41.log" in s for s in w)
    assert any("UPDATE alerts_v41.rules SET watermark" in s for s in w)


def test_already_seen_events_come_from_the_seen_table(env):
    env.rows = {"count(*) AS n FROM alerts_v41.seen_events": [{"n": 0}],
                "SELECT globaleventid FROM alerts_v41.seen_events": [{"globaleventid": 1}]}
    res = v.alert_tick(NOW, dry_run=True)["rules"][1]
    assert res["event_ids"] == [2]


def test_cooldown_and_cap_read_from_state(env):
    env.rows = {"count(*) AS n FROM alerts_v41.seen_events": [{"n": 0}],
                "FROM alerts_v41.cooldown": [{"cell_token": TOKEN, "last_alert_at": NOW - timedelta(hours=1)}]}
    res = v.alert_tick(NOW, dry_run=True)["rules"][1]
    assert res["included"] == 0 and res["suppressed"] == {"cooldown": 2, "cap": 0}
    env.rows = {"count(*) AS n FROM alerts_v41.seen_events": [{"n": 50}]}
    res = v.alert_tick(NOW, dry_run=True)["rules"][1]
    assert res["included"] == 0 and res["suppressed"] == {"cooldown": 0, "cap": 2}


# --- the poller lock -----------------------------------------------------------------------

def test_poller_takes_advisory_lock_7303_2_and_skips_when_it_is_held(monkeypatch):
    seen = []

    class Lock(FakeConn):
        def execute(self, sql, params=()):
            seen.append((WS.sub(" ", sql), params))
            return FakeCursor([(False,)])
    monkeypatch.setattr(v.psycopg, "connect", lambda *a, **k: Lock())
    monkeypatch.setattr(service, "_dsn", lambda: "dsn")
    monkeypatch.setattr(v, "alert_tick", lambda *a, **k: pytest.fail("ticked without the lock"))
    assert v.check_all_v41() is None
    assert seen == [("SELECT pg_try_advisory_lock(%s, %s)", (7303, 2))]
    assert v.ALERT_LOCK != (service._POLLER_LOCK_NS, 1)           # not the legacy poller's lock


# --- isolation -----------------------------------------------------------------------------

def _alert_section_source():
    src = open(v.__file__, encoding="utf-8").read()
    return src[src.index("# Alerts on taxonomy v4.1"):]


def _sql_literals(src):
    return [WS.sub(" ", m.group(0)) for m in re.finditer(r'"(?:INSERT|UPDATE|DELETE|SELECT|CREATE|ALTER|DROP)[^"]*"', src)]


def test_every_write_statement_targets_only_the_v41_schema():
    src = _alert_section_source()
    stmts = _sql_literals(src) + [WS.sub(" ", v.ALERT_SCHEMA_SQL)]
    assert len(stmts) > 15
    for s in stmts:
        if re.match(r'"?(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)', s):
            assert "alerts." not in s and "tmc." not in s and "public." not in s, s
            assert "@S" in s, s


def test_legacy_alerts_schema_is_read_only_and_only_for_users():
    src = _alert_section_source()
    uses = re.findall(r'[^"]*\balerts\.(\w+)[^"]*', src)
    assert set(uses) <= {"users"}
    for stmt in _sql_literals(src):
        if re.search(r"\balerts\.users", stmt):
            assert stmt.lstrip('"').upper().startswith("SELECT"), stmt
    assert "ensure_alerts_schema" not in src and "write_q" not in src and "service.fire_rule" not in src


def test_tmc_reads_are_selects_with_one_swapped_table_each():
    src = _alert_section_source()
    cand_src = src[src.index("def _alert_candidates"):src.index("# --- ticking")]
    selects = re.findall(r'(SELECT .*?)(?:"\s*,|"\))', cand_src, re.S)
    assert len(selects) == 2
    swapped = ("m_event_base", "m_event_map", "m_event_metrics", "m_geo_metrics", "m_situation_metrics",
               "m_geo_taxonomy_metrics")
    joined = [WS.sub(" ", s) for s in selects]
    assert "MAP_TABLE" in cand_src and "tmc.m_event_base" in joined[1] and "JOIN" not in " ".join(joined).upper()
    assert "tmc.m_event_map" not in joined[1] and sum(t in joined[1] for t in swapped) == 1
    assert not any(t in " ".join(joined) for t in ("event_label", "article_label", "filtered"))


def test_schema_sql_never_touches_legacy_objects_and_has_the_dedup_constraints():
    s = WS.sub(" ", v.ALERT_SCHEMA_SQL)
    assert "alerts." not in s and "public." not in s
    assert "UNIQUE (rule_id, tick_at)" in s and "PRIMARY KEY (rule_id, globaleventid)" in s
    assert "min_agreement >= 0.8" in s and "REFERENCES @S.rules" in s
    assert re.search(r"CREATE SCHEMA IF NOT EXISTS @S;", s)
    for tbl in re.findall(r"CREATE TABLE IF NOT EXISTS (\S+)", s):
        assert tbl.startswith("@S."), tbl


def test_flag_off_import_and_registration_have_no_side_effects(monkeypatch):
    monkeypatch.delenv("S2_ALERTS_V41", raising=False)
    monkeypatch.setattr(v.psycopg, "connect", lambda *a, **k: pytest.fail("connected to a database"))
    g, p = main._select_routes("v41")
    assert g and p


def test_aq_substitutes_the_schema_and_does_not_parse_percent_without_params(monkeypatch):
    seen = []

    class Cur:
        description = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            seen.append((sql, params))

    class Conn:
        autocommit = False

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return Cur()

    monkeypatch.setattr(v, "_alert_conn", lambda: Conn())
    v.aq("DELETE FROM @S.rules WHERE name LIKE 'P2%'")
    v.aq("SELECT 1 FROM @S.rules WHERE id = %s", (3,))
    assert seen == [("DELETE FROM alerts_v41.rules WHERE name LIKE 'P2%'", None),
                    ("SELECT 1 FROM alerts_v41.rules WHERE id = %s", (3,))]


def test_unread_count_counts_the_accounts_unseen_digests_today_and_total(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    seen = []
    monkeypatch.setattr(v, "aq", lambda sql, params=(): seen.append((WS.sub(" ", sql), params)) or [{"n": 4, "today": 1, "mx": 90}])
    assert v.api_alerts41_unread_count({"after_id": ["86"]}, USER5) == {"count": 4, "today": 1, "max_id": 90}
    sql, params = seen[0]
    assert "@S.log_reads" in sql
    assert "r.log_id IS NULL" in sql and "l.owner_id = %s" in sql and params[0] == 86 and params[-2:] == (5, 5)   # unseen = no read mark
    assert "error" in v.api_alerts41_unread_count({"after_id": ["x"]}, USER5)


def test_users_endpoint_only_selects_from_the_legacy_directory(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    seen = []
    monkeypatch.setattr(v, "aq", lambda sql, params=(): seen.append(sql) or [{"id": 1, "name": "A", "email": "a@x.org"}])
    assert v.api_alerts41_users({})["users"][0]["id"] == 1
    assert seen[0].lstrip().upper().startswith("SELECT") and "alerts.users" in seen[0]


def test_meta_advertises_the_flag(monkeypatch):
    monkeypatch.setattr(v, "q_v41", lambda *a, **k: [{"t0": None, "t1": None, "n": 0}])
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"build_id": "b", "built_at": HORIZON, "horizon": HORIZON, "window_start": None, "days": 1})
    monkeypatch.setattr(v, "_bounds", lambda: (NOW - timedelta(days=5), NOW, 1))
    monkeypatch.setattr(v, "_cache", {})
    monkeypatch.delenv("S2_ALERTS_V41", raising=False)
    assert v.api_meta({})["alerts_v41"] is False
    v._cache.clear()
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    assert v.api_meta({})["alerts_v41"] is True


# =========================== ownership, edit, instant run, source details ===========================

@pytest.fixture
def api(monkeypatch):
    """The API handlers with the flag on and a recording `aq`; `api.rows` is what the next aq call returns."""
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")

    class A:
        calls = []
        out = []
    a = A()
    a.calls, a.out = [], []

    def fake(sql, params=()):
        a.calls.append((WS.sub(" ", sql), params))
        return [dict(r) for r in a.out]
    monkeypatch.setattr(v, "aq", fake)
    return a


def test_rules_list_is_scoped_to_the_owner_and_admin_sees_all(api):
    api.out = [{"id": 1, "owner_id": 5, "taxa": [], "cell_tokens": []}, {"id": 2, "owner_id": 6, "taxa": [], "cell_tokens": []}]
    out = v.api_alerts41_rules_get({}, USER5)
    assert api.calls[-1][1] == ("v41", 5) and "r.owner_id = %s" in api.calls[-1][0] and out["scope"] == "mine"
    assert [r["can_edit"] for r in out["rules"]] == [True, False] and [r["mine"] for r in out["rules"]] == [True, False]
    out = v.api_alerts41_rules_get({}, ADMIN)                       # admin: everybody's, can edit all
    assert api.calls[-1][1] == ("v41",) and out["scope"] == "all" and all(r["can_edit"] for r in out["rules"])
    assert out["is_admin"] is True and not any(r["mine"] for r in out["rules"])
    out = v.api_alerts41_rules_get({"scope": ["mine"]}, ADMIN)      # admin can narrow to their own
    assert api.calls[-1][1] == ("v41", 1) and out["scope"] == "mine"
    out = v.api_alerts41_rules_get({"scope": ["all"]}, USER5)       # a normal user can never ask for more
    assert api.calls[-1][1] == ("v41", 5) and out["scope"] == "mine"
    v.api_alerts41_rules_get({"source": ["evg"]}, USER5)          # the All sources view asks for its own rules; the GDELT list never shows them
    assert api.calls[-1][1] == ("evg", 5)


def test_log_shows_own_digests_plus_the_system_notice_and_admin_sees_all(api):
    api.out = []
    v.api_alerts41_log({}, USER5)
    sql, params = api.calls[-1]
    assert "kind = 'feed_stalled' OR l.owner_id = %s" in sql and params == (5, 0, 5, 51)      # read marks joined for the caller; limit+1 for has_more
    v.api_alerts41_log({}, ADMIN)
    sql, params = api.calls[-1]
    assert "l.owner_id" not in sql.split("WHERE")[1] and params == (1, 0, 51)
    v.api_alerts41_log({"scope": ["mine"]}, ADMIN)
    assert api.calls[-1][1] == (1, 0, 1, 51)


def test_notification_badge_counts_only_digests_of_the_callers_own_alerts(api):
    api.out = [{"n": 2, "today": 1, "mx": 9}]
    assert v.api_alerts41_unread_count({"after_id": ["3"]}, ADMIN) == {"count": 2, "today": 1, "max_id": 9}
    sql, params = api.calls[-1]
    assert "l.kind = 'digest' AND l.owner_id = %s" in sql and params[-2:] == (1, 1)    # an admin's badge is theirs too


def test_create_records_the_owner(api, monkeypatch):
    monkeypatch.setattr(v, "_check_recipient", lambda clean: None)
    api.out = [{"id": 9}]
    out = v.api_alerts41_rules_post({**BODY, "extra_emails": []}, USER5)
    assert out["rule"]["id"] == 9
    sql, params = api.calls[-1]
    assert "owner_id, owner_name" in sql and params[-10:-8] == (5, "Owner Five") and params[-8] == "event"
    assert "sign in" in v.api_alerts41_rules_post(BODY, None)["error"]


def test_only_the_owner_or_an_admin_may_edit_delete_run_or_preview(api, monkeypatch):
    rule5 = rule(id=3, owner_id=5)
    monkeypatch.setattr(v, "_load_rule", lambda rid: rule5 if rid == 3 else None)
    monkeypatch.setattr(v, "_check_recipient", lambda clean: None)
    body = {**BODY, "id": 3}
    for fn, b in [(v.api_alerts41_rules_update, body), (v.api_alerts41_rules_delete, {"id": 3}),
                  (v.api_alerts41_run, {"id": 3}), (v.api_alerts41_test, {"id": 3})]:
        assert "belongs to another user" in fn(b, USER6)["error"], fn.__name__
    assert v.api_alerts41_rules_delete({"id": 99}, USER5)["error"] == "rule not found"
    assert v.api_alerts41_rules_delete({"id": "x"}, USER5)["error"] == "rule id required"
    api.out = [{"id": 3}]
    assert v.api_alerts41_rules_delete({"id": 3}, USER5) == {"deleted": 1}
    assert v.api_alerts41_rules_delete({"id": 3}, ADMIN) == {"deleted": 1}


def test_edit_restarts_the_rule_only_when_what_it_watches_changes(api, monkeypatch):
    base = rule(id=3, owner_id=5, taxa=["D01"], countries=["IN"], cell_tokens=[TOKEN], cell_level=6, min_band="red",
                min_agreement=0.8, bbox_n=1.0, bbox_s=0.0, bbox_e=1.0, bbox_w=0.0)
    monkeypatch.setattr(v, "_load_rule", lambda rid: base)
    monkeypatch.setattr(v, "_check_recipient", lambda clean: None)
    same = {"id": 3, "name": "x", "taxa": ["D01"], "countries": ["IN"], "cell_level": 6, "cell_tokens": [TOKEN],
            "recipient_user_id": 3, "extra_emails": ["n@x.org"], "cooldown_minutes": 60, "daily_cap": 5}
    api.out = [{"id": 3}]

    def update_call():
        return [c for c in api.calls if c[0].startswith("UPDATE")][-1]

    out = v.api_alerts41_rules_update(same, USER5)                    # only who is told / how often changed
    assert out["restarted"] is False and "created_at=now()" not in update_call()[0]
    assert not any("cell_tier_state" in c[0] for c in api.calls)       # nothing about the first look is touched
    box = region.bbox_of_tokens([TOKEN])
    assert box[0] in update_call()[1]                                  # the area box is computed from the kept cells
    assert "owner_id = COALESCE(owner_id, %s)" in update_call()[0] and update_call()[1][-3:-1] == (5, "Owner Five")
    for patch in ({"taxa": ["D02"]}, {"countries": []}, {"cell_tokens": [T2]}, {"cell_level": 5, "cell_tokens": [v._cell(LAT, LON, 5).token]}, {"min_band": "yellow"}):
        api.calls.clear()
        out = v.api_alerts41_rules_update({**same, **patch}, USER5)
        assert out["restarted"] is True and "created_at=now(), watermark=now(), last_run_at=NULL" in update_call()[0], patch
        # a new scope starts from a clean first look: the old colours are forgotten
        assert any("DELETE FROM alerts_v41.cell_tier_state" in c[0] or "cell_tier_state WHERE rule_id" in c[0] for c in api.calls), patch
    assert "active must be" in v.api_alerts41_rules_update({**same, "active": "yes"}, USER5)["error"]
    assert v.api_alerts41_rules_update({**same, "active": False}, USER5)["restarted"] is False
    assert "unknown taxonomy" in v.api_alerts41_rules_update({**same, "taxa": ["D00"]}, USER5)["error"]


def test_scope_changed_ignores_ordering_and_agreement_float_noise():
    r = rule(taxa=["D01", "D02"], countries=["IN", "PK"], cell_tokens=["a", "b"], min_agreement=0.8)
    clean = {"taxa": ["D02", "D01"], "countries": ["PK", "IN"], "cell_tokens": ["b", "a"], "cell_level": LEVEL,
             "min_band": "red", "min_agreement": v._f32(0.8)}
    assert v.scope_changed(r, clean) is False
    assert v.scope_changed(r, {**clean, "min_agreement": 0.9}) is True


# ---- instant run ----

def test_manual_match_ignores_creation_and_watermark_but_not_scope_dedup_or_window():
    r = rule(created_at=NOW - timedelta(minutes=5), watermark=NOW - timedelta(minutes=5))
    old = cand(1, labelled_at=NOW - timedelta(hours=10))
    assert match(r, [old]) == []                                                       # a scheduled check would skip it
    assert [e["globaleventid"] for e in v.match_rule(r, [old], NOW, manual=True, age_from=NOW - timedelta(hours=24))] == [1]
    assert v.match_rule(r, [old], NOW, manual=True, age_from=NOW - timedelta(hours=1)) == []   # outside the window
    assert v.match_rule(r, [old], NOW, manual=True, seen={1}, age_from=NOW - timedelta(hours=24)) == []
    assert v.match_rule(r, [cand(2, w=0.2)], NOW, manual=True, age_from=NOW - timedelta(hours=24)) == []  # severity gate
    assert v.match_rule(r, [cand(3, label_agreement=0.5)], NOW, manual=True, age_from=NOW - timedelta(hours=24)) == []


def test_manual_run_commits_a_real_digest_without_cooldown_or_watermark(env):
    env.rows["FROM alerts_v41.cooldown"] = [{"cell_token": TOKEN, "last_alert_at": NOW - timedelta(minutes=1)}]
    res = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False, manual=True, age_from=NOW - timedelta(hours=24))
    assert res["committed"] and res["included"] == 2 and res["manual"] is True
    c = env.conns[0]
    sql = [s for s, _ in c.statements]
    assert not any("FROM alerts_v41.cooldown" in x for x in sql)                       # cooldown not consulted
    assert any("pg_advisory_xact_lock" in x for x in sql)                              # serialised with a scheduled check
    assert not any("SET watermark" in x for x in sql)
    assert any("UPDATE alerts_v41.rules SET last_run_at" in x for x in sql)
    logp = [p for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.log")][0]
    assert logp[-3:] == (5, "Owner Five", "manual")                                    # owner notified, marked manual
    assert any("INSERT INTO alerts_v41.cooldown" in x for x in sql)                    # but the cooldown starts afterwards


def test_scheduled_run_marks_owner_and_kind_and_locks_the_rule(env):
    v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False)
    sql = [s for s, _ in env.conns[0].statements]
    assert sql[0].startswith("SELECT pg_advisory_xact_lock")
    logp = [p for s, p in env.conns[0].statements if s.startswith("INSERT INTO alerts_v41.log")][0]
    assert logp[-3:] == (5, "Owner Five", "scheduled")
    dry = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=True)
    assert dry["committed"] is False and len(env.conns) == 2
    assert not any("pg_advisory_xact_lock" in s for s, _ in env.conns[1].statements)  # a preview takes no lock


def test_run_now_uses_the_latest_24h_of_available_data_and_reports_staleness(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    horizon = datetime.now(UTC) - timedelta(hours=23)
    seen = {}
    monkeypatch.setattr(v, "_load_rule", lambda rid: rule(id=3, owner_id=None))
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": horizon})
    monkeypatch.setattr(v, "_alert_candidates", lambda floor: seen.setdefault("floor", floor) and [])
    monkeypatch.setattr(v, "_run_rule", lambda r, c, now, h, **kw: seen.update(rule=r, kw=kw) or {"included": 0, "rule_id": 3})
    out = v.api_alerts41_run({"id": 3}, ADMIN)
    assert seen["kw"]["manual"] is True and seen["kw"]["dry_run"] is False
    assert seen["kw"]["age_from"] == horizon - timedelta(hours=24)
    assert seen["floor"] <= horizon - timedelta(hours=24)
    assert out["stale"] is True and 22.9 <= out["data_age_hours"] <= 23.1 and out["window_hours"] == 24
    assert seen["rule"]["owner_id"] == 1                                                # an ownerless rule notifies the runner
    monkeypatch.setattr(v, "_load_rule", lambda rid: rule(id=3, active=False))
    assert v.api_alerts41_run({"id": 3}, ADMIN)["error"] == "rule is paused"


# ---- source details in the alert ----

def test_digest_items_carry_the_source_details():
    ev = [{**cand(1), "cell_token": TOKEN, "band": "red", "primary_doc": "https://www.example.org/news/a-1"}]
    it = v.digest_items(ev, {"titles": {"https://www.example.org/news/a-1": "Clashes erupt in Delhi"}})[0]
    assert it["source"] == "example.org" and it["title"] == "Clashes erupt in Delhi"
    assert it["url"] == "https://www.example.org/news/a-1" and it["place"] == "Delhi" and it["country"] == "IN"
    assert it["domain_id"] == "D01" and it["domain"] and "category" not in it and "category_path" not in it
    assert (it["n_articles"], it["n_sources"], it["n_mentions"], it["tone"]) == (3, 2, 11, -4.2)
    assert it["agreement"] == 0.9 and it["w"] == 0.9 and it["band"] == "red"
    assert it["event_time"].endswith("+00:00") and it["labelled_at"].endswith("+00:00")
    assert v.digest_items(ev)[0]["title"] is None                                      # headline is best effort


def test_email_lists_everything_that_contributed_and_the_domain_only():
    ctx = {"titles": {"https://example.org/1": "First headline", "https://other.org/a": "Second outlet"},
           "linked": {1: [{"url": "https://example.org/1", "mentiontimedate": NOW}, {"url": "https://other.org/a", "mentiontimedate": NOW - timedelta(hours=1)}]},
           "cameo": {"175": "Use tactics of violent repression"}, "actors": {"GOV": "Government", "OPP": "Political Opposition"}}
    ev = [{**cand(i), "cell_token": TOKEN, "band": "red", "eventcode": "175", "actor1code": "GOV", "actor2code": "OPP",
           "goldsteinscale": -9.0, "cas_kill": 3, "cas_wound": 5, "cas_arrest": None, "cas_affect": None} for i in (1, 2)]
    items = v.digest_items(ev, ctx)
    subj, plain, html_body = v._digest_email(rule(countries=["IN"], cell_tokens=[TOKEN]), items, 2, 3, horizon=HORIZON, manual=True,
                                             log_id=77, names={"IN": "India"})
    assert subj.startswith("[S2 alert] 2 new events") and "r1" in subj
    for needle in ("set by Owner Five", "instant run", "notification #77", "3 more held back", "Data as of", "IST",
                   "Region:    India (whole country) + 1 grid cell outside", "Severity:  critical only",
                   "Headline: First headline", "Domain:   D01 ·", "What:     Use tactics of violent repression · Government → Political Opposition",
                   "Where:    Delhi, IN", "Harm:     killed 3 · wounded 5", "Goldstein -9.0", "3 articles", "2 sources", "11 mentions",
                   "label agreement 0.9", "event ", "labelled ", "Articles: 2 linked", "https://example.org/1", "https://other.org/a", "Second outlet"):
        assert needle in plain, needle
    for gone in ("Category:", "Topic", "Sub-topic", "D01.T01", "T01.C01"):
        assert gone not in plain and gone not in html_body, gone          # the domain is enough: no topic/sub-topic/category
    assert plain.index("1. [RED]") < plain.index("2. [RED]")
    assert "<table" in html_body and 'href="https://example.org/1"' in html_body and 'href="https://other.org/a"' in html_body
    assert "First headline" in html_body and "Government → Political Opposition" in html_body
    many = [{**cand(i), "cell_token": TOKEN, "band": "red"} for i in range(1, 61)]
    _, plain60, html60 = v._digest_email(rule(), v.digest_items(many), 60, 0)
    assert "more not listed" not in plain60                                 # all 60 are listed, nothing is cut
    assert all(f"{n}. [RED]" in plain60 for n in (1, 30, 31, 60))


def test_schema_has_ownership_and_run_kind_columns_additively():
    s = WS.sub(" ", v.ALERT_SCHEMA_SQL)
    for needle in ("owner_id INTEGER", "owner_name TEXT", "run_kind TEXT NOT NULL DEFAULT 'scheduled'",
                   "ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS owner_id", "ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS run_kind",
                   "CREATE INDEX IF NOT EXISTS log_owner_idx ON @S.log (owner_id, id)"):
        assert needle in s, needle
    assert "alerts." not in s and "public." not in s


# =========================== colour-change ("tier") alerts ===========================

BOX = {"bbox_n": 30.0, "bbox_s": 20.0, "bbox_e": 80.0, "bbox_w": 70.0}


def trule(**kw):
    base = {"alert_type": "tier", "taxa": [], "countries": [], "agg_mode": "mean", "agg_critical_min": 1,
            "agg_elevated_min": 1, "cell_tokens": [TOKEN, T2, T3], **BOX}
    return rule(**{**base, **kw})


def test_tier_rule_ignores_taxonomy_but_watches_countries_and_cells():
    body = {**BODY, "alert_type": "tier", "taxa": ["D01"], "countries": ["IN"]}
    clean, err = v.validate_rule(body)
    assert err is None and clean["alert_type"] == "tier" and clean["taxa"] == [] and clean["countries"] == ["IN"]
    assert clean["agg_mode"] == "mean" and (clean["agg_critical_min"], clean["agg_elevated_min"]) == (1, 1)
    assert clean["bbox"][0] is not None                                             # box computed from the cells, not trusted from the client
    only_country, err = v.validate_rule({**body, "cell_tokens": []})
    assert err is None and only_country["cell_tokens"] == [] and only_country["bbox"] == (None, None, None, None)
    assert "choose at least one" in v.validate_rule({**body, "cell_tokens": [], "countries": []})[1]
    clean, _ = v.validate_rule({**body, "agg_mode": "count", "agg_critical_min": 3, "agg_elevated_min": "2"})
    assert (clean["agg_mode"], clean["agg_critical_min"], clean["agg_elevated_min"]) == ("count", 3, 2)
    clean, _ = v.validate_rule({**body, "agg_mode": "bogus", "agg_critical_min": 999})
    assert (clean["agg_mode"], clean["agg_critical_min"]) == ("mean", 1)
    ev, _ = v.validate_rule({**BODY, "alert_type": "bogus"})
    assert ev["alert_type"] == "event"                                              # unknown type -> the taxonomy alert
    assert v.validate_rule({**BODY, "alert_type": "event"}, force_type="tier")[0]["alert_type"] == "tier"


def test_an_edit_can_never_change_the_type(api, monkeypatch):
    base = trule(id=3, owner_id=5)
    monkeypatch.setattr(v, "_load_rule", lambda rid: base)
    monkeypatch.setattr(v, "_check_recipient", lambda clean: None)
    api.out = [{"id": 3}]
    body = {"id": 3, "name": "n", "cell_level": LEVEL, "cell_tokens": [TOKEN, T2, T3], "recipient_user_id": 3,
            "alert_type": "event", "taxa": ["D01"]}
    v.api_alerts41_rules_update(body, USER5)
    sql, params = [c for c in api.calls if c[0].startswith("UPDATE")][-1]
    assert [] in params and ["D01"] not in params                                  # taxa dropped: it stays a colour rule


def test_tier_params_are_the_map_params_built_from_the_rule():
    p = v.tier_params(trule(hybrid_yellow=0.2, hybrid_red=0.7, agg_mode="count", agg_critical_min=2, agg_elevated_min=3), "2026-10-10")
    assert p["date"] == ["2026-10-10"] and p["color_mode"] == ["hybrid"]
    assert (p["hybrid_yellow"], p["hybrid_red"]) == (["0.2"], ["0.7"])
    assert (p["agg_mode"], p["agg_critical_min"], p["agg_elevated_min"]) == (["count"], ["2"], ["3"])
    assert (p["n"], p["s"], p["e"], p["w"]) == (["30.0"], ["20.0"], ["80.0"], ["70.0"])
    assert "taxa" not in p and "quality" not in p and "countries" not in p        # colour is never filtered by category/country
    p2 = v.tier_params({**trule(), "bbox_n": None}, "2026-10-10")                  # no stored box: computed from the cells
    assert float(p2["n"][0]) >= 28.6 and float(p2["s"][0]) <= 13.1
    with pytest.raises(ValueError):
        v.tier_params({**trule(cell_tokens=[]), "bbox_n": None}, "2026-10-10")
    assert "n" not in v.tier_params(trule(countries=["IN"]), "2026-10-10")         # a country is coloured over the whole world view


def test_tier_snapshot_uses_the_map_fold_so_alert_and_map_colours_cannot_differ(monkeypatch):
    rows = [{"lat": LAT, "lon": LON, "n_events": 3, "sev_mean": 0.8, "sev_max": 0.9, "n_mentions": 5, "tone_mean": -1.0,
             "n_growing": 0, "n_fitted": 0, "last_seen": NOW, "place": "Delhi", "critical_count": 2, "elevated_count": 0,
             "casualty_flag": False, "n_raw": 3, "url_keys": {1, 2, 3}}]
    seen = {}
    monkeypatch.setattr(v, "_locations", lambda p: seen.setdefault("p", p) and rows)
    r = trule(cell_tokens=[TOKEN, "ffff"], cell_level=LEVEL)
    current, by_tok, p = v.tier_snapshot(r, "2026-10-10")
    cells, _ = v.fold_map(rows, p, LEVEL)                                          # exactly what /api/s2/map would draw
    assert current[TOKEN] == {c["token"]: c["tier"] for c in cells}[TOKEN] == "red"
    assert current["ffff"] == "green"                                              # a cell with no events is green, as on the map
    assert seen["p"]["date"] == ["2026-10-10"]
    monkeypatch.setattr(v, "_locations", lambda p: [{**rows[0], "sev_mean": 0.3, "critical_count": 0, "elevated_count": 3}])
    assert v.tier_snapshot(r, "2026-10-10")[0][TOKEN] == "yellow"


def test_plan_tier_seeds_then_fires_only_on_worsening():
    r = trule(daily_cap=50)
    cur = {"a": "red", "b": "yellow", "c": "green"}
    plan = v.plan_tier(r, cur, {}, {}, 0, NOW)                                      # first look: baseline only
    assert plan["seeds"] == ["a", "b", "c"] and plan["changes"] == [] and plan["included"] == []
    plan = v.plan_tier(r, cur, {"a": "green", "b": "yellow", "c": "red"}, {}, 0, NOW)
    assert plan["changes"] == [("a", "green", "red")]                               # b unchanged, c improved: silent
    assert plan["seeds"] == [] and plan["included"] == [("a", "green", "red")] and plan["opened"] == ["a"]
    plan = v.plan_tier(r, {"a": "yellow", "b": "red", "c": "yellow"}, {"a": "green", "b": "yellow", "c": "green"}, {}, 0, NOW)
    assert [c[0] for c in plan["changes"]] == ["b", "a", "c"] or plan["changes"][0] == ("b", "yellow", "red")   # red first
    assert plan["changes"][0][2] == "red"
    plan = v.plan_tier(r, {"a": "red"}, {"a": "yellow"}, {}, 0, NOW)                # yellow -> red counts
    assert plan["included"] == [("a", "yellow", "red")]


def test_plan_tier_cooldown_cap_and_instant_run():
    r = trule(daily_cap=2, cooldown_minutes=360)
    cur = {"a": "red", "b": "red", "c": "red"}
    st = {"a": "green", "b": "green", "c": "green"}
    plan = v.plan_tier(r, cur, st, {"a": NOW - timedelta(hours=1)}, 0, NOW)
    assert [(c[0], c[3]) for c in plan["suppressed"]] == [("a", "cooldown")] and [c[0] for c in plan["included"]] == ["b", "c"]
    plan = v.plan_tier(r, cur, st, {}, 1, NOW)                                      # one already alerted in the last 24 h
    assert [c[0] for c in plan["included"]] == ["a"] and [c[3] for c in plan["suppressed"]] == ["cap", "cap"]
    plan = v.plan_tier(r, cur, st, {"a": NOW}, 0, NOW, manual=True)                 # an instant run ignores the cooldown
    assert [c[0] for c in plan["included"]] == ["a", "b"] and [c[3] for c in plan["suppressed"]] == ["cap"]


def test_evidence_is_the_events_at_or_above_the_new_colour_per_changed_cell():
    r = trule(cell_level=LEVEL)
    rows = [{"globaleventid": i, "lat": LAT, "lon": LON, "w": w, "category_id": "D01.T01.C01", "countrycode": "IN",
             "fullname": "Delhi", "label_agreement": 0.9, "primary_doc": f"https://example.org/{i}", "n_articles": 1,
             "n_sources": 1, "n_mentions": 1, "tone_mean": 0.0, "dateadded_ts": NOW}
            for i, w in enumerate([0.05, 0.2, 0.5, 0.7, 0.8, 0.95, 0.99, 0.9, 0.85, 0.75, 0.71], 1)]
    red = v.pick_evidence(rows, r, {TOKEN: "red"})
    assert [e["w"] for e in red[TOKEN]] == [0.99, 0.95, 0.9, 0.85, 0.8, 0.75, 0.71, 0.7]    # every event at or above red (up to the bound)
    assert len(v.pick_evidence(rows, r, {TOKEN: "red"}, per_cell=5)[TOKEN]) == 5
    assert all(e["band"] == "red" and e["cell_token"] == TOKEN for e in red[TOKEN])
    yellow = v.pick_evidence(rows, r, {TOKEN: "yellow"}, per_cell=20)
    assert {e["w"] for e in yellow[TOKEN]} == {0.2, 0.5, 0.7, 0.8, 0.95, 0.99, 0.9, 0.85, 0.75, 0.71}
    assert v.pick_evidence(rows, r, {"other": "red"}) == {}


@pytest.fixture
def tenv(env, monkeypatch):
    env.rows["FROM alerts_v41.cell_tier_state"] = []
    env.rows["coalesce(sum(n_events)"] = [{"n": 0}]
    env.current = {"a": "red", "b": "green", "c": "yellow"}
    env.cells = {"a": {"token": "a", "poly": [[10, 20], [12, 22]], "n": 7, "sev": 0.8, "critical_count": 2, "elevated_count": 1}}
    monkeypatch.setattr(v, "_data_max", lambda: NOW)
    monkeypatch.setattr(v, "tier_snapshot", lambda r, day: (dict(env.current), env.cells, {"date": [day]}))
    monkeypatch.setattr(v, "_tier_evidence", lambda r, p, targets: {t: [{**cand(1), "cell_token": t, "band": "red"}] for t in targets})
    return env


def test_first_colour_check_only_records_the_baseline(tenv):
    res = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=False)
    assert res["committed"] and res["included"] == 0 and res["seeded"] == 3 and res["colours"] == {"red": 1, "yellow": 1, "green": 1}
    sql = [s for s, _ in tenv.conns[0].statements]
    assert sum("INSERT INTO alerts_v41.cell_tier_state" in x for x in sql) == 3          # baseline stored for every cell
    assert not any("INSERT INTO alerts_v41.log" in x for x in sql)                       # and no alert on creation
    assert not any("INSERT INTO alerts_v41.cooldown" in x for x in sql)


def test_a_worsening_commits_one_tier_digest_state_and_cooldown_in_one_transaction(tenv):
    tenv.rows["FROM alerts_v41.cell_tier_state"] = [{"cell_token": "a", "last_tier": "green"}, {"cell_token": "b", "last_tier": "yellow"},
                                                    {"cell_token": "c", "last_tier": "red"}]
    res = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=False)
    assert res["included"] == 1 and res["changes"] == [{"cell_token": "a", "from": "green", "to": "red"}] and res["committed"]
    c = tenv.conns[0]
    assert len(tenv.conns) == 1 and c.rollbacks == 0
    ins = [(s, p) for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.log")]
    assert len(ins) == 1 and "'tier'" in ins[0][0] and ins[0][1][-3:] == (5, "Owner Five", "scheduled")
    items = ins[0][1][6].obj
    assert items[0]["tier_from"] == "green" and items[0]["tier_to"] == "red" and items[0]["cell_token"] == "a"
    assert items[0]["events"][0]["source"] == "example.org" and items[0]["lat"] == 11.0
    sql = [s for s, _ in c.statements]
    assert sum("INSERT INTO alerts_v41.cell_tier_state" in x for x in sql) == 3          # every cell's colour is recorded (also improvements)
    assert any("INSERT INTO alerts_v41.cooldown" in x for x in sql) and any("last_run_at" in x for x in sql)
    assert ("deliver", 11) in tenv.aq_calls


def test_colour_preview_writes_nothing_and_an_instant_run_skips_the_cooldown(tenv):
    tenv.rows["FROM alerts_v41.cell_tier_state"] = [{"cell_token": "a", "last_tier": "green"}]
    tenv.rows["FROM alerts_v41.cooldown"] = [{"cell_token": "a", "last_alert_at": NOW - timedelta(minutes=1)}]
    dry = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=True)
    assert dry["included"] == 0 and dry["suppressed"]["cooldown"] == 1 and not dry["committed"]       # cooling: held back
    assert not [w for c in tenv.conns for w in writes(c.statements)]
    run = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=False, manual=True)
    assert run["included"] == 1 and run["manual"] is True
    assert not any("FROM alerts_v41.cooldown" in s for s, _ in tenv.conns[1].statements)


def test_alert_tick_runs_colour_rules_without_reading_the_event_candidates(tenv, monkeypatch):
    monkeypatch.setattr(v, "_alert_candidates", lambda floor: pytest.fail("a colour-only tick must not read event candidates"))
    tenv.rules = [trule()]
    out = v.alert_tick(NOW, dry_run=True)
    assert out["rules"][1]["alert_type"] == "tier" and out["rules"][1]["seeded"] == 3
    tenv.rules = [trule(), rule(id=2)]                                                   # mixed: both run
    monkeypatch.setattr(v, "_alert_candidates", lambda floor: tenv.cands)
    out = v.alert_tick(NOW, dry_run=True)
    assert out["rules"][1]["alert_type"] == "tier" and "alert_type" not in out["rules"][2] and out["rules"][2]["included"] == 2


def test_instant_run_of_a_colour_rule_checks_colours_not_events(monkeypatch):
    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setenv("S2_ALERTS_V41", "true")
    horizon = datetime.now(UTC) - timedelta(hours=1)
    got = {}
    monkeypatch.setattr(v, "_load_rule", lambda rid: trule(id=3, owner_id=5))
    monkeypatch.setattr(v, "_build_info", lambda force=False: {"horizon": horizon})
    monkeypatch.setattr(v, "_alert_candidates", lambda floor: pytest.fail("colour run must not read event candidates"))
    monkeypatch.setattr(v, "_run_tier_rule", lambda r, now, h, **kw: got.update(kw=kw) or {"included": 1, "alert_type": "tier"})
    out = v.api_alerts41_run({"id": 3}, USER5)
    assert got["kw"] == {"dry_run": False, "manual": True} and out["stale"] is False and out["alert_type"] == "tier"


def test_colour_change_email_lists_cells_old_and_new_colour_and_the_events_behind_them():
    r = trule(name="Delhi colours")
    items = v.tier_items([("a", "green", "red"), ("b", "yellow", "red")], {"a": {"poly": [[1, 2], [3, 4]], "n": 9, "sev": 0.8}},
                         {"a": [{**cand(1), "cell_token": "a", "band": "red"}]}, {"titles": {"https://example.org/1": "Clashes in Delhi"}})
    subj, plain, html_body = v._digest_email({**r, "alert_type": "tier"}, items, 2, 1, horizon=HORIZON)
    assert subj == "[S2 colour change] 2 cells got worse: Delhi colours"
    for needle in ("Colour-change alert: 2 cells got worse", "Delhi colours (set by Owner Five)", "1 more held back",
                   "1. Cell a (S2 level 6): green -> RED", "9 events in the cell today", "Headline: Clashes in Delhi",
                   "https://example.org/1", "Domain:   D01", "3 articles"):
        assert needle in plain, needle
    assert "2. Cell b" in plain and "<h4" in html_body and "Clashes in Delhi" in html_body


def test_tier_schema_pieces_exist_and_are_isolated():
    s = WS.sub(" ", v.ALERT_SCHEMA_SQL)
    for needle in ("CHECK (alert_type IN ('event', 'tier'))", "DROP CONSTRAINT IF EXISTS rules_alert_type_check",
                   "CREATE TABLE IF NOT EXISTS @S.cell_tier_state", "PRIMARY KEY (rule_id, cell_token)",
                   "ADD COLUMN IF NOT EXISTS agg_mode", "ADD COLUMN IF NOT EXISTS alert_type TEXT NOT NULL DEFAULT 'event'"):
        assert needle in s, needle
    assert "alerts." not in s and "public." not in s


def test_editing_a_colour_rule_recomputes_its_area_from_its_cells(api, monkeypatch):
    base = trule(id=3, owner_id=5)
    monkeypatch.setattr(v, "_load_rule", lambda rid: base)
    monkeypatch.setattr(v, "_check_recipient", lambda clean: None)
    api.out = [{"id": 3}]
    body = {"id": 3, "name": "renamed", "cell_level": LEVEL, "cell_tokens": [TOKEN, T2, T3], "recipient_user_id": 3}
    out = v.api_alerts41_rules_update(body, USER5)
    assert "error" not in out and out["restarted"] is False
    update = [c for c in api.calls if c[0].startswith("UPDATE")][-1]
    assert update[1][5:9] == region.bbox_of_tokens([TOKEN, T2, T3])


# =========================== e-mail status and re-send ===========================

def test_runs_report_what_happened_to_the_e_mail(env, monkeypatch):
    monkeypatch.setattr(v, "_deliver_digest", lambda *a, **k: {"status": "disabled", "error": None, "recipients": 2})
    res = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False, manual=True, age_from=NOW - timedelta(hours=24))
    assert res["email"] == {"status": "disabled", "error": None, "recipients": 2}


def test_rules_list_says_whether_e_mail_is_on(api, monkeypatch):
    api.out = []
    monkeypatch.delenv("S2_ALERTS_V41_EMAIL", raising=False)
    assert v.api_alerts41_rules_get({}, USER5)["email_enabled"] is False
    monkeypatch.setenv("S2_ALERTS_V41_EMAIL", "true")
    assert v.api_alerts41_rules_get({}, USER5)["email_enabled"] is True


def test_resend_rules(api, monkeypatch):
    monkeypatch.delenv("S2_ALERTS_V41_EMAIL", raising=False)
    assert "switched off" in v.api_alerts41_resend({"log_id": 4}, USER5)["error"]
    monkeypatch.setenv("S2_ALERTS_V41_EMAIL", "true")
    assert v.api_alerts41_resend({}, USER5)["error"] == "log_id required"
    api.out = []
    assert v.api_alerts41_resend({"log_id": 4}, USER5)["error"] == "notification not found"
    row = {"id": 4, "kind": "digest", "rule_id": 7, "owner_id": 5, "items": [{"x": 1}], "n_events": 3, "n_suppressed": 1,
           "build_horizon": HORIZON, "run_kind": "manual", "alert_type": "event"}
    api.out = [row]
    assert "another user" in v.api_alerts41_resend({"log_id": 4}, USER6)["error"]
    sent = {}
    monkeypatch.setattr(v, "_load_rule", lambda rid: None)
    assert "deleted" in v.api_alerts41_resend({"log_id": 4}, USER5)["error"]
    monkeypatch.setattr(v, "_load_rule", lambda rid: rule(id=rid))
    monkeypatch.setattr(v, "_deliver_digest", lambda r, lid, items, n, held, **kw: sent.update(r=r, lid=lid, items=items, n=n, held=held, kw=kw) or {"status": "sent", "error": None, "recipients": 2})
    out = v.api_alerts41_resend({"log_id": 4}, USER5)
    assert out == {"log_id": 4, "email": {"status": "sent", "error": None, "recipients": 2}}
    assert sent["lid"] == 4 and sent["items"] == [{"x": 1}] and sent["n"] == 3 and sent["held"] == 1 and sent["kw"]["manual"] is True
    assert v.api_alerts41_resend({"log_id": 4}, ADMIN)["email"]["status"] == "sent"      # an admin may re-send anyone's


# =========================== content never repeats from one alert to the next ===========================

def test_article_key_ignores_scheme_www_fragment_slash_case_and_tracking_parameters():
    k = v.article_key("https://www.Example.org/news/a-1/?utm_source=x&id=7#top")
    assert k == "example.org/news/a-1?id=7"
    assert v.article_key("http://example.org/news/a-1?id=7&fbclid=abc") == k
    assert v.article_key("https://example.org/") == "example.org"
    assert v.article_key("") == "" and v.article_key(None) == ""
    assert v.article_key("https://example.org/a") != v.article_key("https://example.org/b")


def test_dedupe_keeps_one_event_per_article_and_drops_articles_already_notified():
    a1 = cand(1, w=0.9, primary_doc="https://example.org/a")
    a2 = cand(2, w=0.8, primary_doc="https://www.example.org/a/?utm_x=1")        # same article, another event of it
    b = cand(3, w=0.7, primary_doc="https://example.org/b")
    c = cand(4, w=0.6, primary_doc="https://example.org/c")                       # notified by an earlier alert
    kept, merged, repeats = v.dedupe_articles([a1, a2, b, c], {v.article_key("https://example.org/c")})
    assert [e["globaleventid"] for e in kept] == [1, 3] and kept[0]["merged_events"] == 1 and kept[1]["merged_events"] == 0
    assert [e["globaleventid"] for e in merged[1]] == [2] and [e["globaleventid"] for e in repeats] == [4]
    no_url = v.dedupe_articles([cand(5, primary_doc=None), cand(6, primary_doc=None)], set())[0]
    assert len(no_url) == 2                                                          # no URL: each event is its own article


def test_an_article_notified_before_does_not_come_back_as_a_new_event(env):
    env.rows["FROM alerts_v41.seen_articles"] = [{"article_key": v.article_key("https://example.org/1")}]
    res = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False)
    assert res["included"] == 1 and res["event_ids"] == [2] and res["repeats"] == 1
    c = env.conns[0]
    seen = [p for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.seen_events")]
    assert any(p[1] == 1 and p[2] == "duplicate" for p in seen)                       # event 1 is remembered as a repeat, never re-evaluated
    arts = [p for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.seen_articles")]
    assert [p[1] for p in arts] == [v.article_key("https://example.org/2")]          # only what this alert covers is remembered


def test_two_events_of_one_article_are_one_item_and_both_are_remembered(env):
    env.cands = [cand(1, w=0.9), cand(5, w=0.7, primary_doc="https://example.org/1"), cand(2, w=0.95)]
    res = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False)
    assert res["included"] == 2 and res["merged"] == 1 and sorted(res["event_ids"]) == [1, 2]
    c = env.conns[0]
    ins = [p for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.log")][0]
    items = ins[6].obj
    assert sorted(i["globaleventid"] for i in items) == [1, 2] and {i["globaleventid"]: i["also_events"] for i in items} == {1: 1, 2: 0}
    outcomes = {p[1]: p[2] for s, p in c.statements if s.startswith("INSERT INTO alerts_v41.seen_events")}
    assert outcomes == {1: "alerted", 2: "alerted", 5: "merged"}                      # event 5 never comes back on its own


def test_the_next_alert_with_the_same_content_is_empty(env):
    env.rows["SELECT globaleventid FROM alerts_v41.seen_events"] = [{"globaleventid": 1}, {"globaleventid": 2}]
    res = v._run_rule(rule(), env.cands, NOW, HORIZON, dry_run=False)
    assert res["included"] == 0 and res["log_id"] is None
    assert not any(s.startswith("INSERT INTO alerts_v41.log") for s, _ in env.conns[0].statements)
    assert ("deliver", 11) not in env.aq_calls                                       # and no e-mail for it


def test_colour_evidence_lists_each_article_once_and_never_after_it_was_notified():
    inc = [("a", "green", "red"), ("b", "yellow", "red"), ("c", "green", "yellow")]
    ev = {"a": [{**cand(1), "primary_doc": "https://example.org/1"}, {**cand(2), "primary_doc": "https://example.org/2"}],
          "b": [{**cand(3), "primary_doc": "https://example.org/2"}],                  # the same article as in cell a
          "c": [{**cand(4), "primary_doc": "https://example.org/4"}]}
    fresh, stale = v.fresh_evidence(inc, ev, {v.article_key("https://example.org/4")})
    assert [e["globaleventid"] for e in fresh["a"]] == [1, 2] and "b" not in fresh and "c" not in fresh
    assert stale == [("b", "yellow", "red"), ("c", "green", "yellow")]                  # nothing new to say about these cells


def test_a_colour_change_without_a_new_article_is_held_and_its_colour_is_not_recorded(tenv):
    tenv.rows["FROM alerts_v41.cell_tier_state"] = [{"cell_token": "a", "last_tier": "green"}, {"cell_token": "b", "last_tier": "green"},
                                                    {"cell_token": "c", "last_tier": "yellow"}]
    tenv.rows["FROM alerts_v41.seen_articles"] = [{"article_key": v.article_key("https://example.org/1")}]   # cand(1)'s article
    res = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=False)
    assert res["included"] == 0 and res["suppressed"]["no_new_articles"] == 1 and res["changes"] == []
    sql = [s for s, _ in tenv.conns[0].statements]
    assert not any("INSERT INTO alerts_v41.log" in x for x in sql) and not any("INSERT INTO alerts_v41.cooldown" in x for x in sql)
    upserts = [p for s, p in tenv.conns[0].statements if s.startswith("INSERT INTO alerts_v41.cell_tier_state")]
    assert sorted(p[1] for p in upserts) == ["b", "c"]                                  # cell a keeps "green": it fires when news arrives
    tenv.rows["FROM alerts_v41.seen_articles"] = []                                     # a new article pops up
    res2 = v._run_tier_rule(trule(), NOW, HORIZON, dry_run=False)
    assert res2["included"] == 1 and res2["changes"] == [{"cell_token": "a", "from": "green", "to": "red"}]


# =========================== seen / unseen per account, and notifications by date ===========================

def test_the_log_can_be_filtered_by_seen_status_and_by_day(api):
    api.out = []
    v.api_alerts41_log({"status": ["unseen"]}, USER5)
    sql, params = api.calls[-1]
    assert "r.log_id IS NULL" in sql and "l.kind = 'digest'" in sql and params == (5, 0, 5, 5, 51)
    v.api_alerts41_log({"status": ["seen"]}, USER5)
    assert "r.log_id IS NOT NULL" in api.calls[-1][0]
    v.api_alerts41_log({"date": ["2026-10-28"], "status": ["all"]}, USER5)
    sql, params = api.calls[-1]
    assert "(l.triggered_at AT TIME ZONE %s)::date = %s::date" in sql and params[-3:-1] == (v._day_tz(), "2026-10-28")
    v.api_alerts41_log({"before_id": ["40"], "limit": ["10"]}, USER5)
    assert "l.id < %s" in api.calls[-1][0] and api.calls[-1][1][-2:] == (40, 11)
    for bad in ({"status": ["maybe"]}, {"date": ["28/10/2026"]}, {"before_id": ["x"]}):
        assert "error" in v.api_alerts41_log(bad, USER5), bad


def test_an_admin_asking_for_unseen_or_seen_only_ever_gets_their_own(api):
    api.out = []
    v.api_alerts41_log({"status": ["unseen"], "scope": ["all"]}, ADMIN)
    sql, _ = api.calls[-1]
    assert "l.owner_id = %s" in sql                                              # never everybody's notifications


def test_log_rows_carry_seen_for_the_owner_only_and_say_if_there_is_more(api):
    api.out = [{"id": i, "owner_id": 5 if i % 2 else 6, "seen": True} for i in range(5, 0, -1)]
    out = v.api_alerts41_log({"limit": ["4"]}, ADMIN)
    assert out["has_more"] is True and len(out["log"]) == 4
    assert {r["id"]: r["seen"] for r in out["log"]} == {5: None, 4: None, 3: None, 2: None}     # admin id is 1: nobody here is theirs


def test_days_summary_counts_per_day_and_unseen(api):
    import datetime as dt
    api.out = [{"day": dt.date(2026, 10, 28), "total": 3, "unseen": 1}, {"day": dt.date(2026, 10, 27), "total": 2, "unseen": 0}]
    out = v.api_alerts41_log_days({"days": ["14"]}, USER5)
    assert out["days"] == [{"day": "2026-10-28", "total": 3, "unseen": 1}, {"day": "2026-10-27", "total": 2, "unseen": 0}]
    sql, params = api.calls[-1]
    assert "log_reads" in sql and "GROUP BY 1 ORDER BY 1 DESC" in sql and params[-1] == 14 and 5 in params
    assert "error" in v.api_alerts41_log_days({"days": ["x"]}, USER5)
    v.api_alerts41_log_days({"days": ["9999"]}, USER5)
    assert api.calls[-1][1][-1] == 120                                            # bounded


def test_marking_seen_only_touches_the_callers_own_digests(api):
    api.out = [{"log_id": 11}, {"log_id": 12}]
    out = v.api_alerts41_seen({"ids": [11, 12, 13]}, USER5)
    assert out == {"marked": 2}
    sql, params = api.calls[-1]
    assert "INSERT INTO @S.log_reads" in sql and "l.kind = 'digest' AND l.owner_id = %s" in sql and "ON CONFLICT DO NOTHING" in sql
    assert params == (5, 5, [11, 12, 13])
    v.api_alerts41_seen({"all": True}, USER5)
    sql, params = api.calls[-1]
    assert "ANY(%s)" not in sql and params == (5, 5) and "AT TIME ZONE" not in sql
    v.api_alerts41_seen({"all": True, "date": "2026-10-28"}, USER5)          # one day only (today's Unseen list)
    sql, params = api.calls[-1]
    assert "(l.triggered_at AT TIME ZONE %s)::date = %s::date" in sql and params == (5, 5, v._day_tz(), "2026-10-28")
    assert "error" in v.api_alerts41_seen({"all": True, "date": "28/10/2026"}, USER5)
    for bad in ({}, {"ids": []}, {"ids": ["1"]}, {"ids": [True]}, {"ids": list(range(501))}, {"all": "yes"}):
        assert "error" in v.api_alerts41_seen(bad, USER5), bad
    assert "sign in" in v.api_alerts41_seen({"all": True}, None)["error"]


def test_the_read_marks_table_and_the_one_time_seeding_exist():
    sql = WS.sub(" ", v.ALERT_SCHEMA_SQL)
    assert "CREATE TABLE IF NOT EXISTS @S.log_reads" in sql and "PRIMARY KEY (user_id, log_id)" in sql
    assert "REFERENCES @S.log(id) ON DELETE CASCADE" in sql and "reads_seeded BOOLEAN NOT NULL DEFAULT false" in sql


def test_the_new_routes_are_registered():
    assert v.ALERT_ROUTES["/api/alerts41/log/days"] is v.api_alerts41_log_days
    assert v.ALERT_POST_ROUTES["/api/alerts41/seen"] is v.api_alerts41_seen


def test_green_band_reports_every_event_and_yellow_skips_normal_ones():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    base = {"created_at": now - timedelta(days=2), "watermark": now - timedelta(days=2), "cell_level": 4, "taxa": [], "countries": ["IN"], "cell_tokens": []}
    cand = {"globaleventid": 1, "labelled_at": now - timedelta(hours=1), "dateadded_ts": now - timedelta(hours=2), "category_id": "D01.T01.C01", "label_agreement": 0.9,
            "w": 0.05, "lat": 28.6, "lon": 77.2, "countrycode": "IN"}
    assert len(v.match_rule({**base, "min_band": "green"}, [cand], now)) == 1          # Normal and up: a low-severity event is reported
    assert v.match_rule({**base, "min_band": "yellow"}, [cand], now) == []             # Elevated and up: it is not
    assert v.match_rule({**base, "min_band": "red"}, [cand], now) == []


def test_validate_rule_accepts_the_three_severity_floors_and_the_tier_floor():
    body = {"alert_type": "event", "countries": ["IN"], "cell_level": 4, "recipient_user_id": 1}
    for band in ("green", "yellow", "red"):
        clean, err = v.validate_rule({**body, "min_band": band})
        assert err is None and clean["min_band"] == band
    assert v.validate_rule({**body, "min_band": "blue"})[1]
    clean, err = v.validate_rule({**body, "alert_type": "tier", "min_tier": "red"})
    assert err is None and clean["min_tier"] == "red"
    assert v.validate_rule({**body, "alert_type": "tier"})[0]["min_tier"] == "yellow"
    assert v.validate_rule({**body, "alert_type": "tier", "min_tier": "green"})[1]


def test_plan_tier_critical_only_skips_a_cell_turning_merely_elevated():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    cur, state = {"a": "yellow", "b": "red", "c": "green"}, {"a": "green", "b": "yellow", "c": "green"}
    both = v.plan_tier({"min_tier": "yellow", "cooldown_minutes": 0, "daily_cap": 50}, cur, state, {}, 0, now)
    assert [c[0] for c in both["included"]] == ["b", "a"]                                  # worst first: red, then yellow
    crit = v.plan_tier({"min_tier": "red", "cooldown_minutes": 0, "daily_cap": 50}, cur, state, {}, 0, now)
    assert [c[0] for c in crit["included"]] == ["b"]
    legacy = v.plan_tier({"cooldown_minutes": 0, "daily_cap": 50}, cur, state, {}, 0, now)   # a rule from before the floor existed keeps reporting every worsening
    assert len(legacy["included"]) == 2


def test_ticked_severities_select_exactly_those_bands_and_tier_colours():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    base = {"created_at": now - timedelta(days=2), "watermark": now - timedelta(days=2), "cell_level": 4, "taxa": [], "countries": ["IN"], "cell_tokens": [], "min_band": "green"}
    def c(gid, w):
        return {"globaleventid": gid, "labelled_at": now - timedelta(hours=1), "dateadded_ts": now - timedelta(hours=2), "category_id": "D01.T01.C01", "label_agreement": 0.9,
                "w": w, "lat": 28.6, "lon": 77.2, "countrycode": "IN"}
    cands = [c(1, 0.05), c(2, 0.4), c(3, 0.9)]                              # Normal, Elevated, Critical
    ids = lambda sev: sorted(e["globaleventid"] for e in v.match_rule({**base, "severities": sev}, cands, now))      # noqa: E731
    assert ids(["yellow"]) == [2] and ids(["red", "green"]) == [1, 3] and ids(["red"]) == [3] and ids(["red", "yellow", "green"]) == [1, 2, 3]
    cur, state = {"a": "yellow", "b": "red"}, {"a": "green", "b": "yellow"}
    only_elev = v.plan_tier({"severities": ["yellow"], "cooldown_minutes": 0, "daily_cap": 50}, cur, state, {}, 0, now)
    assert [x[0] for x in only_elev["included"]] == ["a"]                   # b turned Critical: not ticked


def test_validate_rule_severities_and_delivery():
    body = {"alert_type": "event", "countries": ["IN"], "cell_level": 4, "recipient_user_id": 1}
    ok, err = v.validate_rule({**body, "severities": ["red", "green"], "delivery_mode": "interval", "interval_minutes": 90})
    assert err is None and ok["severities"] == ["red", "green"] and ok["min_band"] == "green" and ok["delivery_mode"] == "interval" and ok["interval_minutes"] == 90
    assert v.validate_rule({**body, "severities": []})[1].startswith("tick at least one severity")
    assert v.validate_rule({**body, "alert_type": "tier", "severities": ["green"]})[1]
    for bad in (0, 1441, None, "5"):
        assert v.validate_rule({**body, "delivery_mode": "interval", "interval_minutes": bad})[1], bad
    assert v.validate_rule({**body})[0]["delivery_mode"] == "instant"


def test_interval_rules_are_due_only_after_their_interval_classic():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    r = {"delivery_mode": "interval", "interval_minutes": 60, "last_run_at": now - timedelta(minutes=59)}
    assert not v.interval_due(r, now) and v.interval_due({**r, "last_run_at": now - timedelta(minutes=60)}, now)
    assert not v.interval_due({"delivery_mode": "instant", "last_run_at": None}, now)
