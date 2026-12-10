"""Identity gates + state fixes for the ingestor's live rules (offline: no DB, no network)."""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend"))
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend", "ingestor"))
ing = pytest.importorskip("ingest_shakti")


def rec(**kw):
    d = dict(hex="760001", callsign="TST1", registration=None, lat=30.0, lon=78.0, alt_geom=30000, alt_baro="30000",
             ground_speed=420, heading=90, vertical_rate=0, aircraft_category="Military", aircraft_type="military",
             category_source="feed", country_source="feed", reg_country="China", in_inner_zone=True,
             border_zone="INNER", border_proximity_km=10.0, last_seen_source="FR24", icao_type_code="C17")
    d.update(kw)
    return d


def types(anoms):
    return sorted(a["anomaly_type"] for a in anoms)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    ing.aircraft_state.clear()
    monkeypatch.setattr(ing, "_rule_on", lambda *a, **k: True)
    monkeypatch.setattr(ing, "_severity_for", lambda t, c=None, default="critical": default)


OUT = dict(lat=33.0, lon=80.0, in_inner_zone=False)


def test_rule005_needs_trusted_military_and_trusted_foreign_country():
    prev = {"in_inner_zone": False}
    assert "boundary_violation" in types(ing.detect_anomalies(rec(), prev))
    assert "boundary_violation" not in types(ing.detect_anomalies(rec(country_source="predicted"), prev))
    assert "boundary_violation" not in types(ing.detect_anomalies(rec(category_source="inferred"), prev))
    assert "boundary_violation" not in types(ing.detect_anomalies(rec(country_source="user_verified", reg_country="Unknown"), prev))


def test_rule019_border_recon_is_labelled_rule_019_and_needs_trusted_country():
    r = rec(in_inner_zone=False, border_zone="INNER", border_proximity_km=20.0)
    a = [x for x in ing.detect_anomalies(r, {"in_inner_zone": False, "border_proximity_km": 999.0}) if x["anomaly_type"] == "border_recon"]
    assert a and a[0]["rule_triggered"] == "RULE-019"
    r2 = rec(in_inner_zone=False, border_zone="INNER", border_proximity_km=20.0, country_source="predicted")
    assert "border_recon" not in types(ing.detect_anomalies(r2, {"in_inner_zone": False, "border_proximity_km": 999.0}))


def test_rule015_fires_for_unregistered_real_hex_near_india_and_not_for_registered(monkeypatch):
    monkeypatch.setattr(ing, "_registry_cache", {})
    r = rec(registered_owner=None, manufacturer=None, aircraft_model=None, registration=None, hex="760099", reg_country="Unknown",
            category_source="inferred", country_source="predicted", aircraft_category="Unknown")
    assert "uncorrelated_target" in types(ing.detect_anomalies(r, None))
    monkeypatch.setattr(ing, "_registry_cache", {"760099": {"category": "Military"}})
    assert "uncorrelated_target" not in types(ing.detect_anomalies(r, None))
    # an FR24 radar id (8 chars) is not an ICAO address: never 'uncorrelated'
    monkeypatch.setattr(ing, "_registry_cache", {})
    assert "uncorrelated_target" not in types(ing.detect_anomalies({**r, "hex": "41DFB72B"}, None))


def test_rule016_iff_deactivation_fires_with_stored_state_and_is_gated():
    ing.update_aircraft_state(rec(alt_geom=34000, border_proximity_km=30.0, in_inner_zone=False, border_zone="OUTER"))
    prev = ing.aircraft_state["760001"]
    prev["last_seen"] = datetime.now(timezone.utc) - timedelta(minutes=40)
    cur = rec(in_inner_zone=False, border_zone="NONE", border_proximity_km=400.0)
    assert "iff_deactivation" in types(ing.detect_anomalies(cur, prev))
    assert "iff_deactivation" not in types(ing.detect_anomalies({**cur, "category_source": "inferred"}, prev))
    assert "iff_deactivation" not in types(ing.detect_anomalies({**cur, "country_source": "predicted"}, prev))


def test_rule017_repeat_incursion_counts_across_updates():
    out, inn = rec(**OUT), rec()
    ing.update_aircraft_state(out)
    assert "repeat_incursion" not in types(ing.detect_anomalies(inn, ing.aircraft_state["760001"]))
    ing.update_aircraft_state(inn)          # first incursion recorded
    ing.update_aircraft_state(out)
    prev = ing.aircraft_state["760001"]
    assert prev["incursion_count"] == 1
    assert "repeat_incursion" in types(ing.detect_anomalies(inn, prev))                      # second one within 24 h
    assert "repeat_incursion" not in types(ing.detect_anomalies({**inn, "country_source": "predicted"}, prev))
    prev["incursion_first_at"] = datetime.now(timezone.utc) - timedelta(hours=30)           # window expired
    assert "repeat_incursion" not in types(ing.detect_anomalies(inn, prev))


