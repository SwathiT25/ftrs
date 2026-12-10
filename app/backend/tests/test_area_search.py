from datetime import datetime, timedelta, timezone

import pytest

from adsb_backend import area_search as A

T0 = datetime(2026, 10, 16, 6, 0, tzinfo=timezone.utc)


def row(minutes, lat, lon, alt=30000, gs=450, ground=False):
    return {"timestamp": T0 + timedelta(minutes=minutes), "lat": lat, "lon": lon, "alt_baro": "ground" if ground else alt, "alt_geom": None if ground else alt,
            "ground_speed": 0 if ground else gs}


@pytest.fixture(scope="module")
def pk():
    return A.resolve_area(["Pakistan"])


def roles_of(sightings, area, before=False, after=False, near_km=0):
    visits = A.classify(sightings, area, near_km)
    assert visits, "expected a visit"
    return A.finish_roles(visits[0], before, after)


def test_catalog_has_countries_regions_and_zone_flags():
    c = A.catalog()
    names = {x["name"]: x for x in c["countries"]}
    assert {"Pakistan", "Iran", "India", "Turkey"} <= set(names)
    assert names["Pakistan"]["eez"] and names["Pakistan"]["adiz"] and names["Iran"]["adiz"]
    assert any(r["name"] == "Middle East" and "Iran" in r["countries"] for r in c["regions"])
    assert all(len(r["countries"]) >= 3 for r in c["regions"])           # every region name resolves to real countries


def test_region_and_unknown_area():
    a = A.resolve_area(["region:South Asia"])
    assert {"India", "Pakistan", "Bangladesh"} <= a["countries"]
    with pytest.raises(ValueError):
        A.resolve_area(["Atlantis"])
    with pytest.raises(ValueError):
        A.resolve_area([])


def test_takeoff_from_a_pakistani_airport(pk):
    s = [row(0, 31.52, 74.40, ground=True), row(1, 31.52, 74.40, ground=True), row(5, 31.7, 74.2, alt=4000), row(12, 32.5, 73.0, alt=20000)]
    r = roles_of(s, pk, before=False, after=True)
    assert {"inside", "took_off", "departed_from"} <= r and "arrived_at" not in r and "passed_through" not in r


def test_landing_in_pakistan(pk):
    s = [row(0, 25.5, 66.5, alt=25000), row(8, 25.1, 67.0, alt=3000), row(12, 24.9, 67.16, ground=True)]
    r = roles_of(s, pk, before=True, after=False)
    assert {"inside", "landed", "arrived_at"} <= r and "departed_from" not in r


def test_overflight_is_passing_through(pk):
    s = [row(0, 35.0, 62.0 + 0.0, alt=36000), row(30, 30.0, 68.0, alt=36000)]
    s = [row(0, 29.0, 64.0), row(40, 28.0, 66.0)]
    r = roles_of(s, pk, before=True, after=True)
    assert r == {"inside", "passed_through"}


def test_seen_only_far_away_is_not_a_visit(pk):
    assert A.classify([row(0, 48.8, 2.3), row(5, 49.0, 2.5)], pk) == []        # Paris


def test_eez_counts_as_the_country(pk):
    assert A.inside_area(pk, 24.0, 66.0)                                         # Arabian Sea off Karachi: Pakistan's EEZ
    assert not A.inside_area(pk, 28.6, 77.2)                                     # Delhi


def test_near_is_outside_but_within_the_margin(pk):
    s = [row(0, 31.6, 75.0)]                                                     # India, about 40 km from the border
    assert A.classify(s, pk, near_km=0) == []
    v = A.classify(s, pk, near_km=100)
    assert v and v[0]["roles"] == {"near"}


def test_visits_split_after_a_long_gap(pk):
    s = [row(0, 29.0, 64.0), row(10, 28.5, 65.0), row(200, 29.0, 64.0)]
    assert len(A.classify(s, pk)) == 2


def test_window_rules():
    now = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)
    ws, we = A.parse_window(hours=48, now=now)
    assert we - ws == timedelta(hours=48)
    with pytest.raises(ValueError):
        A.parse_window(hours=24 * 8, now=now)
    with pytest.raises(ValueError):
        A.parse_window(start="2026-10-17T00:00:00Z", end="2026-10-16T00:00:00Z", now=now)
    ws, we = A.parse_window(start="2026-10-10T00:00:00Z", end="2026-10-12T00:00:00Z", now=now)
    assert (we - ws).days == 2
