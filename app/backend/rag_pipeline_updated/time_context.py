"""One authoritative, immutable UTC request time for the news RAG pipeline.

Before this module every stage that needed "today" called ``date.today()``
itself: ``india_router.assess``, ``planner.QueryPlanner.plan`` and
``planner_v3.CompactQueryPlanner.plan`` each captured their own clock reading
whenever the caller passed ``as_of=None`` -- which is exactly what the
production ingress (``news_backend/routers/chat.py`` -> ``app_support.
run_rag_timed``) did on every turn. That is three independent, host-local
(non-UTC) clock reads per request, any two of which can straddle a midnight
boundary, and none of which is reproducible in a test.

T66 replaces that with a single :class:`TimeContext` captured once per request
at ingress and threaded, unchanged and by identity, through every stage:

    run_rag_timed / AgenticRAGPipeline.run   <- the only capture points
        -> QueryContextResolver.resolve      (carried on QueryResolution)
        -> IndiaRelevanceRouter.assess       (trusted date in the prompt)
        -> QueryPlanner.plan / CompactQueryPlanner.plan
             -> contracts.bind_query_plan_identity / bind_application_owned_fields
                (QueryPlan.as_of is bound from the application context; a model
                 that emits its own "as_of" is overwritten, never consulted)

Design rules this module enforces:

* **UTC only.** A naive datetime is rejected rather than silently assumed to
  be UTC or local; a non-UTC aware datetime is normalized to UTC.
* **Immutable.** :class:`TimeContext` and both clocks are frozen dataclasses,
  so a stage cannot mutate the context that later stages will read.
* **Injectable.** :class:`FrozenClock` makes every derived value deterministic
  in tests; :class:`SystemClock` is the only thing that reads the real clock.
* **Application-owned.** ``as_of`` is derived here from the trusted context.
  Model output never produces it (see the binder functions above), and
  :func:`normalize_as_of` refuses a caller-supplied ``as_of`` that contradicts
  the request context instead of quietly picking a winner.

Nothing here changes retrieval ranking or applies any recency policy -- T68/T69
own that. This is only the trusted time source those tasks will build on.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

UTC = timezone.utc

#: Same shape the planner/India-router contracts have always validated.
_AS_OF_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")

#: Provenance labels for :attr:`TimeContext.source`. ``system`` is a real clock
#: read, ``frozen`` a :class:`FrozenClock` (tests, replay), ``injected`` any
#: other caller-supplied clock, and ``supplied_as_of`` a legacy caller that had
#: only a calendar date (see :meth:`TimeContext.from_as_of`).
TIME_CONTEXT_SOURCES = frozenset({"system", "frozen", "injected", "supplied_as_of"})


class TimeContextError(ValueError):
    """An invalid or contradictory request time was supplied.

    Subclasses ``ValueError`` so the existing ``as_of`` validation contract of
    ``assess()``/``plan()`` (documented as raising ``ValueError``) is preserved
    for every existing caller and test.
    """


@runtime_checkable
class Clock(Protocol):
    """Anything that can report the current instant as an aware datetime."""

    def now(self) -> datetime: ...


@dataclass(frozen=True)
class SystemClock:
    """The one place in the pipeline that reads the real wall clock."""

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class FrozenClock:
    """A fixed instant, for deterministic tests and reproducible replays."""

    instant: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "instant", _as_utc(self.instant, "FrozenClock.instant"))

    def now(self) -> datetime:
        return self.instant


def _as_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, datetime):
        raise TimeContextError(f"{label} must be a datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        # Fail closed: guessing UTC or local for a naive datetime is exactly
        # the ambiguity this module exists to remove.
        raise TimeContextError(f"{label} must be timezone-aware; naive datetimes are rejected")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class TimeContext:
    """The immutable UTC request time shared by every stage of one turn.

    ``now`` is always tz-aware UTC. ``as_of`` is the calendar date derived from
    it and is the only value the prompts and :class:`~.contracts.QueryPlan` see;
    the full instant is kept so the temporal work in T67/T68 can compute
    windows without a second clock read.
    """

    now: datetime
    source: str = "system"

    def __post_init__(self) -> None:
        object.__setattr__(self, "now", _as_utc(self.now, "TimeContext.now"))
        if self.source not in TIME_CONTEXT_SOURCES:
            raise TimeContextError(
                f"TimeContext.source must be one of {sorted(TIME_CONTEXT_SOURCES)!r}, got {self.source!r}"
            )

    @property
    def as_of_date(self) -> date:
        return self.now.date()

    @property
    def as_of(self) -> str:
        """The application-owned ``YYYY-MM-DD`` bound onto every QueryPlan."""
        return self.now.date().isoformat()

    @property
    def now_iso(self) -> str:
        """The full request instant, e.g. ``2026-09-01T09:15:00+00:00``."""
        return self.now.isoformat()

    @property
    def unix_seconds(self) -> float:
        """The request instant as fractional seconds since the Unix epoch."""
        return self.now.timestamp()

    def to_dict(self) -> dict[str, Any]:
        """A flat, log/metric-safe view. No model input is derived from this.

        The five required fields carry stable JSON types on every call:

        ==================  =========  =====================================
        key                 JSON type  value
        ==================  =========  =====================================
        ``now_utc``         string     full UTC instant, ISO-8601 with offset
        ``as_of_date``      string     ``YYYY-MM-DD`` derived from that instant
        ``timezone``        string     always the literal ``"UTC"``
        ``unix_seconds``    number     fractional seconds since the epoch
        ``source``          string     one of :data:`TIME_CONTEXT_SOURCES`
        ==================  =========  =====================================

        ``as_of`` and ``request_time_utc`` are retained **as aliases only**, for
        log/metric consumers written before this shape was fixed; they duplicate
        ``as_of_date`` and ``now_utc`` respectively and never replace them. New
        consumers must read the required keys. Note ``as_of_date`` is a string
        here while :attr:`TimeContext.as_of_date` is a :class:`datetime.date` --
        this mapping is the JSON-safe projection of the context, not the context.
        """
        return {
            "now_utc": self.now_iso,
            "as_of_date": self.as_of,
            "timezone": "UTC",
            "unix_seconds": self.unix_seconds,
            "source": self.source,
            # Aliases (see docstring): duplicates, not replacements.
            "as_of": self.as_of,
            "request_time_utc": self.now_iso,
        }

    @classmethod
    def capture(cls, clock: Clock | None = None) -> "TimeContext":
        return capture_time_context(clock)

    @classmethod
    def from_as_of(cls, as_of: str) -> "TimeContext":
        """Build a context from a legacy caller that only has a calendar date.

        The instant is midnight UTC of that date because the time of day is
        genuinely unknown -- ``source="supplied_as_of"`` marks it so a later
        recency policy can tell it apart from a real clock read.
        """
        return cls(datetime.combine(date.fromisoformat(validate_as_of(as_of)), datetime.min.time(), tzinfo=UTC), "supplied_as_of")


def capture_time_context(clock: Clock | None = None) -> TimeContext:
    """Read the clock exactly once and freeze the result.

    Called at request ingress only (``app_support.run_rag_timed`` and
    ``pipeline.AgenticRAGPipeline.run``). Every other stage receives the
    resulting context; none of them capture their own.
    """
    if clock is None:
        clock = SystemClock()
    if not hasattr(clock, "now") or not callable(clock.now):
        raise TimeContextError("clock must expose a callable now()")
    source = "system" if isinstance(clock, SystemClock) else "frozen" if isinstance(clock, FrozenClock) else "injected"
    return TimeContext(clock.now(), source)


def validate_as_of(value: Any) -> str:
    """Validate a caller-supplied ``as_of`` string, unchanged from the
    identical check that used to be copy-pasted into ``india_router``,
    ``planner`` and ``planner_v3`` -- same message, same ``ValueError`` type."""
    if not isinstance(value, str) or not _AS_OF_PATTERN.fullmatch(value):
        raise TimeContextError("as_of must be an ISO calendar date in YYYY-MM-DD format")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise TimeContextError("as_of must be an ISO calendar date in YYYY-MM-DD format") from exc
    return value


def require_time_context(value: Any) -> TimeContext:
    if not isinstance(value, TimeContext):
        raise TimeContextError(f"time_context must be a TimeContext, got {type(value).__name__}")
    return value


def resolve_request_time_context(
    *,
    time_context: TimeContext | None = None,
    as_of: str | None = None,
    clock: Clock | None = None,
) -> TimeContext:
    """Resolve the one context for a request, capturing at most once.

    Precedence: an explicit ``time_context`` (never re-derived, never
    re-captured), then a legacy ``as_of`` string, then the clock. Supplying
    both a context and a contradicting ``as_of`` is an error rather than a
    silent choice.
    """
    if time_context is not None:
        context = require_time_context(time_context)
        if as_of is not None and validate_as_of(as_of) != context.as_of:
            raise TimeContextError(
                f"as_of {as_of!r} conflicts with the request time context ({context.as_of!r})"
            )
        return context
    if as_of is not None:
        return TimeContext.from_as_of(as_of)
    return capture_time_context(clock)


def normalize_as_of(
    as_of: str | None = None,
    *,
    time_context: TimeContext | None = None,
    clock: Clock | None = None,
) -> str:
    """The trusted ``as_of`` for one stage.

    Used by ``india_router.assess``, ``planner.plan`` and ``planner_v3.plan``
    in place of their old private ``date.today()`` fallbacks. When a request
    context is present nothing reads a clock at all; the bare-``None`` case
    stays supported for existing callers/tests and now resolves in **UTC**
    rather than host-local time.
    """
    return resolve_request_time_context(time_context=time_context, as_of=as_of, clock=clock).as_of


def accepts_time_context(func: Callable[..., Any]) -> bool:
    """Whether ``func`` declares a ``time_context`` parameter (or ``**kwargs``).

    The pipeline is deliberately duck-typed: ``pipeline.india_router`` and
    ``pipeline.planner`` are routinely offline doubles whose signatures predate
    this module (``assess(query, *, as_of=None)``). Probing the signature keeps
    every one of those callers working untouched while the real
    implementations receive the full context.
    """
    try:
        parameters = inspect.signature(func).parameters
    except (TypeError, ValueError):  # builtins, C callables, exotic wrappers
        return False
    for parameter in parameters.values():
        if parameter.name == "time_context" and parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def call_with_time_context(func: Callable[..., Any], *args: Any, time_context: TimeContext | None = None, **kwargs: Any) -> Any:
    """Call ``func``, passing ``time_context`` only if it can accept it."""
    if time_context is not None and accepts_time_context(func):
        kwargs["time_context"] = time_context
    return func(*args, **kwargs)
