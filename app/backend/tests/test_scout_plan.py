"""Tests for the retrieval plan carried on `begin.searches`.

Scout is supposed to emit `begin` plus one search tool call per angle in a single
turn. Measured against the configured model it emits `begin` and nothing else in 26
of 26 runs, so every non-chitchat query fell through the fail-open to one synthetic
`search_all_platforms` - losing subquery decomposition, the distinct keyword_query,
the scope filter and all three author tools. The plan now travels inside `begin`,
which the model does fill reliably, and `_calls_from_plan` maps it back onto the
tool-call shape the rest of the pipeline already speaks.

These tests pin the mapping and the degradation paths. They are pure-function tests:
no DB, no LLM, no FAISS.
"""

from __future__ import annotations

import sys
import types

import pytest

from app.agents.schemas import Begin, SearchPlan


@pytest.fixture
def scout(monkeypatch):
    """Import scout with `faiss` stubbed.

    scout pulls in the FAISS-backed retrieval chain at module scope via
    tools/platform_tools.py, and faiss is deliberately not installed here. Stubbed
    through monkeypatch so it is restored afterwards, unlike the never-restored
    sys.modules stubs conftest.py calls out.
    """
    if "faiss" not in sys.modules:
        monkeypatch.setitem(sys.modules, "faiss", types.ModuleType("faiss"))
    from app.agents import scout as scout_mod

    return scout_mod


def _args(call: dict) -> dict:
    return call["function"]["arguments"]


def _name(call: dict) -> str:
    return call["function"]["name"]


class TestPlanToToolCallMapping:
    def test_bare_entry_becomes_a_cross_platform_search(self, scout):
        calls, notes = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", semantic_query="transit strike reaction",
                        keyword_query="transit strike commuters")])
        assert notes == []
        assert [_name(c) for c in calls] == ["search_all_platforms"]
        assert _args(calls[0]) == {
            "subquery_id": "sq_1",
            "semantic_query": "transit strike reaction",
            "keyword_query": "transit strike commuters",
        }

    def test_platform_only_becomes_that_platforms_tool(self, scout):
        calls, _ = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", semantic_query="floods",
                        platform="twitter_posts")])
        assert _name(calls[0]) == "search_twitter_posts"
        # The table is in the tool NAME - `build_platform_tools` registers a closure
        # per table, so passing `platform` as a kwarg would be a TypeError.
        assert "platform" not in _args(calls[0])

    def test_author_plus_platform_becomes_the_author_fetch(self, scout):
        calls, notes = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", author="Irrawaddy News",
                        platform="youtube_videos")])
        assert notes == []
        assert _name(calls[0]) == "get_content_by_author"
        a = _args(calls[0])
        assert a["author"] == "Irrawaddy News"
        assert a["platform"] == "youtube_videos"
        # No semantic_query is legitimate here: "what has X posted recently".
        assert "semantic_query" not in a

    def test_channel_becomes_the_youtube_comment_cascade(self, scout):
        calls, _ = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", channel="Irrawaddy News")])
        assert _name(calls[0]) == "get_youtube_comments_for_channel"
        assert _args(calls[0])["channel"] == "Irrawaddy News"
        # `channel` needs no platform - the cascade starts from youtube_videos.
        assert "platform" not in _args(calls[0])

    def test_channel_wins_over_author(self, scout):
        """Both set is contradictory; `channel` is the more specific request
        (audience reaction) so it takes precedence deterministically."""
        calls, _ = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", channel="Some Channel",
                        author="Someone", platform="twitter_posts")])
        assert _name(calls[0]) == "get_youtube_comments_for_channel"

    def test_multiple_entries_preserve_order_and_ids(self, scout):
        calls, _ = scout._calls_from_plan([
            SearchPlan(subquery_id="sq_india", semantic_query="indian coverage"),
            SearchPlan(subquery_id="sq_pak", semantic_query="pakistani coverage"),
        ])
        assert [_args(c)["subquery_id"] for c in calls] == ["sq_india", "sq_pak"]

    def test_missing_subquery_id_is_synthesized(self, scout):
        calls, _ = scout._calls_from_plan(
            [SearchPlan(semantic_query="a"), SearchPlan(semantic_query="b")])
        assert [_args(c)["subquery_id"] for c in calls] == ["sq_1", "sq_2"]


