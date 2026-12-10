"""Alert region (countries UNION cells), country-aware colour alerts and the new-data trigger. Offline: no Postgres."""

import os
import random
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import region, s2, service_v41 as v  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
NAMES = {"IN": "India", "PK": "Pakistan", "CH": "China", "US": "United States", "ZZ": "Nowhere"}


def tok(lat, lon, level=6):
    return s2.cell_of(lat, lon, level).token


# ---- S2 token inverse and geometry ----------------------------------------------------------------

def test_cell_from_token_inverts_cell_of_at_every_level():
    rnd = random.Random(7)
    for _ in range(800):
        lat, lon, lv = rnd.uniform(-85, 85), rnd.uniform(-180, 180), rnd.choice([0, 3, 4, 6, 8, 12, 20, 30])
        c = s2.cell_of(lat, lon, lv)
        d = s2.cell_from_token(c.token)
        assert (d.face, d.i, d.j, d.level, d.token) == (c.face, c.i, c.j, c.level, c.token)


@pytest.mark.parametrize("bad", ["", "zz", "g1", "1234567890abcdef0", None])
def test_cell_from_token_rejects_non_tokens(bad):
    with pytest.raises(ValueError):
        s2.cell_from_token(bad)


def test_a_cell_entirely_inside_a_country_is_dropped_and_others_are_kept():
    nagpur, delhi, karachi, border = tok(21.15, 79.09), tok(28.6, 77.2), tok(24.86, 67.0), tok(31.6, 74.6, 4)
    kept, dropped = region.normalise_region(["IN"], [nagpur, delhi, karachi, border], NAMES)
    assert set(dropped) == {nagpur, delhi}
    assert karachi in kept                                   # Pakistan is not selected: its cell stays
    assert border in kept                                    # a level-4 cell spanning the India/Pakistan border is not "inside"
    quetta = tok(30.2, 71.5)                                                      # Multan, deep inside Pakistan
    kept, dropped = region.normalise_region(["IN", "PK"], [quetta, delhi], NAMES)
    assert set(dropped) == {quetta, delhi} and kept == []                            # each is inside one selected country
    assert karachi in region.normalise_region(["IN", "PK"], [karachi], NAMES)[0]      # a coastal cell reaching into the sea is not
    near_nepal = tok(25.6, 85.1)                                                      # a 150 km cell reaching across into Nepal
    assert near_nepal in region.normalise_region(["IN"], [near_nepal], NAMES)[0]


def test_nothing_is_dropped_when_the_country_cannot_be_matched():
    patna = tok(21.15, 79.09)
    assert region.normalise_region(["ZZ"], [patna], NAMES) == ([patna], [])        # no outline for "Nowhere"
    assert region.normalise_region(["IN"], [patna], {}) == ([patna], [])           # names unavailable
    assert region.normalise_region([], [patna], NAMES) == ([patna], [])            # no country selected
    assert region.normalise_region(["IN"], [], NAMES) == ([], [])


def test_aliased_country_names_match_their_outline():
    assert region.country_parts("China") and region.country_parts("United States")
    beijing = tok(39.9, 116.4, 6)
    assert region.normalise_region(["CH"], [beijing], NAMES)[1] == [beijing]


def test_bbox_of_tokens():
    assert region.bbox_of_tokens([]) is None
    n, s_, e, w = region.bbox_of_tokens([tok(25.6, 85.1, 8)])
    assert s_ < 25.6 < n and w < 85.1 < e


# ---- saving a rule ---------------------------------------------------------------------------------

BODY = {"name": "x", "taxa": [], "countries": ["IN"], "cell_level": 6, "recipient_user_id": 3}


