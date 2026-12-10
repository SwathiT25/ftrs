"""Tests that a search tool's own `stats` payload survives into the answer.

`tools/author_tools.py::_not_found` deliberately distinguishes three different empty
results:

  1. the account NAME never resolved (a typo, or an account not in the corpus),
  2. the account resolved but has no indexed content (an empty feed),
  3. everything else - the corpus genuinely holds nothing on the topic.

Scout's `_harvest` used to read only `payload["evidence"]` and drop
`payload["stats"]` wholesale, so all three collapsed into one answer reading "no
evidence was retrieved" - which asserts (3), the wrong finding for (1) and (2). The
tests here follow that signal end to end: harvest -> orchestrator -> the two
answer-producing routes.

Also covers `_assign_subquery_ids`, the single source of truth these notes are keyed
on. Three places used to derive that mapping independently and disagree, which left
evidence from an id-less call attributed to `None` and rendered under no section.
"""

from __future__ import annotations

import sys
import types

import pytest

from app.agents.direct_answer import (
    CONVERSATIONAL_REPLY,
    NO_RESULTS_REPLY,
    build_direct_answer,
)
from app.agents.evidence_format import describe_retrieval_note, format_evidence_for_prompt
from app.agents.schemas import Subquery


@pytest.fixture
def scout_module(monkeypatch):
    """Import scout with `faiss` stubbed.

    scout pulls in the FAISS-backed retrieval chain at module scope via
    tools/platform_tools.py, and faiss is not installed in every environment.
    Stubbed through monkeypatch so it is restored afterwards, unlike the
    never-restored sys.modules stubs conftest.py calls out.
    """
    if "faiss" not in sys.modules:
        monkeypatch.setitem(sys.modules, "faiss", types.ModuleType("faiss"))
    from app.agents import scout

    return scout


def _call(name: str, **args) -> dict:
    return {"id": f"call_{name}", "function": {"name": name, "arguments": dict(args)}}


def _dispatched(name: str, payload: dict, *, success: bool = True,
                error: str | None = None) -> dict:
    """One entry shaped the way `dispatch_tool_calls` returns them."""
    result = {"success": success, "result": payload}
    if error is not None:
        result["error"] = error
    return {"tool_call": _call(name), "tool": name, "arguments": {}, "result": result}


def _not_found_payload(requested: str, platform: str, resolution: str = "no_match",
                       nearby: list[dict] | None = None) -> dict:
    """Mirrors `author_tools._not_found`'s return value exactly."""
    return {
        "evidence": [],
        "stats": {
            "author_not_found": True,
            "platform": platform,
            "requested_author": requested,
            "resolution": resolution,
            "nearby_authors": nearby if nearby is not None else [],
            "evidence_count": 0,
            "subquery_id": "sq_a",
        },
    }


def _evidence(pk: str, platform: str = "twitter_posts", text: str = "a post") -> dict:
    return {"platform": platform, "pk": pk, "text": text, "author": "someone",
            "timestamp": "2026-01-05", "url": f"https://example.test/{pk}"}


class TestAssignSubqueryIds:
    def test_model_supplied_ids_are_used_verbatim(self, scout_module):
        calls = [_call("search_all_platforms", subquery_id="sq_a"),
                 _call("search_all_platforms", subquery_id="sq_b")]
        assert scout_module._assign_subquery_ids(calls) == ["sq_a", "sq_b"]

    def test_missing_ids_are_synthesized_in_call_order(self, scout_module):
        calls = [_call("list_authors", platform="twitter_posts"),
                 _call("get_content_by_author", author="someone")]
        assert scout_module._assign_subquery_ids(calls) == ["sq_1", "sq_2"]

    def test_a_synthesized_id_never_shadows_a_model_supplied_one(self, scout_module):
        """Otherwise two distinct subqueries silently merge into one bucket.

        The model supplying `sq_1` for the second call is enough to make the naive
        `f"sq_{n}"` counter collide on the first.
        """
        calls = [_call("get_content_by_author", author="someone"),
                 _call("search_all_platforms", subquery_id="sq_1")]
        ids = scout_module._assign_subquery_ids(calls)
        assert ids == ["sq_2", "sq_1"]
        assert len(set(ids)) == 2

    def test_repeated_id_maps_to_one_subquery(self, scout_module):
        calls = [_call("search_all_platforms", subquery_id="sq_a", semantic_query="one"),
                 _call("search_twitter_posts", subquery_id="sq_a", semantic_query="two")]
        ids = scout_module._assign_subquery_ids(calls)
        assert ids == ["sq_a", "sq_a"]
        subqueries = scout_module._build_subqueries(calls, ids)
        assert [s.subquery_id for s in subqueries] == ["sq_a"]
        # First call in wins the label.
        assert subqueries[0].subquery == "one"

    def test_author_tools_label_falls_back_to_the_account_name(self, scout_module):
        """Author tools are legitimately called with no semantic_query at all."""
        calls = [_call("get_content_by_author", author="Irrawaddy News",
                       subquery_id="sq_a"),
                 _call("get_youtube_comments_for_channel", channel="Some Channel",
                       subquery_id="sq_b")]
        subqueries = scout_module._build_subqueries(
            calls, scout_module._assign_subquery_ids(calls))
        assert [s.subquery for s in subqueries] == ["Irrawaddy News", "Some Channel"]


