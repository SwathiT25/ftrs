"""Custom identity rules + watchlist on the raw feed (offline)."""
import os
import sys
import time

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend"))
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend", "ingestor"))
import target_watch as tw  # noqa: E402
import rules  # noqa: E402


def rule(code="CUSTOM-001", op="AND", **c):
    return {"rule_code": code, "enabled": True, "logic_operator": op, "name": "T", "conditions": [c]}


def pair(hex_="ae1234", callsign="RCH415", reg="05-5141", **kw):
    return ({"hex": hex_, "callsign": callsign, "registration": reg, "lat": 33.0, "lon": 65.0, **kw}, "FR24")


# ── matching: case, spaces, hyphens, aliases ─────────────────────────────────────────────────
@pytest.mark.parametrize("field,op,value", [
    ("hex", "equals", "AE1234"), ("hex", "equals", " ae1234 "), ("icao24", "equals", "0xAE1234"), ("icao", "in_list", "111111, ae1234"),
    ("callsign", "equals", "rch415"), ("callsign", "equals", " RCH 415 "), ("callsign", "starts_with", "rc"),
    ("registration", "equals", "0551 41"), ("registration", "equals", "05-5141"), ("flight", "contains", "h41"),
])
def test_identity_conditions_match_regardless_of_case_spaces_and_aliases(field, op, value):
    assert tw.rule_matches(tw.view_of(pair()[0]), rule(field=field, operator=op, value=value))


def test_hyphen_insensitive_registration_and_non_matches():
    v = tw.view_of({"hex": "70A9FD", "callsign": "9NAMQ", "registration": "9N-AMQ"})
    assert tw.rule_matches(v, rule(field="callsign", operator="equals", value="9N-AMQ"))
    assert not tw.rule_matches(v, rule(field="hex", operator="equals", value="70A9FE"))
    assert not tw.rule_matches(tw.view_of({"hex": "70A9FD"}), rule(field="callsign", operator="equals", value=""))


def test_or_and_and_logic_and_identity_rule_detection():
    two = {"rule_code": "C", "logic_operator": "OR", "conditions": [{"field": "hex", "operator": "equals", "value": "AAAAAA"},
                                                                  {"field": "callsign", "operator": "equals", "value": "RCH415"}]}
    assert tw.rule_matches(tw.view_of(pair()[0]), two)
    assert tw.is_identity_rule(two)
    assert not tw.is_identity_rule({"conditions": [{"field": "alt_baro", "operator": ">", "value": 100}]})
    assert not tw.is_identity_rule({"conditions": []})


# ── on-task semantics ────────────────────────────────────────────────────────────────────────
def test_alert_once_when_target_appears_not_while_it_stays_and_again_after_an_absence():
    r = [rule(field="callsign", operator="equals", value="rch415")]
    state, t = {}, 1000.0
    assert len(tw.scan([pair()], r, {}, {}, state, t)) == 1                       # first emission
    assert tw.scan([pair()], r, {}, {}, state, t + 15) == []                       # still on the air
    assert tw.scan([pair()], r, {}, {}, state, t + 600) == []                      # polls keep coming
    assert tw.scan([], r, {}, {}, state, t + 1500) == []
    assert len(tw.scan([pair()], r, {}, {}, state, t + 600 + 31 * 60)) == 1        # next sortie after a 30+ min absence


def test_targets_are_found_on_any_aircraft_airliner_private_or_indian():
    rules_ = [rule("CUSTOM-A", field="callsign", operator="equals", value="kac303"),
              rule("CUSTOM-B", field="registration", operator="equals", value="vt-abc"),
              rule("CUSTOM-C", field="hex", operator="equals", value="aabbcc")]
    feed = [pair("706073", "KAC303", "9K-APM"), pair("800123", "AIC101", "VT-ABC", reg_country="India"), pair("aabbcc", "", "")]
    codes = sorted(h["code"] for h in tw.scan(feed, rules_, {}, {}, {}, 1.0))
    assert codes == ["CUSTOM-A", "CUSTOM-B", "CUSTOM-C"]


