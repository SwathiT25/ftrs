"""T57: session evidence reuse -- deterministic policy + offline-testable store.

Source doc §14.1-14.3. Follow-up turns currently repeat planning and
retrieval from scratch even when the topic/dimensions overlap a prior turn
in the same session; this module adds an explicitly gated, fail-open seam
that lets a compatible follow-up reuse a prior turn's evidence and issue
retrieval only for the missing analysis-branch dimensions.

Architect-ruled scope corrections (plan.md T57, 2026-08-10):

* T51.5 (``published_at`` backfill) is deferred and not started, so real
  publication-freshness data does not exist anywhere in this pipeline.
  ``ingested_at``/``scraped_at`` are explicitly NOT treated as freshness --
  this module never claims to validate freshness; it only *bypasses* reuse
  for anything that looks freshness-sensitive (see ``is_freshness_sensitive``)
  and records the deterministic bypass reason. This is a documented
  limitation, not a gap to silently paper over.
* ``news_session_evidence`` (the Postgres schema this module's records mirror)
  is a separate, unapplied migration
  (``news_backend/migrations/news_session_evidence.sql``) -- never executed
  by this module or by ``session_store.py``'s startup path. A missing table
  fails open to a null store; a disabled flag makes every call here a no-op.
* Reused evidence defaults to process-local (``InMemorySessionEvidenceStore``,
  same documented limitation as this repo's existing conversation memory --
  CLAUDE.md Key Quirk #2 -- in-memory only, cleared on restart, unshared
  across processes) whenever no durable pool/loader is injected.
  ``PostgresSessionEvidenceStore`` persists the durable audit record
  (doc_ids/topic/dimensions/timestamps/fingerprint) matching the source
  doc's schema, and -- as of the Review 081 remediation -- can also
  reconstruct real evidence-chunk fidelity via an injected ``chunk_loader``
  (``retrieval.build_doc_id_chunk_loader``, wired by
  ``app_support.build_pipeline_from_config`` when a durable pool factory is
  available), reattaching each document's persisted subquery mapping from
  ``evidence_summary["doc_subquery_map"]``. Without an injected loader (or on
  any loader failure) ``get_chunks`` still safely falls back to ``None`` /
  full retrieval, exactly the "explicit fail-open integration seam" the
  architect authorized in place of inventing data or bypassing normal
  retrieval.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Protocol, Sequence

from .contracts import QueryPlan
from .retrieval import EvidenceChunk, EvidencePack, RetrievalMetrics
from .recency import RECENCY_POLICY_MODES, merge_recency_outcomes

logger = logging.getLogger("backend.session_evidence")


def _recency_outcome_for_reused(prep: "ReusePreparation", *, enabled: bool):
    """Reclassify cached chunks without treating them as new candidates."""
    if not enabled:
        return None
    from .recency import compute_recency_outcome
    temporal_plan = getattr(prep.full_plan, "temporal_intent", None)
    recent_ids: set[str] = set()
    if temporal_plan is not None:
        intent = temporal_plan.query_intent
        for chunk in prep.reused_chunks:
            published = chunk.hit.verified_published_at
            policy_intents = [intent]
            if intent.mode == "mixed" and temporal_plan is not None:
                policy_intents = [
                    sub_intent for sub_intent in temporal_plan.subquery_intents.values()
                    if sub_intent.mode in RECENCY_POLICY_MODES
                ]
            # TemporalIntent.contains honours both calendar-day and exact
            # timestamp precision (T73); comparing dates by hand here would
            # silently widen "past 24 hours" to two whole days on reuse.
            if published is not None and any(
                sub_intent.contains(published) for sub_intent in policy_intents
            ):
                recent_ids.add(chunk.hit.doc_id)
    return compute_recency_outcome(
        temporal_plan=temporal_plan,
        candidate_hits=(chunk.hit for chunk in prep.reused_chunks),
        selected_hits=(chunk.hit for chunk in prep.reused_chunks),
        recent_candidate_ids=recent_ids,
        enabled=True,
    )

# Bounded so an abandoned/never-cleared process can't grow this dict
# unboundedly across many sessions -- mirrors the bounded-in-memory
# conventions used elsewhere in this repo (e.g. conversation memory's own
# turn/char caps).
MAX_IN_MEMORY_SESSIONS = 500

DEFAULT_TTL_SECONDS = 1800.0

# Deliberately conservative and keyword-based (not a model call -- this must
# stay a cheap, deterministic, offline-testable check). A false positive
# (treating something as freshness-sensitive when it isn't) only costs one
# avoidable full retrieval; a false negative would let stale evidence answer
# a "what's happening right now" query, which is the one thing source doc
# §14.2 says must never happen silently. Bias toward the safe direction.
_FRESHNESS_TERMS: tuple[str, ...] = (
    "latest", "today", "right now", "just now", "breaking", "developing",
    "recent", "recently", "current", "currently", "this week", "this hour",
    "up to date", "up-to-date", "ongoing", "live update", "as of now",
    "happening now", "update on",
    # Review 081 finding 4 / source doc §14.2: fast-moving crisis wording
    # must bypass reuse, same conservative bias as the terms above -- these
    # never assert publication freshness, only trigger the reuse bypass.
    "crisis", "emergency", "urgent", "unfolding", "escalating",
    "fast-moving", "fast moving", "active shooter", "evacuation",
    "casualties",
)


def is_freshness_sensitive(query: str) -> bool:
    """True when ``query`` looks like it needs current information.

    Deliberately over-inclusive per this module's docstring; never treated
    as a freshness *validator* elsewhere, only as a reuse bypass trigger.
    """
    if not isinstance(query, str) or not query.strip():
        return False
    lowered = query.lower()
    return any(term in lowered for term in _FRESHNESS_TERMS)


_TOPIC_KEY_STRIP = re.compile(r"[^\w\s]")
_TOPIC_KEY_SPACE = re.compile(r"\s+")


def normalize_topic_key(resolved_topic: str) -> str:
    """Deterministic, case/punctuation/whitespace-insensitive topic key."""
    if not isinstance(resolved_topic, str):
        raise ValueError("resolved_topic must be a string")
    lowered = resolved_topic.strip().lower()
    stripped = _TOPIC_KEY_STRIP.sub(" ", lowered)
    return _TOPIC_KEY_SPACE.sub(" ", stripped).strip()


def compute_evidence_fingerprint(doc_ids: Sequence[str]) -> str:
    """Stable fingerprint over a doc_id set -- order-independent, dedup'd."""
    unique_sorted = sorted(set(doc_ids))
    digest = hashlib.sha256("|".join(unique_sorted).encode("utf-8")).hexdigest()
    return digest


