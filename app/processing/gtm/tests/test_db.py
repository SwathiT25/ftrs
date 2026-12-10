import psycopg
import pytest

from tmc import db


@pytest.mark.live_db
def test_fetch_allows_literal_percent_without_params(dsn):
    rows = db.fetch(dsn, "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'pg_cat%'")
    assert rows and rows[0]["nspname"] == "pg_catalog"


@pytest.mark.live_db
def test_read_only_connection_rejects_writes(dsn):
    with db.read_only(dsn) as conn, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        with conn.cursor() as cur:
            cur.execute("CREATE TEMP TABLE should_fail (x int)")


@pytest.mark.live_db
def test_server_info_has_no_password(dsn):
    info = db.server_info(dsn)
    assert info["db"] and info["usr"]
    assert "password" not in str(info).lower()
