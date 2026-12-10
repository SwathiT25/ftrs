"""Tests for grouped-marker normalization and citation linkification.

Covers the two ends of the marker lifecycle added to app/agents/citation_check.py:

- `normalize_grouped_markers()` runs before validation, so `[3, 18]` stops
  skipping both the invalid-marker check and the renumbering pass.
- `linkify_markers()` runs after everything else, turning final `[n]` markers into
  markdown links - and specifically AFTER orchestrator's raw-id scrub, which would
  otherwise rewrite each link's own destination.

Pure functions only: no Postgres, no embedding server, no LLM.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from app.agents import citation_check  # noqa: E402


def _citation(pk="p1", url="https://example.com/post/1", platform="reddit",
              author="someone", text="a representative snippet"):
    """A citation as a plain dict, using `schemas.Citation`'s own field names.

    Dicts rather than the pydantic model on purpose: `citation_check` imports
    nothing but `re`, and several news-side test modules replace `pydantic` in
    `sys.modules` with a MagicMock at import time without restoring it. Importing
    the model here would make this file's collection depend on which other tests
    ran first. `linkify_markers` accepts either shape (see `_field`), and
    `test_citations_may_be_model_objects` covers the model path.
    """
    return {"platform": platform, "pk": pk, "url": url, "author": author,
            "quote_or_summary": text}


def _link(n, url="https://example.com/post/1", title="reddit - someone - a representative snippet"):
    r"""The markdown `linkify_markers` is expected to emit.

    Brackets in the link text are escaped so the rendered anchor still reads
    `[n]` rather than a bare `n`; the destination is angle-bracket wrapped so a
    URL containing `)` cannot terminate it early.
    """
    return f"[\\[{n}\\]](<{url}>" + (f' "{title}")' if title else ")")


# --------------------------------------------------------------------------- #
# normalize_grouped_markers                                                    #
# --------------------------------------------------------------------------- #
def test_grouped_marker_is_split_into_single_markers():
    assert citation_check.normalize_grouped_markers(
        "both sources agree [3, 18]."
    ) == "both sources agree [3][18]."


def test_grouped_marker_tolerates_irregular_spacing():
    for raw in ("[3,18]", "[3, 18]", "[ 3 , 18 ]", "[3 ,18]"):
        assert citation_check.normalize_grouped_markers(raw) == "[3][18]"


def test_grouped_marker_handles_more_than_two_numbers():
    assert citation_check.normalize_grouped_markers("counts [1, 2, 4]") == "counts [1][2][4]"


def test_single_markers_and_non_numeric_brackets_are_untouched():
    text = "plain [5] and [not, numbers] and [] stay as they are"
    assert citation_check.normalize_grouped_markers(text) == text


def test_grouped_markers_are_invisible_to_the_marker_helpers_before_normalizing():
    """The bug this normalization exists to fix, pinned so it can't come back."""
    assert citation_check.markers_in("[3, 18]") == []
    # ...and are found once normalized.
    assert citation_check.markers_in(citation_check.normalize_grouped_markers("[3, 18]")) == [3, 18]


def test_normalized_group_survives_validation_and_renumbering():
    """End-to-end over the sequence analyst.analyze() runs.

    Evidence positions 3 and 18 are real; 99 is not. After normalization the group
    is validated like any other marker, the hallucinated one is stripped, and the
    survivors are renumbered onto a contiguous 1-based citations list.
    """
    numbered_evidence = {3: {"pk": "a"}, 18: {"pk": "b"}}
    text = citation_check.normalize_grouped_markers("both agree [3, 18], but [99] does not.")

    bad = citation_check.find_invalid_markers(text, numbered_evidence)
    assert bad == [99]

    text = citation_check.strip_markers(text, bad)
    used = list(dict.fromkeys(citation_check.markers_in(text)))
    assert used == [3, 18]

    remapped = citation_check.renumber_markers(text, {old: new for new, old in enumerate(used, start=1)})
    assert remapped == "both agree [1][2], but  does not."


# --------------------------------------------------------------------------- #
# linkify_markers                                                              #
# --------------------------------------------------------------------------- #
def test_marker_becomes_markdown_link_with_title():
    out = citation_check.linkify_markers("as reported [1].", [_citation()])
    assert out == f"as reported {_link(1)}."


def test_each_marker_links_to_its_own_citation():
    citations = [
        _citation(pk="a", url="https://example.com/a"),
        _citation(pk="b", url="https://example.com/b"),
    ]
    out = citation_check.linkify_markers("first [1] second [2]", citations)
    assert out == f"first {_link(1, 'https://example.com/a')} second {_link(2, 'https://example.com/b')}"


def test_repeated_marker_is_linked_every_time():
    out = citation_check.linkify_markers("[1] and again [1]", [_citation()])
    assert out.count("(<https://example.com/post/1>") == 2