def plan_dimensions(plan: QueryPlan) -> tuple[str, ...]:
    """The plan's analysis-branch names, used as the reuse "dimension" unit --
    the same branch identity T54's ``covered_branch_ids``/``unsupported_branch_ids``
    already use, so reuse dimension-compatibility means the same thing
    elsewhere in the pipeline that already talks about branch coverage."""
    return tuple(branch.branch for branch in plan.analysis_branches)


def covered_dimensions_from_chunks(
    chunks: Sequence[EvidenceChunk], plan: QueryPlan
) -> tuple[str, ...]:
    """Review 081 finding 3: the actual set of branches ``chunks`` support,
    derived from each chunk's real ``subquery_ids`` mapped through the full
    plan's branch topology -- never the planned-but-possibly-uncited
    ``plan_dimensions(plan)``. A branch with zero evidence chunks (e.g. every
    search for it came back empty) is correctly absent here even though it
    was planned, so a record built from this can't claim reuse coverage for
    a branch nothing actually supports. Order follows ``plan.analysis_branches``
    for determinism, matching ``plan_dimensions``'s own ordering.
    """
    subquery_to_branch = {
        subquery.id: branch.branch
        for branch in plan.analysis_branches
        for subquery in branch.subqueries
    }
    covered: list[str] = []
    for branch in plan.analysis_branches:
        if branch.branch in covered:
            continue
        if any(
            subquery_to_branch.get(sid) == branch.branch
            for chunk in chunks
            for sid in chunk.subquery_ids
        ):
            covered.append(branch.branch)
    return tuple(covered)


