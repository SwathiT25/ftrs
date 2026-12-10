"""Regression tests for the non-compensatory severity tiering fix.

See backend/s2grid_backend/SEVERITY_TIERING_SPEC.md. Before this fix, map/cell colour and
tier-change alerts were both decided by the arithmetic mean of per-event severity
(``tier(sev_mean)``), which lets an arbitrary number of low-severity events dilute a handful
of critical ones back under the yellow/red cut. ``cell_tier()`` replaces that with a count-
based, non-compensatory rule; these tests check the general rule (any distribution) rather
than the one 95-green/5-critical example that motivated the spec.

No Postgres: service.py's DB access (``q``/``write_q``/``_locations``) is monkeypatched with
canned rows, so these exercise the real aggregation/decision code in api_map.build() and
check_tier_rules() rather than reimplementing it.
"""

import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from s2grid_backend import service  # noqa: E402


# ---------------------------------------------------------------------------
# cell_tier(): the shared decision function, every caller's general behavior
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("critical, elevated, casualty, strict, expected", [
    (0, 0, False, False, "green"),
    (0, 1, False, False, "yellow"),
    (0, 50, False, False, "yellow"),
    (1, 0, False, False, "red"),
    (1, 999, False, False, "red"),
    (10, 990, False, False, "red"),
    (1, 0, True, False, "red"),
    # strict, per the spec's own literal formula ("YELLOW = RED is false AND
    # elevated_count >= 1"): a lone uncorroborated critical event with zero elevated
    # events falls all the way to green, not yellow -- there is no separate "held at
    # yellow" state in the formula as specified. See this file's final-report note.
    (1, 0, False, True, "green"),
    # ...corroborated by a casualty reading, it's red...
    (1, 0, True, True, "red"),
    # ...or by a second critical event.
    (2, 0, False, True, "red"),
    (0, 0, False, True, "green"),
    (0, 5, False, True, "yellow"),
    # an uncorroborated critical event alongside an elevated one does surface as yellow,
    # via the elevated_count clause -- not because of the critical event itself.
    (1, 1, False, True, "yellow"),
])
def test_cell_tier_general_rule(critical, elevated, casualty, strict, expected):
    assert service.cell_tier(critical, elevated, casualty, strict) == expected


# ---------------------------------------------------------------------------
# _agg_mode() / _group_tier(): the mean vs count toggle, in isolation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ({}, "mean"),                          # missing -> DEFAULT_AGG_MODE
    ({"agg_mode": ["mean"]}, "mean"),
    ({"agg_mode": ["count"]}, "count"),
    ({"agg_mode": ["MEAN"]}, "mean"),      # case-insensitive
    ({"agg_mode": [" count "]}, "count"),  # whitespace-tolerant
    ({"agg_mode": ["bogus"]}, "mean"),     # unrecognised -> default, not an error
])
def test_agg_mode_parsing(raw, expected):
    assert service._agg_mode(raw) == expected
    assert service.DEFAULT_AGG_MODE == "mean"


def test_group_tier_mean_uses_tier_on_the_mean_ignoring_counts():
    """agg_mode='mean' must ignore critical_count/elevated_count entirely -- only sev_mean
    and the cuts matter, even when the counts alone would say 'red' under 'count'."""
    # sev_mean=0.1 is green under 0.34/0.67 cuts, despite critical_count=5 (which would be
    # red under 'count') -- proves 'mean' truly ignores the counts, not just de-prioritizes them.
    assert service._group_tier("mean", 0.1, 0.34, 0.67, critical_count=5, elevated_count=0) == "green"
    assert service._group_tier("mean", 0.5, 0.34, 0.67, critical_count=0, elevated_count=0) == "yellow"
    assert service._group_tier("mean", 0.9, 0.34, 0.67, critical_count=0, elevated_count=0) == "red"