def test_url_containing_parentheses_stays_one_link():
    """The reason destinations are angle-bracket wrapped - a bare destination
    would terminate at the first `)` and emit broken markup."""
    url = "https://example.com/wiki/Kashmir_(region)"
    out = citation_check.linkify_markers("[1]", [_citation(url=url)])
    assert out == _link(1, url)


def test_marker_without_url_is_left_as_plain_text():
    assert citation_check.linkify_markers("[1]", [_citation(url=None)]) == "[1]"


def test_out_of_range_marker_is_left_as_plain_text():
    assert citation_check.linkify_markers("[1] and [7]", [_citation()]).endswith("and [7]")


def test_marker_index_zero_is_left_as_plain_text():
    """`[0]` has no citation - 1-based numbering means index 0 would wrap to the
    last entry under naive list indexing."""
    assert citation_check.linkify_markers("[0]", [_citation()]) == "[0]"


def test_url_with_unsafe_characters_is_left_as_plain_text():
    for url in ("https://example.com/a b", "https://example.com/<x>", "https://example.com/a\tb"):
        assert citation_check.linkify_markers("[1]", [_citation(url=url)]) == "[1]"


def test_empty_citations_list_returns_text_unchanged():
    assert citation_check.linkify_markers("nothing to cite [1]", []) == "nothing to cite [1]"


def test_title_omits_missing_fields_and_flattens_quotes():
    citation = _citation(platform="telegram", url="https://example.com/t",
                         author=None, text='he said "go home"')
    out = citation_check.linkify_markers("[1]", [citation])
    assert out == _link(1, "https://example.com/t", "telegram - he said 'go home'")


def test_long_title_is_truncated():
    citation = _citation(text="x" * 500)
    out = citation_check.linkify_markers("[1]", [citation])
    title = out.split('"')[1]
    assert title.endswith("...")
    assert len(title) <= 203  # cap + ellipsis


def test_citations_may_be_model_objects():
    """The pipeline passes `schemas.Citation` instances, not dicts - `_field` has
    to read attributes as well as keys. A plain object stands in for the model so
    this file stays free of the pydantic import (see `_citation`)."""
    class _Obj:
        platform, pk, url, author, quote_or_summary = (
            "reddit", "a", "https://example.com/a", None, None)

    assert citation_check.linkify_markers("[1]", [_Obj()]) == _link(1, "https://example.com/a", "reddit")


def test_missing_attributes_do_not_raise():
    """An object lacking the optional fields entirely still linkifies."""
    class _Bare:
        url = "https://example.com/a"

    assert citation_check.linkify_markers("[1]", [_Bare()]) == _link(1, "https://example.com/a", title=None)


# --------------------------------------------------------------------------- #
# scrub_raw_citation_ids, and its ordering against linkify_markers             #
# --------------------------------------------------------------------------- #
def test_scrub_replaces_a_raw_url_echoed_inline():
    citations = [_citation(pk="abcdef123456", url="https://example.com/post/1")]
    out = citation_check.scrub_raw_citation_ids("see https://example.com/post/1 now", citations)
    assert out == "see [1] now"


def test_scrub_leaves_short_bare_ids_alone():
    """A reddit pk of `97` must not turn "97% of users" into "[1]% of users" -
    bare ids are only substituted at >= 10 chars."""
    citations = [_citation(pk="97", url=None)]
    assert citation_check.scrub_raw_citation_ids("97% of users agree", citations) == "97% of users agree"
    # ...but a bracketed short id is still unambiguous, so it is replaced.
    assert citation_check.scrub_raw_citation_ids("as noted [97]", citations) == "as noted [1]"


def test_scrub_then_linkify_produces_intact_links():
    """The order orchestrator.py uses: scrub first, linkify last."""
    citations = [_citation(pk="abcdef123456", url="https://example.com/post/1")]
    answer = "the post at https://example.com/post/1 says so [1]."

    scrubbed = citation_check.scrub_raw_citation_ids(answer, citations)
    assert "https://example.com/post/1" not in scrubbed  # inline URL became a marker

    linked = citation_check.linkify_markers(scrubbed, citations)
    # Both the echoed URL and the original marker are now proper links.
    assert linked.count("(<https://example.com/post/1>") == 2
    assert "(<[1]>" not in linked


def test_linkify_then_scrub_would_corrupt_links():
    """Pins WHY the order above matters - the scrub rewrites its own output's
    destinations if it runs second. Guards against a future reordering."""
    citations = [_citation(url="https://example.com/post/1")]

    linked = citation_check.linkify_markers("cited [1].", citations)
    corrupted = citation_check.scrub_raw_citation_ids(linked, citations)

    # The scrub replaces the URL wherever it appears - including inside the link
    # destination it was never meant to touch - leaving a link pointing at `[1]`.
    assert "(<[1]>" in corrupted
    assert "https://example.com/post/1" not in corrupted