def test_saving_drops_cells_inside_the_selected_country_and_reports_it():
    inside, outside = tok(21.15, 79.09), tok(24.86, 67.0)
    clean, err = v.validate_rule({**BODY, "cell_tokens": [inside, outside]}, country_names=NAMES)
    assert err is None and clean["cell_tokens"] == [outside] and clean["dropped_cells"] == 1
    assert clean["countries"] == ["IN"]
    box = region.bbox_of_tokens([outside])
    assert clean["bbox"] == box                                                    # the box follows the KEPT cells


def test_a_country_alone_is_a_valid_region_for_both_alert_types():
    for kind in ("event", "tier"):
        clean, err = v.validate_rule({**BODY, "alert_type": kind, "cell_tokens": []}, country_names=NAMES)
        assert err is None and clean["cell_tokens"] == [] and clean["countries"] == ["IN"]


def test_every_cell_must_be_a_real_cell_at_the_rule_level():
    assert "invalid grid cell" in v.validate_rule({**BODY, "cell_tokens": ["a"]})[1]
    assert "level 6" in v.validate_rule({**BODY, "cell_tokens": [tok(10, 10, 5)]})[1]
    assert "choose at least one" in v.validate_rule({**BODY, "countries": [], "cell_tokens": []})[1]


# ---- colour-change alerts over a country --------------------------------------------------------

def test_watched_cells_are_the_picked_cells_plus_every_cell_holding_a_country_event(monkeypatch):
    patna, delhi, extra = tok(25.6, 85.1), tok(28.6, 77.2), tok(19.07, 72.87)
    seen = {}

    def fake_q(sql, params=()):
        seen["sql"], seen["params"] = sql, params
        return [{"lat": 25.6, "lon": 85.1}, {"lat": 28.6, "lon": 77.2}]
    monkeypatch.setattr(v, "q_v41", fake_q)
    r = {"cell_level": 6, "cell_tokens": [extra], "countries": ["IN"], "hybrid_yellow": 0.12, "hybrid_red": 0.67}
    p = v.tier_params(r, "2026-10-28")
    assert v.watched_cells(r, p) == {patna, delhi, extra}
    assert ["IN"] in seen["params"] and "b.countrycode = ANY" in seen["sql"]
    # no country: no query at all, just the picked cells
    monkeypatch.setattr(v, "q_v41", lambda *a, **k: pytest.fail("no country, no query"))
    assert v.watched_cells({**r, "countries": []}, v.tier_params({**r, "countries": []}, "2026-10-28")) == {extra}


def test_a_new_country_cell_that_starts_red_is_a_worsening_once_the_rule_has_had_its_first_look():
    r = {"cooldown_minutes": 360, "daily_cap": 50}
    current = {"a": "red", "b": "green"}
    first = v.plan_tier(r, current, {}, {}, 0, NOW, baseline=False)
    assert first["seeds"] == ["a", "b"] and first["included"] == []                 # the first look only records
    later = v.plan_tier(r, current, {"b": "green"}, {}, 0, NOW, baseline=True)       # "a" is new since, was green before
    assert [c[0] for c in later["included"]] == ["a"] and later["included"][0][1:] == ("green", "red")
    assert later["seeds"] == []
    # yellow -> red still alerts, red -> yellow never does, with a baseline too
    mixed = v.plan_tier(r, {"a": "red", "b": "yellow"}, {"a": "yellow", "b": "red"}, {}, 0, NOW, baseline=True)
    assert [c[0] for c in mixed["included"]] == ["a"]


# ---- the trigger: new data, not a timer ----------------------------------------------------------

