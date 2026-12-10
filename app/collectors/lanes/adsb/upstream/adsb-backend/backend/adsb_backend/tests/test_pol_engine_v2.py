"""Offline tests for Pattern of Life v2 (docs/ADSB_POL_DEFINITION.md)."""
from datetime import datetime, timedelta, timezone

from adsb_backend import pol_engine as pe


def agg(**kw):
    base = dict(days=10, points=500, weekday_days={}, hour_days={}, level_n=0,
                level_p05=None, level_p95=None, cells=[])
    base.update(kw)
    return base


FOREIGN = {"hex": "A12345", "reg_country": "United States", "callsign": "UAL1",
           "lat": 51.0, "lon": 0.0, "origin": "", "destination": ""}


def fresh(**kw):
    p = {"standard_weekdays": [0, 1], "typical_departure_hours": [10, 11],
         "min_cruise_altitude": 30000, "max_cruise_altitude": 36000,
         "spatial_corridors": [[51.0, 0.0]] * 5,
         "last_profiled_at": datetime.now(timezone.utc) - timedelta(days=1)}
    p.update(kw)
    return p


def rec(**kw):
    r = dict(FOREIGN, timestamp="2026-10-05T10:30:00+00:00",  # Monday
             alt_geom=33000, ground_speed=450, vertical_rate=0)
    r.update(kw)
    return r


# ---- eligibility ----
def test_eligibility_thresholds():
    assert pe.build_profile(agg(days=2, points=500)) is None
    assert pe.build_profile(agg(days=3, points=49)) is None
    assert pe.build_profile(agg(days=3, points=50)) is not None


def test_weekday_rule():
    # D=10: >=2 dates, or >=1.5 dates (15%) -> 2 qualifies, 1 does not
    p = pe.build_profile(agg(days=10, weekday_days={0: 2, 1: 1, 2: 5}))
    assert p["standard_weekdays"] == [0, 2]
    # D=20: 15% = 3; n=2 qualifies via the absolute rule, 1 never does
    p = pe.build_profile(agg(days=20, weekday_days={3: 1, 4: 2}))
    assert p["standard_weekdays"] == [4]
    # D=3: one date = 33% >= 15% -> qualifies
    p = pe.build_profile(agg(days=3, weekday_days={6: 1}))
    assert p["standard_weekdays"] == [6]


def test_hour_rule():
    # D=10 -> max(2, 2.0) = 2 ; D=30 -> max(2, 6) = 6
    p = pe.build_profile(agg(days=10, hour_days={5: 2, 6: 1}))
    assert p["typical_departure_hours"] == [5]
    p = pe.build_profile(agg(days=30, hour_days={5: 5, 6: 6}))
    assert p["typical_departure_hours"] == [6]


def test_level_band_margin_and_null():
    p = pe.build_profile(agg(level_n=20, level_p05=30000.4, level_p95=35999.2))
    assert p["min_cruise_altitude"] == 30000 - 1000
    assert p["max_cruise_altitude"] == 36000 + 1000
    p = pe.build_profile(agg(level_n=19, level_p05=30000, level_p95=36000))
    assert p["min_cruise_altitude"] is None and p["max_cruise_altitude"] is None


def test_corridor_selection_and_cap():
    cells = [(1.0, 1.0, 1, 99), (2.0, 2.0, 2, 5), (3.0, 3.0, 4, 1), (4.0, 4.0, 2, 9)]
    p = pe.build_profile(agg(cells=cells))
    assert p["spatial_corridors"] == [[3.0, 3.0], [4.0, 4.0], [2.0, 2.0]]
    many = [(i / 20, 0.0, 2, 1) for i in range(700)]
    assert len(pe.build_profile(agg(cells=many))["spatial_corridors"]) == pe.MAX_CORRIDOR_CELLS


