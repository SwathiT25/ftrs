"""Offline tests for the EVG alert engine's pure parts (no database): validation, matching, newness / escalation, digest keys."""
from datetime import datetime, timedelta, timezone

import pytest

from s2grid_backend import evg_alerts as ea

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def ev(i="EV-1", level="4", country="IN", lanes=None, lat=28.6, lon=77.2, first=None, updated=None, cat="D05.T02.C05", **kw):
    return {"event_id": i, "headline": "h", "primary_domain": "D05", "topic_id": None, "category_id": cat, "country": country, "loc_name": "Delhi", "lat": lat, "lon": lon,
            "s2_l4": "397", "s2_l6": None, "s2_l8": None, "s2_l10": None, "initiators": [{"id": "ent:army"}], "targets": [], "killed": None, "killed_total": None,
            "injured": None, "n_articles": 2, "n_sources": 2, "lane_mix": {"gdelt": 1, "trusted": 1} if lanes is None else lanes,
            "first_seen": first or NOW - timedelta(hours=1), "last_seen": NOW - timedelta(minutes=30), "updated_at": updated or NOW - timedelta(minutes=10),
            "sev_s": 46.0, "sev_level": level, **kw}


def rule(**kw):
    return {"id": 1, "taxa": [], "countries": ["IN"], "cell_tokens": [], "cell_level": 4, "lanes": [], "min_level": 4,
            "created_at": NOW - timedelta(days=1), "watermark": NOW - timedelta(hours=2), **kw}


def test_validate_requires_a_region_recipient_and_known_level():
    ok, err = ea.validate_evg_rule({"countries": ["in"], "min_level": 4, "recipient_user_id": 3})
    assert err is None and ok["countries"] == ["IN"] and ok["min_band"] == "red" and ok["lanes"] == []
    assert ea.validate_evg_rule({"countries": [], "recipient_user_id": 3})[1]
    assert ea.validate_evg_rule({"countries": ["IN"]})[1] == "choose a recipient"
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "min_level": 2})[1]       # 2 is not a choice: Normal = 1, Elevated = 3, Critical = 4
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "extra_emails": ["nope"]})[1]


def test_lanes_are_filtered_to_known_ones():
    ok, _ = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "lanes": ["satp", "bogus"], "min_level": 3})
    assert ok["lanes"] == ["satp"] and ok["min_band"] == "yellow"


def test_severity_choices_are_normal_elevated_critical():
    for lvl, band in ((1, "green"), (3, "yellow"), (4, "red")):
        ok, err = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "min_level": lvl})
        assert err is None and ok["min_band"] == band and ok["alert_type"] == "event"
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "min_level": 5})[1]


def test_grid_instability_alert_validates_its_own_floor_and_ignores_taxonomy():
    ok, err = ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3, "taxa": ["D01"], "min_tier": "red", "min_level": 3})
    assert err is None and ok["alert_type"] == "tier" and ok["min_tier"] == "red" and ok["taxa"] == [] and ok["min_level"] is None
    assert ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3})[0]["min_tier"] == "yellow"
    assert ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3, "min_tier": "green"})[1]


def test_normal_level_events_are_matched_when_the_rule_asks_for_everything():
    cands = [ev("a", "1"), ev("b", "2"), ev("c", "3")]
    assert [e["event_id"] for e in ea.prefilter(rule(min_level=1), cands)] == ["a", "b", "c"]
    assert [e["event_id"] for e in ea.prefilter(rule(min_level=3), cands)] == ["c"]


class _FakeEvg:
    def __init__(self, rows):
        self.rows = rows

    def q(self, sql, args=None):
        return self.rows


def test_tier_snapshot_colours_cells_by_their_worst_event(monkeypatch):
    rows = [ev("a", "5", lat=28.6, lon=77.2), ev("b", "3", lat=28.61, lon=77.21), ev("c", "2", lat=19.0, lon=72.8, country="IN"), ev("d", "4", lat=40.0, lon=-100.0, country="US")]
    monkeypatch.setattr(ea, "_evg", lambda: _FakeEvg(rows))
    cur, cells, _ = ea.tier_snapshot(rule(countries=["IN"]), NOW)
    delhi, mumbai = ea._token(rows[0], 4), ea._token(rows[2], 4)
    assert cur[delhi] == "red" and cur[mumbai] == "green" and len(cur) == 2          # the US cell is outside the region
    assert cells[delhi]["critical_count"] == 1 and cells[delhi]["elevated_count"] == 1 and cells[delhi]["n"] == 2


