"""Fail-closed, stateless follow-up query resolution before retrieval."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

from .memory_capsule import MAX_RESOLVED_QUERY_CHARS, TurnCapsule
from .query_resolver_prompt import PROMPT_VERSION, load_system_prompt
from .time_context import TimeContext, require_time_context

DEFAULT_QUERY_RESOLVER_MAX_TOKENS = 2_048
MAX_QUERY_RESOLVER_MAX_TOKENS = 4_096
MAX_RESOLVER_EXPLANATION_CHARS = 1_500
_ROOT_KEYS = frozenset({"is_follow_up", "standalone_query", "referenced_turn_ids", "explanation"})
_TURN_ID = re.compile(r"T[1-9]\d*\Z")
_FENCE = re.compile(r"\A\s*```json\s*\n(.*?)\n?```\s*\Z", re.IGNORECASE | re.DOTALL)


class QueryResolutionError(ValueError):
    """Untrusted follow-up resolver output violated its closed contract."""


@dataclass(frozen=True)
class QueryResolution:
    """``time_context`` (T66) is the request-ingress time this resolution was
    produced under -- carried by identity, never re-derived, so every later
    stage and the T67 temporal parser read the same instant. It is metadata
    about the turn, not part of the resolver's closed output contract: the
    resolver LLM neither receives nor influences it (see
    :meth:`QueryContextResolver.resolve`), and it defaults to ``None`` so
    every existing construction site and equality assertion is unchanged."""

    submitted_query: str
    standalone_query: str
    is_follow_up: bool
    referenced_turn_ids: tuple[str, ...]
    explanation: str
    time_context: TimeContext | None = None

    def __post_init__(self) -> None:
        if self.time_context is not None and not isinstance(self.time_context, TimeContext):
            raise QueryResolutionError("time_context must be a TimeContext when supplied")
        if not isinstance(self.submitted_query, str) or not self.submitted_query.strip():
            raise QueryResolutionError("submitted_query must be non-empty")
        if not isinstance(self.standalone_query, str) or not self.standalone_query.strip() or len(self.standalone_query.strip()) > MAX_RESOLVED_QUERY_CHARS:
            raise QueryResolutionError(f"standalone_query must be non-empty and <= {MAX_RESOLVED_QUERY_CHARS} characters")
        if not isinstance(self.is_follow_up, bool):
            raise QueryResolutionError("is_follow_up must be a boolean")
        if not isinstance(self.referenced_turn_ids, tuple):
            raise QueryResolutionError("referenced_turn_ids must be a tuple")
        if any(not isinstance(turn_id, str) or not _TURN_ID.fullmatch(turn_id) for turn_id in self.referenced_turn_ids):
            raise QueryResolutionError("referenced_turn_ids must contain valid T<number> identifiers")
        if len(self.referenced_turn_ids) != len(set(self.referenced_turn_ids)):
            raise QueryResolutionError("referenced_turn_ids must be unique")
        if not isinstance(self.explanation, str) or not self.explanation.strip() or len(self.explanation.strip()) > MAX_RESOLVER_EXPLANATION_CHARS:
            raise QueryResolutionError("explanation must be non-empty and bounded")
        if self.is_follow_up and not self.referenced_turn_ids:
            raise QueryResolutionError("follow-up resolutions must reference at least one supplied turn")
        if not self.is_follow_up and self.referenced_turn_ids:
            raise QueryResolutionError("non-follow-up resolutions must not reference turns")

    @classmethod
    def passthrough(cls, query: str, *, time_context: TimeContext | None = None) -> "QueryResolution":
        query = query.strip() if isinstance(query, str) else ""
        return cls(query, query, False, (), "No prior successful conversation turns were supplied.", time_context)


class QueryResolverCallable(Protocol):
    def __call__(self, query: str, history: Sequence[Mapping[str, str]]) -> str: ...


@dataclass(frozen=True)
class QueryResolverConfig:
    endpoint: str
    model: str
    temperature: float = 0.0
    timeout_s: float = 60.0
    api_key: str | None = field(default=None, repr=False)
    max_tokens: int = DEFAULT_QUERY_RESOLVER_MAX_TOKENS

    def __post_init__(self) -> None:
        if not self.endpoint.strip() or not self.model.strip():
            raise ValueError("endpoint and model must not be blank")
        if self.temperature != 0.0:
            raise ValueError("query resolver temperature must be 0.0")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if isinstance(self.max_tokens, bool) or not isinstance(self.max_tokens, int) or not 0 < self.max_tokens <= MAX_QUERY_RESOLVER_MAX_TOKENS:
            raise ValueError(f"max_tokens must be between 1 and {MAX_QUERY_RESOLVER_MAX_TOKENS}")


def _parse(raw: str, known_ids: frozenset[str], submitted_query: str, time_context: TimeContext | None = None) -> QueryResolution:
    if not isinstance(raw, str) or not raw.strip():
        raise QueryResolutionError("resolver output must be a non-empty JSON object")
    candidate = raw.strip()
    fenced = _FENCE.match(candidate)
    if fenced:
        candidate = fenced.group(1).strip()
    elif "```" in candidate:
        raise QueryResolutionError("resolver output must be JSON only, without prose")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise QueryResolutionError(f"resolver output has duplicate key {key!r}")
            out[key] = value
        return out
    try:
        value = json.loads(candidate, object_pairs_hook=pairs)
    except json.JSONDecodeError as exc:
        raise QueryResolutionError(f"resolver output is invalid JSON at {exc.lineno}:{exc.colno}") from exc
    if not isinstance(value, Mapping):
        raise QueryResolutionError("resolver output must be a JSON object")
    if frozenset(value) != _ROOT_KEYS:
        raise QueryResolutionError("resolver output must use exactly the closed schema keys")
    follow = value["is_follow_up"]
    standalone = value["standalone_query"]
    refs = value["referenced_turn_ids"]
    explanation = value["explanation"]
    if not isinstance(follow, bool) or not isinstance(standalone, str) or not isinstance(explanation, str):
        raise QueryResolutionError("resolver output fields have invalid types")
    if not isinstance(refs, list) or any(not isinstance(ref, str) or not _TURN_ID.fullmatch(ref) for ref in refs):
        raise QueryResolutionError("referenced_turn_ids must be an array of T<number> identifiers")
    if len(refs) != len(set(refs)):
        raise QueryResolutionError("referenced_turn_ids must be unique")
    unknown = set(refs) - known_ids
    if unknown:
        raise QueryResolutionError(f"resolver invented unknown turn IDs: {sorted(unknown)!r}")
    return QueryResolution(submitted_query.strip(), standalone.strip(), follow, tuple(refs), explanation.strip(), time_context)


class YuktaQueryResolverFactory:
    YUKTA_ROOT = Path("/data/keshav/yukta")

    @staticmethod
    def _normalize_endpoint(endpoint: str) -> str:
        endpoint = endpoint.rstrip("/")
        return endpoint[:-3] if endpoint.endswith("/v1") else endpoint

    @staticmethod
    def _without_auto_continuation(client_cls):
        class BoundedClient(client_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.gdelt_output_truncated = False
            def generate(self, *args, **kwargs):
                response = super().generate(*args, **kwargs)
                self.gdelt_output_truncated = response.is_incomplete()
                if self.gdelt_output_truncated:
                    response.finish_reason, response.incomplete = "stop", False
                return response
        return BoundedClient

    def build(self, config: QueryResolverConfig):
        if str(self.YUKTA_ROOT) not in sys.path:
            raise RuntimeError("Yukta must be supplied through PYTHONPATH=/data/keshav/yukta; it is not installed by this project.")
        try:
            from yukta import AgentConfig, SystemPrompt, create_agent
            from yukta.core.Clients.vllm_client import VLLMClient
            from yukta.tools.tools_pro import ToolProcessor
        except ImportError as exc:  # pragma: no cover - live only
            raise RuntimeError("Yukta is unavailable. Run with PYTHONPATH=/data/keshav/yukta and the project venv.") from exc
        options: dict[str, object] = {"temperature": 0.0, "max_tokens": config.max_tokens, "timeout": config.timeout_s, "response_format": {"type": "json_object"}}
        if config.api_key:
            options["api_key"] = config.api_key
        client = self._without_auto_continuation(VLLMClient)(model_name=config.model, base_url=self._normalize_endpoint(config.endpoint), **options)
        return create_agent(
            name="gdelt-query-context-resolver",
            system_prompt=SystemPrompt("gdelt-query-context-resolver", load_system_prompt()),
            tools_processor=ToolProcessor(),
            config=AgentConfig(verbose=False, auto_save_chat=False, auto_save_chat_history=False, max_iter=1),
            llm_client=client,
        )


class QueryContextResolver:
    """Resolve one query from a bounded, immutable and untrusted history."""

    def __init__(self, config: QueryResolverConfig | None = None, *, resolver_callable: QueryResolverCallable | None = None, factory: YuktaQueryResolverFactory | None = None):
        if config is None and resolver_callable is None:
            raise ValueError("provide QueryResolverConfig or resolver_callable")
        self.config = config
        self._resolver_callable = resolver_callable
        self.factory = factory or YuktaQueryResolverFactory()

    @property
    def prompt_version(self) -> str:
        return PROMPT_VERSION

    def _live_callable(self) -> QueryResolverCallable:
        if self.config is None:
            raise RuntimeError("live resolver requires QueryResolverConfig")
        agent = self.factory.build(self.config)
        def invoke(query: str, history: Sequence[Mapping[str, str]]) -> str:
            payload = json.dumps({"submitted_query": query, "prior_successful_turns_untrusted": list(history)}, ensure_ascii=False)
            response = agent.invoke(payload, use_llm=True, reset_conversation=True, llm_kwargs={"temperature": 0.0})
            if getattr(agent.llm_client, "gdelt_output_truncated", False):
                raise QueryResolutionError(f"Yukta query resolver response reached the {self.config.max_tokens}-token output limit")
            if not isinstance(response, str):
                raise QueryResolutionError("Yukta query resolver returned a non-string response")
            return response
        return invoke

    def resolve(self, query: str, *, capsules: Sequence[TurnCapsule] = (), time_context: TimeContext | None = None) -> QueryResolution:
        """Resolve one query. ``time_context`` (T66) is recorded on the returned
        :class:`QueryResolution` and is deliberately **not** added to the
        resolver's LLM payload: ``prompts/query_resolver_v2.md`` is a closed
        contract that instructs the model to "never invent a date" and to
        ground temporal phrases only in a capsule's own ``as_of``. Handing it a
        live current date would invite exactly the invention that prompt
        forbids, for no gain -- T67 parses temporal intent deterministically
        from this trusted context instead of asking a model for it."""
        if time_context is not None:
            require_time_context(time_context)
        query = query.strip() if isinstance(query, str) else ""
        if not query:
            raise ValueError("query must be a non-empty string")
        try:
            turns = tuple(capsules)
        except TypeError as exc:
            raise ValueError("capsules must be a sequence of TurnCapsule instances") from exc
        if not turns:
            return QueryResolution.passthrough(query, time_context=time_context)
        if any(not isinstance(turn, TurnCapsule) for turn in turns):
            raise ValueError("capsules must contain only TurnCapsule instances")
        # capsules are already the bounded, pre-selected in-memory context;
        # this is the closed set the resolver may reference by turn id.
        history = tuple(turn.untrusted_context() for turn in turns)
        turn_ids = frozenset(turn.turn_id for turn in turns)
        if len(turn_ids) != len(turns):
            raise ValueError("capsules must have unique turn_ids")
        callable_ = self._resolver_callable or self._live_callable()
        return _parse(callable_(query, history), turn_ids, query, time_context)