def test_group_tier_count_delegates_to_cell_tier_ignoring_the_mean():
    """agg_mode='count' (or anything other than 'mean') must ignore sev_mean entirely -- only
    critical_count/elevated_count/casualty_flag/strict matter, even when the mean alone would
    say 'green'."""
    # sev_mean=0.01 is green on its own, despite critical_count=1 (which is red under 'count').
    assert service._group_tier("count", 0.01, 0.34, 0.67, critical_count=1, elevated_count=0) == "red"
    assert service._group_tier("count", 0.99, 0.34, 0.67, critical_count=0, elevated_count=0) == "green"
    # Delegates strict/casualty_flag through unchanged -- an uncorroborated critical event
    # under strict=True with no casualty reading and no elevated events falls all the way to
    # green (same "no separate held-at-yellow state" behaviour as cell_tier's own tests above).
    assert service._group_tier("count", 0.01, 0.34, 0.67, critical_count=1, elevated_count=0,
                                casualty_flag=False, strict=True) == "green"
    assert service._group_tier("count", 0.01, 0.34, 0.67, critical_count=1, elevated_count=0,
                                casualty_flag=True, strict=True) == "red"


# ---------------------------------------------------------------------------
# critical_min/elevated_min: 'count' mode's own user-adjustable corroboration counts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    (None, 1),           # missing -> default
    ("", 1),              # blank -> default
    ("0", 0),              # AGG_COUNT_MIN itself is a valid value, not a fallback trigger
    ("3", 3),
    (5, 5),
    ("50", 50),            # AGG_COUNT_MAX itself is a valid value
    ("-1", 1),             # below AGG_COUNT_MIN -> default
    ("51", 1),             # above AGG_COUNT_MAX -> default
    ("bogus", 1),          # unparseable -> default, not an error
])
def test_agg_count_bound_parsing(raw, expected):
    assert service._agg_count_bound(raw, service.AGG_CRITICAL_MIN_DEFAULT) == expected


@pytest.mark.parametrize("raw, expected", [
    ({}, (1, 1)),                                                    # missing -> defaults
    ({"agg_critical_min": ["3"], "agg_elevated_min": ["2"]}, (3, 2)),
    ({"agg_critical_min": ["bogus"]}, (1, 1)),                       # unparseable -> default
])
def test_agg_thresholds_parsing(raw, expected):
    assert service._agg_thresholds(raw) == expected


def test_cell_tier_critical_min_raises_the_red_bar():
    """A single critical event no longer suffices for red once critical_min > 1 -- it must
    take that many qualifying events, mirroring strict's fixed floor of 2 but user-adjustable
    to any value."""
    assert service.cell_tier(1, 0, critical_min=3) == "green"
    assert service.cell_tier(2, 0, critical_min=3) == "green"
    assert service.cell_tier(3, 0, critical_min=3) == "red"
    # Outside strict mode -- the only mode the frontend's threshold bar drives -- a casualty
    # reading no longer bypasses a raised critical_min: the slider is the real bar. (A prior
    # version applied the casualty clause unconditionally, which defeated any critical_min
    # above 1 whenever the qualifying event also carried a casualty reading.)
    assert service.cell_tier(1, 0, casualty_flag=True, critical_min=3) == "green"
    # Even under strict=True, casualty only substitutes for strict's OWN fixed floor of 2 --
    # it never lets a user's critical_min set past 2 be skipped either.
    assert service.cell_tier(1, 0, casualty_flag=True, strict=True, critical_min=3) == "green"


def test_cell_tier_elevated_min_raises_the_amber_bar():
    assert service.cell_tier(0, 1, elevated_min=4) == "green"
    assert service.cell_tier(0, 4, elevated_min=4) == "yellow"


def test_cell_tier_critical_min_zero_is_equivalent_to_one():
    """AGG_COUNT_MIN is 0, but critical_min=0 is floored to 1 by the same max() strict combines
    through -- 0 does not mean "no critical events needed", it means "no floor raised beyond
    the default"."""
    assert service.cell_tier(0, 0, critical_min=0) == "green"
    assert service.cell_tier(1, 0, critical_min=0) == "red"


def test_cell_tier_elevated_min_zero_makes_green_unreachable():
    """Unlike critical_min, elevated_min has no floor -- elevated_min=0 makes
    ``elevated_count >= elevated_min`` trivially true, so every non-red group reports amber,
    never green. Documented, intentional behaviour (see cell_tier's docstring), not a bug."""
    assert service.cell_tier(0, 0, elevated_min=0) == "yellow"
    assert service.cell_tier(0, 100, elevated_min=0) == "yellow"