class TestHarvestKeepsToolStats:
    def test_author_not_found_becomes_a_note_on_its_subquery(self, scout_module):
        dispatched = [_dispatched(
            "get_content_by_author",
            _not_found_payload("irrawadi news", "youtube_videos",
                               nearby=[{"author": "Irrawaddy News", "count": 412}]),
        )]
        evidence, stats = scout_module._harvest(dispatched, ["sq_a"])

        assert evidence == []
        note = stats["subquery_notes"]["sq_a"][0]
        assert note["kind"] == "author_not_found"
        assert note["requested"] == "irrawadi news"
        assert note["platform"] == "youtube_videos"
        assert note["resolution"] == "no_match"
        assert note["nearby_authors"] == [{"author": "Irrawaddy News", "count": 412}]

    def test_a_successful_search_produces_no_notes(self, scout_module):
        dispatched = [_dispatched("search_all_platforms",
                                  {"evidence": [_evidence("1")], "stats": {}})]
        _, stats = scout_module._harvest(dispatched, ["sq_a"])
        assert stats["subquery_notes"] == {}

    def test_evidence_is_attributed_to_a_synthesized_id(self, scout_module):
        """The bug the id unification fixes.

        A call the model gave no `subquery_id` got a synthesized id on its
        `Subquery`, but `known_ids` was built only from model-supplied ids - so the
        id was rejected here and the evidence landed under `None`, rendering under
        no section at all.
        """
        dispatched = [_dispatched("get_content_by_author",
                                  {"evidence": [_evidence("1")], "stats": {}})]
        evidence, _ = scout_module._harvest(dispatched, ["sq_1"])
        assert [e["subquery_id"] for e in evidence] == ["sq_1"]

    def test_a_failed_tool_contributes_an_error_not_a_note(self, scout_module):
        dispatched = [_dispatched("get_content_by_author", {}, success=False,
                                  error="connection refused")]
        _, stats = scout_module._harvest(dispatched, ["sq_a"])
        assert stats["tool_errors"] == ["get_content_by_author: connection refused"]
        assert stats["subquery_notes"] == {}
        assert stats["failed"] is True

    def test_notes_and_evidence_coexist_on_different_subqueries(self, scout_module):
        dispatched = [
            _dispatched("get_content_by_author",
                        _not_found_payload("nobody", "twitter_posts")),
            _dispatched("search_all_platforms",
                        {"evidence": [_evidence("1")], "stats": {}}),
        ]
        evidence, stats = scout_module._harvest(dispatched, ["sq_a", "sq_b"])
        assert list(stats["subquery_notes"]) == ["sq_a"]
        assert [e["subquery_id"] for e in evidence] == ["sq_b"]