# ---- helpers ----
def test_circular_hour_distance():
    assert pe.circular_hour_distance(23, 0) == 1
    assert pe.circular_hour_distance(0, 12) == 12
    assert pe.circular_hour_distance(5, 5) == 0


def test_haversine():
    assert abs(pe.haversine_km(0, 0, 0, 1) - 111.2) < 0.5
    assert pe.haversine_km(10, 10, 10, 10) == 0


def test_hex_regex():
    assert pe.is_icao_hex("A1B2C3") and pe.is_icao_hex("a1b2c3")
    assert not pe.is_icao_hex("420AE555") and not pe.is_icao_hex("ZZZZZZ")
    assert not pe.is_icao_hex(None) and not pe.is_icao_hex("A1B2C")


# ---- exclusion ----
def test_exclusion_policy():
    assert pe._should_exclude(FOREIGN) is False
    assert pe._should_exclude(dict(FOREIGN, lat=20.0, lon=78.0)) is True
    assert pe._should_exclude(dict(FOREIGN, origin="VIDP")) is True


# ---- detection ----
def test_freshness_gate():
    old = fresh(last_profiled_at=datetime.now(timezone.utc) - timedelta(days=15))
    assert pe.detect_pol_deviations(rec(timestamp="2026-10-08T03:00:00+00:00"), old) == []
    assert pe.detect_pol_deviations(rec(), {}) == []
    assert pe.pol_evaluation_status(old, FOREIGN)[0] is False
    assert "days old" in pe.pol_evaluation_status(old, FOREIGN)[1]
    assert pe.pol_evaluation_status(None, None)[1] == pe.NOT_ENOUGH_HISTORY
    assert pe.pol_evaluation_status(fresh(), dict(FOREIGN, lat=20.0, lon=78.0))[0] is False
    assert pe.pol_evaluation_status(fresh(), FOREIGN) == (True, "")


def test_no_deviation_when_matching():
    assert pe.detect_pol_deviations(rec(), fresh()) == []


def test_all_four_deviations_and_keys():
    r = rec(timestamp="2026-10-07T03:00:00+00:00",  # Wednesday 03h
            alt_geom=20000, lat=60.0, lon=10.0)
    devs = pe.detect_pol_deviations(r, fresh())
    assert sorted(d["type"] for d in devs) == [
        "kinematic_deviation", "spatial_deviation", "temporal_deviation", "temporal_deviation"]
    for d in devs:
        assert {"type", "desc", "value", "baseline"} <= set(d)


def test_hour_wraps_midnight_and_tolerance():
    p = fresh(typical_departure_hours=[23], standard_weekdays=[0])
    assert pe.detect_pol_deviations(rec(timestamp="2026-10-05T01:00:00+00:00"), p) == []
    assert len(pe.detect_pol_deviations(rec(timestamp="2026-10-05T02:00:00+00:00"), p)) == 1  # 3 h


def test_altitude_only_in_level_flight_with_band():
    assert pe.detect_pol_deviations(rec(alt_geom=20000, vertical_rate=2000), fresh()) == []
    assert pe.detect_pol_deviations(rec(alt_geom=20000), fresh(min_cruise_altitude=None,
                                                               max_cruise_altitude=None)) == []
    assert len(pe.detect_pol_deviations(rec(alt_geom=20000), fresh())) == 1


def test_corridor_needs_5_cells_and_15km():
    near = rec(lat=51.0, lon=0.1)  # ~7 km
    assert pe.detect_pol_deviations(near, fresh()) == []
    far = rec(lat=51.0, lon=0.3)  # ~21 km
    assert [d["type"] for d in pe.detect_pol_deviations(far, fresh())] == ["spatial_deviation"]
    assert pe.detect_pol_deviations(far, fresh(spatial_corridors=[[51.0, 0.0]] * 4)) == []


def test_naive_timestamp_treated_as_utc():
    assert pe.detect_pol_deviations(rec(timestamp=datetime(2026, 10, 5, 10, 30)), fresh()) == []