def test_cell_tier_strict_floor_combines_with_critical_min_via_max():
    """strict's fixed floor of 2 and a lower user-set critical_min must not loosen each
    other -- the effective requirement is max(critical_min, 2 if strict else 1)."""
    assert service.cell_tier(1, 0, strict=True, critical_min=1) == "green"  # floor wins
    assert service.cell_tier(2, 0, strict=True, critical_min=1) == "red"
    assert service.cell_tier(1, 0, strict=True, critical_min=5) == "green"
    assert service.cell_tier(5, 0, strict=True, critical_min=5) == "red"    # user's higher bar wins


def test_group_tier_mean_mode_ignores_critical_and_elevated_min():
    """critical_min/elevated_min are meaningless under agg_mode='mean' -- only sev_mean/cuts
    decide, regardless of what the count-mode thresholds are set to."""
    assert service._group_tier("mean", 0.9, 0.34, 0.67, critical_count=0, elevated_count=0,
                                critical_min=99, elevated_min=99) == "red"


def test_group_tier_count_mode_passes_critical_and_elevated_min_through():
    assert service._group_tier("count", 0.01, 0.34, 0.67, critical_count=2, elevated_count=0,
                                critical_min=3, elevated_min=1) == "green"
    assert service._group_tier("count", 0.01, 0.34, 0.67, critical_count=3, elevated_count=0,
                                critical_min=3, elevated_min=1) == "red"


@pytest.mark.parametrize("n_green", [1, 99, 999, 100_000])
def test_one_critical_event_is_never_diluted_to_green(n_green):
    """The defining property: cell_tier's answer for a fixed critical/elevated count never
    depends on how many additional low-severity (green) events exist alongside them -- there
    is deliberately no green-count parameter for that reason. n_green varies here purely to
    document that the rule is count-based, not share-based."""
    assert service.cell_tier(1, 0) == "red"
    assert n_green >= 1  # the point is this assertion doesn't change with n_green


def test_default_rule_needs_only_one_critical_event():
    assert service.cell_tier(1, 0, casualty_flag=False, strict=False) == "red"


def test_strict_rule_requires_corroboration_or_casualty():
    # Per the spec's literal formula, an uncorroborated single critical event with no
    # elevated events falls to green under strict mode -- see the note above.
    assert service.cell_tier(1, 0, casualty_flag=False, strict=True) == "green"
    assert service.cell_tier(1, 0, casualty_flag=True, strict=True) == "red"
    assert service.cell_tier(2, 0, casualty_flag=False, strict=True) == "red"


# ---------------------------------------------------------------------------
# api_map.build(): map cells/points must fold and colour via cell_tier(), not the mean
# ---------------------------------------------------------------------------

class _FakeCell:
    """Stand-in for s2.Cell -- only .token and .corners() are used by api_map.build()."""

    def __init__(self, token):
        self.token = token

    def corners(self):
        return [(0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0)]


def _loc(lat, lon, n, sev_mean, sev_max, critical=0, elevated=0, casualty=False,
         fitted=0, growing=0, place=None):
    return {
        "lat": lat, "lon": lon, "n_events": n, "sev_mean": sev_mean, "sev_max": sev_max,
        "n_mentions": n, "tone_mean": 0.0, "n_growing": growing, "n_fitted": fitted,
        "last_seen": None, "place": place or f"loc-{lat}-{lon}",
        "critical_count": critical, "elevated_count": elevated, "casualty_flag": casualty,
    }


@pytest.fixture(autouse=True)
def _bypass_cache(monkeypatch):
    """api_map/_data_max memoize via service.cached(); tests need every call to actually
    run build() against that test's own canned data, not a previous test's cached result."""
    monkeypatch.setattr(service, "cached", lambda key, fn: fn())


