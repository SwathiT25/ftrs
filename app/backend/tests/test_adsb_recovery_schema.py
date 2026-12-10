"""Verification queue / Flightradar24 recovery tables (recovery_schema.py) and the batch-nearest airport cap."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from adsb_backend import recovery_schema

MIGRATION = Path(__file__).resolve().parents[1] / "adsb_backend/DB/migrations/2026-11-26_verification_recovery_tables.sql"


def test_every_table_the_features_use_is_created():
    sql = "\n".join(recovery_schema.STATEMENTS)
    for table in ("aircraft_verification_requests", "fr24_credit_balance", "fr24_recovery_audit_log"):
        assert f"CREATE TABLE IF NOT EXISTS flight_tracking_adsb.{table}" in sql


def test_statements_are_idempotent():
    for statement in recovery_schema.STATEMENTS:
        head = statement.lstrip().split("(")[0].upper()
        assert "IF NOT EXISTS" in head, statement[:80]


def test_migration_file_runs_the_same_statements():
    text = MIGRATION.read_text()
    for statement in recovery_schema.STATEMENTS:
        assert statement in text


def test_startup_applies_the_schema():
    src = (Path(__file__).resolve().parents[1] / "adsb_backend/main_v3.py").read_text()
    assert "await recovery_schema.apply_async(conn)" in src


class _Conn:
    def __init__(self):
        self.sql = []

    async def execute(self, statement):
        self.sql.append(statement)


def test_apply_async_runs_every_statement():
    import asyncio

    conn = _Conn()
    asyncio.run(recovery_schema.apply_async(conn))
    assert conn.sql == recovery_schema.STATEMENTS


@pytest.fixture
def main_v3():
    from adsb_backend import main_v3
    return main_v3


def test_batch_nearest_takes_at_most_the_cap(main_v3):
    point = {"lat": 28.6, "lon": 77.2}
    main_v3.BatchAirportRequest(points=[point] * main_v3.MAX_BATCH_AIRPORT_POINTS)
    with pytest.raises(ValidationError):
        main_v3.BatchAirportRequest(points=[point] * (main_v3.MAX_BATCH_AIRPORT_POINTS + 1))
