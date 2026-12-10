"""The flight-user importer may add people, but must not overwrite an existing account unless explicitly allowed."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auth import user_store as us  # noqa: E402


class _FlightCursor:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return self.rows


class _FlightConn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self, **kw):
        return _FlightCursor(self.rows)

    def close(self):
        pass


class _NewsCursor:
    def __init__(self, existing):
        self.existing = existing
        self.sql = []
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self._last = self.existing if sql.lstrip().upper().startswith("SELECT ID, USERNAME") else None

    def fetchone(self):
        return self._last


class _NewsConn:
    def __init__(self, cur):
        self.cur = cur

    def cursor(self, **kw):
        return self.cur

    def commit(self):
        pass


def _run(monkeypatch, *, existing, allow=None):
    flight_rows = [{"email": "pilot@example.org", "full_name": "Pilot", "role": "admin", "is_active": True,
                    "password_hash": "ab" * 32, "salt": "cd" * 8}]
    cur = _NewsCursor(existing)
    monkeypatch.setattr(us, "_fortress_pg_dsn_kwargs", lambda: {"host": "x"})
    monkeypatch.setattr(us.psycopg2, "connect", lambda **k: _FlightConn(flight_rows))
    monkeypatch.setattr(us, "_get_pool", lambda: object())
    monkeypatch.setattr(us, "_acquire", lambda pool: _NewsConn(cur))
    monkeypatch.setattr(us, "_release", lambda pool, conn: None)
    if allow is None:
        monkeypatch.delenv("FLIGHT_USER_IMPORT_UPDATE_EXISTING", raising=False)
    else:
        monkeypatch.setenv("FLIGHT_USER_IMPORT_UPDATE_EXISTING", allow)
    us.ingest_flight_users()
    return [s for s in cur.sql if s.lstrip().upper().startswith(("UPDATE", "INSERT"))]


def test_existing_account_is_not_overwritten_by_default(monkeypatch):
    writes = _run(monkeypatch, existing={"id": 1, "username": "pilot@example.org", "email": "pilot@example.org"})
    assert not any(w.lstrip().upper().startswith("UPDATE") for w in writes)


def test_existing_account_is_updated_only_when_explicitly_allowed(monkeypatch):
    writes = _run(monkeypatch, existing={"id": 1, "username": "pilot@example.org", "email": "pilot@example.org"}, allow="true")
    assert any(w.lstrip().upper().startswith("UPDATE app_users SET password_hash".upper()) for w in writes)


def test_missing_accounts_are_still_added(monkeypatch):
    writes = _run(monkeypatch, existing=None)
    assert any(w.lstrip().upper().startswith("INSERT INTO APP_USERS") for w in writes)