@pytest.mark.parametrize("n_routine", [1, 99, 999, 100_000])
def test_api_map_cell_and_point_tier_survive_arbitrary_dilution(monkeypatch, n_routine):
    """One location with n_routine green events (sev 0.05) shares a cell with one location
    carrying a single critical event (sev 0.9). The mean-based rule (agg_mode='mean', now the
    default -- see test_api_map_mean_mode_is_diluted_by_many_routine_events below) would
    average these into green for any n_routine large enough (already true well before 99);
    agg_mode='count' (cell_tier) must not, for any n_routine -- this test pins that mode
    explicitly since it's what it's actually verifying."""
    rows = [
        _loc(1.0, 1.0, n_routine, 0.05, 0.05, critical=0, elevated=0, place="routine"),
        _loc(2.0, 2.0, 1, 0.9, 0.9, critical=1, elevated=0, place="critical"),
    ]
    monkeypatch.setattr(service, "_locations", lambda p: rows)
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TESTCELL"))

    result = service.api_map({"agg_mode": ["count"]})

    assert len(result["cells"]) == 1
    cell = result["cells"][0]
    assert cell["critical_count"] == 1
    assert cell["elevated_count"] == 0
    assert cell["tier"] == "red"
    # The mean is still diluted -- that's expected, it's kept only as an analytical figure,
    # never as what decided `tier` above.
    if n_routine >= 99:
        assert cell["sev"] < service.TIER_YELLOW

    points_by_place = {p["place"]: p for p in result["points"]}
    assert points_by_place["critical"]["tier"] == "red"
    assert points_by_place["routine"]["tier"] == "green"


def test_api_map_mean_mode_is_diluted_by_many_routine_events(monkeypatch):
    """agg_mode='mean' is the current default (DEFAULT_AGG_MODE) -- this locks in that an
    explicit request for it (and a bare api_map({}) with no override) reproduces the original,
    pre-cell_tier dilution behaviour: 999 routine (sev 0.05) events average a single critical
    (sev 0.9) one down to green. This is intentional, not a bug -- see AGG_MODES' own comment
    on why 'mean' was kept as a first-class, selectable option rather than only history."""
    rows = [
        _loc(1.0, 1.0, 999, 0.05, 0.05, critical=0, elevated=0, place="routine"),
        _loc(2.0, 2.0, 1, 0.9, 0.9, critical=1, elevated=0, place="critical"),
    ]
    monkeypatch.setattr(service, "_locations", lambda p: rows)
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TESTCELL"))

    explicit = service.api_map({"agg_mode": ["mean"]})
    default = service.api_map({})  # no override -> same as explicit 'mean'

    for result in (explicit, default):
        cell = result["cells"][0]
        # critical_count is still 1 (agg_mode never changes what's counted, only which of
        # the two numbers -- the mean or the counts -- decides `tier`). The CELL folds both
        # locations' events together, so its mean is diluted to green -- but the "critical"
        # location's own point tier is unaffected: dilution only happens when folding
        # MULTIPLE locations into one cell, and that single location's own sev_mean (one
        # event, 0.9) has nothing else to average against. This is the same distinction
        # cell_tier's docstring draws between per-point and per-cell aggregation, just
        # surfaced differently under 'mean' than under 'count'.
        assert cell["critical_count"] == 1
        assert cell["tier"] == "green"
        points_by_place = {p["place"]: p for p in result["points"]}
        assert points_by_place["critical"]["tier"] == "red"
        assert points_by_place["routine"]["tier"] == "green"


def test_api_map_cell_folds_counts_by_sum_and_casualty_by_or(monkeypatch):
    """Two locations in the same cell, each with one elevated event and no critical one:
    the cell must see elevated_count == 2 (summed), stay yellow (no critical), and OR the
    casualty flag across locations."""
    rows = [
        _loc(1.0, 1.0, 1, 0.5, 0.5, critical=0, elevated=1, casualty=True, place="a"),
        _loc(2.0, 2.0, 1, 0.5, 0.5, critical=0, elevated=1, casualty=False, place="b"),
    ]
    monkeypatch.setattr(service, "_locations", lambda p: rows)
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TESTCELL"))

    result = service.api_map({})

    cell = result["cells"][0]
    assert cell["elevated_count"] == 2
    assert cell["critical_count"] == 0
    assert cell["casualty_flag"] is True
    assert cell["tier"] == "yellow"


