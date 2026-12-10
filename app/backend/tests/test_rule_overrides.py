import pytest

from adsb_backend import rule_overrides as ro
from adsb_backend import rule_variants as rv
from adsb_backend import alert_config as ac
from adsb_backend import watchlist_access as wa

BASE_AIR = {"rule_code": "AIR-001", "enabled": True, "severity_level": "critical", "monitored_airports": ["OPAA", "OPBB"],
            "thresholds": {"max_proximity_km": 50, "heli_max_alt_ft": 1000}}
BASE_MIL = {"rule_code": "MIL-001", "enabled": True, "severity_level": "critical", "monitored_countries": ["pakistan", "china"], "thresholds": {}}


# ── validation ──────────────────────────────────────────────────────────────────────────────────────────────────────
def test_clean_patch_accepts_known_fields_and_normalises():
    p = ro.clean_patch("AIR-001", {"mode": "edited", "thresholds": {"max_proximity_km": "75.5", "heli_max_alt_ft": 1200},
                                   "add_airports": ["vabb", " VABB ", "vidp"], "severity": "high", "channels": {"email": False, "sms": None}})
    assert p["thresholds"] == {"max_proximity_km": 75.5, "heli_max_alt_ft": 1200}
    assert p["add_airports"] == ["VABB", "VIDP"] and p["severity"] == "high" and p["channels"] == {"email": False, "sms": None}
    assert ro.clean_patch("MIL-001", {"add_countries": ["  Sri   Lanka", "IRAN"]})["add_countries"] == ["sri lanka", "iran"]


@pytest.mark.parametrize("code,patch,msg", [
    ("AIR-001", {"thresholds": {"max_proximity_km": 0}}, "between"),
    ("AIR-001", {"thresholds": {"max_proximity_km": "abc"}}, "number"),
    ("AIR-001", {"thresholds": {"nonsense": 1}}, "cannot be changed"),
    ("AIR-001", {"mode": "sometimes"}, "Mode"),
    ("RULE-009", {"mode": "edited"}, "no version"),
    ("RULE-009", {"thresholds": {"duration_mins": 5}}, "cannot be changed"),
    ("MIL-001", {"add_airports": ["OPAA"]}, "no airports"),
    ("AIR-001", {"add_countries": ["x"]}, "no countries"),
    ("AIR-001", {"severity": "urgent"}, "Severity"),
    ("RULE-009", {"severity": "high"}, "cannot be changed"),
    ("AIR-001", {"channels": {"fax": True}}, "channel"),
    ("AIR-001", {"channels": {"email": "yes"}}, "true, false or null"),
])
def test_clean_patch_refuses_bad_input(code, patch, msg):
    with pytest.raises(ro.OverrideError, match=msg):
        ro.clean_patch(code, patch)


def test_channels_are_allowed_on_every_rule():
    assert ro.clean_patch("RULE-009", {"channels": {"email": True, "in_app": False}})["channels"] == {"email": True, "in_app": False}


# ── merge, effective rule, reset semantics ──────────────────────────────────────────────────────────────────────────
def test_merge_per_key_and_null_removes():
    cur = ro.merge(None, ro.clean_patch("AIR-001", {"thresholds": {"max_proximity_km": 80}, "channels": {"email": False}}))
    cur = ro.merge(cur, ro.clean_patch("AIR-001", {"thresholds": {"heli_max_alt_ft": 900}}))
    assert cur["thresholds"] == {"max_proximity_km": 80, "heli_max_alt_ft": 900} and cur["mode"] == "both"
    cur = ro.merge(cur, ro.clean_patch("AIR-001", {"thresholds": {"max_proximity_km": None}, "channels": {"email": None}}))
    assert cur["thresholds"] == {"heli_max_alt_ft": 900} and cur["channels"] == {}


