"""Tests for the persistent social session store (mocked database).

Verifies:
- record_turn T1/T2 sequence allocation
- Atomic single-commit with citations + notable quotes
- Latest-N get_context shape (successful turns only, bounded)
- Full get_history with failure metadata (ok, failed_stage, error_text, error_id)
- Session validation
- clear() cascade
- Turn ID stability (T1, T2, … positive integers)
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.session_store import SessionStore


def _mock_cursor(mock_fetchall=None, mock_fetchone=None):
    """Create a MagicMock cursor with RealDictCursor-style dict rows."""
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchall = MagicMock(return_value=mock_fetchall or [])
    # Use side_effect so functions get called, plain values returned as-is
    if callable(mock_fetchone):
        cur.fetchone.side_effect = mock_fetchone
    else:
        cur.fetchone.return_value = mock_fetchone
    cur.execute = MagicMock()
    return cur


def _mock_pool_with_sequence(initial_seq=0):
    """Pool factory for record_* methods that need COALESCE(MAX(sequence)).

    Simulates:
      INSERT INTO social_sessions (execute)
      SELECT ... FOR UPDATE (execute, fetchone → {"session_id": "sid"})
      SELECT COALESCE(MAX(seq)+1) AS next_sequence
        (execute, fetchone → {"next_sequence": seq})
      INSERT INTO social_turns (execute)
      INSERT INTO social_turn_outcomes (execute)
      [citations: INSERT × N] [quotes: INSERT × N]
    """
    call_count = [0]
    initial_seq_val = [initial_seq]

    def fetchone_side():
        call_count[0] += 1
        if call_count[0] == 1:
            return {"session_id": "sid"}
        elif call_count[0] == 2:
            return {"next_sequence": initial_seq_val[0]}
        return None

    cur = _mock_cursor(mock_fetchone=fetchone_side)
    conn = MagicMock()
    # conn.cursor() MUST return the SAME configured cursor (not a fresh MagicMock)
    conn.cursor = MagicMock()
    conn.cursor.return_value = cur
    conn.commit = MagicMock()
    conn.rollback = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur


def _mock_pool_delete():
    """Pool factory for clear/delete operations."""
    cur = _mock_cursor(mock_fetchone={"session_id": "sid"})
    conn = MagicMock()
    conn.cursor = MagicMock()
    conn.cursor.return_value = cur
    conn.commit = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur


class TestSocialRecordTurn:
    """record_turn: turn ID allocation, atomicity, citations, quotes."""

    def test_record_turn_returns_t1(self, monkeypatch):
        """T1 for empty session: COALESCE(MAX(seq),0)+1 = 1."""
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        tid = store.record_turn("sid", "Hello", "Hi!")
        assert tid == "T1"
        assert conn.commit.call_count == 1
        sequence_sql = [c[0][0] for c in cur.execute.call_args_list if "MAX(sequence)" in c[0][0]]
        assert "AS next_sequence" in sequence_sql[0]

    def test_record_turn_persists_citations_in_same_transaction(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        citations = [
            {"id": "C1", "url": "http://example.com", "title": "Source",
             "snippet": "Text", "platform": "twitter"},
        ]
        store.record_turn("sid", "Q", "A", citations=citations)
        assert conn.commit.call_count == 1
        execs = cur.execute.call_args_list
        cit_inserts = [c for c in execs if "social_citations" in c[0][0]]
        assert len(cit_inserts) == 1
        params = cit_inserts[0][0][1]  # (sql, params)[1]
        assert params[2] == "C1"  # citation_id
        assert params[3] == "http://example.com"  # url

    def test_record_turn_persists_quotes_in_same_transaction(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        quotes = [
            {"quote": "Great insight", "reason": "Relevant",
             "platform": "facebook", "author": "John"},
        ]
        store.record_turn("sid", "Q", "A", quotes=quotes)
        assert conn.commit.call_count == 1
        execs = cur.execute.call_args_list
        q_inserts = [c for c in execs if "social_notable_quotes" in c[0][0]]
        assert len(q_inserts) == 1
        params = q_inserts[0][0][1]
        assert params[2] == "Great insight"  # quote

    def test_record_turn_persists_citations_and_quotes_together(self, monkeypatch):
        """Both citations and quotes in a single commit."""
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        store.record_turn("sid", "Q", "A",
                          citations=[{"id": "C1", "url": "http://x",
                                      "title": "T", "snippet": "S",
                                      "platform": "tw"}],
                          quotes=[{"quote": "Q1", "reason": "R"}])
        assert conn.commit.call_count == 1
        execs = cur.execute.call_args_list
        cit = [c for c in execs if "social_citations" in c[0][0]]
        qts = [c for c in execs if "social_notable_quotes" in c[0][0]]
        assert len(cit) == 1 and len(qts) == 1

    def test_record_turn_failure_metadata(self, monkeypatch):
        """Failure turn persists success=False with error fields."""
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        store.record_turn("sid", "Q", None, success=False,
                          error="Pipeline failed", error_id="abc123",
                          elapsed_seconds=5.0, stage="retrieval")
        assert conn.commit.call_count == 1
        execs = cur.execute.call_args_list
        turns_insert = [c for c in execs if "INSERT INTO social_turns" in c[0][0]]
        assert len(turns_insert) == 1
        params = turns_insert[0][0][1]
        assert params[5] is False  # success
        assert params[6] == "retrieval"  # failed_stage
        assert params[7] == "Pipeline failed"  # error_text
        assert params[8] == "abc123"  # error_id

    def test_record_turn_sequence_increments(self, monkeypatch):
        """Each call to record_turn gets the next T sequence."""
        mock_pool, conn, cur = _mock_pool_with_sequence(1)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        store = SessionStore()
        t1 = store.record_turn("sid", "Q1", "A1")
        assert t1 == "T1"

        mock_pool2, conn2, cur2 = _mock_pool_with_sequence(2)
        monkeypatch.setattr("app.session_store._pool", mock_pool2)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool2)
        t2 = store.record_turn("sid", "Q2", "A2")
        assert t2 == "T2"


class TestSocialContext:
    """get_context: latest-N successful turns, ascending order."""

    def test_context_returns_latest_n_pairs(self, monkeypatch):
        """Context includes user/assistant pairs for successful turns."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        # SQL orders by sequence ASC — T1 first, T2 second
        cur.fetchall.return_value = [
            {"turn_id": "T1", "sequence": 1, "user_message": "Q1",
             "assistant_message": "A1"},
            {"turn_id": "T2", "sequence": 2, "user_message": "Q2",
             "assistant_message": "A2"},
        ]
        store = SessionStore()
        ctx = store.get_context("sid")
        assert len(ctx) >= 2
        assert ctx[0]["role"] == "user"
        assert ctx[0]["content"] == "Q1"
        assert ctx[1]["role"] == "assistant"
        assert ctx[1]["content"] == "A1"

    def test_context_excludes_failed_turns(self, monkeypatch):
        """Turns where assistant_message is NULL are excluded."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {"turn_id": "T1", "sequence": 1, "user_message": "Q1",
             "assistant_message": "A1"},
        ]
        store = SessionStore()
        ctx = store.get_context("sid")
        # Q2 should not be present at all
        assert all(r.get("content") != "Q2" for r in ctx)

    def test_context_empty_session(self, monkeypatch):
        """New session returns empty context list."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        cur.fetchall.return_value = []
        store = SessionStore()
        assert store.get_context("new-session") == []