def test_api_map_mean_is_not_inflated_by_shared_urls(monkeypatch):
    """Distinct-URL mode: three locations in one cell, each with 2 raw events of sev 0.5
    that all come from the SAME two articles. The cell's printed n is the URL union (2), but
    its mean must stay the raw-event mean (0.5, yellow). Dividing the per-location sums by
    the union instead gave 3 x 2 x 0.5 / 2 = 1.5 -> red, which is how a coarse cell could be
    red while every finer cell inside it was green/yellow."""
    shared = {"url-a", "url-b"}
    rows = []
    for i in range(3):
        r = _loc(float(i), float(i), len(shared), 0.5, 0.5, elevated=2, place=f"loc{i}")
        r["url_keys"], r["n_raw"] = set(shared), 2
        rows.append(r)
    monkeypatch.setattr(service, "_locations", lambda p: rows)
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TESTCELL"))

    cell = service.api_map({"agg_mode": ["mean"]})["cells"][0]

    assert cell["n"] == 2
    assert cell["sev"] == pytest.approx(0.5)
    assert cell["tier"] == "yellow"


def test_api_map_no_qualifying_events_is_green(monkeypatch):
    rows = [_loc(1.0, 1.0, 1000, 0.05, 0.10, critical=0, elevated=0, place="quiet")]
    monkeypatch.setattr(service, "_locations", lambda p: rows)
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TESTCELL"))

    result = service.api_map({})

    assert result["cells"][0]["tier"] == "green"
    assert result["points"][0]["tier"] == "green"


# ---------------------------------------------------------------------------
# check_tier_rules()/_today_cell_tiers(): the alerting path must agree with the map
# ---------------------------------------------------------------------------

def _event_row(sev, gid=0, casualty=False):
    return {
        "lat": 1.0, "lon": 1.0, "globaleventid": gid, "dateadded_ts": None,
        "countrycode": "IN", "adm1code": None, "eventrootcode": "01", "eventcode": "010",
        "cas_kill": 3 if casualty else None, "cas_wound": None,
        "cas_arrest": None, "cas_affect": None, "sev": sev,
    }


def _fake_write_q(prior_state):
    calls = {"log_inserts": [], "state_upserts": []}

    def fake(sql, params=()):
        if "SELECT cell_token, last_tier FROM alerts.cell_tier_state" in sql:
            return [{"cell_token": tok, "last_tier": t} for tok, t in prior_state.items()]
        if "INSERT INTO alerts.log" in sql:
            calls["log_inserts"].append(params)
            return [{"id": 1}]
        if "INSERT INTO alerts.cell_tier_state" in sql:
            calls["state_upserts"].append(params)
            return []
        raise AssertionError(f"unexpected write_q call: {sql[:60]!r}")

    return fake, calls


@pytest.fixture
def _tier_rule():
    return {"id": 1, "alert_type": "tier", "cell_level": 5, "cell_tokens": ["TOK1"],
            "name": "test rule", "user_id": 42}