@dataclass(frozen=True)
class SessionEvidenceRecord:
    """Mirrors ``news_session_evidence``'s column shape (source doc §14.1)."""

    session_id: str
    topic_key: str
    evidence_version: int
    resolved_topic: str
    doc_ids: tuple[str, ...]
    covered_dimensions: tuple[str, ...]
    evidence_summary: Mapping[str, Any]
    retrieved_at: float
    expires_at: float
    fingerprint: str

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise ValueError("session_id must be a non-blank string")
        if not isinstance(self.topic_key, str) or not self.topic_key.strip():
            raise ValueError("topic_key must be a non-blank string")
        if isinstance(self.evidence_version, bool) or not isinstance(self.evidence_version, int) or self.evidence_version < 1:
            raise ValueError("evidence_version must be a positive integer")
        if not isinstance(self.resolved_topic, str):
            raise ValueError("resolved_topic must be a string")
        if not isinstance(self.doc_ids, tuple) or any(not isinstance(d, str) or not d for d in self.doc_ids):
            raise ValueError("doc_ids must be a tuple of non-blank strings")
        if not isinstance(self.covered_dimensions, tuple) or any(
            not isinstance(d, str) or not d for d in self.covered_dimensions
        ):
            raise ValueError("covered_dimensions must be a tuple of non-blank strings")
        if not isinstance(self.evidence_summary, Mapping):
            raise ValueError("evidence_summary must be a mapping")
        for name in ("retrieved_at", "expires_at"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a number")
        if self.expires_at < self.retrieved_at:
            raise ValueError("expires_at must not precede retrieved_at")
        if not isinstance(self.fingerprint, str):
            raise ValueError("fingerprint must be a string")


@dataclass(frozen=True)
class ReuseDecision:
    """Deterministic outcome of evaluating one candidate record against one
    follow-up request. ``reason`` is always set -- it is the metric/audit
    string surfaced through the T44 stage-metrics seam (see
    ``build_reuse_metrics_kwargs``)."""

    eligible: bool
    reason: str
    missing_dimensions: tuple[str, ...] = ()


def evaluate_reuse(
    record: SessionEvidenceRecord | None,
    *,
    requested_topic_key: str,
    requested_dimensions: Sequence[str],
    now: float,
    freshness_sensitive: bool,
) -> ReuseDecision:
    """Pure policy function -- source doc §14.2, safeguards in the order
    that produces the most specific reason string for observability."""
    if record is None:
        return ReuseDecision(False, "no_prior_evidence")
    if record.topic_key != requested_topic_key:
        return ReuseDecision(False, "topic_mismatch")
    if now >= record.expires_at:
        return ReuseDecision(False, "ttl_expired")
    if freshness_sensitive:
        return ReuseDecision(False, "freshness_sensitive_bypass")
    if bool(record.evidence_summary.get("uncertain")):
        return ReuseDecision(False, "uncertain_prior_evidence")
    if not record.doc_ids:
        return ReuseDecision(False, "no_valid_documents")
    missing = tuple(d for d in requested_dimensions if d not in record.covered_dimensions)
    reason = "full_reuse" if not missing else "partial_reuse_missing_dimensions"
    return ReuseDecision(True, reason, missing_dimensions=missing)


def merge_evidence_chunks(
    reused: Sequence[EvidenceChunk], fresh: Sequence[EvidenceChunk]
) -> tuple[EvidenceChunk, ...]:
    """Deterministic merge: reused chunks first (stable order), then any
    freshly retrieved chunk whose doc_id wasn't already covered by reuse.
    Never duplicates a doc_id."""
    seen: set[str] = set()
    merged: list[EvidenceChunk] = []
    for chunk in (*reused, *fresh):
        doc_id = chunk.hit.doc_id
        if doc_id in seen:
            continue
        seen.add(doc_id)
        merged.append(chunk)
    return tuple(merged)


# --------------------------------------------------------------------------- #
# Store seam
# --------------------------------------------------------------------------- #


class SessionEvidenceStore(Protocol):
    def get(self, session_id: str, topic_key: str) -> SessionEvidenceRecord | None: ...

    def get_chunks(self, session_id: str, topic_key: str) -> tuple[EvidenceChunk, ...] | None: ...

    def put(self, record: SessionEvidenceRecord, chunks: tuple[EvidenceChunk, ...]) -> None: ...


class NullSessionEvidenceStore:
    """Default/disabled-flag store -- ``get``/``get_chunks`` always miss,
    ``put`` is a no-op. Mirrors ``NullStageMetricsSink``'s convention: the
    flag-off path is a genuine no-op, not an incidentally-empty implementation."""

    def get(self, session_id: str, topic_key: str) -> SessionEvidenceRecord | None:
        return None

    def get_chunks(self, session_id: str, topic_key: str) -> tuple[EvidenceChunk, ...] | None:
        return None

    def put(self, record: SessionEvidenceRecord, chunks: tuple[EvidenceChunk, ...]) -> None:
        return None


class InMemorySessionEvidenceStore:
    """Process-local store -- the only store that can actually skip a live
    retrieval call today (see module docstring for why). Bounded by
    ``MAX_IN_MEMORY_SESSIONS`` with simple FIFO eviction so a long-lived
    process can't grow this unboundedly."""

    def __init__(self, *, max_sessions: int = MAX_IN_MEMORY_SESSIONS) -> None:
        self._max_sessions = max_sessions
        self._records: dict[tuple[str, str], SessionEvidenceRecord] = {}
        self._chunks: dict[tuple[str, str], tuple[EvidenceChunk, ...]] = {}
        self._order: list[tuple[str, str]] = []

    def get(self, session_id: str, topic_key: str) -> SessionEvidenceRecord | None:
        return self._records.get((session_id, topic_key))

    def get_chunks(self, session_id: str, topic_key: str) -> tuple[EvidenceChunk, ...] | None:
        return self._chunks.get((session_id, topic_key))

    def put(self, record: SessionEvidenceRecord, chunks: tuple[EvidenceChunk, ...]) -> None:
        key = (record.session_id, record.topic_key)
        if key not in self._records and len(self._order) >= self._max_sessions:
            evicted = self._order.pop(0)
            self._records.pop(evicted, None)
            self._chunks.pop(evicted, None)
        if key not in self._records:
            self._order.append(key)
        self._records[key] = record
        self._chunks[key] = chunks

    def clear_session(self, session_id: str) -> None:
        """Companion to ``session_store.clear`` -- not wired into it by this
        ticket (session_store.py's delete endpoint clears conversation
        history only), but available for a future integration."""
        stale = [key for key in self._order if key[0] == session_id]
        for key in stale:
            self._records.pop(key, None)
            self._chunks.pop(key, None)
            self._order.remove(key)


STAGE_TABLE = "news_session_evidence"


class PostgresSessionEvidenceStore:
    """Live-schema-aware store, usable only after the T57 migration has
    actually been applied. Never constructed by default (flag off); when
    constructed with the migration missing, ``_check_table_exists`` raises
    once (loud, logged) and callers fall back to ``NullSessionEvidenceStore``
    -- same pattern as ``stage_metrics.PostgresStageMetricsSink``.

    ``get_chunks`` reloads live document content through an injected
    ``chunk_loader`` (Review 081 finding 2 -- e.g.
    ``retrieval.build_doc_id_chunk_loader(backend)``, wired by production
    callers in ``app_support.build_pipeline_from_config``) and reattaches
    each document's original ``subquery_ids`` from the record's persisted
    ``evidence_summary["doc_subquery_map"]`` so coverage accounting
    (``covered_dimensions_from_chunks``) stays honest. When no loader is
    injected (e.g. offline/CLI use without a live retrieval backend),
    ``get_chunks`` returns ``None`` exactly as before -- an explicit
    fail-open seam, not a silent gap. Any loader failure (bad connection,
    grain mismatch, etc.) is caught and also falls open to ``None``.
    """

    def __init__(self, pool_factory, *, chunk_loader: "Callable[[Sequence[str]], Sequence[EvidenceChunk]] | None" = None) -> None:
        self._pool_factory = pool_factory
        self._chunk_loader = chunk_loader
        self._check_table_exists()

    def _check_table_exists(self) -> None:
        pool = self._pool_factory()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_name = %s AND table_schema = ANY(current_schemas(false))",
                    (STAGE_TABLE,),
                )
                if cur.fetchone() is None:
                    raise RuntimeError(
                        "RAG_SESSION_EVIDENCE_REUSE_ENABLED=true but "
                        f"{STAGE_TABLE} does not exist -- apply "
                        "news_backend/migrations/news_session_evidence.sql "
                        "before enabling this flag."
                    )
        finally:
            pool.putconn(conn)

    def get(self, session_id: str, topic_key: str) -> SessionEvidenceRecord | None:
        try:
            pool = self._pool_factory()
            conn = pool.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT session_id, topic_key, evidence_version, resolved_topic, "
                        f"doc_ids, covered_dimensions, evidence_summary, fingerprint, "
                        f"extract(epoch from retrieved_at), extract(epoch from expires_at) "
                        f"FROM {STAGE_TABLE} WHERE session_id = %s AND topic_key = %s",
                        (session_id, topic_key),
                    )
                    row = cur.fetchone()
            finally:
                pool.putconn(conn)
        except Exception:
            logger.exception(
                "failed to read session evidence for session %s topic %s (non-fatal)",
                session_id, topic_key,
            )
            return None
        if row is None:
            return None
        return SessionEvidenceRecord(
            session_id=row[0], topic_key=row[1], evidence_version=row[2],
            resolved_topic=row[3], doc_ids=tuple(row[4] or ()),
            covered_dimensions=tuple(row[5] or ()), evidence_summary=dict(row[6] or {}),
            fingerprint=row[7] or "", retrieved_at=float(row[8]), expires_at=float(row[9]),
        )

    def get_chunks(self, session_id: str, topic_key: str) -> tuple[EvidenceChunk, ...] | None:
        if self._chunk_loader is None:
            return None
        record = self.get(session_id, topic_key)
        if record is None or not record.doc_ids:
            return None
        try:
            loaded = self._chunk_loader(record.doc_ids)
        except Exception:
            logger.exception(
                "session evidence chunk_loader failed for session %s topic %s "
                "(non-fatal, falling back to full retrieval)",
                session_id, topic_key,
            )
            return None
        valid_doc_ids = set(record.doc_ids)
        raw_map = record.evidence_summary.get("doc_subquery_map")
        doc_subquery_map = raw_map if isinstance(raw_map, Mapping) else {}
        validated: list[EvidenceChunk] = []
        seen: set[str] = set()
        for chunk in loaded:
            doc_id = chunk.hit.doc_id
            # Never invent evidence from a doc_id alone: only IDs the record
            # actually claimed AND the loader actually found come back, and
            # never duplicated.
            if doc_id not in valid_doc_ids or doc_id in seen:
                continue
            seen.add(doc_id)
            subquery_ids = doc_subquery_map.get(doc_id)
            if isinstance(subquery_ids, (list, tuple)) and all(
                isinstance(sid, str) for sid in subquery_ids
            ):
                chunk = replace(chunk, subquery_ids=tuple(subquery_ids))
            validated.append(chunk)
        if not validated:
            return None
        return tuple(validated)

    def put(self, record: SessionEvidenceRecord, chunks: tuple[EvidenceChunk, ...]) -> None:
        try:
            import psycopg2.extras

            pool = self._pool_factory()
            conn = pool.getconn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO {STAGE_TABLE} (session_id, topic_key, evidence_version, "
                        f"resolved_topic, doc_ids, covered_dimensions, evidence_summary, "
                        f"fingerprint, retrieved_at, expires_at) "
                        f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, to_timestamp(%s), to_timestamp(%s)) "
                        f"ON CONFLICT (session_id, topic_key) DO UPDATE SET "
                        f"evidence_version = EXCLUDED.evidence_version, "
                        f"resolved_topic = EXCLUDED.resolved_topic, "
                        f"doc_ids = EXCLUDED.doc_ids, "
                        f"covered_dimensions = EXCLUDED.covered_dimensions, "
                        f"evidence_summary = EXCLUDED.evidence_summary, "
                        f"fingerprint = EXCLUDED.fingerprint, "
                        f"retrieved_at = EXCLUDED.retrieved_at, "
                        f"expires_at = EXCLUDED.expires_at",
                        (
                            record.session_id, record.topic_key, record.evidence_version,
                            record.resolved_topic, list(record.doc_ids), list(record.covered_dimensions),
                            psycopg2.extras.Json(dict(record.evidence_summary)), record.fingerprint,
                            record.retrieved_at, record.expires_at,
                        ),
                    )
                conn.commit()
            finally:
                pool.putconn(conn)
        except Exception:
            logger.exception(
                "failed to persist session evidence for session %s topic %s (non-fatal)",
                record.session_id, record.topic_key,
            )