class TestEvidenceBlockRendersNotes:
    def test_note_replaces_the_generic_empty_line(self):
        subqueries = [Subquery(subquery_id="sq_a", subquery="irrawadi news")]
        notes = {"sq_a": [{"kind": "author_not_found", "platform": "youtube_videos",
                           "requested": "irrawadi news", "resolution": "no_match",
                           "nearby_authors": [{"author": "Irrawaddy News", "count": 9}]}]}

        block, numbered = format_evidence_for_prompt(subqueries, {"sq_a": []},
                                                     notes=notes)

        assert "NO EVIDENCE RETRIEVED FOR THIS SUBQUERY." not in block
        assert 'NO ACCOUNT MATCHING "irrawadi news" EXISTS ON youtube_videos' in block
        assert "Irrawaddy News" in block
        assert numbered == {}

    def test_note_line_carries_no_citation_marker(self):
        """Notes must be uncitable: they are not posts, and a `[n]` on one would
        let the Analyst cite a retrieval diagnostic as a source."""
        subqueries = [Subquery(subquery_id="sq_a", subquery="nobody")]
        notes = {"sq_a": [{"kind": "author_not_found", "platform": "twitter_posts",
                           "requested": "nobody", "resolution": "no_match",
                           "nearby_authors": []}]}

        block, numbered = format_evidence_for_prompt(subqueries, {"sq_a": []},
                                                     notes=notes)

        note_line = next(ln for ln in block.splitlines() if "NO ACCOUNT MATCHING" in ln)
        assert "[1]" not in note_line
        assert note_line.strip().startswith("(")
        assert numbered == {}

    def test_empty_bucket_with_no_note_keeps_the_generic_line(self):
        subqueries = [Subquery(subquery_id="sq_a", subquery="floods")]
        block, _ = format_evidence_for_prompt(subqueries, {"sq_a": []})
        assert "NO EVIDENCE RETRIEVED FOR THIS SUBQUERY." in block

    def test_note_and_evidence_both_render_when_both_exist(self):
        """One author tool can miss while another search for the same subquery
        succeeds; the numbering must still be correct."""
        subqueries = [Subquery(subquery_id="sq_a", subquery="irrawaddy")]
        notes = {"sq_a": [{"kind": "author_not_found", "platform": "twitter_posts",
                           "requested": "nobody", "resolution": "no_match",
                           "nearby_authors": []}]}

        block, numbered = format_evidence_for_prompt(
            subqueries, {"sq_a": [_evidence("p1"), _evidence("p2")]}, notes=notes)

        assert "NO ACCOUNT MATCHING" in block
        assert set(numbered) == {1, 2}
        assert "   [1] (" in block and "   [2] (" in block

    def test_resolved_but_empty_channel_reads_differently(self):
        note = {"kind": "author_not_found", "platform": "youtube_videos",
                "requested": "Irrawaddy News",
                "resolution": "channel_has_no_videos", "nearby_authors": []}
        described = describe_retrieval_note(note)
        assert "RESOLVED ON youtube_videos BUT HAS NO INDEXED CONTENT" in described
        assert "NO ACCOUNT MATCHING" not in described

    def test_unknown_note_kind_renders_nothing(self):
        assert describe_retrieval_note({"kind": "something_else"}) == ""


class TestDirectAnswerEmptyResult:
    def test_empty_evidence_no_longer_returns_the_greeting(self):
        """The bug: both empty paths returned CONVERSATIONAL_REPLY, so "I found
        nothing" answered with "Hi! I'm a social-media intelligence assistant..."."""
        subqueries = [Subquery(subquery_id="sq_a", subquery="floods")]
        answer = build_direct_answer(subqueries, {"sq_a": []})

        assert answer.answer != CONVERSATIONAL_REPLY
        assert answer.answer == NO_RESULTS_REPLY
        assert answer.citations == []

    def test_empty_evidence_with_a_note_reports_the_unmatched_name(self):
        subqueries = [Subquery(subquery_id="sq_a", subquery="irrawadi news")]
        notes = {"sq_a": [{"kind": "author_not_found", "platform": "youtube_videos",
                           "requested": "irrawadi news", "resolution": "no_match",
                           "nearby_authors": [{"author": "Irrawaddy News", "count": 9}]}]}

        answer = build_direct_answer(subqueries, {"sq_a": []}, notes=notes)

        assert answer.answer != NO_RESULTS_REPLY
        assert answer.answer != CONVERSATIONAL_REPLY
        assert 'could not find an account matching "irrawadi news"' in answer.answer
        assert "Irrawaddy News" in answer.answer
        # User-facing prose, not the prompt's flagged form.
        assert "NO ACCOUNT MATCHING" not in answer.answer

    def test_resolved_but_empty_channel_says_so(self):
        subqueries = [Subquery(subquery_id="sq_a", subquery="Irrawaddy News")]
        notes = {"sq_a": [{"kind": "author_not_found", "platform": "youtube_videos",
                           "requested": "Irrawaddy News",
                           "resolution": "channel_has_no_videos",
                           "nearby_authors": []}]}

        answer = build_direct_answer(subqueries, {"sq_a": []}, notes=notes)

        assert "no content indexed" in answer.answer
        assert "could not find an account" not in answer.answer

    def test_evidence_present_is_unaffected(self):
        subqueries = [Subquery(subquery_id="sq_a", subquery="floods")]
        answer = build_direct_answer(subqueries, {"sq_a": [_evidence("p1")]})

        assert answer.answer.startswith("Here's what I found")
        assert len(answer.citations) == 1
        assert "[1]" in answer.answer


