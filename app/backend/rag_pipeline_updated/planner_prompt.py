"""Versioned Query Planner system prompt artifact loader."""

from __future__ import annotations

from pathlib import Path

from .index_profile import CHUNK_GRAIN_PROFILE, IndexGrainProfile, IndexGrainConfigError


PROMPT_VERSION = "2.1.0"
_PROMPTS_DIR = Path(__file__).with_name("prompts")
_PROMPT_PATH = _PROMPTS_DIR / "query_planner_v2.md"
_FIELDS_PARTIAL_PATH = {
    "chunk": _PROMPTS_DIR / "query_planner_v2_fields_chunk.md",
    "article": _PROMPTS_DIR / "query_planner_v2_fields_article.md",
}

# T37: the shared preamble/rules body ends and the grain-specific
# "Legal metadata_filters fields" section begins at this exact heading.
# query_planner_v2.md itself is NOT split on disk (deliberately -- see
# planner_prompt.py's load_system_prompt() docstring below for why): the
# split happens here, in memory, every call. query_planner_v2_fields_chunk.md
# is a byte-identical copy of "everything from this marker to end of file" in
# today's query_planner_v2.md (tests/test_planner_prompt_grain_aware.py
# proves assembling body + that partial reproduces the original file exactly).
_FIELDS_SECTION_MARKER = "## Legal metadata_filters fields"


def load_system_prompt(profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE) -> str:
    """Load the checked-in planner policy, per-grain (T37).

    query_planner_v2.md holds the shared preamble/rules body followed by
    chunk grain's own "Legal metadata_filters fields" section (unchanged,
    today's exact content). Deliberately NOT physically split on disk: this
    function locates ``_FIELDS_SECTION_MARKER`` in that file's text and
    concatenates the shared body with the matching grain's fields partial
    (``query_planner_v2_fields_chunk.md`` or ``query_planner_v2_fields_article.md``)
    in memory instead. This keeps query_planner_v2.md's on-disk content
    100% byte-identical to before T37 -- required because
    tests/test_metadata_prefilter.py's TestPlannerPromptFilterVocabularyInSync
    (off-limits, T15-T19 track) reads that file directly by path and asserts
    on its raw "**Keyword fields**"/"**Integer fields**"/etc. content;
    physically deleting that section from the file (as plan.md's T37 entry
    literally describes) would break that off-limits test outright (a
    missing-substring error, not just a failed assertion). See .pair/log.md's
    T37 entry for the full reasoning.

    For chunk grain (the default), body + the chunk partial reproduces
    today's full query_planner_v2.md content character-for-character --
    proven by tests/test_planner_prompt_grain_aware.py's byte-identical test.
    """
    full_text = _PROMPT_PATH.read_text(encoding="utf-8")
    marker_index = full_text.index(_FIELDS_SECTION_MARKER)
    body = full_text[:marker_index]
    try:
        partial_path = _FIELDS_PARTIAL_PATH[profile.grain]
    except KeyError:
        raise IndexGrainConfigError(
            f"load_system_prompt: no fields partial for grain {profile.grain!r}"
        ) from None
    return body + partial_path.read_text(encoding="utf-8")
