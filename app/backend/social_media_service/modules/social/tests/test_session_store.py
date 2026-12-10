"""Tests for the revamped session store: the citation field fix and
owner-scoping added on top of the legacy app/session_store.py behavior
(see infrastructure/session_store.py's module comments for both).
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from social_media_service.modules.social.infrastructure.session_store import (
    SessionOwnershipError,
    SessionStore,
)


def _mock_cursor(mock_fetchall=None, mock_fetchone=None):
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchall = MagicMock(return_value=mock_fetchall or [])
    if callable(mock_fetchone):
        cur.fetchone.side_effect = mock_fetchone
    else:
        cur.fetchone.return_value = mock_fetchone
    cur.execute = MagicMock()
    return cur


def _mock_pool_with_sequence(initial_seq=0, owner_row=None, expect_owner_check=False):
    """Simulates record_turn's cursor call sequence:
      [_assert_owner: SELECT owner_id]  (only when the test's record_turn call
                                          actually passes owner_id -
                                          expect_owner_check must match that)
      INSERT INTO social_sessions ... (execute)
      SELECT ... FOR UPDATE (execute, fetchone -> {"session_id": "sid"})
      SELECT COALESCE(MAX(seq)+1) (execute, fetchone -> {"next_sequence": seq})
      INSERT INTO social_turns / social_turn_outcomes / citations / quotes
    """
    call_count = [0]
    offset = 1 if expect_owner_check else 0

    def fetchone_side():
        call_count[0] += 1
        n = call_count[0]
        if expect_owner_check and n == 1:
            return owner_row
        elif n == 1 + offset:
            return {"session_id": "sid"}
        elif n == 2 + offset:
            return {"next_sequence": initial_seq}
        return None

    cur = _mock_cursor(mock_fetchone=fetchone_side)
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    conn.rollback = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur


class TestCitationFidelity:
    """record_turn/get_turn_citations use Citation's real field names."""

    def test_record_turn_persists_real_citation_fields(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(1, owner_row=None)
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        store = SessionStore()
        citations = [{
            "platform": "twitter", "pk": "123", "url": "http://example.com",
            "author": "alice", "timestamp": "2026-01-01T00:00:00Z",
            "quote_or_summary": "a real quote",
        }]
        store.record_turn("sid", "Q", "A", citations=citations)
        assert conn.commit.call_count == 1
        execs = cur.execute.call_args_list
        cit_inserts = [c for c in execs if "social_citations" in c[0][0]]
        assert len(cit_inserts) == 1
        sql, params = cit_inserts[0][0]
        assert "pk" in sql and "author" in sql and "quote_or_summary" in sql
        # pk, author, timestamp, quote_or_summary land in the modern columns —
        # not dropped the way the legacy id/title/snippet read did.
        assert "123" in params
        assert "alice" in params
        assert "a real quote" in params

    def test_get_turn_citations_returns_modern_shape(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        cur.fetchall.return_value = [{
            "platform": "twitter", "pk": "123", "url": "http://example.com",
            "author": "alice", "timestamp": "2026-01-01T00:00:00Z",
            "quote_or_summary": "a real quote",
        }]
        citations = SessionStore().get_turn_citations("sid", "T1")
        assert citations == [{
            "platform": "twitter", "pk": "123", "url": "http://example.com",
            "author": "alice", "timestamp": "2026-01-01T00:00:00Z",
            "quote_or_summary": "a real quote",
        }]


class TestSessionOwnership:
    """record_turn/get_* raise SessionOwnershipError for a mismatched owner."""

    def test_record_turn_raises_when_owner_mismatches(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(
            1, owner_row={"owner_id": "user-A"}, expect_owner_check=True
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        store = SessionStore()
        with pytest.raises(SessionOwnershipError):
            store.record_turn("sid", "Q", "A", owner_id="user-B")
        # Ownership must be checked before any write in this transaction.
        insert_calls = [
            c for c in cur.execute.call_args_list if "INSERT INTO social_turns" in c[0][0]
        ]
        assert insert_calls == []

    def test_record_turn_allows_matching_owner(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(
            1, owner_row={"owner_id": "user-A"}, expect_owner_check=True
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        store = SessionStore()
        tid = store.record_turn("sid", "Q", "A", owner_id="user-A")
        assert tid == "T1"
        assert conn.commit.call_count == 1

    def test_record_turn_allows_unowned_session_with_no_owner_id_given(self, monkeypatch):
        """Calling without owner_id (e.g. a dev/no-auth path) never raises —
        SessionOwnershipError only fires when the caller actually asserts an
        identity that conflicts with the recorded one."""
        mock_pool, conn, cur = _mock_pool_with_sequence(1, owner_row={"owner_id": "user-A"})
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        store = SessionStore()
        tid = store.record_turn("sid", "Q", "A")
        assert tid == "T1"

    def test_get_history_raises_when_owner_mismatches(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._pool",
            mock_pool,
        )
        monkeypatch.setattr(
            "social_media_service.modules.social.infrastructure.session_store._get_pool",
            lambda: mock_pool,
        )
        cur.fetchone.side_effect = None
        cur.fetchone.return_value = {"owner_id": "user-A"}
        store = SessionStore()
        with pytest.raises(SessionOwnershipError):
            store.get_history("sid", owner_id="user-B")
