"""The automatic daily scan is OFF by default; only a run an administrator just queued by hand is honoured."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from fortress.modules.medium_resolution.daily_scan.application import pipeline
from geoint.modules.medium_resolution.store import schema


@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    monkeypatch.delenv("FORTRESS_ENABLED", raising=False)
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    return db


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)    # what the run-now endpoint passes


def _age_run(run_id: str, minutes: int):
    old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes)
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_runs SET scheduled_for_utc = ? WHERE run_id = ?", [old, run_id]))


def test_default_is_off_everywhere(ops):
    assert pipeline._fortress_runtime_enabled() is False
    cfg = schema.with_ops_read(lambda c: c.execute("SELECT enabled FROM monitoring_scan_config WHERE config_id='default'").fetchone())
    assert cfg[0] is False                                   # the seeded schedule is disabled too


def test_nothing_is_claimed_when_auto_scan_is_off(ops):
    assert pipeline.scheduler_claim_due() is None


def test_a_fresh_manual_run_is_still_honoured(ops):
    run_id = pipeline.create_scan_run(date.today(), _now(), force=True)
    assert pipeline.scheduler_claim_due() == run_id


def test_a_stale_queued_run_is_never_started_behind_anyones_back(ops):
    run_id = pipeline.create_scan_run(date.today(), _now(), force=True)
    _age_run(run_id, 24 * 60)
    assert pipeline.scheduler_claim_due() is None


def test_only_the_stored_switch_turns_it_on_never_the_environment(ops, monkeypatch):
    monkeypatch.setenv("FORTRESS_ENABLED", "true")                       # the old environment switch no longer does anything
    assert pipeline._fortress_runtime_enabled() is False
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET enabled = true WHERE config_id = 'default'"))
    assert pipeline._fortress_runtime_enabled() is True                  # what POST /fortress/scan/auto stores after the password check


def test_a_legacy_enabled_flag_that_no_administrator_confirmed_is_switched_off(ops):
    from geoint.platform.master_db import seed_scan_defaults

    def enable(c):
        c.execute("UPDATE monitoring_scan_config SET enabled = true WHERE config_id = 'default'")
        seed_scan_defaults(c)
    schema.with_ops_write(enable)
    assert pipeline._fortress_runtime_enabled() is False                 # came from the old environment switch: locked off once

    def confirmed(c):
        c.execute("INSERT INTO monitoring_audit_log (audit_id, action, actor, entity_type, entity_id, details_json, created_at) VALUES ('a1', 'scan.auto_enable', 'user:x', 'scan_config', 'default', '{}', now())")
        c.execute("UPDATE monitoring_scan_config SET enabled = true WHERE config_id = 'default'")
        seed_scan_defaults(c)
    schema.with_ops_write(confirmed)
    assert pipeline._fortress_runtime_enabled() is True                  # an administrator really enabled it: it survives restarts


def test_a_fresh_master_database_gets_a_disabled_default_scan_config(tmp_path, monkeypatch):
    """Ops == master (the production layout): the config row must exist (else the settings API answers 503) and be OFF."""
    from geoint.platform.master_db import ensure_master_schema

    db = tmp_path / "master.duckdb"
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(db))
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.delenv("FORTRESS_ENABLED", raising=False)
    schema._SCHEMA_READY.clear()
    ensure_master_schema(db)
    row = schema.with_ops_read(lambda c: c.execute("SELECT enabled FROM monitoring_scan_config WHERE config_id='default'").fetchone())
    assert row is not None and row[0] is False
    assert schema.with_ops_read(lambda c: c.execute("SELECT COUNT(*) FROM monitoring_scheduler_state").fetchone()[0]) == 1


def test_forcing_a_rerun_of_an_existing_day_refreshes_its_timestamp(ops):
    """Re-running a date that already has a run must count as 'just queued', not inherit the old (stale) timestamp."""
    first = pipeline.create_scan_run(date.today(), _now(), force=True)
    _age_run(first, 24 * 60)
    assert pipeline.scheduler_claim_due() is None
    again = pipeline.create_scan_run(date.today(), _now(), force=True)
    assert again == first                                     # same logical day -> the same run row is re-queued
    assert pipeline.scheduler_claim_due() == first


def test_background_alert_scanner_idles_while_the_automatic_scan_is_off(ops, monkeypatch):
    import asyncio

    from geoint.modules.medium_resolution.alerts import evaluator as alerts

    calls = []
    monkeypatch.setattr(alerts, "SCAN_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(alerts, "scan_and_alert", lambda: calls.append("scan") or 0)
    monkeypatch.setattr(alerts, "sync_core_alerts_to_projection", lambda: 0)
    # the loop asks the customer through the monitoring port (registered explicitly, so the test does not depend on test order)
    from geoint.sdk import monitoring
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _fortress_runtime_enabled

    monkeypatch.setattr(monitoring, "_provider", monitoring.MonitoringProvider(
        router=None, scheduler_loop=lambda stop: None, start_regrid=lambda: None, runtime_enabled=_fortress_runtime_enabled,
        change_geojson=lambda *a, **k: None, sync_alerts_projection=lambda: 0, build_alert_export=lambda alert: None))

    async def spin():
        task = asyncio.create_task(alerts.alert_scan_loop())
        await asyncio.sleep(0.15)
        off = list(calls)
        schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET enabled = true WHERE config_id = 'default'"))
        await asyncio.sleep(0.3)
        task.cancel()
        return off, list(calls)

    off, on = asyncio.run(spin())
    assert off == []                                                      # nothing polled while the switch is off
    assert on                                                             # and it starts the moment an administrator turns it on


def test_a_catalog_sync_never_undoes_an_administrators_scan_area(ops):
    """An edited (source 'ui') scan area survives the NAS catalog sync that mirrors the original coordinates."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _upsert_location_and_aoi

    def run(conn):
        first = _upsert_location_and_aoi(conn, 7, "Sector Seven", 30.0, 78.0, 3000.0, source="preingested")
        edited = _upsert_location_and_aoi(conn, 7, "Sector Seven", 31.0, 79.0, 4000.0, source="ui")        # what the Locations page does
        again = _upsert_location_and_aoi(conn, 7, "Sector Seven", 30.0, 78.0, 3000.0, source="preingested")   # the next sync
        return first, edited, again

    first, edited, again = schema.with_ops_write(run)
    assert first != edited and again == edited
    row = schema.with_ops_read(lambda c: c.execute("SELECT center_lat, center_lon, radius_m FROM monitoring_location_aois WHERE location_id = 7 AND active = true").fetchall())
    assert row == [(31.0, 79.0, 4000.0)]
