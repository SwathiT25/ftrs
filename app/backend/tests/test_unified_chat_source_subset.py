"""Hybrid plans that cover only one authorized source are completed, not rejected (2026-10-14 regression:
"latest 5 X post from @handle" in Hybrid -> planner planned Social only -> unified_chat_turn_failed)."""
import pytest

from unified_chat.contracts import RetrievalQuery, SourcePlan, UnifiedPlan
from unified_chat.orchestrator import UnifiedPlanError
import unified_chat.orchestrator as orch

Cls = next(v for k, v in vars(orch).items() if isinstance(v, type) and hasattr(v, "_complete_source_set"))


def _plan(**sources):
    return UnifiedPlan(standalone_query="latest 5 X posts from @Rational314159", india_relevance="n/a",
                       route="listing", **sources)


def _sp(source):
    return SourcePlan(source=source, subqueries=(RetrievalQuery(id="q1", semantic_query="x", keyword_query="x"),))


def test_hybrid_social_only_plan_gets_a_news_fallback():
    out = Cls._complete_source_set(_plan(social=_sp("social")), {"news", "social"})
    assert out.social is not None and out.news is not None
    assert out.news.subqueries[0].semantic_query == "latest 5 X posts from @Rational314159"
    assert out.news.source == "news"


def test_complete_plan_is_unchanged():
    p = _plan(news=_sp("news"), social=_sp("social"))
    assert Cls._complete_source_set(p, {"news", "social"}) is p


def test_unauthorized_source_still_rejected():
    with pytest.raises(UnifiedPlanError):
        Cls._complete_source_set(_plan(news=_sp("news"), social=_sp("social")), {"social"})


def test_empty_plan_still_rejected():
    with pytest.raises(UnifiedPlanError):
        Cls._complete_source_set(_plan(), {"news", "social"})


def test_single_mode_matching_plan_passes():
    p = _plan(social=_sp("social"))
    assert Cls._complete_source_set(p, {"social"}) is p


def test_default_recent_with_bad_strict_window_parses():
    """The model's bounds are ignored for default_recent, so a reversed strict window must not fail parsing."""
    from datetime import datetime, timezone
    from unified_chat.intake import IntakeDecision
    t = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
    d = IntakeDecision(action="retrieve", start_utc=t, end_utc=t, strict=True, time_mode="default_recent")
    assert d.time_mode == "default_recent"


def test_explicit_strict_reversed_window_still_rejected():
    from datetime import datetime, timezone
    from unified_chat.intake import IntakeDecision
    t = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc)
    with pytest.raises(Exception):
        IntakeDecision(action="retrieve", start_utc=t, end_utc=t, strict=True, time_mode="explicit")
