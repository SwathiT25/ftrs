"""India exclusion uses the official outline, not the old 8-35.5N/68.5-97.5E rectangle."""
from datetime import datetime, timedelta, timezone

import pytest

from adsb_backend import rules
from adsb_backend.india_geo import is_inside_india
from adsb_backend.nationality import is_india_entry

INSIDE = {"New Delhi": (28.61, 77.21), "Leh": (34.16, 77.58), "Aksai Chin": (35.2, 79.3),
          "Gilgit": (35.92, 74.31), "Itanagar": (27.08, 93.6), "Port Blair": (11.62, 92.73)}
# All of these were inside the old rectangle (except Karachi/Colombo) and are not India.
OUTSIDE = {"Lahore": (31.55, 74.34), "Islamabad": (33.68, 73.05), "Kathmandu": (27.72, 85.32),
           "Dhaka": (23.81, 90.41), "Mandalay": (21.96, 96.08), "Lhasa": (29.65, 91.1),
           "Thimphu": (27.47, 89.64), "Bay of Bengal": (15.0, 88.0), "Karachi": (24.86, 67.0)}


@pytest.mark.parametrize("name", INSIDE)
def test_inside_official_outline(name):
    assert is_inside_india(*INSIDE[name])


@pytest.mark.parametrize("name", OUTSIDE)
def test_outside_official_outline(name):
    assert not is_inside_india(*OUTSIDE[name])


def test_invalid_input_is_not_inside():
    assert not is_inside_india(None, 77.0)
    assert not is_inside_india("x", 77.0)


def _foreign(lat, lon, **kw):
    r = {"hex": "760abc", "callsign": "PAF123", "reg_country": "Pakistan", "aircraft_category": "Military",
         "lat": lat, "lon": lon}
    r.update(kw)
    return r


def test_foreign_aircraft_over_pakistan_is_evaluated():
    assert rules.should_exclude_flight_from_rules(_foreign(*OUTSIDE["Lahore"])) is False


def test_foreign_aircraft_over_india_is_excluded():
    assert rules.should_exclude_flight_from_rules(_foreign(*INSIDE["New Delhi"])) is True


def test_near_border_flag_does_not_override_known_position():
    # The ingestor sets in_inner_zone for foreign military merely near the border.
    assert rules.should_exclude_flight_from_rules(_foreign(*OUTSIDE["Lahore"], in_inner_zone=True)) is False


def test_flag_still_used_without_position():
    r = _foreign(None, None, in_inner_zone=True)
    r.pop("lat"); r.pop("lon")
    assert rules.should_exclude_flight_from_rules(r) is True


def _pt(lat, lon, t):
    return {"hex": "760abc", "lat": lat, "lon": lon, "timestamp": t}


def test_india_entry_from_geometry_when_no_flags():
    t0 = datetime(2026, 10, 10, 6, 0, tzinfo=timezone.utc)
    assert is_india_entry(_pt(*OUTSIDE["Lahore"], t0), _pt(*INSIDE["New Delhi"], t0 + timedelta(minutes=1)))
    assert not is_india_entry(_pt(*INSIDE["New Delhi"], t0), _pt(*OUTSIDE["Lahore"], t0 + timedelta(minutes=1)))
    assert not is_india_entry(_pt(*OUTSIDE["Lahore"], t0), _pt(*OUTSIDE["Islamabad"], t0 + timedelta(minutes=1)))


def test_explicit_flags_still_fail_closed():
    t0 = datetime(2026, 10, 10, 6, 0, tzinfo=timezone.utc)
    prev = {**_pt(*OUTSIDE["Lahore"], t0), "india_geometry_verified": True, "india_geometry_status": "unknown"}
    cur = {**_pt(*INSIDE["New Delhi"], t0 + timedelta(minutes=1)), "india_geometry_verified": True, "india_geometry_status": "inside"}
    assert not is_india_entry(prev, cur)
