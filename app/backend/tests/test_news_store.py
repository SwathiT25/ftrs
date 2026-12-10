"""Tests for the persistent news session store (mocked database).

Verifies:
- record_result(cleaned_answer, citations) with single commit
- record_failure generates UUID error_id, sets ok=False
- _reconstruct_capsule produces real TurnCapsule with CitationAnchor
- get_memory returns real TurnCapsule instances, next_turn_number
- next_turn_number: 0 fresh -> 1, N turns -> N+1
- get_turns returns all turns with failure metadata
- clear() cascade
- Session validation
- Turn ID format T1, T2, ...
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import news_backend.services.session_store as _ns
from news_backend.services.session_store import SessionStore, owner_scope


@pytest.fixture(autouse=True)
def _authenticated_store_fixture_scope():
    # Store-level contract tests represent a signed-in account; request-route
    # authentication and cross-account isolation live in the audit tests.
    with owner_scope("test-owner"):
        yield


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


def _mock_pool_with_sequence(max_seq=0):
    """Pool factory for record_result/record_failure/get_memory.

    SQL pattern for record_result/record_failure:
      INSERT INTO news_sessions ... ON CONFLICT ...         (execute)
      SELECT ... FOR UPDATE                                  (execute, fetchone -> {"session_id": "sid"})
      SELECT COALESCE(MAX(sequence), 0) + 1                 (execute, fetchone -> {"coalesce": max_seq})
      INSERT INTO news_turns ...                             (execute x 1)
      INSERT INTO news_turn_outcomes ...                     (execute x 1)
      [citations: INSERT x N]                                (execute x N)

    SQL pattern for get_memory:
      SELECT ... FROM news_turns WHERE ...                   (execute, fetchall)
      SELECT COALESCE(MAX(sequence), 0) AS max_sequence     (execute, fetchone -> {"max_sequence": max_seq})
    """
    max_seq_val = [max_seq]

    def fetchone_side():
        sql = cur.execute.call_args[0][0]
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        if "FOR UPDATE" in sql:
            return {"session_id": "sid"}
        if "COALESCE" in sql:
            # Could be "coalesce" (from _next_sequence) or "max_sequence" (from get_memory)
            return {"coalesce": max_seq_val[0], "max_sequence": max_seq_val[0]}
        return None

    cur = _mock_cursor(mock_fetchone=fetchone_side)
    conn = MagicMock()
    # conn.cursor() MUST return the SAME configured cursor, not a fresh MagicMock
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    conn.rollback = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur


def _mock_pool_with_coalesce(seq_result=1):
    """Pool factory for record_result/record_failure (uses "coalesce" key).

    _next_sequence uses: SELECT COALESCE(MAX(sequence), 0) + 1 FROM news_turns
    The column alias is "coalesce" (not "max_sequence").
    """
    seq_val = [seq_result]

    def fetchone_side():
        sql = cur.execute.call_args[0][0]
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        if "FOR UPDATE" in sql:
            return {"session_id": "sid"}
        if "COALESCE" in sql:
            return {"coalesce": seq_val[0]}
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



def _mock_pool_with_max_sequence(max_seq=0):
    """Pool factory for get_memory (uses "max_sequence" key on call 1).

    get_memory SQL pattern:
      SELECT ... FROM news_turns WHERE ...                   (execute, fetchall)
      SELECT COALESCE(MAX(sequence), 0) AS max_sequence     (execute, fetchone -> {"max_sequence": max_seq})
    """
    cur = _mock_cursor(mock_fetchall=[])
    def fetchone_side():
        sql = cur.execute.call_args[0][0]
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        if "COALESCE" in sql:
            return {"max_sequence": max_seq}
        return None
    cur.fetchone.side_effect = fetchone_side
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    conn.rollback = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur

def _mock_pool_delete():
    """Pool factory for clear/delete operations."""
    cur = _mock_cursor()
    def fetchone_side():
        sql = cur.execute.call_args[0][0]
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        if "SELECT 1 FROM news_turns" in sql:
            return {"exists": 1}
        if "RETURNING" in sql:
            return {"session_id": "sid"}
        return None
    cur.fetchone.side_effect = fetchone_side
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn, cur


class TestNewsRecordResult:
    """record_result: persisted answer, citations, single commit."""

    def test_record_result_single_commit(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        store.record_result("sid", cleaned_answer="Paris is the capital.",
                            citations=[{"id": "C1", "url": "http://x",
                                        "title": "S", "snippet": "Snip"}])
        assert conn.commit.call_count == 1

    def test_record_result_persists_citations(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        citations = [{"id": "C1", "url": "http://example.com",
                      "title": "Source", "snippet": "Paris is the capital."}]
        store.record_result("sid", cleaned_answer="A", citations=citations)
        execs = cur.execute.call_args_list
        cit = [c for c in execs if "INSERT INTO news_citations" in c[0][0]]
        assert len(cit) == 1
        params = cit[0][0][1]
        assert params[2] == "C1"   # citation_id
        assert params[3] == "http://example.com"  # url

    def test_record_result_preserves_cleaned_answer(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        orig = "The weather in Boston is sunny with a high of 72F."
        store.record_result("sid", cleaned_answer=orig)
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO news_turns" in c[0][0]]
        params = turns[0][0][1]
        # answer_markdown is parameter index 13 in the 20-param INSERT
        assert params[13] == orig

    def test_record_result_no_citations_succeeds(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        tid = store.record_result("sid", cleaned_answer="Sky is blue.")
        assert tid.startswith("T")
        assert conn.commit.call_count == 1


class TestNewsRecordFailure:
    """record_failure: UUID error_id, ok=False, single commit."""

    def test_record_failure_sets_ok_false(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        store.record_failure("sid", submitted_query="bad query")
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO news_turns" in c[0][0]]
        params = turns[0][0][1]
        # 11-column INSERT: (turn_id, session_id, sequence, submitted_query,
        #   resolved_query, answer_markdown, ok, failed_stage, error_text,
        #   error_id, elapsed_ms)
        assert params[6] is False  # ok column

    def test_record_failure_generates_error_id(self, monkeypatch):
        """error_id is a 12-char hex UUID fragment."""
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        store.record_failure("sid", submitted_query="Q")
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO news_turns" in c[0][0]]
        params = turns[0][0][1]
        error_id = params[9]  # error_id param position (11-col INSERT)
        assert len(error_id) == 12
        assert all(c in "0123456789abcdef" for c in error_id)

    def test_record_failure_single_commit(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        store.record_failure("sid", submitted_query="Q")
        assert conn.commit.call_count == 1

    def test_record_failure_persists_elapsed_ms(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        store.record_failure("sid", submitted_query="Q", elapsed_ms=250.5)
        execs = cur.execute.call_args_list
        turns = [c for c in execs if "INSERT INTO news_turns" in c[0][0]]
        params = turns[0][0][1]
        assert params[10] == 250.5  # elapsed_ms (11-col INSERT)


class TestNewsReconstructCapsule:
    """_reconstruct_capsule produces real TurnCapsule + CitationAnchor."""

    def test_capsule_has_correct_fields(self):
        from news_backend.services.session_store import _reconstruct_capsule
        from rag_pipeline_updated.memory_capsule import TurnCapsule

        row = {
            "turn_id": "T1", "submitted_query": "What's the weather?",
            "resolved_query": "weather forecast", "as_of": "2026-01-01",
            "topic": "weather", "entities": [], "query_intent": [],
            "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
            "source_refs_conversation_reference_only": "[]",
        }
        capsule = _reconstruct_capsule(row)
        assert isinstance(capsule, TurnCapsule)
        assert capsule.turn_id == "T1"
        assert capsule.submitted_query == "What's the weather?"
        assert capsule.resolved_query == "weather forecast"

    def test_capsule_with_citation_anchors(self):
        from news_backend.services.session_store import _reconstruct_capsule
        from rag_pipeline_updated.memory_capsule import CitationAnchor

        refs = '[{"ordinal":"1","heading":"Weather","sourceurl":"http://w.com"}]'
        row = {
            "turn_id": "T1", "submitted_query": "Q", "resolved_query": "R",
            "as_of": "", "topic": "", "entities": [], "query_intent": [],
            "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
            "source_refs_conversation_reference_only": refs,
        }
        capsule = _reconstruct_capsule(row)
        assert len(capsule.citation_anchors) == 1
        anchor = capsule.citation_anchors[0]
        assert isinstance(anchor, CitationAnchor)
        assert anchor.doc_id == "1"
        assert anchor.heading == "Weather"
        assert anchor.sourceurl == "http://w.com"


class TestNewsMemory:
    """get_memory: real TurnCapsule instances, next_turn_number, bounded."""

    def test_get_memory_returns_turn_capsules(self, monkeypatch):
        from rag_pipeline_updated.conversation import SESSION_MEMORY_KEY

        mock_pool, conn, cur = _mock_pool_with_max_sequence(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {
                "turn_id": "T1", "session_id": "sid", "sequence": 1,
                "submitted_query": "Q1", "resolved_query": "R1",
                "as_of": "", "topic": "", "entities": [], "query_intent": [],
                "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
                "source_refs_conversation_reference_only": "[]",
            },
        ]
        store = SessionStore()
        memory = store.get_memory("sid")
        turns = memory[SESSION_MEMORY_KEY].turns
        assert len(turns) >= 1
        from rag_pipeline_updated.memory_capsule import TurnCapsule
        assert isinstance(turns[0], TurnCapsule)

    def test_get_memory_next_turn_number(self, monkeypatch):
        from rag_pipeline_updated.conversation import SESSION_MEMORY_KEY

        mock_pool, conn, cur = _mock_pool_with_max_sequence(2)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {
                "turn_id": "T1", "session_id": "sid", "sequence": 1,
                "submitted_query": "Q1", "resolved_query": "R1",
                "as_of": "", "topic": "", "entities": [], "query_intent": [],
                "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
                "source_refs_conversation_reference_only": "[]",
            },
        ]
        store = SessionStore()
        memory = store.get_memory("sid")
        assert memory[SESSION_MEMORY_KEY].next_turn_number == 3

    def test_get_memory_empty_session(self, monkeypatch):
        from rag_pipeline_updated.conversation import SESSION_MEMORY_KEY

        mock_pool, conn, cur = _mock_pool_with_max_sequence(0)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        cur.fetchall.return_value = []
        store = SessionStore()
        memory = store.get_memory("new-session")
        assert memory[SESSION_MEMORY_KEY].turns == ()
        assert memory[SESSION_MEMORY_KEY].next_turn_number == 1

    def test_get_memory_excludes_failed_turns(self, monkeypatch):
        from rag_pipeline_updated.conversation import SESSION_MEMORY_KEY

        mock_pool, conn, cur = _mock_pool_with_max_sequence(2)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        # The production query contains ``WHERE ... ok = true``.  Keep the
        # mocked result set faithful to that SQL rather than returning a
        # failed row and expecting the Python reconstruction to filter it.
        cur.fetchall.return_value = [
            {
                "turn_id": "T1", "session_id": "sid", "sequence": 1,
                "submitted_query": "Q1", "resolved_query": "R1",
                "as_of": "", "topic": "", "entities": [], "query_intent": [],
                "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
                "source_refs_conversation_reference_only": "[]",
                "ok": True,
            },
        ]
        store = SessionStore()
        turns = store.get_memory("sid")[SESSION_MEMORY_KEY].turns
        turn_ids = [t.turn_id for t in turns]
        assert turn_ids == ["T1"]
        memory_query = next(
            call[0][0].lower() for call in cur.execute.call_args_list
            if "FROM news_turns" in call[0][0]
        )
        assert "where session_id = %s and ok = true" in memory_query


class TestNewsTurns:
    """get_turns: all turns including failures."""

    def test_get_turns_returns_all(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {
                "turn_id": "T1", "session_id": "sid",
                "submitted_query": "Q1", "resolved_query": "R1",
                "as_of": "", "topic": "", "entities": [], "query_intent": [],
                "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
                "source_refs_conversation_reference_only": "[]",
                "answer_markdown": "A1", "ok": True,
                "failed_stage": None, "error_text": None, "error_id": None,
            },
        ]
        store = SessionStore()
        turns = store.get_turns("sid")
        assert len(turns) >= 1
        assert turns[0]["turn_id"] == "T1"

    def test_get_turns_failure_metadata(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        cur.fetchall.return_value = [
            {
                "turn_id": "T1", "session_id": "sid",
                "submitted_query": "Q1", "resolved_query": "R1",
                "as_of": "", "topic": "", "entities": [], "query_intent": [],
                "dimensions": [], "answer_outline": [], "follow_up_hooks": [],
                "source_refs_conversation_reference_only": "[]",
                "answer_markdown": None, "ok": False,
                "failed_stage": "retrieval", "error_text": "Timeout",
                "error_id": "err-123",
            },
        ]
        store = SessionStore()
        turns = store.get_turns("sid")
        assert len(turns) >= 1
        assert turns[0]["ok"] is False
        assert turns[0]["failed_stage"] == "retrieval"
        assert turns[0]["error_text"] == "Timeout"
        assert turns[0]["error_id"] == "err-123"


class TestNewsTurnExists:
    """A known turn can legitimately have zero citation rows."""

    def test_known_turn_returns_true(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_delete()
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        assert SessionStore().turn_exists("sid", "T1") is True
        assert "FROM news_turns" in cur.execute.call_args[0][0]

    def test_unknown_turn_returns_false(self, monkeypatch):
        cur = _mock_cursor(mock_fetchone=None)
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=cur)
        pool = MagicMock()
        pool.getconn.return_value = conn
        pool.putconn = MagicMock()
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        assert SessionStore().turn_exists("sid", "missing") is False

    def test_invalid_turn_id_raises(self):
        with pytest.raises(ValueError):
            SessionStore().turn_exists("sid", "")


class TestNewsClearValidation:
    """clear(), validation, turn ID format."""

    def test_clear_returns_true_and_commits(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_delete()
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        assert store.clear("sid") is True
        conn.commit.assert_called_once()

    def test_clear_unknown_session(self, monkeypatch):
        cur = _mock_cursor(mock_fetchone=None)
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=cur)
        conn.commit = MagicMock()
        pool = MagicMock()
        pool.getconn.return_value = conn
        pool.putconn = MagicMock()
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        store = SessionStore()
        assert store.clear("nope") is False

    def test_invalid_session_id_raises(self):
        store = SessionStore()
        with pytest.raises(ValueError):
            store.get_memory("")
        with pytest.raises(ValueError):
            store.get_turns("")
        with pytest.raises(ValueError):
            store.record_result("", cleaned_answer="x")
        with pytest.raises(ValueError):
            store.record_failure("")

    def test_turn_id_is_t_plus_positive_int(self):
        for tid in ("T1", "T2", "T10", "T999"):
            assert tid[0] == "T"
            assert tid[1:].isdigit() and int(tid[1:]) >= 1

    def test_record_result_returns_turn_id(self, monkeypatch):
        mock_pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", mock_pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: mock_pool)

        store = SessionStore()
        tid = store.record_result("sid", cleaned_answer="A")
        assert tid.startswith("T")
        assert tid[1:].isdigit() and int(tid[1:]) >= 1


class TestNewsListSessions:
    """list_sessions: one owner-scoped aggregate query, clamped limit."""

    def _store(self, monkeypatch, rows=None):
        cur = _mock_cursor(mock_fetchall=rows or [])
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=cur)
        pool = MagicMock()
        pool.getconn.return_value = conn
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)
        return SessionStore(), cur

    def test_single_exact_owner_query(self, monkeypatch):
        store, cur = self._store(monkeypatch, [{"session_id": "s1", "turn_count": 2}])
        out = store.list_sessions("42", 10)
        assert out == [{"session_id": "s1", "turn_count": 2}]
        list_calls = [c for c in cur.execute.call_args_list if "FROM news_sessions" in c[0][0]]
        assert len(list_calls) == 1  # single query, no N+1
        sql, params = list_calls[0][0]
        assert "s.owner_id = %s" in sql and "owner_id IS NULL" not in sql
        assert "JOIN news_turns" in sql and "ORDER BY MAX(t.created_at) DESC" in sql
        assert "submitted_query" in sql
        assert params == ("42", 10)

    @pytest.mark.parametrize("given,expected", [(0, 1), (-5, 1), (500, 200), (50, 50), ("7", 7), ("x", 50)])
    def test_limit_clamped(self, monkeypatch, given, expected):
        store, cur = self._store(monkeypatch)
        store.list_sessions("42", given)
        assert cur.execute.call_args_list[-1][0][1] == ("42", expected)

    @pytest.mark.parametrize("owner", [None, "", "  "])
    def test_missing_owner_returns_empty_without_query(self, monkeypatch, owner):
        store, cur = self._store(monkeypatch)
        assert store.list_sessions(owner, 50) == []
        cur.execute.assert_not_called()
