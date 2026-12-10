"""Zone alert engine + zone index (offline)."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adsb_backend"))
import zone_alerts as za  # noqa: E402
import zones_data  # noqa: E402

T0 = datetime(2026, 10, 13, 6, 0, tzinfo=timezone.utc)
ZONE = "ADIZ:PK:a-d-i-z-east-2-2-1-2"


def rec(**kw):
    d = dict(hex="ae144b", callsign="RCH415", registration="05-5141", lat=31.5, lon=74.3, alt_geom=30000, ground_speed=400, aircraft_category="Military",
             category_source="feed", country_source="feed", reg_country="United States", aircraft_subcategory="Transport", icao_type_code="C17")
    d.update(kw)
    return d


def rule(**kw):
    d = dict(id=1, name="Test", events=["enter", "exit", "dwell", "landing", "takeoff"], categories=["military"], country_mode="any",
             countries=[], dwell_minutes=10, cooldown_minutes=60, zone_ids=[ZONE])
    d.update(kw)
    return d


def run(seq, r=None, rec_kw=None):
    """seq: [(minutes, inside, grounded)] -> list of (minute, event)"""
    r, state, out = r or rule(), None, []
    for minute, inside, grounded in seq:
        rc = rec(**(rec_kw or {}), **({"alt_geom": 0, "ground_speed": 2} if grounded else {}))
        ev, state = za.step(r, rc, state, [ZONE] if inside else [], T0 + timedelta(minutes=minute))
        out += [(minute, e["event"]) for e in ev]
    return out


# ── aircraft filters ─────────────────────────────────────────────────────────────────────────
def test_category_filters_use_trusted_identity_only():
    assert za.applies(rule(categories=["military"]), rec())
    assert not za.applies(rule(categories=["military"]), rec(category_source="inferred"))                 # a guess is not military
    assert za.applies(rule(categories=["helicopter"]), rec(aircraft_category="Other", category_source="inferred", aircraft_subcategory="Helicopter"))
    assert za.applies(rule(categories=["uav"]), rec(aircraft_category="UAV", category_source="feed"))
    assert not za.applies(rule(categories=["uav"]), rec())
    assert za.applies(rule(categories=["any"]), rec(category_source="inferred", country_source="predicted"))


def test_country_filters_never_pass_on_an_unknown_or_predicted_country():
    assert za.applies(rule(country_mode="foreign"), rec(), zone_country_iso="Pakistan")
    assert not za.applies(rule(country_mode="foreign"), rec(reg_country="Pakistan"), zone_country_iso="Pakistan")       # the owner's own aircraft
    assert not za.applies(rule(country_mode="foreign"), rec(country_source="predicted"), zone_country_iso="Pakistan")
    assert za.applies(rule(country_mode="list", countries=["united states", "Russia"]), rec())
    assert not za.applies(rule(country_mode="list", countries=["Russia"]), rec())


def test_altitude_and_speed_limits():
    assert za.applies(rule(min_alt_ft=20000, max_alt_ft=40000, min_speed_kts=300), rec())
    assert not za.applies(rule(max_alt_ft=10000), rec())
    assert not za.applies(rule(min_speed_kts=500), rec())
    assert not za.applies(rule(min_alt_ft=1000), rec(alt_geom=None, alt_baro=None))


# ── events ───────────────────────────────────────────────────────────────────────────────────
def test_first_sighting_inside_enters_and_exit_needs_two_polls():
    assert run([(0, True, False)]) == [(0, "enter")]
    assert run([(0, True, False), (1, False, False)]) == [(0, "enter")]                        # one poll outside: not yet
    assert run([(0, True, False), (1, False, False), (2, False, False)]) == [(0, "enter"), (2, "exit")]


def test_border_flutter_does_not_alert():
    seq = [(0, False, False), (1, True, False), (2, False, False), (3, True, False), (4, False, False)]
    assert run(seq) == []


def test_dwell_fires_once_after_the_set_time():
    seq = [(m, True, False) for m in range(0, 25)]
    ev = run(seq)
    assert ev == [(0, "enter"), (10, "dwell")]


def test_landing_and_takeoff_inside_a_zone():
    seq = [(0, True, False), (1, True, False), (2, True, True), (3, True, True), (80, True, False)]
    ev = run(seq, rule(events=["landing", "takeoff"], cooldown_minutes=5))
    assert ev == [(2, "landing"), (80, "takeoff")]
    assert run([(0, False, False), (1, False, True)], rule(events=["landing"])) == []                 # on the ground outside: nothing


def test_only_selected_events_fire_and_cooldown_suppresses_repeats():
    assert run([(0, True, False)], rule(events=["exit"])) == []
    seq = [(0, True, False), (1, False, False), (2, False, False), (3, True, False), (4, True, False), (5, False, False), (6, False, False)]
    ev = run(seq, rule(events=["enter", "exit"], cooldown_minutes=60))
    assert ev == [(0, "enter"), (2, "exit")]                          # re-entry and second exit are inside the 60 min cooldown


def test_state_survives_a_restart():
    r = rule(events=["enter"])
    ev1, st = za.step(r, rec(), None, [ZONE], T0)
    import json
    st2 = json.loads(json.dumps(st))                                  # as stored in the database
    ev2, _ = za.step(r, rec(), st2, [ZONE], T0 + timedelta(minutes=1))
    assert [e["event"] for e in ev1] == ["enter"] and ev2 == []


def test_hourly_cap():
    cap = za.HourlyCap()
    assert all(cap.allow(1, 3, T0) for _ in range(3)) and not cap.allow(1, 3, T0) and cap.allow(2, 3, T0)
    assert cap.allow(1, 3, T0 + timedelta(hours=1))


# ── zone index ───────────────────────────────────────────────────────────────────────────────
def test_adiz_membership_on_known_points():
    idx = zones_data.ZoneIndex()
    allz = list(idx.features)
    assert idx.containing(31.5, 74.35, allz) == ["ADIZ:PK:a-d-i-z-east-2-2-1-2"]                  # Lahore
    assert idx.containing(37.5, 127.0, allz) == ["ADIZ:KR:korea-adiz-kadiz"]                      # Seoul
    assert idx.containing(25.2, 55.3, allz) == []                                                 # Dubai
    meta = {m["layer"]: m for m in idx.layers_meta()}
    assert meta["ADIZ"]["available"] and meta["ADIZ"]["zone_count"] == 28 and meta["ASR"]["available"]
    assert {c["iso"] for c in meta["ADIZ"]["countries"]} >= {"IND", "PAK", "CHN", "BGD", "MMR", "LKA", "IRN"}
    assert len(idx.geojson("ADIZ", ["PAK"])["features"]) == 4


def test_eez_layer_membership():
    from adsb_backend import zones_data
    ix = zones_data.ZoneIndex()
    eez = [z for z, f in ix.features.items() if f["properties"]["layer"] == "EEZ"]
    assert len(eez) > 250
    off_chennai = [ix.features[z]["properties"]["name"] for z in ix.containing(13.0, 81.5, eez)]
    assert "Indian Exclusive Economic Zone" in off_chennai
    assert ix.containing(28.6, 77.2, eez) == []                     # Delhi is on land
    meta = {m["layer"]: m for m in ix.layers_meta()}
    assert meta["EEZ"]["available"] and meta["ADIZ"]["available"] and meta["ASR"]["available"]
    assert {c["iso"] for c in meta["ASR"]["countries"]} >= {"IND", "USA", "TUR", "THA"}


# ── effective dates / times of a geofence (user area) ────────────────────────────────────────────────────────────────
from datetime import datetime, timezone  # noqa: E402

from adsb_backend import zone_alerts as _za  # noqa: E402

_IST_WINDOW = {"dates": ["2026-10-20", "2026-10-21"], "start": "10:00", "end": "13:00", "tz": "IST"}


def _t(d, h, m):
    return datetime(2026, 10, d, h, m, tzinfo=timezone.utc)


def test_rules_without_a_schedule_are_always_evaluated():
    rules = [{"id": 1}, {"id": 2, "schedule": None}]
    assert _za.split_by_schedule(rules, _t(5, 0, 0)) == (rules, [])


def test_scheduled_rules_are_split_into_on_and_off_ids():
    rules = [{"id": 1}, {"id": 2, "schedule": _IST_WINDOW}, {"id": 3, "schedule": {**_IST_WINDOW, "dates": ["2026-11-01"]}}]
    on, off = _za.split_by_schedule(rules, _t(20, 5, 0))                 # 10:30 IST on the 20th
    assert [r["id"] for r in on] == [1, 2] and off == [3]
    on, off = _za.split_by_schedule(rules, _t(20, 8, 0))                 # 13:30 IST: window over
    assert [r["id"] for r in on] == [1] and off == [2, 3]
    assert _za.rule_active(rules[1], _t(21, 4, 30)) and not _za.rule_active(rules[1], _t(21, 7, 30))


def test_alert_text_names_the_effective_window_only_for_scheduled_rules():
    rec = {"callsign": "PLA1", "reg_country": "China"}
    plain = _za.describe({"name": "R"}, "enter", "Z", rec)
    assert plain == "[ZONE ALERT] R: PLA1 (China) entered Z." and "Effective" not in plain
    timed = _za.describe({"name": "R", "schedule": _IST_WINDOW}, "enter", "Z", rec)
    assert timed.endswith("Effective: 20/10/2026 – 21/10/2026, 10:00–13:00 IST.")


def test_aircraft_inside_when_the_window_opens_is_reported_as_entered():
    """The ingestor wipes the state of an off rule; the first sighting inside after that is an 'enter' (not 'was already in')."""
    rule = {"id": 1, "events": list(_za.EVENTS), "categories": ["any"], "cooldown_minutes": 1, "schedule": _IST_WINDOW}
    rec = {"hex": "abc", "aircraft_category": "Military"}
    ev, state = _za.step(rule, rec, None, ["area:1"], _t(20, 4, 31))     # first poll after 10:00 IST, aircraft already inside
    assert [e["event"] for e in ev] == ["enter"]
    ev, state = _za.step(rule, rec, state, ["area:1"], _t(20, 4, 32))    # still inside: nothing more
    assert ev == []
