"""Controlled-aircraft proof for AIR-001, GEO-001, RULE-009 and RULE-010 (offline: no DB, no network)."""
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend"))
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend", "ingestor"))
import rules  # noqa: E402

T0 = datetime(2026, 10, 11, 6, 0, tzinfo=timezone.utc)
MINHAS = {"ident": "OPMS", "name": "Minhas AB", "lat": 33.868, "lon": 72.401, "country": "PK", "is_priority": True}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(rules, "notifications", None)
    monkeypatch.setattr(rules, "_AIRBASE_COORDS_CACHE", {"OPMS": MINHAS})
    cfg = {
        "AIR-001": {"rule_code": "AIR-001", "enabled": True, "severity_level": "critical", "send_email": False,
                    "send_notification": False, "thresholds": {"max_proximity_km": 50.0},
                    "monitored_airports": ["OPMS"], "anomaly_type": "priority_airbase_alert"},
        "GEO-001": {"rule_code": "GEO-001", "enabled": True, "severity_level": "critical", "send_email": False,
                    "send_notification": False, "thresholds": {}, "anomaly_type": "geofence_incursion_alert",
                    "monitored_geofences": [{"id": "g1", "name": "Test fence", "lat": 22.25, "lon": 91.81, "radius_km": 5.0}]},
        "RULE-009": {"rule_code": "RULE-009", "enabled": True, "severity_level": "critical", "send_email": False,
                     "send_notification": False, "thresholds": {}, "anomaly_type": "circling_pattern"},
    }
    monkeypatch.setattr(rules, "get_rule_by_code", lambda code: cfg.get(code))
    monkeypatch.setattr(rules, "_RULES_CACHE", cfg)


def ac(lat, lon, alt=800, gs=90, hdg=0, **kw):
    d = dict(hex="760abc", callsign="TST1", registration=None, lat=lat, lon=lon, alt_baro=str(alt), alt_geom=alt,
             ground_speed=gs, heading=hdg, vertical_rate=0, aircraft_category="Military", aircraft_type="military",
             reg_country="Pakistan", timestamp=T0, in_inner_zone=False)
    d.update(kw)
    return d


# ── AIR-001 ──────────────────────────────────────────────────────────────────────────────────
def test_air001_low_slow_aircraft_at_a_priority_airbase_alerts():
    a = rules.eval_priority_airbase_rule(ac(33.87, 72.41))
    assert len(a) == 1 and a[0]["rule_code"] == "AIR-001" and "Landing/Takeoff" in a[0]["description"]


def test_air001_aircraft_far_from_every_airbase_does_not_alert_even_if_pointing_at_one():
    # 1,000 km west of Minhas, heading straight at it: "heading towards" must not mean "anywhere in the world"
    far = ac(33.9, 63.0, alt=35000, gs=450, hdg=90)
    assert rules.eval_priority_airbase_rule(far) == []


def test_air001_indian_aircraft_never_alert():
    assert rules.eval_priority_airbase_rule(ac(33.87, 72.41, registration="VT-ABC", reg_country="India")) == []


def test_ingestor_process_loads_the_airbase_list_from_the_database():
    """The ingestor is a separate process; the airbase cache used to be filled only by the API's async loader."""
    assert hasattr(rules, "update_airbase_cache_sync")

    class Cur:
        description = [("ident",), ("name",), ("latitude_deg",), ("longitude_deg",), ("iso_country",), ("is_priority",)]

        def execute(self, *a, **k): pass
        def fetchall(self): return [("OPMS", "Minhas AB", 33.868, 72.401, "PK", True), ("XX", "no coords", None, None, "", False)]
    rules._AIRBASE_COORDS_CACHE.clear()
    assert rules.update_airbase_cache_sync(Cur()) is True
    assert set(rules._AIRBASE_COORDS_CACHE) == {"OPMS"} and rules._AIRBASE_COORDS_CACHE["OPMS"]["is_priority"] is True


# ── GEO-001 ──────────────────────────────────────────────────────────────────────────────────
def test_geo001_inside_the_fence_alerts_outside_does_not():
    assert len(rules.eval_geofence_rule(ac(22.251, 91.812))) == 1
    assert rules.eval_geofence_rule(ac(24.0, 91.812)) == []


# ── RULE-009 circling (path rule) ────────────────────────────────────────────────────────────
def circle(minutes, radius_km=3.0, alt=3000, gs=120, step_s=30):
    rows, n = [], int(minutes * 60 / step_s)
    for i in range(n + 1):
        ang = 2 * math.pi * i / 40                       # one orbit every 20 minutes
        lat = 31.0 + (radius_km / 111.0) * math.sin(ang)
        lon = 72.0 + (radius_km / 111.0) * math.cos(ang)
        hdg = (math.degrees(ang) + 90) % 360
        rows.append(ac(lat, lon, alt=alt, gs=gs, hdg=hdg, timestamp=T0 + timedelta(seconds=i * step_s)))
    return rows


def straight(minutes, step_s=30):
    return [ac(31.0 + 0.002 * i, 72.0, alt=3000, gs=120, hdg=0, timestamp=T0 + timedelta(seconds=i * step_s))
            for i in range(int(minutes * 60 / step_s) + 1)]


def types(found):
    return {a["anomaly_type"] for a in found}


def test_rule009_circling_for_over_an_hour_at_low_level_alerts():
    assert "circling_pattern" in types(rules.detect_path_anomalies(circle(70)))


def test_rule009_straight_low_flight_or_short_orbit_does_not_alert():
    assert "circling_pattern" not in types(rules.detect_path_anomalies(straight(70)))
    assert "circling_pattern" not in types(rules.detect_path_anomalies(circle(30)))
    assert "circling_pattern" not in types(rules.detect_path_anomalies(circle(70, alt=30000, gs=450)))   # cruising jet


# ── RULE-010 PoL spatial deviation ───────────────────────────────────────────────────────────
def profile(cells, fresh=True):
    return {"hex": "760ABC", "spatial_corridors": cells, "standard_weekdays": [], "typical_departure_hours": [],
            "last_profiled_at": datetime.now(timezone.utc) - timedelta(days=1 if fresh else 400)}


CORRIDOR = [[31.0 + 0.05 * i, 72.0] for i in range(12)]


def test_rule010_off_corridor_alerts_on_corridor_does_not_and_stale_profile_is_not_evaluated():
    off = straight(5)
    off = [{**r, "lat": 31.0 + 0.002 * i, "lon": 73.0} for i, r in enumerate(off)]        # ~95 km east of the corridor
    on = straight(5)
    assert "spatial_deviation" in types(rules.detect_path_anomalies(off, pol_profile=profile(CORRIDOR)))
    assert "spatial_deviation" not in types(rules.detect_path_anomalies(on, pol_profile=profile(CORRIDOR)))
    assert "spatial_deviation" not in types(rules.detect_path_anomalies(off, pol_profile=profile(CORRIDOR, fresh=False)))
