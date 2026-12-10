"""The DuckDB access store: isolation inside a shared database, atomicity, concurrency, backup/restore."""
from __future__ import annotations

import threading

import pytest

from geoint.access.db import Store
from geoint.access.errors import AccessError
from geoint.platform.database import connect_duckdb


@pytest.fixture()
def shared_db(tmp_path):
    path = tmp_path / "shared.duckdb"
    with connect_duckdb(path, guarded=False) as conn:                      # the app's own (non-access) tables
        conn.execute("CREATE TABLE users (id INTEGER, note VARCHAR)")      # same name as an access table, other schema
        conn.execute("INSERT INTO users VALUES (1, 'warehouse')")
    return path


def test_access_tables_live_in_their_own_schema(shared_db):
    store = Store("duckdb", path=shared_db)
    assert store.migrate() >= 1
    with store.tx() as c:
        c.execute("INSERT INTO users (user_id, customer_id, email, full_name, created_at, updated_at) VALUES ('u1','c','a@b.co','A','t','t')")
    with store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM users") == 1
        assert c.scalar("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='access' AND table_name='audit_log'") == 1
    with connect_duckdb(shared_db, guarded=False) as conn:                 # the foreign table is untouched
        assert conn.execute("SELECT note FROM main.users").fetchall() == [("warehouse",)]
        assert conn.execute("SELECT COUNT(*) FROM access.users").fetchone()[0] == 1


def test_rollback_and_commit_on_failure(shared_db):
    store = Store("duckdb", path=shared_db)
    store.migrate()

    class Recorded(AccessError):
        commit_tx = True

    with pytest.raises(RuntimeError):
        with store.tx() as c:
            c.execute("INSERT INTO kv (key, value) VALUES ('a','1')")
            raise RuntimeError("boom")
    with store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM kv WHERE key='a'") == 0
    with pytest.raises(Recorded):
        with store.tx() as c:
            c.execute("INSERT INTO kv (key, value) VALUES ('b','1')")
            raise Recorded("recorded failure", code="x")
    with store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM kv WHERE key='b'") == 1


def test_nested_tx_joins_and_rowcounts(shared_db):
    store = Store("duckdb", path=shared_db)
    store.migrate()
    with store.tx() as outer:
        outer.execute("INSERT INTO kv (key, value) VALUES ('x','1')")
        with store.tx() as inner:
            assert inner is outer
            assert inner.execute("UPDATE kv SET value = '2' WHERE key = 'x'") == 1
            assert inner.execute("DELETE FROM kv WHERE key = 'nope'") == 0
    with store.read() as c:
        assert c.scalar("SELECT value FROM kv WHERE key='x'") == "2"


def test_threads_share_the_database_with_other_writers(shared_db):
    store = Store("duckdb", path=shared_db)
    store.migrate()
    errors: list[BaseException] = []

    def access_writer(n: int) -> None:
        try:
            for i in range(15):
                with store.tx() as c:
                    c.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (f"t{n}-{i}", "v"))
        except BaseException as exc:                                       # noqa: BLE001
            errors.append(exc)

    def warehouse_writer() -> None:
        try:
            for i in range(15):
                with connect_duckdb(shared_db, guarded=False) as conn:
                    conn.execute("INSERT INTO main.users VALUES (?, 'w')", [100 + i])
        except BaseException as exc:                                       # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=access_writer, args=(n,)) for n in range(6)] + [threading.Thread(target=warehouse_writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    with store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM kv") == 90
    with connect_duckdb(shared_db, guarded=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM main.users").fetchone()[0] == 16


def test_backup_and_restore_roundtrip(shared_db, tmp_path):
    store = Store("duckdb", path=shared_db)
    store.migrate()
    with store.tx() as c:
        c.execute("INSERT INTO kv (key, value) VALUES ('keep','1')")
    store.backup_to(tmp_path / "bk")
    assert (tmp_path / "bk" / "kv.parquet").is_file()
    with store.tx() as c:
        c.execute("DELETE FROM kv")
        c.execute("INSERT INTO kv (key, value) VALUES ('other','2')")
    assert store.restore_from(tmp_path / "bk") >= 1
    with store.read() as c:
        assert [r["key"] for r in c.query("SELECT key FROM kv")] == ["keep"]


def test_migrations_are_idempotent_and_drop_foreign_keys(shared_db):
    store = Store("duckdb", path=shared_db)
    v1 = store.migrate()
    assert store.migrate() == v1
    with store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM duckdb_constraints() WHERE constraint_type = 'FOREIGN KEY' AND schema_name = 'access'") == 0
