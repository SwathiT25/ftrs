"""MIL-001/002/003 v2 -- offline: no DB, no network."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adsb_backend"))

import mil_airspace  # noqa: E402
import mil_rules  # noqa: E402
from nationality import trusted_country, trusted_military  # noqa: E402

T0 = datetime(2026, 10, 10, tzinfo=timezone.utc)
CITIES = {
    "lahore": (31.5, 74.35), "beijing": (39.9, 116.4), "colombo": (6.93, 79.85), "delhi": (28.6, 77.2),
    "dubai": (25.2, 55.3), "kabul": (34.5, 69.2), "london": (51.5, -0.1), "mid_sea": (18.0, 64.0),
    "kathmandu": (27.7, 85.3), "thimphu": (27.47, 89.64), "tehran": (35.7, 51.4),
}


def rec(minute, place, country, *, alt=30000, gs=400, cat="Military", csrc="feed", ksrc="feed", hex_="ABC123", squawk=None):
    lat, lon = CITIES[place] if isinstance(place, str) else place
    return dict(hex=hex_, callsign="TST1", lat=lat, lon=lon, timestamp=T0 + timedelta(minutes=minute),
                reg_country=country, aircraft_category=cat, category_source=csrc, country_source=ksrc,
                alt_geom=alt, ground_speed=gs, squawk=squawk)


def run(seq, cfg=lambda code: None):
    state, out = None, []
    for i, (place, country, kw) in enumerate(seq):
        alerts, landings, state = mil_rules.evaluate(rec(i, place, country, **kw), state, cfg)
        out += [(i, a["rule_code"], a["airspace"], a["landed"]) for a in alerts]
        out += [(i, "LANDED", l["rule_code"]) for l in landings]
    return out


def codes(out):
    return [o[1] for o in out]


# ── airspace ────────────────────────────────────────────────────────────────────────────────
def test_airspace_named_countries_and_international_waters():
    assert mil_airspace.airspace_of(*CITIES["lahore"]) == "Pakistan"
    assert mil_airspace.airspace_of(*CITIES["beijing"]) == "China"
    assert mil_airspace.airspace_of(*CITIES["kathmandu"]) == "Nepal"   # inside China's old bounding box
    assert mil_airspace.airspace_of(*CITIES["thimphu"]) == "Bhutan"
    assert mil_airspace.airspace_of(*CITIES["kabul"]) == "Afghanistan"
    assert mil_airspace.airspace_of(*CITIES["delhi"]) == "India"
    assert mil_airspace.airspace_of(*CITIES["mid_sea"]) is None


def test_territorial_sea_is_part_of_the_airspace():
    # Karachi coast: just offshore counts, open sea does not
    assert mil_airspace.airspace_of(24.70, 66.85) == "Pakistan"
    assert mil_airspace.airspace_of(22.0, 66.0) is None


# ── trust gates ─────────────────────────────────────────────────────────────────────────────
def test_predicted_or_inferred_facts_never_alert():
    base = [("lahore", "United States", {})]
    assert codes(run([(p, c, {**kw, "ksrc": "predicted"}) for p, c, kw in base])) == []
    assert codes(run([(p, c, {**kw, "csrc": "inferred"}) for p, c, kw in base])) == []


def test_unknown_country_never_alerts_even_when_operator_verified():
    assert codes(run([("lahore", "Unknown", {"ksrc": "user_verified"})])) == []
    assert trusted_country({"country_source": "user_verified", "reg_country": "Unknown"}) is None
    assert trusted_country({"country_source": "registry", "reg_country": "Pakistan (predicted)"}) == "Pakistan"
    assert not trusted_military({"category_source": "inferred", "aircraft_category": "Military"})


def test_indian_aircraft_never_alert():
    assert codes(run([("lahore", "India", {})])) == []
    r = rec(0, "lahore", "United States", hex_="800123")
    assert mil_rules.evaluate(r, None)[2] is None


# ── MIL-001 ─────────────────────────────────────────────────────────────────────────────────
def test_mil001_foreign_military_enters_monitored_country():
    out = run([("london", "United States", {}), ("lahore", "United States", {}), ("lahore", "United States", {})])
    assert codes(out) == ["MIL-001"] and out[0][2] == "Pakistan"


def test_mil001_also_fires_for_one_monitored_country_in_another():
    out = run([("lahore", "Pakistan", {}), ("beijing", "Pakistan", {}), ("beijing", "Pakistan", {})])
    assert "MIL-001" in codes(out) and "MIL-002" not in codes(out)


def test_mil001_not_in_non_monitored_country_or_over_sea():
    assert codes(run([("london", "United States", {}), ("dubai", "United States", {}), ("mid_sea", "United States", {})])) == []


def test_mil001_landing_updates_the_same_alert():
    out = run([("lahore", "Russia", {}), ("lahore", "Russia", {}), ("lahore", "Russia", {"alt": 0, "gs": 3})])
    assert codes(out) == ["MIL-001", "LANDED"]


def test_mil001_first_seen_on_the_ground_alerts_as_landed():
    assert run([("colombo", "Russia", {"alt": 0, "gs": 0})]) == [(0, "MIL-001", "Sri Lanka", True)]


# ── MIL-002 ─────────────────────────────────────────────────────────────────────────────────
def test_mil002_monitored_country_military_into_non_monitored_country():
    out = run([("lahore", "Pakistan", {}), ("dubai", "Pakistan", {}), ("dubai", "Pakistan", {})])
    assert codes(out)[-1] == "MIL-002" and out[-1][2] == "United Arab Emirates"


def test_mil002_into_india_is_allowed():
    out = run([("lahore", "Pakistan", {}), ("delhi", "Pakistan", {}), ("delhi", "Pakistan", {"alt": 0, "gs": 2})])
    assert out == [(2, "MIL-002", "India", True)]   # first settled in India on the landing poll


def test_mil002_not_for_foreign_aircraft():
    assert "MIL-002" not in codes(run([("london", "United States", {}), ("dubai", "United States", {}), ("dubai", "United States", {})]))


# ── MIL-003 ─────────────────────────────────────────────────────────────────────────────────
def test_mil003_domestic_movement_after_displacement():
    out = run([((31.5, 74.3), "Pakistan", {}), ((32.0, 74.6), "Pakistan", {}), ((32.5, 73.5), "Pakistan", {})])
    assert codes(out) == ["MIL-003"]


def test_mil003_needs_real_movement_and_only_once_per_sortie():
    assert codes(run([((31.5, 74.3), "Pakistan", {}), ((31.6, 74.4), "Pakistan", {})])) == []
    moves = [((31.5 + 0.2 * i, 74.3), "Pakistan", {}) for i in range(8)]
    assert codes(run(moves)).count("MIL-003") == 1


def test_mil003_default_severity_is_high():
    alerts, _, st = mil_rules.evaluate(rec(0, (31.5, 74.3), "Pakistan"), None)
    alerts, _, st = mil_rules.evaluate(rec(1, (32.5, 74.3), "Pakistan"), st)
    assert alerts and alerts[0]["severity_level"] == "high"


def test_border_crossing_is_not_misreported_as_domestic_movement():
    out = run([("lahore", "Pakistan", {}), ("beijing", "Pakistan", {}), ("beijing", "Pakistan", {})])
    assert "MIL-003" not in codes(out)


# ── noise control ───────────────────────────────────────────────────────────────────────────
def test_single_point_border_blip_does_not_alert():
    out = run([("london", "United States", {}), ("lahore", "United States", {}), ("london", "United States", {})])
    assert codes(out) == []


def test_disabled_rule_is_silent():
    cfg = lambda code: {"enabled": False} if code == "MIL-001" else None  # noqa: E731
    assert codes(run([("london", "United States", {}), ("lahore", "United States", {}), ("lahore", "United States", {})], cfg)) == []


def test_new_sortie_after_gap_realerts():
    state = None
    for minute, place in [(0, "lahore"), (1, "lahore")]:
        _, _, state = mil_rules.evaluate(rec(minute, place, "Russia"), state)
    alerts, _, _ = mil_rules.evaluate(rec(13 * 60, "lahore", "Russia"), state)   # past the 12 h cooldown
    assert [a["rule_code"] for a in alerts] == ["MIL-001"]


def test_cooldown_stops_a_resident_aircraft_re_alerting_every_sortie():
    state, fired = None, 0
    for sortie in range(5):                       # five take-offs a day inside the same foreign airspace
        for minute in (0, 1):
            alerts, _, state = mil_rules.evaluate(rec(sortie * 100 + minute, "kathmandu", "Norway"), state)
            fired += len(alerts)
    assert fired == 1
    alerts, _, _ = mil_rules.evaluate(rec(13 * 60 + 500, "kathmandu", "Norway"), state)   # >12 h after the first alert: cooldown over
    assert len(alerts) == 1


# ── MIL-004: low-altitude IFF/squawk toggle in Pakistan ───────────────────────
def test_mil004_squawk_activated_at_low_altitude_in_pakistan():
    r1 = rec(0, "lahore", "Pakistan", alt=1500, gs=150, squawk="")
    r2 = rec(1, "lahore", "Pakistan", alt=1800, gs=160, squawk="5172")
    alerts1, _, st = mil_rules.evaluate(r1, None)
    assert not any(a["rule_code"] == "MIL-004" for a in alerts1)
    alerts2, _, _ = mil_rules.evaluate(r2, st)
    mil4 = [a for a in alerts2 if a["rule_code"] == "MIL-004"]
    assert len(mil4) == 1
    assert "ACTIVATED IFF/Squawk (5172)" in mil4[0]["description"]
    assert mil4[0]["severity_level"] == "critical"


def test_mil004_squawk_turned_off_at_low_altitude_in_pakistan():
    r1 = rec(0, "lahore", "Pakistan", alt=1800, gs=160, squawk="5172")
    r2 = rec(1, "lahore", "Pakistan", alt=1500, gs=150, squawk="")
    alerts1, _, st = mil_rules.evaluate(r1, None)
    alerts2, _, _ = mil_rules.evaluate(r2, st)
    mil4 = [a for a in alerts2 if a["rule_code"] == "MIL-004"]
    assert len(mil4) == 1
    assert "turned OFF IFF/Squawk (previously 5172)" in mil4[0]["description"]
    assert mil4[0]["severity_level"] == "critical"


def test_mil004_no_alert_above_2000_ft():
    r1 = rec(0, "lahore", "Pakistan", alt=5000, gs=300, squawk="5172")
    r2 = rec(1, "lahore", "Pakistan", alt=5000, gs=300, squawk="")
    alerts1, _, st = mil_rules.evaluate(r1, None)
    alerts2, _, _ = mil_rules.evaluate(r2, st)
    assert not any(a["rule_code"] == "MIL-004" for a in alerts2)


def test_mil004_no_alert_outside_pakistan():
    r1 = rec(0, "london", "Pakistan", alt=1500, gs=150, squawk="5172")
    r2 = rec(1, "london", "Pakistan", alt=1500, gs=150, squawk="")
    alerts1, _, st = mil_rules.evaluate(r1, None)
    alerts2, _, _ = mil_rules.evaluate(r2, st)
    assert not any(a["rule_code"] == "MIL-004" for a in alerts2)


def test_mil004_no_alert_when_grounded():
    r1 = rec(0, "lahore", "Pakistan", alt=100, gs=20, squawk="5172")
    r2 = rec(1, "lahore", "Pakistan", alt=100, gs=20, squawk="")
    alerts1, _, st = mil_rules.evaluate(r1, None)
    alerts2, _, _ = mil_rules.evaluate(r2, st)
    assert not any(a["rule_code"] == "MIL-004" for a in alerts2)