class Env:
    """Fake state + build for tick_if_new_data."""
    def __init__(self, monkeypatch, built, last_build_at=None, retry_after=None, rules=(), tick=None):
        self.state = {"last_build_at": last_build_at, "retry_after": retry_after}
        self.ticks, self.writes = [], []
        self.built = built
        monkeypatch.setattr(v, "_build_info", lambda force=False: {"built_at": self.built, "horizon": self.built})

        def aq(sql, params=()):
            if sql.startswith("SELECT last_build_at"):
                return [dict(self.state)]
            self.writes.append((sql, params))
            if "last_build_at = %s" in sql:
                self.state.update(last_build_at=params[0], retry_after=None)
            elif "retry_after = %s" in sql:
                self.state.update(retry_after=params[0])
            return []
        monkeypatch.setattr(v, "aq", aq)
        monkeypatch.setattr(v, "_active_rules41", lambda conn=None: list(rules))

        def fake_tick(now=None, *, dry_run=False, rules=None):
            self.ticks.append(rules)
            return tick() if tick else {"skipped": None, "errors": {}, "rules": {}}
        monkeypatch.setattr(v, "alert_tick", fake_tick)


B1, B2 = NOW - timedelta(hours=2), NOW - timedelta(hours=1)


def test_rules_run_once_per_published_build_and_never_on_a_timer(monkeypatch):
    env = Env(monkeypatch, built=B1)
    assert env.state["last_build_at"] is None
    out = v.tick_if_new_data(NOW)                                  # the first poll after a deploy: evaluate this build
    assert out["skipped"] is None and len(env.ticks) == 1 and env.state["last_build_at"] == B1
    for minute in range(1, 30):                                     # polling again and again: nothing to do
        assert v.tick_if_new_data(NOW + timedelta(minutes=minute))["skipped"] == "no new data"
    assert len(env.ticks) == 1
    env.built = B2                                                  # new data is published
    out = v.tick_if_new_data(NOW + timedelta(minutes=31))
    assert len(env.ticks) == 2 and env.state["last_build_at"] == B2
    assert v.tick_if_new_data(NOW + timedelta(minutes=32))["skipped"] == "no new data"


def test_a_rule_that_never_ran_gets_its_first_look_without_waiting_for_the_next_build(monkeypatch):
    fresh, old = {"id": 1, "last_run_at": None}, {"id": 2, "last_run_at": NOW}
    env = Env(monkeypatch, built=B1, last_build_at=B1, rules=[fresh, old])
    v.tick_if_new_data(NOW)
    assert env.ticks == [[fresh]]                                   # only the new rule, not a full evaluation
    assert env.state["last_build_at"] == B1                         # the build is not re-marked: rules run on the NEXT build as usual


def test_a_failed_evaluation_is_retried_after_a_pause_not_every_poll(monkeypatch):
    env = Env(monkeypatch, built=B1, tick=lambda: {"skipped": None, "errors": {7: "boom"}, "rules": {}})
    v.tick_if_new_data(NOW)
    assert env.state["last_build_at"] is None and env.state["retry_after"] == NOW + timedelta(minutes=v.ALERT_RETRY_MINUTES)
    assert v.tick_if_new_data(NOW + timedelta(minutes=1))["skipped"] == "retry later" and len(env.ticks) == 1
    env.state["retry_after"] = NOW + timedelta(minutes=5)
    v.tick_if_new_data(NOW + timedelta(minutes=6))                  # the pause is over: tried again
    assert len(env.ticks) == 2


def test_a_stale_feed_is_checked_every_poll_and_marks_nothing(monkeypatch):
    env = Env(monkeypatch, built=B1, tick=lambda: {"skipped": "stale feed", "errors": {}, "rules": {}})
    v.tick_if_new_data(NOW)
    v.tick_if_new_data(NOW + timedelta(minutes=1))
    assert len(env.ticks) == 2 and env.state == {"last_build_at": None, "retry_after": None}


def test_no_active_rules_still_counts_the_build_as_handled(monkeypatch):
    env = Env(monkeypatch, built=B1, tick=lambda: {"skipped": "no active rules", "errors": {}, "rules": {}})
    v.tick_if_new_data(NOW)
    assert env.state["last_build_at"] == B1


def test_the_poller_looks_often_but_the_work_is_gated():
    assert v.ALERT_TICK_SECONDS <= 120 and v.ALERT_RETRY_MINUTES >= 1
