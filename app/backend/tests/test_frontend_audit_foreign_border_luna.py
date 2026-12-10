"""Offline regressions for nationality evidence and India-border policy gating."""

from adsb_backend import rules
from adsb_backend.nationality import classify_aircraft_nationality, is_india_entry
from adsb_backend.pol_engine import _is_indian_aircraft, detect_pol_deviations


def _flight(**overrides):
    record = {
        "lat": 28.0,
        "lon": 78.0,
        "hex": "400123",
        "timestamp": "2026-10-03T12:00:00+00:00",
        "aircraft_type": "Boeing 737",
        "reg_country": "United Kingdom",
    }
    record.update(overrides)
    return record


def _entry_pair(**current_overrides):
    previous = _flight(
        timestamp="2026-10-03T12:00:00+00:00",
        india_geometry_verified=True,
        india_geometry_status="outside",
    )
    current = _flight(
        timestamp="2026-10-03T12:00:01+00:00",
        india_geometry_verified=True,
        india_geometry_status="inside",
        **current_overrides,
    )
    return previous, current


def test_india_classification_requires_positive_registration_or_verified_registry():
    assert classify_aircraft_nationality({"hex": "800001"}) == "India"
    assert classify_aircraft_nationality({"hex": "83ffff"}) == "India"
    assert classify_aircraft_nationality({"registration": "VT-ABC"}) == "India"
    assert classify_aircraft_nationality({"registration": "VTABC"}) == "India"
    assert classify_aircraft_nationality({"registration": "VTRANDOM"}) == "Unknown"
    assert classify_aircraft_nationality({"callsign": "VT-ABC"}) == "Unknown"
    assert classify_aircraft_nationality({"hex": "80001"}) == "Unknown"  # Not a valid six-digit address.
    for hex_code in ("400000", "43ffff", "600000", "60ffff"):
        assert classify_aircraft_nationality({"hex": hex_code}) == "Unknown"
    assert classify_aircraft_nationality({"callsign": "TUA123", "reg_country": "India"}) == "Unknown"
    assert classify_aircraft_nationality({"callsign": "AIZ123", "reg_country": "India"}) == "Unknown"
    assert classify_aircraft_nationality({"callsign": "AI123", "reg_country": "India"}) == "Unknown"
    assert classify_aircraft_nationality({"reg_country": "India", "is_country_predicted": True}) == "Unknown"
    assert classify_aircraft_nationality({"reg_country": "India", "is_country_predicted": False}) == "Unknown"
    assert classify_aircraft_nationality({"reg_country": "United Kingdom", "is_user_verified": True}) == "United Kingdom"
    assert _is_indian_aircraft({"callsign": "TUA123", "hex": "400123"}) is False


def test_border_gate_requires_verified_polygon_transition_and_valid_positions():
    prev, cur = _entry_pair()
    assert is_india_entry(prev, cur)
    assert not is_india_entry(prev, _flight(in_inner_zone=True, current_airspace="India"))
    assert not is_india_entry({**prev, "lat": None}, cur)
    assert not is_india_entry({**prev, "india_geometry_status": "unknown"}, cur)


def test_border_gate_requires_same_aircraft_and_strictly_increasing_observed_time():
    previous, current = _entry_pair()
    assert not is_india_entry(previous, {**current, "hex": "400124"})
    assert not is_india_entry(previous, {**current, "hex": "not-icao"})
    assert not is_india_entry(previous, {**current, "timestamp": previous["timestamp"]})
    assert not is_india_entry(previous, {**current, "timestamp": "2026-10-03T11:59:59+00:00"})
    assert not is_india_entry(previous, {key: value for key, value in current.items() if key != "timestamp"})


def test_foreign_india_bound_route_does_not_invent_or_suppress_nationality():
    foreign = _flight(destination_country_code="IN", is_country_predicted=True, reg_country="India")
    assert classify_aircraft_nationality(foreign) == "Unknown"
    assert not rules.is_indian_aircraft(foreign)
    verified_foreign = _flight(destination_country_code="IN", reg_country="United Kingdom", is_user_verified=True)
    assert classify_aircraft_nationality(verified_foreign) == "United Kingdom"
    assert not rules.is_indian_aircraft(verified_foreign)