def test_effective_rule_overlays_only_what_changed_and_leaves_the_admins_rule_alone():
    ov = ro.merge(None, ro.clean_patch("AIR-001", {"thresholds": {"max_proximity_km": 80}, "add_airports": ["VABB"], "remove_airports": ["OPAA"], "severity": "high"}))
    eff = ro.effective_rule(BASE_AIR, ov)
    assert eff["thresholds"] == {"max_proximity_km": 80, "heli_max_alt_ft": 1000}          # untouched key follows the admin
    assert eff["monitored_airports"] == ["OPBB", "VABB"] and eff["severity_level"] == "high"
    assert BASE_AIR["thresholds"]["max_proximity_km"] == 50 and BASE_AIR["monitored_airports"] == ["OPAA", "OPBB"]   # base not mutated
    # when the admin's list is empty (= the priority airbases) the caller passes them in
    eff = ro.effective_rule({**BASE_AIR, "monitored_airports": []}, ro.merge(None, {"remove_airports": ["OPAA"]}), system_airports=["OPAA", "OPBB", "OPCC"])
    assert eff["monitored_airports"] == ["OPBB", "OPCC"]
    eff = ro.effective_rule(BASE_MIL, ro.merge(None, ro.clean_patch("MIL-001", {"add_countries": ["Iran"], "remove_countries": ["china"]})))
    assert eff["monitored_countries"] == ["pakistan", "iran"]


def test_counting_and_empty():
    ov = ro.merge(None, ro.clean_patch("AIR-001", {"thresholds": {"max_proximity_km": 80}, "add_airports": ["A", "B"], "channels": {"email": False}}))
    assert ro.count_fields(ov) == 4 and not ro.is_empty(ov)
    assert ro.is_empty(ro.merge(ov, {"thresholds": {"max_proximity_km": None}, "add_airports": [], "channels": {"email": None}}))
    assert ro.is_empty(None) and ro.is_empty({"mode": "both"}) and not ro.is_empty({"mode": "edited"})


def test_variant_needs_a_real_change_in_a_rule_the_detector_reads():
    assert not ro.has_variant_change("AIR-001", ro.merge(None, {"channels": {"email": False}}))     # channels alone: no second evaluation
    assert ro.has_variant_change("AIR-001", ro.merge(None, {"add_airports": ["VABB"]}))
    assert not ro.has_variant_change("RULE-009", ro.merge(None, {"severity": "high"}))
    assert not ro.has_variant_change("GEO-001", ro.merge(None, {"mode": "edited"}))


def test_admin_changed_since_notices_only_fields_the_user_changed():
    ov = ro.merge(None, ro.clean_patch("AIR-001", {"thresholds": {"max_proximity_km": 80}}))
    snap = ro.snapshot_base("AIR-001", ov, BASE_AIR)
    assert snap == {"thresholds.max_proximity_km": 50}
    assert not ro.admin_changed_since(snap, {**BASE_AIR, "thresholds": {"max_proximity_km": 50, "heli_max_alt_ft": 3000}})   # a field the user left alone
    assert ro.admin_changed_since(snap, {**BASE_AIR, "thresholds": {"max_proximity_km": 60}})


# ── which users get a personal stream ───────────────────────────────────────────────────────────────────────────────
def row(uid, code, mode="both", **kw):
    r = {"owner_user_id": uid, "rule_code": code, "owner_email": f"u{uid}@x.test", "mode": mode, "thresholds": {}, "add_countries": [], "remove_countries": [],
         "add_airports": [], "remove_airports": [], "severity": None, "channels": {}, "base_snapshot": {}}
    r.update(kw)
    return r