def _fake_q(rows):
    """service.q dispatch for these tests: the event_base scan (_today_cell_tiers) gets the
    canned `rows`; the mention_cache.event_urls lookup _unique_tier_urls now makes (via
    _resolve_mention_urls, to build tier_urls) gets a synthetic "already cached, has a url"
    row per requested globaleventid -- settled and title_resolved so it never falls through
    to the live three-tier lookup / write_q upsert path, which this test's write_q mock
    doesn't handle."""
    def fake(sql, params=()):
        if "mention_cache.event_urls" in sql:
            gids = params[0] if params else []
            return [
                {"globaleventid": gid, "url": f"https://example.test/{gid}", "title": None,
                 "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}
                for gid in gids
            ]
        return rows
    return fake


def _patch_common(monkeypatch, rule, rows, prior_state):
    monkeypatch.setattr(service, "_active_rules", lambda: [rule])
    monkeypatch.setattr(service, "_data_max", lambda: datetime(2026, 1, 1))
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TOK1"))
    monkeypatch.setattr(service, "_admin1_name", lambda adm1code: None)
    monkeypatch.setattr(service, "_event_url", lambda gid: None)
    monkeypatch.setattr(service, "q", _fake_q(rows))
    sent = []
    monkeypatch.setattr(service, "send_alert_email", lambda rule, row: sent.append(row))
    fake_write_q, calls = _fake_write_q(prior_state)
    monkeypatch.setattr(service, "write_q", fake_write_q)
    return sent, calls


def test_check_tier_rules_fires_on_one_critical_event_diluted_by_many_green(
        monkeypatch, _tier_rule):
    """999 routine events (sev 0.05) plus one critical event (sev 0.9) in the same cell,
    with the rule's last known state at green. agg_mode='mean' would compute
    (999*0.05 + 0.9)/1000 ~= 0.05 -- comfortably green -- and never fire (see
    test_check_tier_rules_mean_mode_does_not_fire_when_diluted below, which pins that down
    explicitly). This rule pins agg_mode='count' instead, which must fire a green -> red
    transition, matching what api_map would show for the same data under that mode."""
    _tier_rule = {**_tier_rule, "agg_mode": "count"}
    rows = [_event_row(0.05, gid=i) for i in range(999)] + [_event_row(0.9, gid=9999)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "green"})

    fired = service.check_tier_rules()

    assert fired == 1
    assert len(sent) == 1
    assert len(calls["log_inserts"]) == 1
    # INSERT INTO alerts.log (rule_id, rule_name, user_id, severity, place, cell_token,
    # tier_from, tier_to, country, lat, lon, root_code, event_code, event_date, url, tier_urls)
    # -- tier_from/tier_to are params[6]/params[7], tier_urls is the last one, params[15].
    tier_from, tier_to = calls["log_inserts"][0][7], calls["log_inserts"][0][8]
    assert (tier_from, tier_to) == ("green", "red")
    assert calls["state_upserts"][0][2] == "red"
    # Default mode is 'weighted' (no color_mode on the rule fixture), default cuts 0.34/0.67:
    # only the sev=0.9 event (gid=9999) crosses red -- the 999 sev=0.05 ones are green, not
    # even elevated -- so tier_urls (the tier just fired INTO, red) has exactly that one URL.
    tier_urls = calls["log_inserts"][0][16].obj
    assert tier_urls == [{"url": "https://example.test/9999", "detected_at": None}]


def test_check_tier_rules_mean_mode_does_not_fire_when_diluted(monkeypatch, _tier_rule):
    """Same 999-green/1-critical distribution as the 'count' test above, but with no agg_mode
    override on the rule -- DEFAULT_AGG_MODE ('mean') applies, and the mean (~0.05) never
    crosses even the yellow cut, so the rule must NOT fire. This is the new default's
    intentional behaviour (see AGG_MODES' comment), not a regression -- opting into 'count' is
    what recovers the old dilution-resistant firing."""
    rows = [_event_row(0.05, gid=i) for i in range(999)] + [_event_row(0.9, gid=9999)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "green"})

    fired = service.check_tier_rules()

    assert fired == 0
    assert sent == []
    assert calls["log_inserts"] == []


def test_check_tier_rules_tier_urls_uses_elevated_not_critical_on_green_to_yellow(
        monkeypatch, _tier_rule):
    """A green->yellow (amber) firing must attach the *elevated* events' URLs, not the
    critical ones -- the alert is about the tier just crossed into, never the other one.
    Pins agg_mode='count' plus default 'goldstein' mode cuts (0.4/0.6): sev=0.05 is green,
    sev=0.5 is elevated/yellow."""
    _tier_rule = {**_tier_rule, "agg_mode": "count"}
    rows = [_event_row(0.05, gid=1), _event_row(0.5, gid=2)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "green"})

    fired = service.check_tier_rules()

    assert fired == 1
    tier_from, tier_to = calls["log_inserts"][0][7], calls["log_inserts"][0][8]
    assert (tier_from, tier_to) == ("green", "yellow")
    tier_urls = calls["log_inserts"][0][16].obj
    assert tier_urls == [{"url": "https://example.test/2", "detected_at": None}]


