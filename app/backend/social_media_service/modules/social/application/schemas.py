"""Pydantic contracts for the pipeline's two remaining agent stages.

Pipeline: Scout (history -> resolved_query + route + tool calls) -> [route] ->
direct_answer / Analyst.

Two conventions carried over from the previous 5-stage design because they were
load-bearing:

* **Optional over required.** Every extra required field is another chance for the
  model to fail validation, and a validation retry is where corrective text
  ("I apologize for the schema error...") historically leaked into user-facing
  fields. Fields that can be absent are Optional, not required-with-placeholder.

* **Silently drop, don't retry.** A malformed date is dropped by a field_validator
  with a warning, rather than raising and burning a retry attempt. A bad date
  should degrade to no date filter, not fail the whole turn.
"""
import datetime
import logging
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from social_media_service.modules.social.domain.platforms import PLATFORMS

logger = logging.getLogger(__name__)

PLATFORM_NAMES = list(PLATFORMS.keys())


# Values models emit for "no value" when a field is nominally a string. Normalized
# to None rather than searched for literally - gemma demonstrably returns the STRING
# "None"/"null" for an unset optional date, and `platform="none"` would otherwise
# fail an enum check that should just mean "unset".
_NULLISH = {"", "none", "null", "nil", "n/a", "-", "undefined"}


def _nullish_to_none(v):
    if isinstance(v, str) and v.strip().lower() in _NULLISH:
        return None
    return v


# --------------------------------------------------------------------------- #
# Scout                                                                       #
# --------------------------------------------------------------------------- #
class SearchPlan(BaseModel):
    """One search Scout wants run, as an entry in `Begin.searches`.

    WHY THE PLAN LIVES INSIDE `begin` RATHER THAN AS TOOL CALLS
    ------------------------------------------------------------
    Scout is supposed to emit `begin` plus one search tool call per angle, in one
    turn. Measured against the configured model (gemma-4-26b-a4b-it) it emits
    `begin` and nothing else in 26 of 26 runs, so every non-chitchat query fell
    through scout.py's fail-open to a single synthetic `search_all_platforms` -
    silently discarding subquery decomposition, the distinct keyword_query, the
    cosine scope filter and all three author tools.

    That is not fixable by prompting: the model only emits multiple calls when the
    system prompt AND every tool schema are trivially short (verified across a
    catalog-size sweep and two reworded descriptions). It reliably fills ONE tool
    call, so the plan belongs in that call. Nested-array population is verified at
    18/18 runs, including reciprocal subqueries and correct author/platform pairing.

    Which tool each entry maps to is `scout._calls_from_plan`'s job, not this
    model's - see that function for the mapping and for how a malformed entry
    degrades.
    """
    subquery_id: str | None = None
    # Optional because the author tools are legitimately called with no topic at
    # all ("what has X posted recently") - `_calls_from_plan` requires that an entry
    # carry at least one of semantic_query / author / channel.
    semantic_query: str | None = None
    keyword_query: str | None = None
    platform: str | None = None
    author: str | None = None
    channel: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return _nullish_to_none(v)

    @field_validator("platform")
    @classmethod
    def _known_platform(cls, v):
        """An unknown platform is dropped, not raised.

        Dropping degrades the entry to a cross-platform search, which is the right
        default; raising would fail the whole `Begin` contract over one bad field
        and burn a retry - see this module's "silently drop, don't retry" note.
        """
        if v is None:
            return None
        if v not in PLATFORM_NAMES:
            logger.warning(
                "scout planned a search on unknown platform %r, dropping the "
                "platform filter (known: %s)", v, ", ".join(PLATFORM_NAMES),
            )
            return None
        return v