def test_build_variants():
    rows = [row(1, "AIR-001", add_airports=["VABB"]),
            row(2, "AIR-001", mode="original", add_airports=["VABB"]),               # wants the original only: no personal run
            row(3, "AIR-001", channels={"email": False}),                            # channels only
            row(4, "MIL-001", mode="edited", add_countries=["iran"]),
            row(4, "MIL-003", thresholds={"min_displacement_km": 20}),
            row(5, "AIR-001", add_airports=["VABB"])]
    users = {1: {"email": "one@x.test", "active": True}, 4: {"email": "four@x.test", "active": True}, 5: {"email": "five@x.test", "active": False}}
    base = {"AIR-001": BASE_AIR, "MIL-001": BASE_MIL, "MIL-003": {**BASE_MIL, "rule_code": "MIL-003", "thresholds": {"min_displacement_km": 50}}}
    out = rv.build(rows, base.get, lambda: ["OPAA", "OPBB"], users)
    assert sorted(out) == [1, 4]                                                     # 2 original-only, 3 channels-only, 5 inactive
    assert out[1]["email"] == "one@x.test" and out[1]["rules"]["AIR-001"]["monitored_airports"] == ["OPAA", "OPBB", "VABB"]
    assert sorted(out[4]["rules"]) == ["MIL-001", "MIL-003"] and out[4]["rules"]["MIL-003"]["thresholds"]["min_displacement_km"] == 20
    assert "iran" in out[4]["rules"]["MIL-001"]["monitored_countries"]


def test_build_variants_caps_the_number_of_users():
    rows = [row(i, "AIR-001", add_airports=["VABB"]) for i in range(1, 11)]
    users = {i: {"email": f"u{i}@x.test", "active": True} for i in range(1, 11)}
    assert sorted(rv.build(rows, {"AIR-001": BASE_AIR}.get, lambda: [], users, max_users=3)) == [1, 2, 3]


# ── delivery: mode, "both" without duplicates, channels ─────────────────────────────────────────────────────────────
USERS = {1: {"email": "a@x.test", "phone": "+100", "active": True}, 2: {"email": "b@x.test", "phone": "", "active": True},
         3: {"email": "c@x.test", "phone": "", "active": True}}


def rcpt_all():
    return {"emails": {"a@x.test": 1, "b@x.test": 2, "c@x.test": 3}, "sms": {}}


def test_mode_decides_who_gets_the_shared_alert():
    prefs = {(1, "AIR-001"): {"mode": "edited", "channels": {}}, (2, "AIR-001"): {"mode": "original", "channels": {}}, (3, "AIR-001"): {"mode": "both", "channels": {}}}
    out = ac.apply_rule_prefs(rcpt_all(), "AIR-001", "shared", "ABC123", prefs, set(), USERS)
    assert sorted(out["emails"]) == ["b@x.test", "c@x.test"]                         # 1 chose their own version only
    # user 3 chose both and their own version raised the same alert: they get that one, not the shared copy
    out = ac.apply_rule_prefs(rcpt_all(), "AIR-001", "shared", "ABC123", prefs, {("c@x.test", "abc123", "AIR-001")}, USERS)
    assert sorted(out["emails"]) == ["b@x.test"]
    # a private (personal) alert is not subject to the mode, only to channels
    out = ac.apply_rule_prefs({"emails": {"a@x.test": 1}, "sms": {}}, "AIR-001", "private", "ABC123", prefs, set(), USERS)
    assert out["emails"] == {"a@x.test": 1}


def test_channels_per_rule():
    prefs = {(1, "RULE-009"): {"mode": "both", "channels": {"email": False}},
             (2, "RULE-009"): {"mode": "both", "channels": {"email": True, "sms": True}},
             (3, "RULE-009"): {"mode": "both", "channels": {"sms": True}}}
    out = ac.apply_rule_prefs({"emails": {"a@x.test": 1}, "sms": {}}, "RULE-009", "shared", "h", prefs, set(), USERS)
    assert "a@x.test" not in out["emails"]                                           # switched off for this rule
    assert out["emails"].get("b@x.test") == 2                                        # switched on although the account-wide switch is off
    assert out["sms"] == {}                                                          # user 2 has no phone on file; user 3 has none either
    out = ac.apply_rule_prefs({"emails": {}, "sms": {}}, "RULE-009", "shared", "h", {(1, "RULE-009"): {"mode": "both", "channels": {"sms": True}}}, set(), USERS)
    assert out["sms"] == {"+100": 1}
    assert ac.apply_rule_prefs(rcpt_all(), "RULE-009", "shared", "h", {}, set(), USERS) == rcpt_all()    # nobody customised anything