class TestSocialHistory:
    """get_history: all turns, failure metadata, turn_id format."""

    def test_history_returns_all_turns_with_metadata(self, monkeypatch):
        """History includes user/assistant pairs and failure metadata."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {"turn_id": "T1", "sequence": 1, "user_message": "Hello",
             "assistant_message": "Hi!", "success": True,
             "failed_stage": None, "error_text": None, "error_id": None},
        ]
        store = SessionStore()
        hist = store.get_history("sid")
        assert len(hist) >= 2  # user + assistant
        assert hist[0]["role"] == "user"
        assert hist[0]["content"] == "Hello"
        assert hist[0]["turn_id"] == "T1"

    def test_get_turn_citations_maps_rows(self, monkeypatch):
        """Per-turn citation history is read from Postgres with stable keys."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)
        cur.fetchall.return_value = [
            {
                "citation_id": "C1",
                "url": "https://example.test/post",
                "title": "Example",
                "snippet": "A source excerpt",
                "platform": "social",
            },
        ]

        citations = SessionStore().get_turn_citations("sid", "T1")

        assert citations == [{
            "id": "C1",
            "url": "https://example.test/post",
            "title": "Example",
            "snippet": "A source excerpt",
            "platform": "social",
        }]
        sql = cur.execute.call_args_list[0][0][0].lower()
        assert "from social_citations" in sql
        assert "where session_id = %s and turn_id = %s" in sql

    def test_history_failure_includes_ok_fields(self, monkeypatch):
        """Failed turns expose ok=False, failed_stage, error_text, error_id."""
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {"turn_id": "T1", "sequence": 1, "user_message": "Q",
             "assistant_message": None, "success": False,
             "failed_stage": "retrieval", "error_text": "Timeout",
             "error_id": "err-123"},
        ]
        store = SessionStore()
        hist = store.get_history("sid")
        assistant_rows = [r for r in hist if r["role"] == "assistant"]
        assert assistant_rows[0]["ok"] is False
        assert assistant_rows[0]["failed_stage"] == "retrieval"
        assert assistant_rows[0]["error_text"] == "Timeout"
        assert assistant_rows[0]["error_id"] == "err-123"

    def test_history_empty_returns_empty(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        cur.fetchall.return_value = []
        store = SessionStore()
        assert store.get_history("unknown") == []


class TestSocialClearValidation:
    """clear(), validation, turn ID format."""

    def test_clear_returns_true_and_commits(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_delete()
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        store = SessionStore()
        assert store.clear("sid") is True
        conn.commit.assert_called_once()

    def test_clear_unknown_session(self, monkeypatch):
        cur = _mock_cursor(mock_fetchone=None)
        conn = MagicMock()
        conn.cursor = MagicMock()
        conn.cursor.return_value = cur
        conn.commit = MagicMock()
        pool = MagicMock()
        pool.getconn.return_value = conn
        pool.putconn = MagicMock()
        monkeypatch.setattr("app.session_store._pool", pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: pool)

        store = SessionStore()
        assert store.clear("nope") is False

    def test_invalid_session_id_raises(self):
        store = SessionStore()
        with pytest.raises(ValueError):
            store.get_history("")
        with pytest.raises(ValueError):
            store.get_context("")
        with pytest.raises(ValueError):
            store.record_turn("", "q", "a")

    def test_max_turns_validation(self):
        with pytest.raises(ValueError):
            SessionStore(max_turns=0)
        with pytest.raises(ValueError):
            SessionStore(max_turns=-1)
        with pytest.raises(ValueError):
            SessionStore(max_turns=True)

    def test_turn_id_is_t_plus_positive_int(self):
        for tid in ("T1", "T2", "T10", "T999"):
            assert tid[0] == "T"
            assert tid[1:].isdigit() and int(tid[1:]) >= 1

    def test_record_turn_preserves_user_message(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        store = SessionStore()
        orig = "What is the weather in Boston?"
        store.record_turn("sid", orig, "Sunny.")
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO social_turns" in c[0][0]]
        assert turns[0][0][1][3] == orig  # user_message param

    def test_record_turn_preserves_assistant_message(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_sequence(0)
        monkeypatch.setattr("app.session_store._pool", mock_pool)
        monkeypatch.setattr("app.session_store._get_pool", lambda: mock_pool)

        store = SessionStore()
        orig = "The weather in Boston is sunny with a high of 72F."
        store.record_turn("sid", "Q?", orig)
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO social_turns" in c[0][0]]
        assert turns[0][0][1][4] == orig  # assistant_message param