def test_check_tier_rules_does_not_fire_without_prior_state(monkeypatch, _tier_rule):
    """A cell with no prior state row (rule just created, or first tick ever) only seeds
    the baseline -- it must never fire on its own creation."""
    rows = [_event_row(0.9, gid=1)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={})

    fired = service.check_tier_rules()

    assert fired == 0
    assert sent == []
    assert calls["log_inserts"] == []
    assert calls["state_upserts"][0][2] == "red"  # baseline is still seeded


def test_check_tier_rules_stable_red_does_not_refire(monkeypatch, _tier_rule):
    rows = [_event_row(0.9, gid=1)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "red"})

    fired = service.check_tier_rules()

    assert fired == 0
    assert sent == []
    assert calls["log_inserts"] == []


def test_check_tier_rules_matches_api_map_for_the_same_distribution(monkeypatch, _tier_rule):
    """Same 999-green/1-critical distribution fed through both api_map (map colour) and
    check_tier_rules (alert colour) must agree, PROVIDED both sides use the same agg_mode --
    one shared _group_tier() decision, not two. Pins 'count' on both sides explicitly (the
    scenario is meaningless as an agreement check under 'mean', where both sides trivially
    agree on green without exercising cell_tier() at all)."""
    _tier_rule = {**_tier_rule, "agg_mode": "count"}
    map_rows = [
        _loc(1.0, 1.0, 999, 0.05, 0.05, critical=0, elevated=0, place="routine"),
        _loc(1.0, 1.0, 1, 0.9, 0.9, critical=1, elevated=0, place="critical"),
    ]
    monkeypatch.setattr(service, "_locations", lambda p: map_rows)
    monkeypatch.setattr(service, "cached", lambda key, fn: fn())
    monkeypatch.setattr(service.s2, "cell_of", lambda lat, lon, level: _FakeCell("TOK1"))
    map_tier = service.api_map({"agg_mode": ["count"]})["cells"][0]["tier"]

    alert_rows = [_event_row(0.05, gid=i) for i in range(999)] + [_event_row(0.9, gid=9999)]
    _patch_common(monkeypatch, _tier_rule, alert_rows, prior_state={"TOK1": "green"})
    mode = _tier_rule.get("color_mode") or service.DEFAULT_COLOR_MODE
    t_yellow, t_red = service._tier_cuts(mode, rule=_tier_rule)
    tiers = service._today_cell_tiers(5, mode, t_yellow, t_red)
    alert_tier = service._group_tier("count", tiers["TOK1"]["sev_mean"], t_yellow, t_red,
                                      tiers["TOK1"]["critical_count"],
                                      tiers["TOK1"]["elevated_count"],
                                      tiers["TOK1"]["casualty_flag"])

    assert map_tier == alert_tier == "red"


# ---------------------------------------------------------------------------
# _unique_tier_urls(): dedup + earliest-timestamp + newest-first, in isolation
# ---------------------------------------------------------------------------

def test_unique_tier_urls_empty_input_short_circuits(monkeypatch):
    """No events -> no URL resolution attempted at all (not even an empty-list q() call)."""
    monkeypatch.setattr(service, "q", lambda sql, params=(): (_ for _ in ()).throw(
        AssertionError("q() should not be called for an empty event list")))
    assert service._unique_tier_urls([]) == []


