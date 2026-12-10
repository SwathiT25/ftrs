"""T44 (code half) coverage: stage-metrics persistence seam.

Verifies, entirely offline (no real Postgres, no live migration touched):
- build_stage_metrics_payload() shape (schema_version + RetrievalMetrics.to_dict())
- NullStageMetricsSink.record() is a genuine no-op
- PostgresStageMetricsSink fails loudly at construction when the
  news_turn_outcomes.stage_metrics column doesn't exist, succeeds when it does
- PostgresStageMetricsSink.record() persists via UPDATE + commit, and never
  propagates a failure
- SessionStore.record_result/record_failure call the sink strictly after the
  turn's own commit, with zero calls when the flag-off default (Null sink) is
  in effect or when result/result.evidence is absent -- matching the existing
  test_news_store.py mock-pool/cursor conventions
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import news_backend.services.session_store as _ns
from news_backend.services.session_store import SessionStore, owner_scope
from news_backend.services.stage_metrics import (
    NullStageMetricsSink,
    PostgresStageMetricsSink,
    STAGE_METRICS_SCHEMA_VERSION,
    build_stage_metrics_payload,
)
from rag_pipeline_updated.retrieval import RetrievalMetrics


def _mock_cursor(mock_fetchone=None):
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.execute = MagicMock()
    def fetchone():
        sql = cur.execute.call_args[0][0] if cur.execute.call_args else ""
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        return mock_fetchone
    cur.fetchone = MagicMock(side_effect=fetchone)
    return cur


@pytest.fixture(autouse=True)
def _authenticated_store_fixture_scope():
    with owner_scope("test-owner"):
        yield


def _mock_pool(cur):
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    conn.rollback = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn


class FakeStageMetricsSink:
    """In-memory spy sink for SessionStore integration tests."""

    def __init__(self):
        self.calls: list[dict] = []

    def record(self, *, session_id: str, turn_id: str, payload: dict) -> None:
        self.calls.append({"session_id": session_id, "turn_id": turn_id, "payload": payload})


# ===================================================================== #
# 1. build_stage_metrics_payload()
# ===================================================================== #


class TestBuildStageMetricsPayload:
    def test_includes_schema_version(self):
        payload = build_stage_metrics_payload(RetrievalMetrics())
        assert payload["schema_version"] == STAGE_METRICS_SCHEMA_VERSION

    def test_includes_every_to_dict_key(self):
        metrics = RetrievalMetrics()
        payload = build_stage_metrics_payload(metrics)
        for key, value in metrics.to_dict().items():
            assert payload[key] == value

    def test_schema_version_does_not_collide_with_a_metrics_field(self):
        # If RetrievalMetrics.to_dict() ever grows a "schema_version" key,
        # build_stage_metrics_payload's dict-merge would silently let the
        # metrics value win over the constant -- this pins today's contract
        # (no such key exists) so that collision would be caught here first.
        assert "schema_version" not in RetrievalMetrics().to_dict()


# ===================================================================== #
# 2. NullStageMetricsSink
# ===================================================================== #


class TestNullStageMetricsSink:
    def test_record_is_a_no_op(self):
        sink = NullStageMetricsSink()
        assert sink.record(session_id="sid", turn_id="T1", payload={"x": 1}) is None


# ===================================================================== #
# 3. PostgresStageMetricsSink
# ===================================================================== #


class TestPostgresStageMetricsSinkConstruction:
    def test_raises_when_column_missing(self):
        cur = _mock_cursor(mock_fetchone=None)
        pool, _conn = _mock_pool(cur)

        with pytest.raises(RuntimeError, match="stage_metrics.*does not exist"):
            PostgresStageMetricsSink(lambda: pool)

    def test_succeeds_when_column_exists(self):
        cur = _mock_cursor(mock_fetchone=(1,))
        pool, _conn = _mock_pool(cur)

        sink = PostgresStageMetricsSink(lambda: pool)
        assert sink is not None

    def test_construction_releases_the_connection(self):
        cur = _mock_cursor(mock_fetchone=(1,))
        pool, _conn = _mock_pool(cur)

        PostgresStageMetricsSink(lambda: pool)
        pool.putconn.assert_called_once()


class TestPostgresStageMetricsSinkRecord:
    def _sink(self, record_cur, record_conn):
        check_cur = _mock_cursor(mock_fetchone=(1,))
        check_pool, check_conn = _mock_pool(check_cur)
        sink = PostgresStageMetricsSink(lambda: check_pool)

        record_pool = MagicMock()
        record_pool.getconn.return_value = record_conn
        record_pool.putconn = MagicMock()
        sink._pool_factory = lambda: record_pool
        return sink, record_pool

    def test_record_executes_update_and_commits(self):
        cur = _mock_cursor()
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=cur)
        conn.commit = MagicMock()
        sink, record_pool = self._sink(cur, conn)

        sink.record(session_id="sid", turn_id="T1", payload={"schema_version": 1})

        conn.commit.assert_called_once()
        update_calls = [c for c in cur.execute.call_args_list if "UPDATE news_turn_outcomes" in c[0][0]]
        assert len(update_calls) == 1
        params = update_calls[0][0][1]
        assert params[1] == "sid"
        assert params[2] == "T1"
        record_pool.putconn.assert_called_once_with(conn)

    def test_record_failure_is_caught_and_does_not_propagate(self):
        cur = _mock_cursor()
        cur.execute.side_effect = RuntimeError("boom")
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=cur)
        conn.commit = MagicMock()
        sink, _record_pool = self._sink(cur, conn)

        # Must not raise.
        sink.record(session_id="sid", turn_id="T1", payload={})
        conn.commit.assert_not_called()


# ===================================================================== #
# 4. SessionStore integration (mirrors test_news_store.py's conventions)
# ===================================================================== #


def _mock_pool_with_coalesce(coalesce_val=1):
    call_count = [0]

    def fetchone_side():
        sql = cur.execute.call_args[0][0] if cur.execute.call_args else ""
        if "SELECT owner_id" in sql:
            return {"owner_id": "test-owner"}
        call_count[0] += 1
        if call_count[0] == 1:
            return {"session_id": "sid"}
        return {"coalesce": coalesce_val}

    cur = _mock_cursor()
    cur.fetchone = MagicMock(side_effect=fetchone_side)
    pool, conn = _mock_pool(cur)
    return pool, conn, cur


def _timed_result_with_evidence(*, ok: bool = True):
    from rag_pipeline_updated.app_support import StageTimings, TimedRunResult
    from rag_pipeline_updated.contracts import QueryPlan
    from rag_pipeline_updated.retrieval import EvidencePack

    metrics = RetrievalMetrics()
    plan = MagicMock(spec=QueryPlan)
    pack = MagicMock(spec=EvidencePack)
    pack.metrics = metrics
    pack.seeds = ()
    return TimedRunResult(ok=ok, plan=plan, evidence=pack, answer=None, timings=StageTimings())


class TestSessionStoreStageMetricsWiring:
    def test_record_result_calls_sink_after_commit_when_evidence_present(self, monkeypatch):
        pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        fake_sink = FakeStageMetricsSink()
        store = SessionStore(stage_metrics_sink=fake_sink)
        result = _timed_result_with_evidence()

        turn_id = store.record_result(
            "sid", cleaned_answer="A", result=result,
        )

        assert len(fake_sink.calls) == 1
        call = fake_sink.calls[0]
        assert call["session_id"] == "sid"
        assert call["turn_id"] == turn_id
        assert call["payload"]["schema_version"] == STAGE_METRICS_SCHEMA_VERSION

    def test_record_result_skips_sink_when_no_result_passed(self, monkeypatch):
        pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        fake_sink = FakeStageMetricsSink()
        store = SessionStore(stage_metrics_sink=fake_sink)

        store.record_result("sid", cleaned_answer="A")

        assert fake_sink.calls == []

    def test_record_result_skips_sink_when_commit_raises(self, monkeypatch):
        pool, conn, cur = _mock_pool_with_coalesce(1)
        conn.commit.side_effect = RuntimeError("db exploded")
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        fake_sink = FakeStageMetricsSink()
        store = SessionStore(stage_metrics_sink=fake_sink)
        result = _timed_result_with_evidence()

        with pytest.raises(RuntimeError, match="db exploded"):
            store.record_result("sid", cleaned_answer="A", result=result)

        assert fake_sink.calls == []

    def test_record_failure_calls_sink_when_evidence_present(self, monkeypatch):
        pool, conn, cur = _mock_pool_with_coalesce(1)
        monkeypatch.setattr(_ns, "_pool", pool)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        fake_sink = FakeStageMetricsSink()
        store = SessionStore(stage_metrics_sink=fake_sink)
        result = _timed_result_with_evidence(ok=False)

        turn_id = store.record_failure("sid", result)

        assert len(fake_sink.calls) == 1
        assert fake_sink.calls[0]["turn_id"] == turn_id

    def test_default_construction_resolves_null_sink_when_flag_unset(self, monkeypatch):
        monkeypatch.delenv("RAG_PERSIST_STAGE_METRICS_ENABLED", raising=False)
        store = SessionStore()
        sink = store._get_stage_metrics_sink()
        assert isinstance(sink, NullStageMetricsSink)

    def test_malformed_env_var_falls_back_to_null_sink_not_raise(self, monkeypatch, caplog):
        """Review #032 finding 1: app_config_from_env() itself can raise
        (e.g. a malformed RAG_BM25_K) -- that must not escape
        _get_stage_metrics_sink() either, for the same reason a failed sink
        construction must not (see finding 1 of review #031)."""
        monkeypatch.setenv("RAG_BM25_K", "not-an-int")
        store = SessionStore()

        with caplog.at_level("ERROR"):
            sink = store._get_stage_metrics_sink()  # must not raise

        assert isinstance(sink, NullStageMetricsSink)
        assert any("failed to resolve AppConfig" in r.message for r in caplog.records)

    def test_default_construction_resolves_postgres_sink_when_flag_set(self, monkeypatch):
        monkeypatch.setenv("RAG_PERSIST_STAGE_METRICS_ENABLED", "true")
        cur = _mock_cursor(mock_fetchone=(1,))
        pool, _conn = _mock_pool(cur)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        store = SessionStore()
        sink = store._get_stage_metrics_sink()

        from news_backend.services.stage_metrics import PostgresStageMetricsSink as _PSink
        assert isinstance(sink, _PSink)

    def test_flag_set_without_migration_logs_and_falls_back_not_raises(self, monkeypatch, caplog):
        """Review #031 finding 1: enabling the flag before the live migration
        lands must be loud in the logs but must NEVER raise out of
        _get_stage_metrics_sink() -- by the time record_result/record_failure
        call it, the turn has already committed, so an uncaught exception
        here would turn a missing observability column into a hard failure
        reported to the caller for every single request, forever."""
        monkeypatch.setenv("RAG_PERSIST_STAGE_METRICS_ENABLED", "true")
        cur = _mock_cursor(mock_fetchone=None)  # column missing
        pool, _conn = _mock_pool(cur)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        store = SessionStore()
        with caplog.at_level("ERROR"):
            sink = store._get_stage_metrics_sink()  # must not raise

        assert isinstance(sink, NullStageMetricsSink)
        assert any("stage-metrics sink failed to initialize" in r.message for r in caplog.records)

    def test_flag_set_without_migration_does_not_retry_on_subsequent_calls(self, monkeypatch, caplog):
        """The failed construction must be memoized -- otherwise every
        request re-attempts _check_column_exists() (a real getconn/query/
        putconn round trip) and re-logs at ERROR forever."""
        monkeypatch.setenv("RAG_PERSIST_STAGE_METRICS_ENABLED", "true")
        cur = _mock_cursor(mock_fetchone=None)  # column missing
        pool, _conn = _mock_pool(cur)
        monkeypatch.setattr(_ns, "_get_pool", lambda: pool)

        store = SessionStore()
        with caplog.at_level("ERROR"):
            store._get_stage_metrics_sink()
            store._get_stage_metrics_sink()
            store._get_stage_metrics_sink()

        # information_schema check only ran once (the first, failed attempt).
        assert pool.getconn.call_count == 1
