"""Offline tests: severities come from rules_config; emergency squawks bypass the India exclusion."""
import importlib.util
import os

import pytest

from adsb_backend import rules

_INGEST_PATH = os.path.join(os.path.dirname(__file__), "..", "ingestor", "ingest_shakti.py")


def _row(code, atype, sev, enabled=True):
    return {
        "rule_code": code, "name": code, "category": "test", "anomaly_type": atype,
        "severity_level": sev, "enabled": enabled, "send_email": False, "send_notification": True,
        "thresholds": "{}", "monitored_countries": "[]", "monitored_airports": "[]",
        "monitored_geofences": "[]", "description": "",
    }


ROWS = [
    _row("RULE-001", "emergency_squawk", "High"),
    _row("RULE-014", "signal_loss", "low"),
    _row("RULE-019", "border_recon", "medium"),
    _row("MIL-001", "military_cross_border", "critical"),
    _row("MIL-002", "military_cross_border", "low"),
    _row("MIL-003", "domestic_mil_movement", "high"),
    _row("RULE-006", "operator_mismatch", "bogus"),
    _row("RULE-021", "rapid_altitude_change", "medium", enabled=False),
]


class FakeCursor:
    description = [(k,) for k in ROWS[0]]

    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql):
        assert "rules_config" in sql

    def fetchall(self):
        return [tuple(r.values()) for r in self._rows]


class BrokenCursor:
    description = None

    def execute(self, sql):
        raise RuntimeError('relation "flight_tracking_adsb.rules_config" does not exist')


@pytest.fixture
def loaded(monkeypatch):
    monkeypatch.setattr(rules, "_RULES_CACHE", {})
    monkeypatch.setattr(rules, "MONITORED_COUNTRIES", set(rules.MONITORED_COUNTRIES))
    assert rules.load_rules_from_db_sync(FakeCursor(ROWS)) is True


def test_resolve_severity_from_config(loaded):
    assert rules.resolve_severity("domestic_mil_movement", "MIL-003", default="medium") == "high"
    assert rules.resolve_severity("emergency_squawk", default="critical") == "high"  # lowercased
    assert rules.resolve_severity("military_cross_border", "MIL-001") == "critical"
    assert rules.resolve_severity("military_cross_border", "MIL-002") == "low"


def test_mismatched_rule_code_falls_back_to_anomaly_type(loaded):
    # the ingestor labels border_recon as RULE-014 (signal_loss) -> must use RULE-019's severity
    assert rules.resolve_severity("border_recon", "RULE-014", default="critical") == "medium"


def test_defaults(loaded):
    assert rules.resolve_severity("no_such_type", default="critical") == "critical"
    assert rules.resolve_severity("operator_mismatch", "RULE-006", default="high") == "high"  # invalid string


def test_empty_cache_uses_default(monkeypatch):
    monkeypatch.setattr(rules, "_RULES_CACHE", {})
    assert rules.resolve_severity("emergency_squawk", "RULE-001", default="critical") == "critical"
    assert rules.rule_enabled("emergency_squawk", "RULE-001") is True


def test_rule_enabled(loaded):
    assert rules.rule_enabled("rapid_altitude_change") is False
    assert rules.rule_enabled("emergency_squawk", "RULE-001") is True
    assert rules.rule_enabled("not_configured") is True


def test_sync_loader_tolerates_missing_table(monkeypatch):
    monkeypatch.setattr(rules, "_RULES_CACHE", {"X": {"anomaly_type": "x", "severity_level": "low"}})
    assert rules.load_rules_from_db_sync(BrokenCursor()) is False
    assert "X" in rules._RULES_CACHE


@pytest.fixture(scope="module")
def ingest():
    os.environ.setdefault("SHAKTI_DB_URL", "postgresql://u:p@127.0.0.1:1/none")
    spec = importlib.util.spec_from_file_location("ingest_shakti_under_test", _INGEST_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _squawk_record(hex_code, **kw):
    r = {"hex": hex_code, "callsign": "TST1", "registration": "N123", "reg_country": "United States",
         "lat": 20.0, "lon": 78.0, "squawk": "7700"}
    r.update(kw)
    return r


def test_emergency_squawk_foreign_over_india(ingest, monkeypatch):
    # The live path is rules.eval_emergency_squawk_rule (called from write_flights): exempt from the
    # India location exclusion, severity from rules_config.
    monkeypatch.setattr(rules, "_RULES_CACHE", {})
    monkeypatch.setattr(rules, "send_alert_notifications", lambda *a, **k: None)
    rules.load_rules_from_db_sync(FakeCursor(ROWS))
    out = rules.eval_emergency_squawk_rule(_squawk_record("a12345"))
    assert len(out) == 1 and out[0]["anomaly_type"].startswith("emergency_squawk")
    assert out[0]["severity_level"] == "high"  # from config, not the old 'critical'
    # The ingestor's own check only runs when the rules module is missing, so no duplicate row.
    assert [a for a in ingest.detect_anomalies(_squawk_record("a12345")) if a["anomaly_type"].startswith("emergency")] == []


def test_emergency_squawk_indian_aircraft_excluded(ingest, monkeypatch):
    monkeypatch.setattr(rules, "_RULES_CACHE", {})
    monkeypatch.setattr(rules, "send_alert_notifications", lambda *a, **k: None)
    rules.load_rules_from_db_sync(FakeCursor(ROWS))
    rec = _squawk_record("800abc", registration="VT-ABC", reg_country="India")
    assert rules.eval_emergency_squawk_rule(rec) == []
    assert ingest.detect_anomalies(rec) == []


def test_emergency_squawk_ingestor_fallback_without_rules_module(ingest, monkeypatch):
    monkeypatch.setattr(ingest, "rules", None)
    out = ingest.detect_anomalies(_squawk_record("a12345"))
    assert [a["severity_level"] for a in out if a["anomaly_type"] == "emergency_squawk"] == ["critical"]


def test_rules_path_anomalies_emergency_exempt(monkeypatch):
    monkeypatch.setattr(rules, "_RULES_CACHE", {})
    rules.load_rules_from_db_sync(FakeCursor(ROWS))
    prev = _squawk_record("a12345", squawk="1200", timestamp="2026-10-05T10:00:00+00:00")
    cur = _squawk_record("a12345", timestamp="2026-10-05T10:01:00+00:00")
    out = rules.detect_path_anomalies([prev, cur])
    assert [(a["anomaly_type"], a["severity_level"]) for a in out] == [("emergency_squawk", "high")]
    ind_cur = dict(cur, hex="800abc", registration="VT-ABC", reg_country="India")
    assert rules.detect_path_anomalies([dict(prev, hex="800abc", registration="VT-ABC", reg_country="India"), ind_cur]) == []


def test_cap_severity_keeps_unknown_data_downgrade():
    _r = rules
    assert _r.cap_severity('critical', 'medium') == 'medium'
    assert _r.cap_severity('low', 'medium') == 'low'
    assert _r.cap_severity('high', 'high') == 'high'
