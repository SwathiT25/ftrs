"""Tests that a truncated evidence block cannot leave a citable dangling marker.

`format_evidence_for_prompt` caps the block at `MAX_EVIDENCE_BLOCK_CHARS` and returns
`(text, numbered)`. It used to truncate the TEXT while returning the FULL `numbered`
map, so a `[n]` referencing a cut item passed `citation_check.find_invalid_markers`
(the number really is in `numbered`) and `analyst._build_citations` then promoted it
to a real Citation - a citation pointing at evidence the model was never shown.

ARCHITECTURE.md §6 claims an out-of-range marker is the only failure mode left. That
holds only if the rendered text and `numbered` are derived from the same cut, which
is what these tests pin down.
"""

from __future__ import annotations

import app.agents.evidence_format as ef
from app.agents.citation_check import find_invalid_markers
from app.agents.schemas import Subquery


def _item(pk: int, text_len: int = 400) -> dict:
    return {
        "platform": "twitter", "pk": str(pk), "author": f"a{pk}",
        "timestamp": "2026-01-05", "url": f"https://example.test/{pk}",
        "text": f"{pk}-" + ("x" * text_len),
    }


def _render(n_items: int, budget: int, monkeypatch):
    monkeypatch.setattr(ef, "MAX_EVIDENCE_BLOCK_CHARS", budget)
    subqueries = [Subquery(subquery_id="sq_1", subquery="topic")]
    evidence = {"sq_1": [_item(i) for i in range(1, n_items + 1)]}
    return ef.format_evidence_for_prompt(subqueries, evidence)


class TestTruncationPrunesNumbered:
    def test_no_marker_in_numbered_is_absent_from_the_text(self, monkeypatch):
        """The core invariant: everything citable must be visible."""
        text, numbered = _render(40, 3000, monkeypatch)
        assert numbered, "expected at least one surviving item"
        for n in numbered:
            assert f"   [{n}] (" in text

    def test_truncation_actually_dropped_something(self, monkeypatch):
        text, numbered = _render(40, 3000, monkeypatch)
        assert len(numbered) < 40
        assert "truncated to fit context budget" in text

    def test_a_dropped_marker_is_now_reported_invalid(self, monkeypatch):
        """Before the fix this was the silent failure: the highest rendered number
        was gone from the text but still present in `numbered`, so validation passed
        and a Citation was built for evidence the model never saw."""
        _, numbered = _render(40, 3000, monkeypatch)
        dropped = 40
        assert dropped not in numbered
        assert find_invalid_markers(f"claim [{dropped}]", numbered) == [dropped]

    def test_cut_lands_on_a_line_boundary(self, monkeypatch):
        """A mid-line cut strands a half-rendered evidence item that still reads as
        a complete one."""
        text, _ = _render(40, 3000, monkeypatch)
        body = text.split("\n\n[...evidence pack")[0]
        for line in body.splitlines():
            if line.strip().startswith("["):
                # Every rendered evidence line keeps its full "   [n] (tag) text" shape.
                assert ") " in line

    def test_untruncated_block_is_unchanged(self, monkeypatch):
        text, numbered = _render(3, 100_000, monkeypatch)
        assert len(numbered) == 3
        assert "truncated to fit context budget" not in text
        assert find_invalid_markers("a [1] b [2] c [3]", numbered) == []

    def test_surviving_numbers_stay_contiguous_from_one(self, monkeypatch):
        """The block numbers sequentially as it renders, so a cut removes a suffix -
        analyst._build_citations renumbers to 1..n afterwards, but only if what
        survives is the PREFIX."""
        _, numbered = _render(40, 3000, monkeypatch)
        assert sorted(numbered) == list(range(1, len(numbered) + 1))
