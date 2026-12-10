"""Tests for Scout's routing contract and the orchestrator's route escalation.

Verifies:
- `Begin.route_confidence` defaults to "high" (so an omitted value degrades to no
  escalation rather than failing validation)
- A low-confidence "listing" is escalated to "analysis" before the Analyst can be
  skipped; a confident listing is left alone
- The system prompt keeps analysis as the default route
"""

from __future__ import annotations

import sys
import types

import pytest
from pydantic import ValidationError

from app.agents.schemas import Begin


@pytest.fixture
def agents_module(monkeypatch):
    """Import scout/orchestrator with `faiss` stubbed.

    Both pull in the FAISS-backed retrieval chain at module scope via
    tools/platform_tools.py, and faiss is not installed in every environment.
    Stubbed through monkeypatch so it is restored afterwards, unlike the
    never-restored sys.modules stubs conftest.py calls out.
    """
    if "faiss" not in sys.modules:
        monkeypatch.setitem(sys.modules, "faiss", types.ModuleType("faiss"))
    from app.agents import orchestrator, scout

    return orchestrator, scout


def _begin(route: str = "analysis", route_confidence: str = "high") -> Begin:
    return Begin(resolved_query="nepal floods", route=route, route_confidence=route_confidence)


class TestBeginRouteConfidence:
    def test_defaults_to_high_when_omitted(self):
        assert Begin(resolved_query="x", route="listing").route_confidence == "high"

    @pytest.mark.parametrize("confidence", ["high", "low"])
    def test_accepts_supported_values(self, confidence):
        assert _begin("listing", confidence).route_confidence == confidence

    def test_rejects_unknown_value(self):
        with pytest.raises(ValidationError):
            Begin(resolved_query="x", route="listing", route_confidence="medium")


class TestEffectiveRoute:
    def test_low_confidence_listing_is_escalated_to_analysis(self, agents_module):
        orchestrator, _ = agents_module
        assert orchestrator._effective_route(_begin("listing", "low")) == ("analysis", True)

    def test_confident_listing_is_left_alone(self, agents_module):
        orchestrator, _ = agents_module
        assert orchestrator._effective_route(_begin("listing", "high")) == ("listing", False)

    @pytest.mark.parametrize("route", ["analysis", "chitchat"])
    @pytest.mark.parametrize("confidence", ["high", "low"])
    def test_other_routes_are_never_rewritten(self, agents_module, route, confidence):
        orchestrator, _ = agents_module
        assert orchestrator._effective_route(_begin(route, confidence)) == (route, False)


class TestScoutPromptDefaultsToAnalysis:
    """A prompt regression here silently reinstates the bare-listing behaviour."""

    def test_prompt_states_analysis_is_the_default_and_bounds_listing(self, agents_module):
        _, scout = agents_module
        prompt = scout.SCOUT_SYSTEM_PROMPT_TEXT
        assert "ANALYSIS IS THE DEFAULT" in prompt
        assert "explicitly" in prompt.lower()
        assert "route_confidence" in prompt

    def test_prompt_documents_the_author_and_channel_plan_fields(self, agents_module):
        """The author dimension is now expressed as `author`/`channel` fields on a
        `begin.searches` entry rather than as separately-callable tools, because the
        model emits `begin` alone (26/26 runs) and never called those tools. The
        prompt must still teach the distinction, and the `author` REQUIRES `platform`
        rule is what makes the pairing come out right."""
        _, scout = agents_module
        prompt = scout.SCOUT_SYSTEM_PROMPT_TEXT
        assert "author" in prompt and "channel" in prompt
        assert "REQUIRES `platform`" in prompt
        # The old failure this guards: a plain search matches mentions, not authorship.
        assert "mention" in prompt.lower()

    def test_plan_item_schema_carries_the_author_rule(self, agents_module):
        _, scout = agents_module
        props = scout._SEARCH_PLAN_ITEM["properties"]
        assert set(props) >= {"subquery_id", "semantic_query", "keyword_query",
                               "platform", "author", "channel"}
        # The platform enum is what kept the model to real table names.
        from app.models.platforms import PLATFORMS
        assert props["platform"]["enum"] == sorted(PLATFORMS.keys())
        assert "Requires `platform`" in props["author"]["description"]

    def test_begin_tool_exposes_route_confidence(self, agents_module):
        _, scout = agents_module
        param = {p.name: p for p in scout._BEGIN_TOOL.parameters}["route_confidence"]
        assert param.required is True
        assert param.enum == ["high", "low"]