class TestPlanDegradation:
    def test_author_without_platform_degrades_and_says_so(self, scout):
        """`get_content_by_author` needs a table to filter on. Dropping the entry
        would return nothing; silently searching for the name returns posts that
        MENTION it, which is the exact bug the author dimension exists to fix. So it
        degrades AND emits a note."""
        calls, notes = scout._calls_from_plan(
            [SearchPlan(subquery_id="sq_1", author="Irrawaddy News")])

        assert _name(calls[0]) == "search_all_platforms"
        assert _args(calls[0])["semantic_query"] == "Irrawaddy News"
        assert len(notes) == 1
        assert notes[0]["kind"] == "author_filter_unavailable"
        assert notes[0]["requested"] == "Irrawaddy News"
        assert notes[0]["subquery_id"] == "sq_1"

    def test_entry_with_nothing_to_search_on_is_dropped(self, scout):
        calls, notes = scout._calls_from_plan([SearchPlan(subquery_id="sq_1")])
        assert calls == []
        assert notes == []

    def test_every_call_carries_a_semantic_query(self, scout):
        """Every search_* tool requires it; only the author tools make it optional."""
        calls, _ = scout._calls_from_plan([
            SearchPlan(subquery_id="sq_1", author="X"),                    # degraded
            SearchPlan(subquery_id="sq_2", semantic_query="y"),
            SearchPlan(subquery_id="sq_3", platform="reddit_posts", semantic_query="z"),
        ])
        for c in calls:
            if _name(c).startswith("search_"):
                assert _args(c).get("semantic_query")

    def test_unknown_platform_is_dropped_by_the_schema_not_raised(self):
        """A bad enum value must degrade to a cross-platform search rather than fail
        the whole `Begin` contract and burn a retry."""
        plan = SearchPlan(subquery_id="sq_1", semantic_query="x", platform="myspace")
        assert plan.platform is None

    def test_nullish_strings_are_normalized_to_none(self):
        """The model returns the literal string "None"/"null" for unset fields."""
        plan = SearchPlan(subquery_id="sq_1", semantic_query="x",
                          author="none", channel="null", keyword_query="")
        assert plan.author is None
        assert plan.channel is None
        assert plan.keyword_query is None

    def test_begin_accepts_and_normalizes_a_nullish_date(self):
        b = Begin(resolved_query="q", route="analysis", start_date="None",
                  end_date="2026-01-31", searches=[])
        assert b.start_date is None
        assert b.end_date == "2026-01-31"


class TestBeginContract:
    def test_searches_defaults_to_empty(self):
        b = Begin(resolved_query="hi", route="chitchat")
        assert b.searches == []

    def test_searches_parses_nested_dicts(self):
        b = Begin.model_validate({
            "resolved_query": "q", "route": "analysis", "route_confidence": "high",
            "searches": [{"subquery_id": "sq_1", "semantic_query": "x",
                          "platform": "reddit_posts"}],
        })
        assert isinstance(b.searches[0], SearchPlan)
        assert b.searches[0].platform == "reddit_posts"


class TestModelVisibleCatalog:
    def test_only_begin_is_advertised(self, scout):
        """The 15 search tools were advertised and never called - 15,300 of 17,283
        chars of schema on every call for nothing. They stay REGISTERED so
        execute_tool can resolve the plan's calls by name."""
        assert scout._model_visible_tools() == ["begin"]

    def test_search_tools_stay_registered_for_dispatch(self, scout):
        names = {t.name for t in scout._get_tools()}
        assert "begin" in names
        # Everything _calls_from_plan can emit must be resolvable by name.
        assert "search_all_platforms" in names
        assert "get_content_by_author" in names
        assert "get_youtube_comments_for_channel" in names
        assert "search_reddit_posts" in names
        # Harness-invoked only, never model-visible.
        assert "get_full_content" not in names