def test_rule018_uses_type_code_not_substrings():
    prev = {"in_inner_zone": False}
    assert "bomber_transit" in types(ing.detect_anomalies(rec(icao_type_code="C17"), prev))
    assert "bomber_transit" not in types(ing.detect_anomalies(rec(icao_type_code="A332", callsign="H6XYZ", aircraft_model="A330-200"), prev))
    assert "bomber_transit" not in types(ing.detect_anomalies(rec(icao_type_code="C17", category_source="inferred"), prev))


def test_rule020_needs_trusted_identity_and_authoritative_route():
    base = dict(in_inner_zone=False, border_zone="NONE", border_proximity_km=900.0, origin_airport_icao="OPKC",
                destination_airport_icao="LTFM", origin_airport_iata="KHI", destination_airport_iata="IST")
    assert "proxy_corridor" in types(ing.detect_anomalies(rec(**base), None))
    guessed = {**base, "origin_airport_iata": None, "destination_airport_iata": None}
    assert "proxy_corridor" not in types(ing.detect_anomalies(rec(**guessed), None))
    assert "proxy_corridor" not in types(ing.detect_anomalies(rec(**base, country_source="predicted"), None))


def test_central_dedupe_collapses_repeats_inside_the_window():
    class Cur:
        def __init__(self, rows): self.rows = rows
        def execute(self, *a, **k): pass
        def fetchall(self): return self.rows
    now = datetime.now(timezone.utc)
    mk = lambda t: {"hex": "E49555", "anomaly_type": t}  # noqa: E731
    kept = ing._drop_recent_duplicates(Cur([("e49555", "emergency_squawk", now - timedelta(minutes=10))]),
                                       [mk("emergency_squawk"), mk("emergency_squawk"), mk("vip_aircraft_detected"), mk("vip_aircraft_detected")])
    assert [a["anomaly_type"] for a in kept] == ["vip_aircraft_detected"]
    old = Cur([("e49555", "emergency_squawk", now - timedelta(minutes=90))])
    assert len(ing._drop_recent_duplicates(old, [mk("emergency_squawk")])) == 1     # 60 min window has passed


# ── provenance (build_record) ────────────────────────────────────────────────────────────────
def mk(hex_, **kw):
    d = {"hex": hex_, "callsign": "XYZ1", "lat": 31.5, "lon": 74.3, "alt_baro": "30000", "alt_geom": 30000,
         "ground_speed": 400, "timestamp": "2026-10-11T00:00:00+00:00"}
    d.update(kw)
    return d


def build(hex_, registry, **kw):
    ing._registry_cache.clear()
    ing._registry_cache.update(registry)
    ing._REGISTRY_CATEGORY_FIXES.clear()
    ing._REGISTRY_COUNTRY_FIXES.clear()
    ing.aircraft_enrichment_cache.clear()
    return ing.build_record(mk(hex_, **kw), kw.pop("source", "ADSB"), None)


def test_bare_legacy_registry_military_is_not_trusted():
    r = build("760001", {"760001": {"category": "Military", "country": "Pakistan", "is_user_verified": False, "category_source": None}},
              aircraft_type="unknown")
    assert r["aircraft_category"] == "Military" and r["category_source"] == "inferred"      # shown, never alerted on


def test_registry_military_confirmed_by_feed_or_type_code_is_trusted():
    base = {"category": "Military", "country": "Pakistan", "is_user_verified": False}
    assert build("760001", {"760001": {**base, "category_source": "feed"}}, aircraft_type="unknown")["category_source"] == "registry"
    assert build("760001", {"760001": {**base, "category_source": None, "typecode": "F16"}}, aircraft_type="unknown")["category_source"] == "registry"


def test_registry_country_is_trusted_only_when_the_hex_block_agrees():
    reg = {"category": "Military", "category_source": "feed", "is_user_verified": False}
    ok = build("760001", {"760001": {**reg, "country": "Pakistan"}}, aircraft_type="unknown")
    bad = build("760001", {"760001": {**reg, "country": "China"}}, aircraft_type="unknown")       # 0x76 is Pakistan's block
    assert ok["country_source"] == "registry" and bad["country_source"] == "predicted"


def test_synthetic_fr24_radar_id_never_gets_registry_trust():
    reg = {"41DFB72B": {"category": "Military", "category_source": "feed", "country": "China", "is_user_verified": False}}
    r = build("41DFB72B", reg, aircraft_type="unknown")
    assert r["category_source"] == "inferred" and r["country_source"] == "predicted"


def test_feed_country_wins_over_registry_and_corrects_it():
    reg = {"760001": {"category": "Military", "category_source": "feed", "country": "China", "is_user_verified": False}}
    r = build("760001", reg, aircraft_type="unknown", reg_country="Pakistan", is_country_predicted=False)
    assert (r["reg_country"], r["country_source"]) == ("Pakistan", "feed")
    assert ing._REGISTRY_COUNTRY_FIXES == {"760001": "Pakistan"}