class TestOrchestratorThreadsNotesThrough:
    """The seam between the two halves above.

    `_harvest` producing a note and `direct_answer`/`evidence_format` rendering one
    are both covered, but neither proves the orchestrator actually carries
    `scout_stats["subquery_notes"]` from one to the other - which is precisely where
    this could silently do nothing.
    """

    @pytest.fixture
    def orchestrator_module(self, monkeypatch):
        if "faiss" not in sys.modules:
            monkeypatch.setitem(sys.modules, "faiss", types.ModuleType("faiss"))
        from app.agents import orchestrator

        return orchestrator

    @staticmethod
    def _stub_scout(orchestrator, monkeypatch, *, route, notes):
        from app.agents.schemas import Begin

        begin = Begin(resolved_query="what has irrawadi news posted",
                      route=route, route_confidence="high")
        subqueries = [Subquery(subquery_id="sq_a", subquery="irrawadi news")]
        stats = {"tools_called": ["get_content_by_author"], "tool_errors": [],
                 "evidence_count": 0, "subquery_notes": notes, "failed": False}

        monkeypatch.setattr(orchestrator.scout, "run_scout",
                            lambda *a, **k: (begin, subqueries, {"sq_a": []}, stats))
        # Enrichment only, and it needs a live DB - not what this test is about.
        monkeypatch.setattr(orchestrator, "_build_volume_trend", lambda *a, **k: None)

    NOTE = {"sq_a": [{"kind": "author_not_found", "platform": "youtube_videos",
                      "requested": "irrawadi news", "resolution": "no_match",
                      "nearby_authors": [{"author": "Irrawaddy News", "count": 9}]}]}

    def test_listing_route_reports_the_unmatched_name(self, orchestrator_module,
                                                       monkeypatch):
        self._stub_scout(orchestrator_module, monkeypatch, route="listing",
                         notes=self.NOTE)

        result = orchestrator_module.answer_query("what has irrawadi news posted")

        assert result["success"] is True
        assert result["route"] == "listing"
        assert 'could not find an account matching "irrawadi news"' in result["answer"]
        assert result["run_stats"]["scout"]["subquery_notes"] == self.NOTE

    def test_listing_route_with_no_note_says_it_found_nothing(self, orchestrator_module,
                                                               monkeypatch):
        self._stub_scout(orchestrator_module, monkeypatch, route="listing", notes={})

        result = orchestrator_module.answer_query("posts about floods")

        assert result["answer"] == NO_RESULTS_REPLY
        assert result["answer"] != CONVERSATIONAL_REPLY

    def test_analysis_route_gets_the_note_in_its_evidence_block(self, orchestrator_module,
                                                                 monkeypatch):
        """Assert on what the Analyst is actually handed, not on its output."""
        self._stub_scout(orchestrator_module, monkeypatch, route="analysis",
                         notes=self.NOTE)

        seen: dict = {}

        def _capture(subqueries, evidence_by_subquery, trends=None, agent=None, *,
                     notes=None):
            seen["notes"] = notes
            block, _ = format_evidence_for_prompt(subqueries, evidence_by_subquery,
                                                  trends, notes=notes)
            seen["block"] = block
            raise RuntimeError("stop after capturing the prompt input")

        monkeypatch.setattr(orchestrator_module.analyst, "analyze", _capture)

        result = orchestrator_module.answer_query("what has irrawadi news posted")

        assert result["success"] is False and result["stage"] == "analysis"
        assert seen["notes"] == self.NOTE
        assert 'NO ACCOUNT MATCHING "irrawadi news" EXISTS ON youtube_videos' in seen["block"]
        assert "NO EVIDENCE RETRIEVED FOR THIS SUBQUERY." not in seen["block"]