def test_tier_snapshot_picked_cell_without_events_is_normal(monkeypatch):
    monkeypatch.setattr(ea, "_evg", lambda: _FakeEvg([ev("a", "5")]))
    cur, _, _ = ea.tier_snapshot(rule(countries=[], cell_tokens=["89c25"], cell_level=6), NOW)
    assert cur == {"89c25": "green"}


def test_tier_snapshot_respects_the_sources_filter(monkeypatch):
    monkeypatch.setattr(ea, "_evg", lambda: _FakeEvg([ev("a", "5", lanes={"satp": 1}), ev("b", "3", lanes={"gdelt": 1})]))
    cur, _, _ = ea.tier_snapshot(rule(lanes=["gdelt"]), NOW)
    assert list(cur.values()) == ["yellow"]


def test_prefilter_level_country_and_lanes():
    cands = [ev("a", "4"), ev("b", "3"), ev("c", "5", country="PK"), ev("d", "4", lanes={"satp": 2})]
    assert [e["event_id"] for e in ea.prefilter(rule(), cands)] == ["a", "d"]
    assert [e["event_id"] for e in ea.prefilter(rule(min_level=3), cands)] == ["a", "b", "d"]
    assert [e["event_id"] for e in ea.prefilter(rule(lanes=["satp"]), cands)] == ["d"]


def test_prefilter_region_is_countries_union_cells():
    near = ev("n", country="PK")                       # not in the country list, but inside the picked cell
    token = ea._token(near, 4)
    r = rule(countries=["IN"], cell_tokens=[token], cell_level=4)
    assert [e["event_id"] for e in ea.prefilter(r, [near, ev("far", country="US", lat=40.0, lon=-100.0)])] == ["n"]


def test_new_event_needs_first_seen_after_the_rule_started():
    e = ea.prefilter(rule(), [ev()])[0]
    assert ea.is_new(rule(), e, None, manual=False, now=NOW)
    old = ea.prefilter(rule(), [ev(first=NOW - timedelta(days=3))])[0]
    assert not ea.is_new(rule(), old, None, manual=False, now=NOW)


def test_only_a_higher_level_brings_back_an_alerted_event():
    e5 = ea.prefilter(rule(), [ev(level="5")])[0]
    assert ea.is_new(rule(), e5, 4, manual=False, now=NOW)         # escalated 4 -> 5, re-scored since the rule's floor
    assert not ea.is_new(rule(), e5, 5, manual=False, now=NOW)
    e4 = ea.prefilter(rule(), [ev(level="4")])[0]
    assert not ea.is_new(rule(), e4, 4, manual=False, now=NOW)


def test_instant_run_ignores_the_creation_time():
    old = ea.prefilter(rule(), [ev(first=NOW - timedelta(days=3))])[0]
    assert ea.is_new(rule(), old, None, manual=True, now=NOW)
    assert not ea.is_new(rule(), old, 4, manual=True, now=NOW)


def test_actor_names():
    assert ea._actor_name({"id": "ent:adam_hamilton"}) == "Adam Hamilton"
    assert ea._actor_name({"id": "country:in"}) == "IN"
    assert ea._actors([{"id": "ent:a_b"}, {"id": "ent:c"}, {"id": "ent:d"}]) == "A B, C"


@pytest.mark.parametrize("lvl,band", [(5, "red"), (4, "red"), (3, "yellow"), (2, "green")])
def test_band_of(lvl, band):
    assert ea.band_of(lvl) == band


# ---- ticked severities, delivery mode ---------------------------------------------------------------------------------

def test_ticked_severities_are_validated_and_set_the_lowest_level():
    ok, err = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "severities": ["yellow", "red"]})
    assert err is None and ok["severities"] == ["red", "yellow"] and ok["min_level"] == 3 and ok["min_band"] == "yellow"
    ok, _ = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "severities": ["green"]})
    assert ok["min_level"] == 1 and ok["severities"] == ["green"]
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "severities": []})[1].startswith("tick at least one severity")
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "severities": ["purple"]})[1]