# ── in-app visibility ───────────────────────────────────────────────────────────────────────────────────────────────
def test_alert_visibility_hides_shared_alerts_of_rules_the_viewer_muted():
    user = {"role": "user", "email": "a@x.test"}
    shared = {"rule_code": "AIR-001"}
    own = {"rule_code": "AIR-001", "audience": "private", "owner": "a@x.test", "variant": True}
    other = {"rule_code": "AIR-001", "audience": "private", "owner": "b@x.test", "variant": True}
    assert wa.alert_visible(shared, user) and wa.alert_visible(own, user) and not wa.alert_visible(other, user)
    assert not wa.alert_visible(shared, user, frozenset({"AIR-001"})) and wa.alert_visible(own, user, frozenset({"AIR-001"}))   # "my version" only
    assert not wa.alert_visible(shared, user, frozenset({"*AIR-001"})) and not wa.alert_visible(own, user, frozenset({"*AIR-001"}))   # in-app off
    assert wa.alert_visible(other, {"role": "admin", "email": "z@x.test"})                                                        # admins review everything
    assert wa.alert_visible({"rule_code": "MIL-001"}, user, frozenset({"AIR-001"}))


# ── the detector honours a user's version ───────────────────────────────────────────────────────────────────────────
def test_air001_runs_with_a_users_own_airports_and_distance():
    from adsb_backend import rules
    saved = (rules._AIRBASE_COORDS_CACHE, rules.get_rule_by_code)
    rules._AIRBASE_COORDS_CACHE = {
        "OPAA": {"ident": "OPAA", "name": "Alpha AB", "lat": 33.00, "lon": 73.00, "country": "PK", "is_priority": True},
        "OPCC": {"ident": "OPCC", "name": "Charlie (user added)", "lat": 33.10, "lon": 73.20, "country": "PK", "is_priority": False}}
    rules.get_rule_by_code = lambda code: {"rule_code": code, "enabled": True, "thresholds": {}, "monitored_airports": ["OPAA"]}
    try:
        rec = {"hex": "760a05", "lat": 33.10, "lon": 73.20, "gs": 120, "alt_baro": 800, "heading": 0, "aircraft_category": "Military", "reg_country": "Pakistan", "callsign": "T1"}
        a0 = rules.eval_priority_airbase_rule(dict(rec), notify=False)
        assert a0 and a0[0]["airbase_ident"] == "OPAA"                                 # the admin list only: OPCC is not on it
        mine = ro.effective_rule({"rule_code": "AIR-001", "enabled": True, "thresholds": {}, "monitored_airports": ["OPAA"]},
                                 ro.merge(None, {"add_airports": ["OPCC"], "remove_airports": ["OPAA"], "thresholds": {"max_proximity_km": 20}}))
        a = rules.eval_priority_airbase_rule(dict(rec), rule=mine, notify=False)
        assert a and a[0]["airbase_ident"] == "OPCC"                                  # on the user's own list, nothing about OPAA
        far = dict(rec, lat=33.10, lon=73.60)                                          # ~37 km from OPCC: inside the admin's 50 km, outside the user's 20 km
        assert rules.eval_priority_airbase_rule(far, rule=mine, notify=False) == []
    finally:
        rules._AIRBASE_COORDS_CACHE, rules.get_rule_by_code = saved


def test_india_cannot_be_added_to_a_monitored_list():
    with pytest.raises(ro.OverrideError, match="India"):
        ro.clean_patch("MIL-001", {"add_countries": ["Iran", "India"]})