class Begin(BaseModel):
    """Scout's forced first tool call - carries the three pipeline-wide decisions
    that used to require a separate Researcher + Planner round-trip: the
    history-resolved query, the routing decision, and (optionally) a real date
    window. See agents/scout.py; can't be enforced as a *required* tool call by
    the LLM API (yukta's `tool_choice` is hardcoded `"auto"`), so scout.py
    validates its presence post-hoc instead.
    """
    resolved_query: str
    route: Literal["chitchat", "listing", "analysis"]
    # Defaulted rather than required, per this module's "Optional over required"
    # convention: a missing value degrades to no escalation instead of burning a
    # validation retry. orchestrator.py escalates a low-confidence "listing" to
    # "analysis" rather than letting a shaky call skip the Analyst entirely.
    route_confidence: Literal["high", "low"] = "high"
    # Same convention as the old PlannerContract's start_date/end_date: set ONLY
    # when the query implies a genuinely bounded window, dropped (not retried) if
    # malformed or reversed.
    start_date: str | None = None
    end_date: str | None = None
    # The retrieval plan. Empty is correct ONLY for route="chitchat"; scout.py
    # fails open to one synthetic search_all_platforms otherwise, and counts that
    # so the fallback can't fire unnoticed the way it did on 100% of queries.
    searches: list[SearchPlan] = Field(default_factory=list)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _blank_date_to_none(cls, v):
        # gemma returns the literal string "None"/"null" here for an unset window.
        return _nullish_to_none(v)

    @field_validator("start_date", "end_date")
    @classmethod
    def _valid_iso_date(cls, v):
        if v is None:
            return None
        try:
            datetime.date.fromisoformat(v)
        except (ValueError, TypeError):
            # TypeError too: a non-string (int, dict) reaches fromisoformat as-is,
            # and that must degrade to "no date filter" like any other bad value
            # rather than failing the whole contract.
            logger.warning("scout produced a malformed date %r, dropping", v)
            return None
        return v

    @model_validator(mode="after")
    def _ensure_date_order(self):
        if self.start_date and self.end_date and self.start_date > self.end_date:
            logger.warning(
                "scout produced start_date > end_date (%s > %s), dropping both",
                self.start_date, self.end_date,
            )
            self.start_date = None
            self.end_date = None
        return self


class Subquery(BaseModel):
    """One retrieval sub-question, derived from the `subquery_id`/`semantic_query`
    Scout put on its own search tool calls - not a separately declared field.
    Used only as the section label when rendering the evidence block
    (evidence_format.py) and the listing header in direct_answer.py.
    """
    subquery_id: str
    subquery: str


# --------------------------------------------------------------------------- #
# Analyst                                                                     #
# --------------------------------------------------------------------------- #
class Citation(BaseModel):
    platform: str
    pk: str
    url: str | None = None
    author: str | None = None
    timestamp: str | None = None
    quote_or_summary: str


class QuoteRef(BaseModel):
    """A standout citation worth surfacing verbatim, addressed directly by
    (platform, pk) rather than by index into a model-authored citations list.
    The model picks WHICH item stands out; it never writes the quote text itself -
    analyst.py looks (platform, pk) up against the real evidence and attaches the
    actual text, dropping the quote entirely on a lookup miss rather than falling
    through to a model paraphrase.
    """
    platform: str
    pk: str
    why_notable: str | None = None


class Analysis(BaseModel):
    """The Analyst's single-call output - merges what used to be Synthesis's draft
    and the Verifier's revision pass. `[n]` markers in `answer_markdown` reference
    the evidence block's own sequential numbering (see evidence_format.py), not a
    self-authored citations array - the harness builds the final `Citation` objects
    itself from evidence it already has, so the model never writes one and can't
    transcribe it wrong. citation_check.py validates the markers actually used
    against that numbering post-hoc.
    """
    answer_markdown: str
    # 3-6 curated, not one per citation - see QuoteRef docstring.
    notable_quotes: list[QuoteRef] = Field(default_factory=list)
    evidence_sufficiency: Literal["sufficient", "thin", "insufficient"]


class FinalAnswer(BaseModel):
    """Common shape both direct_answer.py's deterministic listing and analyst.py's
    Analysis-derived result normalize into, so orchestrator.py has one conversion
    path into the response dict regardless of which route produced it.
    """
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    revisions_made: list[str] = Field(default_factory=list)
    unsupported_claims_removed: list[str] = Field(default_factory=list)
    notable_quotes: list[dict] = Field(default_factory=list)
    evidence_sufficiency: str | None = None
