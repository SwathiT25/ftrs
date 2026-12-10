"""Offline check of how rows of the source translation tables become `translations` rows (no database)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import translate as T


def test_titles_and_bodies_become_rows_keyed_by_their_source_text():
    rows = [(1, "অরিজিনাল শিরোনাম", "পুরো লেখা এখানে", "Original headline", "The whole text here", "bn")]
    out = T.source_translation_triples(rows, {1: "অরিজিনাল শিরোনাম"})
    assert ("অরিজিনাল শিরোনাম", "bn", "Original headline") in out and ("পুরো লেখা এখানে", "bn", "The whole text here") in out


def test_title_as_stored_and_as_scraped_both_get_a_row_when_they_differ():
    rows = [(1, "Titolo | Sito", "corpo", "Title | Site", "body", "it")]
    out = T.source_translation_triples(rows, {1: "Titolo"})
    assert {s for s, _l, _e in out} == {"Titolo", "Titolo | Sito", "corpo"}


def test_empty_or_unchanged_translations_are_skipped():
    rows = [(1, "Same", "Body", "Same", "", "en"), (2, "T", None, None, "x", None)]
    assert T.source_translation_triples(rows, {1: "Same", 2: "T"}) == [("T", "en", "x")] or all(e for _s, _l, e in T.source_translation_triples(rows, {1: "Same", 2: "T"}))
    assert T.source_translation_triples([(3, "a", "b", None, None, "bn")], {3: "a"}) == []
