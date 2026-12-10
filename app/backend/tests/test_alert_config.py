from adsb_backend import alert_config as ac

USERS = {
    1: {"email": "admin@x.org", "phone": "+911", "active": True},
    2: {"email": "alice@x.org", "phone": "", "active": True},
    3: {"email": "bob@x.org", "phone": "+913", "active": True},
    4: {"email": "gone@x.org", "phone": "", "active": False},
}


def test_rule_code_of_spellings():
    assert ac.rule_code_of("rule_mil-003", "domestic_mil_movement", {"rule_code": "MIL-003"}) == "MIL-003"
    assert ac.rule_code_of("rule_mil-002", None, None) == "MIL-002"
    assert ac.rule_code_of("rule_custom_001", None, None) == "CUSTOM-001"
    assert ac.rule_code_of("SQUAWK-EMERGENCY", "emergency_squawk_7700", None) == "RULE-001"
    assert ac.rule_code_of("emergency_squawk", None, None) == "RULE-001"
    assert ac.rule_code_of("unauthorized_boundary_crossing", None, None) == "RULE-005"
    assert ac.rule_code_of("RULE-009", None, '{"live_path_rule": true}') == "RULE-009"
    assert ac.rule_code_of("ZONE-12", None, {"zone_rule_id": 12}) == "ZONE-12"
    assert ac.rule_code_of("vip_live_rule", None, None) == "VIP"


def test_audience_of():
    assert ac.audience_of({"audience": "private", "owner": "Alice@X.org"}) == ("private", "alice@x.org")
    assert ac.audience_of({"audience": "shared"}) == ("shared", "")
    assert ac.audience_of('{"audience": "private", "owner": "a@b.co"}') == ("private", "a@b.co")
    assert ac.audience_of(None) == ("shared", "")


def test_shared_alert_goes_to_everyone_subscribed_with_email_on():
    chans = {1: {"email": True, "sms": None}, 2: {"email": True, "sms": True}, 3: {"email": False, "sms": True}}
    r = ac.resolve_recipients("MIL-001", "shared", "", USERS, set(), chans, {})
    assert set(r["emails"]) == {"admin@x.org", "alice@x.org"}          # bob has e-mail off, inactive user skipped
    assert r["sms"] == {"+913": 3}                                       # alice has no phone; admin sms not enabled


def test_unsubscribed_rule_is_skipped_only_for_that_user():
    chans = {u: {"email": True, "sms": None} for u in USERS}
    r = ac.resolve_recipients("RULE-009", "shared", "", USERS, {(2, "RULE-009")}, chans, {})
    assert "alice@x.org" not in r["emails"] and "bob@x.org" in r["emails"]


def test_private_alert_reaches_owner_only_even_for_admin():
    chans = {u: {"email": True, "sms": None} for u in USERS}
    r = ac.resolve_recipients("ZONE-3", "private", "alice@x.org", USERS, set(), chans, {})
    assert set(r["emails"]) == {"alice@x.org"}


def test_pseudo_rules_ignore_rule_switches_but_not_audience():
    chans = {u: {"email": True, "sms": None} for u in USERS}
    r = ac.resolve_recipients("WATCHLIST-LIVE", "shared", "", USERS, {(2, "WATCHLIST-LIVE")}, chans, {})
    assert "alice@x.org" in r["emails"]


def test_extra_emails_do_not_depend_on_the_account_address_switch():
    extras = {2: ["alice.home@y.org", "alice.team@y.org"]}
    on = ac.resolve_recipients("MIL-001", "shared", "", USERS, set(), {2: {"email": True, "sms": None}}, extras)
    assert on["emails"]["alice.home@y.org"] == 2 and "alice@x.org" in on["emails"]
    off = ac.resolve_recipients("MIL-001", "shared", "", USERS, set(), {2: {"email": False, "sms": None}}, extras)
    assert "alice@x.org" not in off["emails"] and {"alice.home@y.org", "alice.team@y.org"} <= set(off["emails"])
    muted = ac.resolve_recipients("MIL-001", "shared", "", USERS, {(2, "MIL-001")}, {2: {"email": False, "sms": None}}, extras)
    assert "alice.home@y.org" not in muted["emails"]               # the per-rule switch still applies
    private = ac.resolve_recipients("ZONE-1", "private", "bob@x.org", USERS, set(), {}, extras)
    assert "alice.home@y.org" not in private["emails"]             # a private alert goes to its owner (and the owner's extras) only


