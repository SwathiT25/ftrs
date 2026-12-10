"""Offline tests for Meeting Notes staging + dry-run push-to-feedback.

These never touch live ``feedback_items``. The dry-run path is asserted to
roll back without inserting feedback rows.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date

import pytest

from feedback_backend import meeting_notes_store
from feedback_backend.customer_store import FeedbackError, MEETING_NOTE_SOURCE, _normalize_source


def test_normalize_source_accepts_meeting_notes():
    assert _normalize_source("meeting_notes") == MEETING_NOTE_SOURCE
    assert _normalize_source("meeting-note") == MEETING_NOTE_SOURCE
    assert _normalize_source("Meeting Notes") == MEETING_NOTE_SOURCE


def test_normalize_source_still_rejects_unknown():
    with pytest.raises(FeedbackError) as exc:
        _normalize_source("something_else")
    assert exc.value.status_code == 400


class FakeCursor:
    def __init__(self, notes, module=None, max_serial=100):
        self.notes = {int(n["id"]): dict(n) for n in notes}
        self.module = module or {"id": 1, "name": "Common Functionality", "status": "active"}
        self.max_serial = max_serial
        self.executed = []
        self._result = None
        self._results = []
        self.inserts_feedback_items = 0
        self.inserts_feedback_batches = 0
        self.note_updates = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, query, params=None):
        sql = " ".join(str(query).split())
        self.executed.append((sql, params))
        low = sql.lower()

        if "pg_advisory_xact_lock" in low:
            self._result = None
            return
        if "coalesce(max(serial_no)" in low and "feedback_items" in low:
            self._result = {"n": self.max_serial}
            return
        if "from feedback_meeting_notes" in low and "where n.id = any" in low:
            ids = list(params[0]) if params else []
            self._results = [self.notes[i] for i in ids if i in self.notes]
            self._result = None
            return
        if "from feedback_modules where id" in low:
            mid = int(params[0]) if params else None
            if mid == int(self.module["id"]):
                self._result = dict(self.module)
            else:
                self._result = None
            return
        if "lower(btrim(name)) = lower" in low or "insert into feedback_modules" in low:
            self._result = dict(self.module)
            return
        if "insert into feedback_batches" in low:
            self.inserts_feedback_batches += 1
            self._result = {"id": 900 + self.inserts_feedback_batches}
            return
        if "insert into feedback_items" in low:
            self.inserts_feedback_items += 1
            self._result = {"id": 800 + self.inserts_feedback_items}
            return
        if "update feedback_meeting_notes" in low and "status = 'pushed'" in low:
            self.note_updates.append(params)
            self._result = None
            return
        if "from feedback_meeting_note_images" in low:
            self._results = []
            self._result = None
            return
        self._result = None
        self._results = []

    def fetchone(self):
        return self._result

    def fetchall(self):
        return list(self._results)


class FakeConn:
    def __init__(self, cursor):
        self.cursor_obj = cursor
        self.rolled_back = False
        self.committed = False

    def cursor(self, **_kwargs):
        return self.cursor_obj

    def rollback(self):
        self.rolled_back = True

    def commit(self):
        self.committed = True


def test_push_dry_run_previews_serials_without_writing_feedback(monkeypatch):
    admin = {"id": 7, "role": "admin", "username": "admin", "full_name": "Admin"}
    notes = [
        {
            "id": 11,
            "note_date": date(2026, 10, 20),
            "description": "Discussed map lag",
            "given_by": "Alice",
            "deadline_date": None,
            "action_by_owner": "Bob",
            "module_id": 1,
            "status": "pending",
            "feedback_item_id": None,
            "module_name": "Common Functionality",
        },
        {
            "id": 12,
            "note_date": date(2026, 10, 21),
            "description": "Need export fix",
            "given_by": "Alice",
            "deadline_date": date(2026, 10, 30),
            "action_by_owner": None,
            "module_id": 1,
            "status": "pending",
            "feedback_item_id": None,
            "module_name": "Common Functionality",
        },
    ]
    cur = FakeCursor(notes, max_serial=250)
    conn = FakeConn(cur)

    @contextmanager
    def fake_connection():
        try:
            yield conn
            if not conn.rolled_back:
                conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(meeting_notes_store, "connection", fake_connection)
    monkeypatch.setattr(meeting_notes_store, "admin_store", type("A", (), {"audit": staticmethod(lambda *a, **k: None)})())

    result = meeting_notes_store.push_to_feedback(admin, [11, 12], dry_run=True)

    assert result["dry_run"] is True
    assert result["pushed"] is False
    assert result["count"] == 2
    assert result["items"][0]["serial_no"] == 251
    assert result["items"][1]["serial_no"] == 252
    assert result["items"][0]["source"] == MEETING_NOTE_SOURCE
    assert result["items"][0]["note_id"] == 11
    assert cur.inserts_feedback_items == 0
    assert cur.inserts_feedback_batches == 0
    assert cur.note_updates == []
    assert conn.rolled_back is True


def test_push_rejects_already_pushed(monkeypatch):
    admin = {"id": 7, "role": "admin", "username": "admin", "full_name": "Admin"}
    notes = [{
        "id": 5,
        "note_date": date.today(),
        "description": "Done",
        "given_by": "A",
        "deadline_date": None,
        "action_by_owner": None,
        "module_id": 1,
        "status": "pushed",
        "feedback_item_id": 99,
        "module_name": "Common Functionality",
    }]
    cur = FakeCursor(notes)
    conn = FakeConn(cur)

    @contextmanager
    def fake_connection():
        yield conn

    monkeypatch.setattr(meeting_notes_store, "connection", fake_connection)

    with pytest.raises(FeedbackError) as exc:
        meeting_notes_store.push_to_feedback(admin, [5], dry_run=True)
    assert exc.value.status_code == 400
    assert "Already pushed" in exc.value.detail
    assert cur.inserts_feedback_items == 0


def test_create_requires_description(monkeypatch):
    admin = {"id": 7, "role": "admin", "username": "admin", "full_name": "Admin"}
    with pytest.raises(FeedbackError) as exc:
        meeting_notes_store.create_note(admin, {"description": "   "})
    assert exc.value.status_code == 400
    assert "Description is required" in exc.value.detail


def test_ensure_meeting_name_blank_is_none():
    class Cur:
        def execute(self, *_a, **_k):
            raise AssertionError("blank meeting name must not hit the database")

        def fetchone(self):
            return None

    assert meeting_notes_store._ensure_meeting_name(Cur(), "   ", 1) is None


def test_ensure_meeting_name_rejects_too_long():
    class Cur:
        def execute(self, *_a, **_k):
            return None

        def fetchone(self):
            return None

    with pytest.raises(FeedbackError) as exc:
        meeting_notes_store._ensure_meeting_name(Cur(), "x" * 501, 1)
    assert exc.value.status_code == 400
    assert "too long" in exc.value.detail
