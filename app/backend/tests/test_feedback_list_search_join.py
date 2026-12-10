"""Paginated feedback list must JOIN modules when search filters on m.name."""

from __future__ import annotations

from contextlib import contextmanager


class RecordingCursor:
    def __init__(self):
        self.queries: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.queries.append(query)

    def fetchone(self):
        return {"n": 0}

    def fetchall(self):
        return []


class RecordingConnection:
    def __init__(self):
        self.cursor_obj = RecordingCursor()

    def cursor(self, **_kwargs):
        return self.cursor_obj


def test_paginated_search_count_and_id_sql_join_modules(monkeypatch):
    from feedback_backend import customer_store

    conn = RecordingConnection()

    @contextmanager
    def fake_connection():
        yield conn

    monkeypatch.setattr(customer_store, "connection", fake_connection)
    monkeypatch.setattr(customer_store, "_decorate_items", lambda *_a, **_k: [])
    monkeypatch.setattr(customer_store, "_known_status_names", lambda *_a, **_k: [])

    admin = {"id": 1, "role": "admin", "username": "tester"}
    result = customer_store.list_items(
        admin,
        view="vendor",
        search="Maldives",
        page=1,
        page_size=5,
        sort="serial_no",
        order="desc",
    )

    assert result["total"] == 0
    assert result["items"] == []
    assert len(conn.cursor_obj.queries) >= 2

    count_sql = conn.cursor_obj.queries[0]
    id_sql = conn.cursor_obj.queries[1]
    assert "JOIN feedback_modules m" in count_sql
    assert "JOIN feedback_modules m" in id_sql
    assert "m.name" in count_sql
    assert "COALESCE(m.name, '') ILIKE" in count_sql


def test_paginated_list_without_search_still_joins_modules(monkeypatch):
    from feedback_backend import customer_store

    conn = RecordingConnection()

    @contextmanager
    def fake_connection():
        yield conn

    monkeypatch.setattr(customer_store, "connection", fake_connection)
    monkeypatch.setattr(customer_store, "_decorate_items", lambda *_a, **_k: [])

    admin = {"id": 1, "role": "admin", "username": "tester"}
    customer_store.list_items(
        admin,
        view="vendor",
        page=1,
        page_size=5,
        sort="module",
        order="asc",
    )

    count_sql = conn.cursor_obj.queries[0]
    id_sql = conn.cursor_obj.queries[1]
    assert "JOIN feedback_modules m" in count_sql
    assert "JOIN feedback_modules m" in id_sql
