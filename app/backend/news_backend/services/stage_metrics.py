"""Stage-metrics persistence seam for T44 (code half only).

``rag_pipeline_updated.retrieval.RetrievalMetrics`` is computed on every
request (``EvidencePack.metrics``) and already leaves the process today --
``chat.py`` returns ``result.evidence.metrics.to_dict()`` as the
``retrieval_metrics`` response field -- but it is never persisted anywhere.
This module adds the capture/persistence seam behind
``AppConfig.persist_stage_metrics`` (env: ``RAG_PERSIST_STAGE_METRICS_ENABLED``,
default False) without touching the real database schema: the live
``ALTER TABLE news_turn_outcomes ADD COLUMN stage_metrics JSONB`` migration is
a separate, later change that requires Keshav's explicit go-ahead (same class
of action as any other production DDL against his Postgres).

Two properties this module is designed around (architect ruling, 2026-08-07):

1. Flag off (default): ``NullStageMetricsSink`` is a genuine no-op, so
   ``SessionStore.record_result``/``record_failure`` are byte-identical to
   before T44.
2. Flag on with the migration NOT yet applied must be loud in the logs (an
   ``ERROR``-level ``logger.exception`` naming the missing column, the first
   time construction fails) but must NEVER raise into
   ``record_result``'s/``record_failure``'s own atomic turn transaction and
   roll back the user's answer over a missing observability column --
   ``SessionStore._get_stage_metrics_sink()`` (session_store.py) catches a
   failed ``PostgresStageMetricsSink`` construction and memoizes a
   ``NullStageMetricsSink`` fallback so this does not retry (and re-log) on
   every subsequent request (review #031 finding 1). Once constructed
   successfully, a per-call persistence failure is caught, logged, and
   swallowed here in ``record()``: losing a metrics row is acceptable, losing
   a turn is not.
"""

from __future__ import annotations

import logging
from typing import Protocol

from rag_pipeline_updated.retrieval import RetrievalMetrics

logger = logging.getLogger("backend.stage_metrics")

STAGE_METRICS_TABLE = "news_turn_outcomes"
STAGE_METRICS_COLUMN = "stage_metrics"
STAGE_METRICS_SCHEMA_VERSION = 1


class StageMetricsSink(Protocol):
    def record(self, *, session_id: str, turn_id: str, payload: dict) -> None: ...


class NullStageMetricsSink:
    """Default sink (``persist_stage_metrics=False``). ``record()`` is a
    deliberate no-op -- this is what makes the flag-off path zero behavior
    change, not an incidental side effect of an empty implementation."""

    def record(self, *, session_id: str, turn_id: str, payload: dict) -> None:
        return None


class PostgresStageMetricsSink:
    """Live sink, usable only after T44's live migration has actually added
    ``news_turn_outcomes.stage_metrics``. ``pool_factory`` is a zero-arg
    callable returning a ``psycopg2.pool`` object with ``getconn``/``putconn``
    (matches ``session_store._get_pool``'s own signature so this can be
    wired in without a new pooling abstraction).
    """

    def __init__(self, pool_factory) -> None:
        self._pool_factory = pool_factory
        self._check_column_exists()

    def _check_column_exists(self) -> None:
        pool = self._pool_factory()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                # Review #031 finding 3: schema-qualify the check -- an
                # unqualified information_schema.columns scan matches a
                # same-named column in ANY schema the role can see, but
                # record()'s unqualified UPDATE resolves through search_path,
                # which may not be the schema this check actually found.
                cur.execute(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = %s AND column_name = %s "
                    "AND table_schema = ANY(current_schemas(false))",
                    (STAGE_METRICS_TABLE, STAGE_METRICS_COLUMN),
                )
                if cur.fetchone() is None:
                    raise RuntimeError(
                        "RAG_PERSIST_STAGE_METRICS_ENABLED=true but "
                        f"{STAGE_METRICS_TABLE}.{STAGE_METRICS_COLUMN} does not exist -- "
                        "apply T44's live migration "
                        f"(ALTER TABLE {STAGE_METRICS_TABLE} ADD COLUMN "
                        f"{STAGE_METRICS_COLUMN} JSONB) before enabling this flag."
                    )
        finally:
            pool.putconn(conn)

    def record(self, *, session_id: str, turn_id: str, payload: dict) -> None:
        """Persist outside the turn's own transaction (see module docstring).
        Any failure here is caught, logged at ERROR, and never propagates."""
        try:
            import psycopg2.extras

            pool = self._pool_factory()
            conn = pool.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        f"UPDATE {STAGE_METRICS_TABLE} "
                        f"SET {STAGE_METRICS_COLUMN} = %s "
                        "WHERE session_id = %s AND turn_id = %s",
                        (psycopg2.extras.Json(payload), session_id, turn_id),
                    )
                conn.commit()
            finally:
                pool.putconn(conn)
        except Exception:
            logger.exception(
                "failed to persist stage metrics for session %s turn %s (non-fatal)",
                session_id, turn_id,
            )


def build_stage_metrics_payload(metrics: RetrievalMetrics) -> dict:
    """JSONB-ready payload from an existing ``RetrievalMetrics``.

    Adds ``schema_version`` so the blob stays migratable if its shape changes
    later -- ``metrics.to_dict()`` alone has no version key of its own.
    """
    return {"schema_version": STAGE_METRICS_SCHEMA_VERSION, **metrics.to_dict()}
