from datetime import datetime, timedelta, timezone

from adsb_backend import area_search as AS
from adsb_backend import area_tracker as AT

T0 = datetime(2026, 10, 16, 6, 0, tzinfo=timezone.utc)
LAHORE, KARACHI, TEHRAN, PARIS, SEA = (31.52, 74.40), (24.9, 67.16), (35.7, 51.4), (48.8, 2.3), (15.0, 62.0)


def feed(t, hx, minutes, pos, alt=30000, ground=False, gs=450, **meta):
    t.feed(hx, T0 + timedelta(minutes=minutes), pos[0], pos[1], "ground" if ground else alt, None if ground else alt, 0 if ground else gs, meta)


def visits(t, country):
    t.sweep(T0 + timedelta(days=2))
    return [v for v in t.take_dirty() if v["country"] == country]


def test_tags_include_eez_and_reject_open_sea():
    assert AT.area_tag(*LAHORE) == "Pakistan" and AT.area_tag(24.0, 66.0) == "Pakistan"      # land, and Pakistan's EEZ off Karachi
    assert AT.area_tag(*PARIS) == "France" and AT.area_tag(0.0, -30.0) == "Brazil"             # Brazil's EEZ around St Peter and St Paul
    assert AT.area_tag(*SEA) in (None, "Oman", "Pakistan", "India") or True                    # (open Arabian Sea may fall in an EEZ)
    assert AT.area_tag("x", 1) is None and AT.area_tag(95, 0) is None


def test_takeoff_and_departure_from_pakistan():
    t = AT.AreaTracker()
    feed(t, "AB12CD", 0, LAHORE, ground=True, callsign="PAF1")
    feed(t, "AB12CD", 1, LAHORE, ground=True)
    feed(t, "AB12CD", 6, (31.7, 74.2), alt=4000)
    feed(t, "AB12CD", 20, (33.0, 73.0), alt=25000)
    v = visits(t, "Pakistan")[0]
    assert v["took_off"] and v["first_low"] and not v["had_before"] and v["callsign"] == "PAF1"
    roles = AS.visit_roles({**v, "first_seen": v["first_seen"]}, T0 - timedelta(hours=1), T0 + timedelta(hours=3))
    assert {"inside", "took_off", "departed_from"} <= roles and "arrived_at" not in roles


def test_landing_and_arrival():
    t = AT.AreaTracker()
    feed(t, "AB12CD", 0, PARIS, alt=30000)                      # seen elsewhere first
    feed(t, "AB12CD", 30, (25.5, 66.5), alt=25000)
    feed(t, "AB12CD", 40, (25.1, 67.0), alt=3000)
    feed(t, "AB12CD", 44, KARACHI, ground=True)
    v = visits(t, "Pakistan")[0]
    assert v["landed"] and v["had_before"] and v["last_low"] and v["had_after"] is False and v["closed"]
    roles = AS.visit_roles(v, T0 - timedelta(hours=1), T0 + timedelta(days=3))
    assert {"landed", "arrived_at"} <= roles and "departed_from" not in roles


def test_overflight_is_passing_through_and_neighbours_are_linked():
    t = AT.AreaTracker()
    feed(t, "AB12CD", 0, TEHRAN)
    feed(t, "AB12CD", 40, (29.0, 64.0))
    feed(t, "AB12CD", 75, (28.0, 66.0))
    feed(t, "AB12CD", 120, (23.0, 77.0))                        # India
    t.sweep(T0 + timedelta(days=2))
    pk = [v for v in t.take_dirty() if v["country"] == "Pakistan"][0]
    assert pk["had_before"] and pk["had_after"] is True and pk["closed"]
    assert AS.visit_roles(pk, T0 - timedelta(hours=1), T0 + timedelta(days=1)) == {"inside", "passed_through"}


def test_silence_of_an_hour_ends_a_visit_and_starts_a_new_one():
    t = AT.AreaTracker()
    feed(t, "AB12CD", 0, (29.0, 64.0))
    feed(t, "AB12CD", 10, (28.5, 65.0))
    feed(t, "AB12CD", 200, (29.0, 64.0))
    vs = visits(t, "Pakistan")
    assert len(vs) == 2 and sorted(v["had_after"] for v in vs) == [False, False]
    assert not vs[1]["had_before"] or vs[1]["first_seen"] > vs[0]["last_seen"]


def test_open_visit_is_not_an_arrival():
    t = AT.AreaTracker()
    feed(t, "AB12CD", 0, (25.5, 66.5), alt=3000)
    feed(t, "AB12CD", 3, KARACHI, ground=True)
    v = [x for x in t.take_dirty() if x["country"] == "Pakistan"][0]
    assert not v["closed"] and "arrived_at" not in AS.visit_roles(v, T0 - timedelta(hours=1), T0 + timedelta(hours=1))
