"""Tuned live RULE-010/011/012/021: they alert on real anomalies and stay silent on ordinary flying (offline)."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adsb_backend"))
import live_path_rules as L  # noqa: E402

T0 = datetime(2026, 10, 12, 3, 0, tzinfo=timezone.utc)      # a Monday


def row(i, lat=31.0, lon=72.0, alt=30000, gs=400, vr=0, sub="Transport", step=60):
    return dict(timestamp=T0 + timedelta(seconds=i * step), lat=lat, lon=lon, alt_geom=alt, alt_baro=str(alt),
                ground_speed=gs, vertical_rate=vr, aircraft_subcategory=sub)


CORRIDOR = [[31.0 + 0.05 * i, 72.0 + 0.05 * j] for i in range(15) for j in range(15)]        # 225 cells
PROFILE = {"spatial_corridors": CORRIDOR, "typical_departure_hours": [3, 4, 5, 6, 7, 8], "standard_weekdays": [1, 2, 3, 4],
           "min_cruise_altitude": 28000, "max_cruise_altitude": 36000}


# RULE-010
def test_rule010_sustained_far_departure_alerts_but_brief_or_moderate_or_thin_baseline_does_not():
    far = [row(i, lon=74.5) for i in range(40)]                                   # ~240 km off, 40 min
    assert [f["rule_code"] for f in L.spatial_deviation(far, PROFILE)] == ["RULE-010"]
    assert L.spatial_deviation([row(i, lon=74.5) for i in range(12)], PROFILE) == []          # 12 min only
    assert L.spatial_deviation([row(i, lon=73.0) for i in range(40)], PROFILE) == []          # ~100 km: under 150
    assert L.spatial_deviation(far, {**PROFILE, "spatial_corridors": CORRIDOR[:30]}) == []    # thin baseline
    assert L.spatial_deviation([row(i, lon=74.5, alt=500, gs=40) for i in range(40)], PROFILE) == []   # on the ground


# RULE-011
def test_rule011_needs_unusual_day_and_hour_and_a_regular_schedule():
    unusual = [row(i) for i in range(10)]                                           # Monday 03:xx UTC
    prof = {**PROFILE, "typical_departure_hours": [12, 13, 14, 15, 16, 17], "standard_weekdays": [1, 2, 3]}
    assert [f["rule_code"] for f in L.temporal_deviation(unusual, prof)] == ["RULE-011"]
    assert L.temporal_deviation(unusual, {**prof, "standard_weekdays": [0, 1, 2]}) == []        # Monday is a usual day
    assert L.temporal_deviation(unusual, {**prof, "typical_departure_hours": [2, 3, 4, 5, 6, 7]}) == []   # usual hour
    assert L.temporal_deviation(unusual, {**prof, "typical_departure_hours": [12, 13]}) == []   # no regular schedule


# RULE-012
def test_rule012_needs_sustained_level_flight_well_outside_the_band():
    off = [row(i, alt=45000) for i in range(20)]
    assert [f["rule_code"] for f in L.kinematic_deviation(off, PROFILE)] == ["RULE-012"]
    assert L.kinematic_deviation([row(i, alt=38000) for i in range(20)], PROFILE) == []        # only 2,000 ft outside
    assert L.kinematic_deviation([row(i, alt=45000, vr=2500) for i in range(20)], PROFILE) == []   # climbing, not level
    assert L.kinematic_deviation([row(i, alt=45000) for i in range(5)], PROFILE) == []          # too short


# RULE-021
def test_rule021_flags_impossible_jumps_not_normal_climbs():
    jump = [row(i, alt=30000) for i in range(3)] + [row(i, alt=42000) for i in range(3, 7)]          # +12,000 ft in 60 s, holds
    assert [f["rule_code"] for f in L.altitude_jump(jump)] == ["RULE-021"]
    climb = [row(i, alt=10000 + i * 1500) for i in range(10)]                                        # 1,500 ft/min: ordinary
    assert L.altitude_jump(climb) == []
    spike = [row(0, alt=30000), row(1, alt=45000), row(2, alt=30000), row(3, alt=30000)]            # one glitchy report
    assert L.altitude_jump(spike) == []
    fighter = [row(i, alt=10000, sub="Fighter") for i in range(3)] + [row(i, alt=26000, sub="Fighter") for i in range(3, 7)]
    assert L.altitude_jump(fighter) == []                                                           # 16,000 ft/min is fighter-normal