def test_default_email_switch_applies_when_user_has_no_choice():
    assert ac.resolve_recipients("MIL-001", "shared", "", USERS, set(), {}, {}, default_email_on=False)["emails"] == {}
    assert len(ac.resolve_recipients("MIL-001", "shared", "", USERS, set(), {}, {}, default_email_on=True)["emails"]) == 3


def test_same_address_is_sent_once():
    users = {1: {"email": "a@x.org", "phone": "", "active": True}, 2: {"email": "A@x.org", "phone": "", "active": True}}
    chans = {1: {"email": True, "sms": None}, 2: {"email": True, "sms": None}}
    assert len(ac.resolve_recipients("MIL-001", "shared", "", users, set(), chans, {})["emails"]) == 1


def test_email_validation():
    assert ac.valid_email("a.b+c@d.co") and not ac.valid_email("nope") and not ac.valid_email("a@b")


def test_hourly_mail_allowance_and_mail_content():
    from adsb_backend import alert_delivery as ad
    ad._sent_hours.clear()
    ad.MAX_MAILS_PER_HOUR = 2
    assert ad.hourly_allowance("a@x.org", 3600) and ad.hourly_allowance("a@x.org", 3700) and not ad.hourly_allowance("a@x.org", 3800)
    assert ad.hourly_allowance("a@x.org", 7300)                      # next hour starts afresh
    from datetime import datetime, timezone
    a = {"name": "Rule <x>", "code": "MIL-001", "severity": "high", "description": "d", "callsign": "AB1", "hex": "abc", "lat": 1.0, "lon": 2.0,
         "at": datetime(2026, 10, 16, 5, 30, tzinfo=timezone.utc)}
    subj, html_body, plain = ad.build_mail([a], suppressed=3)
    assert "Rule &lt;x&gt;" in html_body and "16/10/2026 05:30:00 UTC" in html_body and "16/10/2026 11:00:00 IST" in html_body and "3 more" in html_body
    assert subj.startswith("ADS-B alert:")


def test_mail_explains_the_rule_and_why_it_fired():
    from datetime import datetime, timezone
    from adsb_backend import alert_delivery as ad, alert_explain as ex
    e = ex.explain("RULE-009", "Low-Altitude Circling Reconnaissance", "Low-altitude circling or loitering reconnaissance detected over duration threshold.",
                   {"duration_mins": 55, "max_speed_kts": 180, "max_altitude_ft": 8000}, None, None, {"live_path_rule": True}, "circling_pattern")
    assert "Duration: 55 min" in e["settings"] and "Max altitude: 8,000 ft" in e["settings"] and "circles" in e["meaning"]
    c = ex.explain("CUSTOM-002", "dummy", "", None, [{"field": "callsign", "operator": "starts_with", "value": "PAF"}], "AND", {}, "custom_rule")
    assert c["conditions"] == "callsign starts with PAF"
    z = ex.explain("ZONE-3", "Zone alert", "", None, None, None, {"zone_name": "ADIZ East", "event": "enter"}, "zone_alert")
    assert ("Zone", "ADIZ East") in z["facts"] and ("Event", "entered the zone") in z["facts"]
    a = {"name": "Low-Altitude Circling Reconnaissance", "code": "RULE-009", "severity": "high", "description": "Circling for 61 min", "callsign": "JUMBO70",
         "registration": "VT-ABC", "hex": "abc123", "lat": 12.5, "lon": 77.2, "altitude_ft": 4200, "ground_speed": 150, "heading": 90, "vertical_rate": 0,
         "aircraft_type": "B738", "manufacturer": "Boeing", "reg_country": "India", "source": "adsb", "anomaly_type": "circling_pattern",
         "at": datetime(2026, 10, 17, 6, 40, tzinfo=timezone.utc), "explain": e}
    subj, h, p = ad.build_mail([a])
    for needle in ("Why this alert fired", "Current settings", "What it means", "17/10/2026 12:10:00 IST", "ABC123", "4,200 ft", "12.5000"):
        assert needle in h, needle
    assert "#0f2a5c" in h and "#ff" not in h.lower().replace("#ffffff", "")         # light blue theme, no leftover dark/orange palette
    assert "Rule: Low-altitude circling" in p and "Meaning:" in p