# --------------------------------------------------------------------------- #
# Coordinator -- the pipeline-facing seam
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReusePreparation:
    decision: ReuseDecision
    reused_chunks: tuple[EvidenceChunk, ...]
    narrowed_plan: QueryPlan | None
    full_plan: QueryPlan
    topic_key: str


def _narrow_plan_to_dimensions(plan: QueryPlan, dimensions: Sequence[str]) -> QueryPlan | None:
    wanted = set(dimensions)
    narrowed_branches = tuple(b for b in plan.analysis_branches if b.branch in wanted)
    if not narrowed_branches:
        return None
    narrowed_subquery_ids = {sq.id for b in narrowed_branches for sq in b.subqueries}
    narrowed_order = tuple(sid for sid in plan.suggested_retrieval_order if sid in narrowed_subquery_ids)
    if not narrowed_order:
        return None
    return replace(plan, analysis_branches=narrowed_branches, suggested_retrieval_order=narrowed_order)


class SessionEvidenceCoordinator:
    """Ties the policy + store together. Every public method fails open: a
    coordinator error must never break a chat turn (callers additionally
    wrap these calls in their own try/except per this ticket's fail-open
    requirement, but the coordinator itself never raises for a normal
    missing-record/expired/bypassed case -- only for a genuinely malformed
    call, e.g. a non-string session_id)."""

    def __init__(
        self,
        *,
        store: SessionEvidenceStore | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        enabled: bool = False,
        recency_policy_enabled: bool = False,
    ) -> None:
        self.store = store or NullSessionEvidenceStore()
        self.ttl_seconds = ttl_seconds
        self.enabled = enabled
        self.recency_policy_enabled = recency_policy_enabled

    def prepare(self, *, session_id: str, query: str, plan: QueryPlan) -> ReusePreparation:
        topic_key = normalize_topic_key(plan.normalized_query)
        if not self.enabled:
            return ReusePreparation(ReuseDecision(False, "reuse_disabled"), (), None, plan, topic_key)
        dimensions = plan_dimensions(plan)
        record = self.store.get(session_id, topic_key)
        decision = evaluate_reuse(
            record,
            requested_topic_key=topic_key,
            requested_dimensions=dimensions,
            now=time.time(),
            freshness_sensitive=is_freshness_sensitive(query),
        )
        if not decision.eligible:
            return ReusePreparation(decision, (), None, plan, topic_key)
        cached_chunks = self.store.get_chunks(session_id, topic_key)
        if not cached_chunks:
            return ReusePreparation(
                replace(decision, eligible=False, reason="no_cached_chunks"), (), None, plan, topic_key,
            )
        valid_doc_ids = set(record.doc_ids)
        reused = tuple(chunk for chunk in cached_chunks if chunk.hit.doc_id in valid_doc_ids)
        if not reused:
            return ReusePreparation(
                replace(decision, eligible=False, reason="no_valid_documents"), (), None, plan, topic_key,
            )
        # Review 081 finding 3: don't trust record.covered_dimensions (or
        # assume the store actually returned every claimed doc_id) blindly
        # -- recompute what the chunks ACTUALLY reused cover, so a partially
        # missing cached document set (get_chunks came back with fewer docs
        # than record.doc_ids) narrows retrieval to the real gap instead of
        # claiming full/optimistic reuse for a dimension nothing reused
        # actually supports.
        actual_covered = covered_dimensions_from_chunks(reused, plan)
        missing_now = tuple(d for d in dimensions if d not in actual_covered)
        if missing_now:
            reason = (
                "partial_reuse_missing_documents"
                if len(reused) < len(valid_doc_ids)
                else "partial_reuse_missing_dimensions"
            )
            decision = replace(decision, reason=reason, missing_dimensions=missing_now)
        elif decision.missing_dimensions:
            decision = replace(decision, reason="full_reuse", missing_dimensions=())
        narrowed_plan = _narrow_plan_to_dimensions(plan, missing_now) if missing_now else None
        return ReusePreparation(decision, reused, narrowed_plan, plan, topic_key)

    def merge(self, prep: ReusePreparation, delta: EvidencePack | None) -> EvidencePack:
        """Build the final ``EvidencePack`` for a reuse-eligible turn.

        ``delta`` is ``None`` for a full reuse (no missing dimensions, so no
        retrieval call was issued at all); otherwise it's the result of
        retrieving only ``prep.narrowed_plan``. ``query_plan`` on the
        returned pack is always the FULL original plan -- reasoning.py's
        branch-coverage checks (``_branch_topology``) must see every branch
        that was actually expected, not just the narrowed retrieval slice.
        """
        if delta is None:
            return EvidencePack(
                query_plan=prep.full_plan, subquery_results=(), seeds=(),
                chunks=prep.reused_chunks, degradations=(), metrics=RetrievalMetrics(),
                recency_outcome=_recency_outcome_for_reused(
                    prep, enabled=self.recency_policy_enabled,
                ),
            )
        merged_chunks = merge_evidence_chunks(prep.reused_chunks, delta.chunks)
        return EvidencePack(
            query_plan=prep.full_plan, subquery_results=delta.subquery_results,
            seeds=delta.seeds, chunks=merged_chunks, degradations=delta.degradations,
            metrics=delta.metrics,
            recency_outcome=merge_recency_outcomes(
                _recency_outcome_for_reused(prep, enabled=self.recency_policy_enabled),
                delta.recency_outcome,
            ),
        )

    def record(self, *, session_id: str, query: str, plan: QueryPlan, evidence: EvidencePack) -> None:
        if not self.enabled:
            return
        topic_key = normalize_topic_key(plan.normalized_query)
        doc_ids = tuple(dict.fromkeys(chunk.hit.doc_id for chunk in evidence.chunks))
        if not doc_ids:
            return
        now = time.time()
        # Review 081 finding 3: record what evidence.chunks actually cover,
        # not every branch the plan happened to request -- a branch with no
        # cited evidence must not be claimable as reused coverage later.
        covered_dimensions = covered_dimensions_from_chunks(evidence.chunks, plan)
        # Persisted alongside doc_ids (in the existing free-form JSONB
        # evidence_summary column -- no schema change needed) so a durable
        # store's later `get_chunks` reload can reattach each document's
        # real subquery association instead of guessing it (finding 2).
        doc_subquery_map: dict[str, list[str]] = {}
        for chunk in evidence.chunks:
            doc_subquery_map.setdefault(chunk.hit.doc_id, [])
            for sid in chunk.subquery_ids:
                if sid not in doc_subquery_map[chunk.hit.doc_id]:
                    doc_subquery_map[chunk.hit.doc_id].append(sid)
        record = SessionEvidenceRecord(
            session_id=session_id, topic_key=topic_key, evidence_version=1,
            resolved_topic=plan.normalized_query, doc_ids=doc_ids,
            covered_dimensions=covered_dimensions,
            evidence_summary={
                "chunk_count": len(doc_ids),
                # Never a freshness judgement (see module docstring) -- this
                # marks evidence retrieved under a degraded stage (a real
                # quality signal already computed elsewhere) as uncertain,
                # so a later reuse attempt bypasses it rather than silently
                # building on a degraded prior turn.
                "uncertain": bool(evidence.degradations),
                "doc_subquery_map": doc_subquery_map,
            },
            retrieved_at=now, expires_at=now + self.ttl_seconds,
            fingerprint=compute_evidence_fingerprint(doc_ids),
        )
        self.store.put(record, evidence.chunks)


