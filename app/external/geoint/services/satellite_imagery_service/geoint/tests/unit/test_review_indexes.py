"""Reopening or rejecting a reviewed sample must not break the database (DuckDB cannot update an indexed column reliably)."""
from __future__ import annotations

import duckdb
import pytest

from geoint.modules.medium_resolution.store import schema


def _database(tmp_path):
    conn = duckdb.connect(str(tmp_path / "ops.duckdb"))
    conn.execute("CREATE TABLE monitoring_corrections (correction_id VARCHAR PRIMARY KEY, sample_id VARCHAR NOT NULL UNIQUE, change_run_id VARCHAR, "
                 "file_id VARCHAR, status VARCHAR NOT NULL, reviewed_at TIMESTAMP)")
    conn.execute("CREATE TABLE monitoring_approved_results (approved_result_id VARCHAR PRIMARY KEY, sample_id VARCHAR NOT NULL UNIQUE, change_run_id VARCHAR, "
                 "file_id VARCHAR, kind VARCHAR, side VARCHAR, status VARCHAR NOT NULL, approved_at TIMESTAMP)")
    # the indexes an older database carries: they contain the columns that change
    conn.execute("CREATE INDEX idx_monitoring_corrections_run ON monitoring_corrections(change_run_id, status, reviewed_at)")
    conn.execute("CREATE INDEX idx_monitoring_corrections_file ON monitoring_corrections(file_id, status, reviewed_at)")
    conn.execute("CREATE INDEX idx_monitoring_approved_results_run ON monitoring_approved_results(change_run_id, kind, side, status, approved_at)")
    conn.execute("CREATE INDEX idx_monitoring_approved_results_file ON monitoring_approved_results(file_id, kind, side, status, approved_at)")
    conn.execute("INSERT INTO monitoring_corrections VALUES ('s1', 's1', 'run1', NULL, 'submitted', now())")
    conn.execute("INSERT INTO monitoring_approved_results VALUES ('s1', 's1', 'run1', NULL, 'change', NULL, 'approved', now())")
    return conn


def test_old_indexes_are_rebuilt_without_the_columns_that_change(tmp_path):
    conn = _database(tmp_path)
    schema._slim_review_indexes(conn)
    sql = {r[0]: r[1] for r in conn.execute("SELECT index_name, sql FROM duckdb_indexes() WHERE index_name LIKE 'idx_monitoring_%'").fetchall()}
    assert len(sql) == 4 and not any("status" in v or "_at" in v for v in sql.values())
    for i in range(6):                                    # approve / reopen / reject, back and forth, as the review page does
        status = ("approved", "submitted", "rejected")[i % 3]
        conn.execute("UPDATE monitoring_corrections SET status = ?, reviewed_at = now() WHERE sample_id = 's1'", [status])
        conn.execute("UPDATE monitoring_approved_results SET status = ?, approved_at = now() WHERE sample_id = 's1'", [status])
        conn.execute("INSERT INTO monitoring_corrections SELECT * FROM monitoring_corrections WHERE sample_id = 's1' "
                     "ON CONFLICT (sample_id) DO UPDATE SET status = excluded.status, reviewed_at = now()")
    conn.execute("CHECKPOINT")
    assert conn.execute("SELECT count(*) FROM monitoring_corrections").fetchone()[0] == 1


def test_running_it_again_changes_nothing(tmp_path):
    conn = _database(tmp_path)
    schema._slim_review_indexes(conn)
    before = conn.execute("SELECT index_name, sql FROM duckdb_indexes() ORDER BY 1").fetchall()
    schema._slim_review_indexes(conn)
    assert conn.execute("SELECT index_name, sql FROM duckdb_indexes() ORDER BY 1").fetchall() == before