def test_watchlist_matches_hex_case_insensitively_and_callsign_with_hyphen_variants():
    by_hex, by_call = tw.build_watchlist_index([("7a385c", "B-4092", "VIP"), (None, "pak2", None), ("", "", "")])
    feed = [pair("7A385C", "", ""), pair("111111", "PAK2", ""), pair("222222", "B4092", ""), pair("333333", "ZZZ1", "")]
    hits = tw.scan(feed, [], by_hex, by_call, {}, 1.0)
    assert sorted(h["view"]["hex"] for h in hits) == ["111111", "222222", "7A385C"]
    assert all(h["code"] == "WATCHLIST-LIVE" for h in hits)


# ── ingestor integration ─────────────────────────────────────────────────────────────────────
ing = pytest.importorskip("ingest_shakti")


class Conn:
    def __init__(self, already=False):
        self.rows, self.sql, self.already = [], [], already
        self.committed = 0

    def cursor(self, *a, **k): return self
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None): self.sql.append(sql)
    def fetchone(self): return (1,) if self.already else None
    def commit(self): self.committed += 1
    def rollback(self): pass


def prime(monkeypatch, conn, rules_):
    sent, inserted = [], []
    monkeypatch.setattr(ing, "get_conn", lambda: conn)
    monkeypatch.setattr(ing, "_tw_last_load", time.monotonic())
    monkeypatch.setattr(ing, "_tw_identity_rules", rules_)
    monkeypatch.setattr(ing, "_tw_wl_by_hex", {})
    monkeypatch.setattr(ing, "_tw_wl_by_call", {})
    monkeypatch.setattr(ing, "_tw_state", {})
    monkeypatch.setattr(ing.rules, "send_alert_notifications", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr(ing.psycopg2.extras, "execute_values", lambda cur, sql, vals, **k: inserted.extend(vals))
    return sent, inserted


def test_ingestor_raises_the_alert_for_an_airliner_that_the_normal_pipeline_would_drop(monkeypatch):
    sent, inserted = prime(monkeypatch, Conn(), [rule("CUSTOM-009", field="callsign", operator="equals", value="kac303")])
    ing._run_target_watch([pair("706073", "KAC303", "9K-APM", alt_geom=0, ground_speed=15)])
    assert len(inserted) == 1 and inserted[0][6] == "custom_rule" and "KAC303" in inserted[0][8] and inserted[0][16] == "CUSTOM-009"
    assert len(sent) == 1 and sent[0][1]["rule_code"] == "CUSTOM-009"
    ing._run_target_watch([pair("706073", "KAC303", "9K-APM")])                     # next poll, same aircraft: nothing new
    assert len(inserted) == 1


def test_no_second_alert_after_a_restart_if_one_exists_inside_the_window(monkeypatch):
    sent, inserted = prime(monkeypatch, Conn(already=True), [rule("CUSTOM-009", field="hex", operator="equals", value="706073")])
    ing._run_target_watch([pair("706073", "KAC303", "9K-APM")])
    assert inserted == [] and sent == []


def test_custom_rule_flags_are_honoured_and_indian_targets_are_not_excluded():
    rules._CUSTOM_RULES_CACHE.clear()
    rules._CUSTOM_RULES_CACHE["CUSTOM-009"] = {"rule_code": "CUSTOM-009", "enabled": True, "send_email": False, "send_notification": False}
    assert rules.get_rule_by_code("CUSTOM-009")["send_email"] is False
    calls = []
    rules.notifications = type("N", (), {"dispatch_critical_alert": staticmethod(lambda *a, **k: calls.append(a))})
    try:
        rules.send_alert_notifications("custom_rule", "d", "800123", {"hex": "800123", "registration": "VT-ABC", "reg_country": "India", "lat": 28.6, "lon": 77.2}, rule_code="CUSTOM-009")
        assert calls == []                                    # both channels off: nothing sent
        rules._CUSTOM_RULES_CACHE["CUSTOM-009"]["send_notification"] = True
        rules.send_alert_notifications("custom_rule", "d", "800123", {"hex": "800123", "registration": "VT-ABC", "reg_country": "India", "lat": 28.6, "lon": 77.2}, rule_code="CUSTOM-009")
        assert len(calls) == 1                                # an Indian aircraft the user asked about still notifies
    finally:
        rules.notifications = None
        rules._CUSTOM_RULES_CACHE.clear()
