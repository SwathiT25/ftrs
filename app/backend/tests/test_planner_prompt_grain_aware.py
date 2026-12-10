"""T37: per-grain planner system prompt assembly.

query_planner_v2.md is deliberately NOT split on disk (see
planner_prompt.py's load_system_prompt() docstring for the full reasoning):
tests/test_metadata_prefilter.py's TestPlannerPromptFilterVocabularyInSync
(off-limits, T15-T19 track) reads that file directly by path and asserts on
its raw "**Keyword fields**"/"**Integer fields**"/etc. content, so physically
removing that section from the file would break an off-limits test outright.
Instead, load_system_prompt(profile) locates the shared "## Legal
metadata_filters fields" marker in the (untouched) file text at call time and
concatenates the shared body with a grain-specific partial
(query_planner_v2_fields_chunk.md / query_planner_v2_fields_article.md).

This file proves:
- chunk grain's assembled prompt is byte-identical to today's full
  query_planner_v2.md content (the same load-bearing guarantee T31-T36 gave
  for their own byte-identical clauses).
- article grain's assembled prompt contains real article-grain field names
  and does NOT contain chunk-grain-only field names.
- query_planner_v2_fields_chunk.md is itself a byte-identical copy of the
  section it stands in for.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.planner_prompt import (
    _FIELDS_SECTION_MARKER,
    _PROMPT_PATH,
    load_system_prompt,
)

_PROMPTS_DIR = Path(_backend_dir) / "rag_pipeline_updated" / "prompts"


class TestChunkGrainPromptByteIdentical:
    def test_assembled_chunk_prompt_matches_original_file_exactly(self):
        original = _PROMPT_PATH.read_text(encoding="utf-8")
        assembled = load_system_prompt(CHUNK_GRAIN_PROFILE)
        assert assembled == original

    def test_default_profile_is_chunk_grain(self):
        # load_system_prompt() with no argument must be identical to
        # load_system_prompt(CHUNK_GRAIN_PROFILE) -- existing call sites that
        # do not pass a profile keep today's exact prompt.
        assert load_system_prompt() == load_system_prompt(CHUNK_GRAIN_PROFILE)

    def test_chunk_fields_partial_is_byte_identical_copy_of_original_section(self):
        original = _PROMPT_PATH.read_text(encoding="utf-8")
        marker_index = original.index(_FIELDS_SECTION_MARKER)
        original_tail = original[marker_index:]
        partial = (_PROMPTS_DIR / "query_planner_v2_fields_chunk.md").read_text(encoding="utf-8")
        assert partial == original_tail


class TestArticleGrainPromptFieldContent:
    def test_contains_article_grain_field_names(self):
        prompt = load_system_prompt(ARTICLE_GRAIN_PROFILE)
        for name in (
            "gkg.persons", "gkg.organizations", "gkg.themes",
            "gdelt.globaleventid", "ingested_at", "updated_at",
            "gkg.locations_geo", "article_id", "gkg.tone.word_count",
        ):
            assert name in prompt, name

    def test_does_not_contain_chunk_only_field_names(self):
        prompt = load_system_prompt(ARTICLE_GRAIN_PROFILE)
        for name in (
            "chunk_id", "risk.risk_score", "risk.threat_level",
            "chunker_version", "heading_source",
        ):
            assert name not in prompt, name

    def test_published_at_documented_as_always_null_not_usable(self):
        prompt = load_system_prompt(ARTICLE_GRAIN_PROFILE)
        assert "published_at" in prompt
        # The Date fields' actual field-list line (the terse backtick-only
        # line at the end of that subsection, mirroring the chunk partial's
        # own style) must list only the two usable fields -- published_at's
        # mention lives in the cautionary prose above it, not here.
        date_section_start = prompt.index("**Date fields**")
        date_section_end = prompt.index("**Geo field**")
        date_lines = [
            line for line in prompt[date_section_start:date_section_end].splitlines() if line.strip()
        ]
        date_field_list_line = date_lines[-1]
        assert date_field_list_line == "`ingested_at`, `updated_at`."

    def test_unknown_grain_raises_index_grain_config_error(self):
        from dataclasses import dataclass
        from rag_pipeline_updated.index_profile import IndexGrainConfigError

        @dataclass(frozen=True)
        class _BogusProfile:
            grain: str = "paragraph"

        try:
            load_system_prompt(_BogusProfile())
            assert False, "expected IndexGrainConfigError"
        except IndexGrainConfigError:
            pass

    def test_shares_same_preamble_body_as_chunk_grain(self):
        chunk_prompt = load_system_prompt(CHUNK_GRAIN_PROFILE)
        article_prompt = load_system_prompt(ARTICLE_GRAIN_PROFILE)
        marker_index = chunk_prompt.index(_FIELDS_SECTION_MARKER)
        assert chunk_prompt[:marker_index] == article_prompt[:marker_index]


class TestQueryPlannerProfileConstructorParam:
    def test_default_profile_is_chunk_grain(self):
        from rag_pipeline_updated.planner import QueryPlanner

        planner = QueryPlanner(planner_callable=lambda q, a: "{}")
        assert planner.profile is CHUNK_GRAIN_PROFILE

    def test_explicit_article_profile_is_stored(self):
        from rag_pipeline_updated.planner import QueryPlanner

        planner = QueryPlanner(
            planner_callable=lambda q, a: "{}", profile=ARTICLE_GRAIN_PROFILE
        )
        assert planner.profile is ARTICLE_GRAIN_PROFILE