def test_confirmed_border_event_uses_existing_rule_and_legacy_flags_are_not_events(monkeypatch):
    monkeypatch.setattr(rules, "notifications", None)
    monkeypatch.setattr(rules, "get_rule_by_code", lambda code: {
        "rule_code": code, "enabled": True, "severity_level": "high",
        "send_email": False, "send_notification": True,
    } if code == "RULE-005" else None)
    previous, current = _entry_pair(is_user_verified=True)
    anomalies = rules.detect_path_anomalies([previous, current])
    assert len(anomalies) == 1
    assert anomalies[0]["rule_code"] == "RULE-005"
    assert anomalies[0]["severity_level"] == "high"
    assert "United Kingdom" in anomalies[0]["description"]

    legacy_only = rules.detect_path_anomalies([
        _flight(current_airspace="Pakistan", in_inner_zone=False),
        _flight(current_airspace="India", in_inner_zone=True),
    ])
    assert not legacy_only


def test_military_border_event_requires_same_verified_geometry_gate(monkeypatch):
    # RULE-005 (boundary_violation) keeps the verified-geometry India entry gate. MIL-001/002/003 no
    # longer alert on entry INTO India by a non-monitored foreign aircraft (India is not a monitored
    # country; see mil_rules.py and tests/test_mil_rules.py).
    monkeypatch.setattr(rules, "notifications", None)
    previous, current = _entry_pair(
        aircraft_category="Military",
        is_user_verified=True,
    )
    assert rules.detect_military_boundary_violations(current) == []

    legacy = _flight(current_airspace="India", in_inner_zone=True, aircraft_category="Military")
    assert not rules.detect_military_boundary_violations(legacy)


def test_border_exception_does_not_open_general_rule_policy():
    foreign_india_bound = _flight(destination_country_code="IN")
    assert rules.should_exclude_flight_from_rules(foreign_india_bound)
    previous, current = _entry_pair(destination_country_code="IN")
    assert rules.should_exclude_flight_from_rules(current, rule_code="RULE-005", previous_record=previous) is False
    assert rules.should_exclude_flight_from_rules(foreign_india_bound, rule_code="RULE-005")
    assert rules.should_exclude_flight_from_rules(
        {"hex": "800001", "india_geometry_verified": True, "india_geometry_status": "inside"},
        rule_code="RULE-005",
    )


def test_border_notifications_require_existing_configured_rule(monkeypatch):
    calls = []

    class Notifications:
        @staticmethod
        def dispatch_critical_alert(*args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(rules, "notifications", Notifications())
    monkeypatch.setattr(rules, "get_rule_by_code", lambda _code: None)
    rules.send_alert_notifications(
        "boundary_violation", "test", "400123",
        _flight(india_geometry_verified=True, india_geometry_status="inside"),
        rule_code="RULE-005",
    )
    assert calls == []


def test_border_notification_honors_existing_send_email_setting(monkeypatch):
    calls = []

    class Notifications:
        @staticmethod
        def dispatch_critical_alert(*args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(rules, "notifications", Notifications())
    monkeypatch.setattr(rules, "get_rule_by_code", lambda _code: {
        "enabled": True, "severity_level": "medium", "send_email": False,
        "send_notification": True,
    })
    previous, current = _entry_pair()
    rules.send_alert_notifications(
        "boundary_violation", "test", "400123", current,
        rule_code="RULE-005", previous_record=previous,
    )
    assert len(calls) == 1
    assert calls[0][1]["send_email"] is False


def test_disabled_existing_rule_suppresses_event_and_notifications(monkeypatch):
    dispatched = []

    class Notifications:
        @staticmethod
        def dispatch_critical_alert(*args, **kwargs):
            dispatched.append((args, kwargs))

    monkeypatch.setattr(rules, "notifications", Notifications())
    monkeypatch.setattr(rules, "get_rule_by_code", lambda _code: {
        "rule_code": "RULE-005", "enabled": False, "severity_level": "low",
        "send_email": False, "send_notification": False,
    })
    previous, current = _entry_pair()
    assert rules.detect_path_anomalies([previous, current]) == []
    assert detect_pol_deviations(current, {}, previous_record=previous) == []
    assert rules.detect_military_boundary_violations(
        {**current, 'aircraft_category': 'Military'}, previous,
    ) == []
    rules.send_alert_notifications(
        "boundary_violation", "disabled rule fixture", "400123", current,
        rule_code="RULE-005", previous_record=previous,
    )
    assert dispatched == []


def test_pol_border_gate_does_not_enable_unrelated_excluded_deviations(monkeypatch):
    monkeypatch.setattr(rules, 'get_rule_by_code', lambda code: {
        'rule_code': code, 'enabled': True, 'severity_level': 'medium',
    })
    previous, current = _entry_pair()
    events = detect_pol_deviations(current, {}, previous_record=previous)
    assert [event["rule_code"] for event in events] == ["RULE-005"]


def test_7600_remains_outside_emergency_alert_codes():
    assert rules.EMERGENCY_SQUAWKS == {"7700", "7500"}