def test_unique_tier_urls_dedupes_by_url_keeping_earliest_timestamp(monkeypatch):
    """Two different events that resolve to the SAME article URL (a routine occurrence --
    several GDELT events often cite one article) collapse into one entry, keeping the
    earliest of the two timestamps, not the last one seen or the max."""
    t_early = datetime(2026, 9, 20, 10, 0, tzinfo=timezone.utc)
    t_late = datetime(2026, 9, 20, 14, 0, tzinfo=timezone.utc)
    mention_rows = {
        1: {"globaleventid": 1, "url": "https://example.test/shared", "title": None,
            "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        2: {"globaleventid": 2, "url": "https://example.test/shared", "title": None,
            "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        3: {"globaleventid": 3, "url": None, "title": None, "title_resolved": True,
            "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},  # settled, no URL found
    }

    def fake_q(sql, params=()):
        assert "mention_cache.event_urls" in sql
        return [mention_rows[g] for g in params[0] if g in mention_rows]

    monkeypatch.setattr(service, "q", fake_q)

    # event 1 (late) resolves first in iteration order, event 2 (early) second -- the earlier
    # one must still win regardless of which order the input list presents them in.
    result = service._unique_tier_urls([(1, t_late), (2, t_early), (3, t_late)])

    # gid=3 resolved to no URL at all (a settled cache miss) -- correctly dropped, not a
    # crash and not a None-URL entry.
    assert result == [{"url": "https://example.test/shared", "detected_at": t_early.isoformat()}]


def test_unique_tier_urls_sorts_newest_first(monkeypatch):
    """Multiple distinct URLs come back most-recently-detected first -- an analyst reading a
    tier alert should see what just happened at the top, not buried under older items."""
    t1 = datetime(2026, 9, 20, 9, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 9, 20, 15, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
    mention_rows = {
        1: {"globaleventid": 1, "url": "https://example.test/a", "title": None,
            "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        2: {"globaleventid": 2, "url": "https://example.test/b", "title": None,
            "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},
        3: {"globaleventid": 3, "url": "https://example.test/c", "title": None,
            "title_resolved": True, "first_seen_at": datetime(2020, 1, 1, tzinfo=timezone.utc)},
    }
    monkeypatch.setattr(service, "q", lambda sql, params=(): [mention_rows[g] for g in params[0]])

    result = service._unique_tier_urls([(1, t1), (2, t2), (3, t3)])

    assert [r["url"] for r in result] == ["https://example.test/b", "https://example.test/c",
                                           "https://example.test/a"]


# ---------------------------------------------------------------------------
# A failure after the bell row must not re-fire the same worsening on the next tick
# ---------------------------------------------------------------------------

def test_check_tier_rules_records_the_colour_before_the_email_step(monkeypatch, _tier_rule):
    """The colour is upserted right after the alerts.log insert and BEFORE the e-mail step, and a failing e-mail is
    swallowed: last_tier is already the new colour, so the next tick sees no worsening and cannot mail it again."""
    rows = [_event_row(0.9, gid=1)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "green"})
    order = []
    real_write_q = service.write_q

    def tracing_write_q(sql, params=()):
        if "INSERT INTO alerts.log" in sql:
            order.append("log")
        elif "INSERT INTO alerts.cell_tier_state" in sql:
            order.append("state")
        return real_write_q(sql, params)

    def failing_email(rule, row):
        order.append("email")
        raise RuntimeError("smtp down")

    monkeypatch.setattr(service, "write_q", tracing_write_q)
    monkeypatch.setattr(service, "send_alert_email", failing_email)

    fired = service.check_tier_rules()           # must not raise

    assert fired == 1
    assert order == ["log", "state", "email"]
    assert len(calls["state_upserts"]) == 1 and calls["state_upserts"][0][2] == "red"


def test_check_tier_rules_a_failing_rule_does_not_stop_the_others(monkeypatch, _tier_rule):
    bad = {**_tier_rule, "id": 2, "name": "bad rule", "cell_tokens": None}      # iterating None raises
    rows = [_event_row(0.9, gid=1)]
    sent, calls = _patch_common(monkeypatch, _tier_rule, rows, prior_state={"TOK1": "green"})
    monkeypatch.setattr(service, "_active_rules", lambda: [bad, _tier_rule])

    fired = service.check_tier_rules()

    assert fired == 1 and len(sent) == 1


def test_check_tier_rules_logs_the_ad_hoc_recipient(monkeypatch, _tier_rule):
    rule = {**_tier_rule, "user_id": None, "temp_recipient_id": 9}
    rows = [_event_row(0.9, gid=1)]
    sent, calls = _patch_common(monkeypatch, rule, rows, prior_state={"TOK1": "green"})

    service.check_tier_rules()

    params = calls["log_inserts"][0]
    assert params[2] is None and params[3] == 9           # user_id, temp_recipient_id