def test_a_grid_instability_alert_cannot_tick_normal():
    assert ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3, "severities": ["green"]})[1]
    ok, err = ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3, "severities": ["red"]})
    assert err is None and ok["min_tier"] == "red" and ok["min_level"] is None
    ok, _ = ea.validate_evg_rule({"alert_type": "tier", "countries": ["IN"], "recipient_user_id": 3, "severities": ["red", "yellow"]})
    assert ok["min_tier"] == "yellow"


def test_prefilter_uses_exactly_the_ticked_severities():
    cands = [ev("n", "2"), ev("e", "3"), ev("c", "5")]
    ids = lambda sev: [e["event_id"] for e in ea.prefilter(rule(severities=sev), cands)]      # noqa: E731
    assert ids(["yellow"]) == ["e"]                         # Elevated only: not Critical, not Normal
    assert ids(["red", "green"]) == ["n", "c"]              # a gap is allowed: Critical and Normal, not Elevated
    assert ids(["red", "yellow", "green"]) == ["n", "e", "c"]
    assert ids([]) == ["c"]                                 # no ticks stored = the older lowest-level setting (min_level 4 here)


def test_delivery_instant_or_time_interval():
    ok, err = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3})
    assert err is None and ok["delivery_mode"] == "instant" and ok["interval_minutes"] is None
    ok, err = ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "delivery_mode": "interval", "interval_minutes": 150})
    assert err is None and ok["delivery_mode"] == "interval" and ok["interval_minutes"] == 150
    for bad in (0, -5, 24 * 60 + 1, None, "30", True):
        assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "delivery_mode": "interval", "interval_minutes": bad})[1], bad
    assert ea.validate_evg_rule({"countries": ["IN"], "recipient_user_id": 3, "delivery_mode": "weekly"})[1]


def test_interval_rules_are_due_only_after_their_interval():
    r = {"delivery_mode": "interval", "interval_minutes": 90, "last_run_at": NOW - timedelta(minutes=89)}
    assert not ea.interval_due(r, NOW)
    assert ea.interval_due({**r, "last_run_at": NOW - timedelta(minutes=90)}, NOW)
    assert ea.interval_due({**r, "last_run_at": None}, NOW)
    assert not ea.interval_due({"delivery_mode": "instant", "last_run_at": NOW - timedelta(days=9)}, NOW)       # instant rules follow the pipeline, not a clock


def test_tick_runs_instant_rules_on_a_new_run_and_interval_rules_only_when_due(monkeypatch):
    ran = []
    monkeypatch.setattr(ea, "tick", lambda now, rules=None, dry_run=False: (ran.append(sorted(r["id"] for r in rules)) or {"skipped": None, "errors": {}, "rules": {}}))
    calls = []
    monkeypatch.setattr(ea.v41, "aq", lambda sql, params=(): (calls.append(sql) or ([{"last_run_id": 5, "retry_after": None}] if "evg_state WHERE id" in sql else [])))
    monkeypatch.setattr(ea, "_evg", lambda: type("E", (), {"q": staticmethod(lambda *a, **k: [{"r": 6}])})())
    ran_at = NOW - timedelta(minutes=10)
    rules = [{"id": 1, "delivery_mode": "instant", "last_run_at": ran_at}, {"id": 2, "delivery_mode": "interval", "interval_minutes": 60, "last_run_at": ran_at},
             {"id": 3, "delivery_mode": "interval", "interval_minutes": 5, "last_run_at": ran_at}]
    monkeypatch.setattr(ea, "active_rules", lambda conn=None: rules)
    ea.tick_if_new_run(NOW)                                  # a new pipeline run (6 > 5): the instant rule, and the interval rule whose 5 minutes are up
    assert ran[-1] == [1, 3]
    monkeypatch.setattr(ea, "_evg", lambda: type("E", (), {"q": staticmethod(lambda *a, **k: [{"r": 5}])})())
    ea.tick_if_new_run(NOW)                                  # no new run: only the interval rule that is due
    assert ran[-1] == [3]