def test_operator_verified_unknown_country_stays_unknown():
    reg = {"760001": {"category": "Military", "category_source": "user", "country": "Unknown", "is_user_verified": True}}
    r = build("760001", reg, aircraft_type="unknown")
    assert (r["reg_country"], r["country_source"]) == ("Unknown", "user_verified")


def test_dual_use_type_codes_are_shown_as_military_but_never_trusted():
    for t in ("AS50", "EC45", "L410", "AN26", "BAE146"):
        r = build("479694", {}, aircraft_type=t)
        assert r["category_source"] != "feed", t
    assert build("760001", {}, aircraft_type="C17")["category_source"] == "feed"
    assert build("760001", {}, aircraft_type="unknown", feed_mil_flag=True)["category_source"] == "feed"


def test_air001_persisted_alerts_only_for_trusted_military_uav_or_anonymous():
    base = dict(hex="760001", reg_country="Pakistan", aircraft_category="Military", category_source="feed", country_source="feed")
    assert ing._airbase_alert_relevant({**base, "callsign": "PAF1"})                                   # trusted military
    assert not ing._airbase_alert_relevant({**base, "category_source": "inferred", "callsign": "PAF1"})  # guessed military
    assert not ing._airbase_alert_relevant({**base, "aircraft_category": "Unknown", "category_source": "inferred", "callsign": "BHA616"})  # airliner
    assert ing._airbase_alert_relevant({**base, "aircraft_category": "Unknown", "category_source": "inferred", "callsign": "", "registration": ""})  # anonymous
    assert ing._airbase_alert_relevant({**base, "aircraft_category": "UAV", "callsign": "X1"})
    assert not ing._airbase_alert_relevant({**base, "registration": "VT-ABC", "callsign": "X1", "reg_country": "India"})


def test_landing_update_also_sends_a_follow_up_notification(monkeypatch):
    sent = []
    monkeypatch.setattr(ing.rules, "send_alert_notifications", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr(ing.rules, "get_rule_by_code", lambda code: None)
    state = {}

    class Cur:
        def __init__(self): self.n = 0
        def execute(self, sql, params=None):
            if "SELECT hex, state" in sql: self.rows = []
        def fetchall(self): return [(h, s) for h, s in state.items()]
        def fetchone(self): self.n += 1; return (500 + self.n,)

    import psycopg2.extras
    monkeypatch.setattr(psycopg2.extras, "execute_values", lambda cur, sql, vals, **k: state.update({h: s.adapted for h, s in vals}))
    cur = Cur()
    base = dict(hex="760001", callsign="TST", lat=31.5, lon=74.3, heading=90, vertical_rate=0, aircraft_category="Military",
                category_source="feed", country_source="feed", reg_country="Russia", aircraft_type="military",
                last_seen_source="ADSB", manufacturer="x", registration=None)
    t = datetime(2026, 10, 11, 6, 0, tzinfo=timezone.utc)
    ing._process_military_rules(cur, [{**base, "alt_geom": 30000, "ground_speed": 400, "timestamp": t.isoformat()}])
    ing._process_military_rules(cur, [{**base, "alt_geom": 30000, "ground_speed": 400, "timestamp": (t + timedelta(minutes=1)).isoformat()}])
    entry = len(sent)
    ing._process_military_rules(cur, [{**base, "alt_geom": 0, "ground_speed": 2, "timestamp": (t + timedelta(minutes=2)).isoformat()}])
    assert entry == 1 and len(sent) == 2 and "LANDED" in sent[1][0][1] and sent[1][1]["rule_code"] == "MIL-001"


def test_central_dedupe_works_with_a_dict_style_cursor_too():
    class Cur:
        def execute(self, *a, **k): pass
        def fetchall(self):
            return [{"lower": "e49555", "anomaly_type": "circling_pattern", "max": datetime.now(timezone.utc) - timedelta(minutes=10)}]
    out = ing._drop_recent_duplicates(Cur(), [{"hex": "E49555", "anomaly_type": "circling_pattern"}, {"hex": "E49555", "anomaly_type": "gnss_loss"}])
    assert [a["anomaly_type"] for a in out] == ["gnss_loss"]


def test_airline_callsign_beats_a_bare_feed_military_flag():
    r = build("706073", {}, aircraft_type="unknown", callsign="KAC303", feed_mil_flag=True)
    assert r["category_source"] != "feed" and r["aircraft_category"] != "Military"
    assert r["aircraft_subcategory"] == "Commercial Airliner"          # dropped from the map like other airliners
    # a genuine military callsign with the same flag is still trusted
    r2 = build("ae144b", {}, aircraft_type="C17", callsign="RCH415", feed_mil_flag=True)
    assert r2["category_source"] == "feed" and r2["aircraft_category"] == "Military"
    # a flagged aircraft with no airline identity keeps the old behaviour
    r3 = build("760001", {}, aircraft_type="unknown", callsign="XYZ1", feed_mil_flag=True)
    assert r3["category_source"] == "feed"
