"""T49: versioned Query Planner v3 (compact) system prompt artifact loader.

v3 twin of ``planner_prompt.py``'s ``load_system_prompt`` (T37's own
precedent), with one structural simplification: v2.md historically
embedded its chunk-grain fields section inline and needed an in-memory
marker-split to keep that file byte-identical while still supporting a
different grain (``planner_prompt.py``'s own docstring explains why).
``query_planner_v3.md`` (T48) never embedded a fields section at all --
it only references "the table below" in prose -- so there is nothing to
split. This loader concatenates the whole checked-in ``query_planner_v3.md``
body with the matching grain's fields partial directly.

Deliberately does not import from ``planner_prompt.py`` or ``planner.py``
-- same structural-decoupling convention ``planner_v3.py``'s own module
docstring commits to.

Gap found during T49 design (architect ruling): unlike v2, there is no
``query_planner_v3_fields_chunk.md`` -- T48 only shipped the article
partial. ``load_system_prompt_v3`` therefore raises
:class:`IndexGrainConfigError` for chunk grain, not just for a genuinely
unknown grain string. This is reachable by misconfiguration today:
``planner.py``'s ``QueryPlannerConfig``/``YuktaQueryPlannerFactory``
default to ``CHUNK_GRAIN_PROFILE`` (irrelevant to v3, which is never built
through that factory), but nothing stops an operator from passing
``CHUNK_GRAIN_PROFILE`` into :class:`CompactQueryPlannerFactory` -- failing
fast here means that misconfiguration surfaces as one clear exception at
prompt-load time, not a prompt with a dangling "table below" reference and
a model guessing at field names.
"""

from __future__ import annotations

from pathlib import Path

from .index_profile import CHUNK_GRAIN_PROFILE, IndexGrainConfigError, IndexGrainProfile

PROMPT_VERSION = "3.0.0"
_PROMPTS_DIR = Path(__file__).with_name("prompts")
_PROMPT_PATH = _PROMPTS_DIR / "query_planner_v3.md"
_FIELDS_PARTIAL_PATH: dict[str, Path] = {
    "article": _PROMPTS_DIR / "query_planner_v3_fields_article.md",
}


def load_system_prompt_v3(profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE) -> str:
    """Load the checked-in v3 planner policy, per-grain.

    Raises :class:`IndexGrainConfigError` for chunk grain (no
    ``query_planner_v3_fields_chunk.md`` exists yet) and for any other
    grain besides ``"article"``.
    """

    try:
        partial_path = _FIELDS_PARTIAL_PATH[profile.grain]
    except KeyError:
        raise IndexGrainConfigError(
            f"load_system_prompt_v3: no v3 fields partial for grain {profile.grain!r} "
            "(only 'article' exists today -- chunk grain is not yet supported by the "
            "v3 planner prompt)"
        ) from None
    body = _PROMPT_PATH.read_text(encoding="utf-8")
    return body + partial_path.read_text(encoding="utf-8")