def build_reuse_metrics_kwargs(
    *, attempted: bool, prep: ReusePreparation | None
) -> dict[str, Any]:
    """``RetrievalMetrics`` field overrides for the T44 stage-metrics seam
    (``RetrievalMetrics.to_dict()`` -> ``build_stage_metrics_payload`` ->
    ``ChatResponse.retrieval_metrics``, all pre-existing). Additive dict keys
    only -- no existing field is touched, so this stays backward compatible."""
    if not attempted:
        return {
            "session_evidence_reuse_attempted": False,
            "session_evidence_reuse_used": False,
            "session_evidence_reuse_reason": "not_attempted",
            "session_evidence_reuse_missing_dimensions": 0,
            "session_evidence_fingerprint": "",
        }
    if prep is None:
        # Review 081 finding 5: reuse was attempted but coordinator.prepare()
        # raised (caught by app_support._retrieve_with_session_evidence_reuse,
        # which falls back to full retrieval) -- the reason must always be a
        # deterministic non-empty string, never blank, so this failure mode
        # is distinguishable in metrics from every other reuse outcome.
        return {
            "session_evidence_reuse_attempted": True,
            "session_evidence_reuse_used": False,
            "session_evidence_reuse_reason": "coordinator_error",
            "session_evidence_reuse_missing_dimensions": 0,
            "session_evidence_fingerprint": "",
        }
    fingerprint = (
        compute_evidence_fingerprint(chunk.hit.doc_id for chunk in prep.reused_chunks)
        if prep.reused_chunks
        else ""
    )
    return {
        "session_evidence_reuse_attempted": True,
        "session_evidence_reuse_used": prep.decision.eligible,
        "session_evidence_reuse_reason": prep.decision.reason,
        "session_evidence_reuse_missing_dimensions": len(prep.decision.missing_dimensions),
        "session_evidence_fingerprint": fingerprint,
    }
