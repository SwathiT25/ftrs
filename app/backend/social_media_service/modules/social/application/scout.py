"""Scout - the pipeline's first and, for chit-chat/listing queries, only LLM call.
Replaces the old Researcher -> Planner -> Retrieval Agent chain: one turn resolves
history, decides how to route the query, and calls whichever search tools it needs -
all emitted together and dispatched concurrently (tool_dispatch.py), rather than
three sequential round-trips where the Planner's output was tool arguments the
Retrieval Agent just copied verbatim.

THE `begin` TOOL exists because Scout absorbs three pipeline-wide decisions
(resolved_query, route, optional date window) that aren't arguments to any search
tool. It's a tool call rather than parsed out of prose specifically so it keeps the
same strict-Pydantic-contract-plus-retry discipline every other stage in this
pipeline uses - see schemas.py::Begin.

`begin` CANNOT be forced by the API (yukta's `tool_choice` is hardcoded `"auto"` -
verified by reading `vllm_client.py` directly) - its presence is validated
post-hoc, with one repair retry, then a hard failure. This mirrors the same
"silently drop, don't retry-loop" and "one bounded retry" conventions the deleted
Researcher/Planner used for their own recoverable errors.

`route` is a three-way enum, not the old Planner's `needs_analysis` boolean,
because that boolean covered two different things (a listing that still needs
evidence, and chit-chat) and only worked because retrieval always ran regardless.
Scout can legitimately issue zero searches for "hello", so chit-chat needs its own
route rather than falling out of a boolean.

SCOPE FILTERING moved from a pre-retrieval subquery gate (the old
researcher.py::enforce_scope) to intercepting each search tool call before it
executes - same drift-guard rationale (cosine distance from `resolved_query`,
low floor, fails open), just applied at the point where Scout, not a separate
Researcher, is the one deciding what to search for.
"""
import logging
import math
import threading
from dataclasses import dataclass

from yukta import AgentConfig, SystemPrompt, Tool, ToolParameter, ToolProcessor, create_agent
from yukta.core.Clients.llmclientfactory import parse_tool_call_arguments

from social_media_service.modules.social.application.llm_client import make_llm_client
from social_media_service.modules.social.application.schemas import Begin, SearchPlan, Subquery
from social_media_service.modules.social.application.tool_dispatch import dispatch_tool_calls, get_turn_completion
from social_media_service.modules.social.application.config import AGENTS, RETRIEVAL
from social_media_service.modules.social.domain.platforms import PLATFORMS
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.infrastructure.embedding_client import embed_query
from social_media_service.modules.social.tools.author_tools import build_author_tools
from social_media_service.modules.social.tools.platform_tools import build_platform_tools

logger = logging.getLogger(__name__)

MAX_HISTORY_TURNS = 4
MAX_HISTORY_CONTENT_CHARS = 400  # enough to resolve a reference, not to recall an answer

SCOUT_MAX_TOKENS = 2500
MAX_TOOL_CALLS_PER_TURN = 4
TOOL_DISPATCH_WORKERS = 8


def _begin_fn(resolved_query: str, route: str, route_confidence: str = "high",
              start_date: str | None = None, end_date: str | None = None,
              searches: list | None = None) -> dict:
    """No-op: run_scout() reads `begin`'s ARGUMENTS straight from the raw tool
    call, not this return value - it exists only because yukta requires a
    callable `function` on every registered Tool.
    """
    return {"acknowledged": True}


@dataclass
class _ArrayParam(ToolParameter):
    """`ToolParameter` that can carry a JSON-Schema `items`.

    yukta's `ToolParameter.to_dict()` emits only type/description/default/enum, so
    an array-of-objects parameter is inexpressible through it - and `"type":
    "array"` with no `items` is invalid JSON Schema. `begin.searches` needs a real
    nested object schema: that exact shape is what the model was verified against
    (18/18 runs producing a valid plan), so it is reproduced faithfully rather than
    flattened into parallel arrays or a JSON-in-a-string field.
    """
    items: dict | None = None

    def to_dict(self) -> dict:
        d = super().to_dict()
        if self.items:
            d["items"] = self.items
        return d


# Nested schema for one `begin.searches` entry. Mirrors `schemas.SearchPlan`; the
# field descriptions are load-bearing and were tuned against the live model - the
# `author` REQUIRES `platform` line is what got the pairing right 12/12 times, and
# the platform enum is what kept it to real table names.
_SEARCH_PLAN_ITEM = {
    "type": "object",
    "properties": {
        "subquery_id": {
            "type": "string",
            "description": "Short id for this angle, e.g. 'sq_1'. Reuse the same id "
                           "across entries that answer the same angle.",
        },
        "semantic_query": {
            "type": "string",
            "description": "A natural-language sentence describing what to find, for "
                           "embedding similarity. Omit ONLY when fetching an account's "
                           "content regardless of topic.",
        },
        "keyword_query": {
            "type": "string",
            "description": "Just the key terms, space-separated. These are OR-matched, so "
                           "extra terms BROADEN the search. Do NOT copy semantic_query "
                           "here - a full sentence makes this useless.",
        },
        "platform": {
            "type": "string",
            "enum": sorted(PLATFORMS.keys()),
            "description": "Restrict to one platform. Leave unset for the normal "
                           "cross-platform search, which is the default and the right "
                           "choice unless the user named a platform. REQUIRED if you set "
                           "`author`.",
        },
        "author": {
            "type": "string",
            "description": "Only content published BY this account. Use this for 'what has "
                           "X posted' - a plain search would instead return posts that "
                           "merely MENTION X. Requires `platform`.",
        },
        "channel": {
            "type": "string",
            "description": "A YouTube channel name, to fetch the comments left on that "
                           "channel's videos (what the audience said, not what the channel "
                           "posted). Needs no `platform`.",
        },
    },
    "required": ["subquery_id"],
}


_BEGIN_TOOL = Tool(
    name="begin",
    description=(
        "The ONLY tool you call. Records your query resolution, routing decision, and "
        "the full retrieval plan for this query - everything the pipeline needs must be "
        "in this one call. See your system prompt for what each field means."
    ),
    parameters=[
        ToolParameter(
            name="resolved_query", type="string",
            description=("The user's current question, rewritten to be fully self-contained - "
                          "every pronoun and implicit reference resolved against the conversation history."),
            required=True,
        ),
        ToolParameter(
            name="route", type="string",
            description="One of: chitchat, listing, analysis. Default to analysis - see your system prompt.",
            required=True, enum=["chitchat", "listing", "analysis"],
        ),
        ToolParameter(
            name="route_confidence", type="string",
            description=("How confident you are in the route above. Use 'low' whenever it was a "
                          "boundary call - a 'low'-confidence 'listing' is automatically upgraded to "
                          "'analysis' downstream, so err toward 'low' rather than forcing a confident "
                          "call you don't actually have."),
            required=True, enum=["high", "low"],
        ),
        ToolParameter(
            name="start_date", type="string",
            description="ISO 'YYYY-MM-DD', inclusive lower bound. Only if the query implies a genuinely bounded period.",
            required=False,
        ),
        ToolParameter(
            name="end_date", type="string",
            description="ISO 'YYYY-MM-DD', inclusive upper bound. Only if the query implies a genuinely bounded period.",
            required=False,
        ),
        _ArrayParam(
            name="searches", type="array",
            description=("The searches to run for this query - one entry per distinct angle, "
                          f"at most {AGENTS.researcher_max_subqueries}. Leave EMPTY only for "
                          "route='chitchat'. Every other route needs at least one entry, or "
                          "the pipeline has no evidence to work from."),
            required=True, items=_SEARCH_PLAN_ITEM,
        ),
    ],
    function=_begin_fn,
)

SCOUT_SYSTEM_PROMPT_TEXT = """You resolve a user's query into retrieval instructions for a social-media
intelligence system. You are the ONLY component that sees conversation history - everything after you works
from your resolved_query alone, so it must stand completely on its own.

You get exactly ONE turn. Emit all of your tool calls in that single turn - you will not get a chance to look
at results and call more tools.

FIRST, always call `begin` with:
  resolved_query - the user's current question rewritten to be fully self-contained. Resolve every pronoun and
      implicit reference against the history. If the user says "what about last month" or "why did they do
      that", resolved_query must name the actual subject explicitly. Never leave a pronoun in it.
  route - ANALYSIS IS THE DEFAULT. This is an intelligence product: the analytical read is the value the user
      came for, so a substantive question about the corpus is "analysis" unless the user explicitly asked for
      raw items instead.
      "chitchat"  greetings, thanks, meta-questions about you ("who are you", "what can you do"). Leave
                  `searches` EMPTY for this route - no retrieval runs at all.
      "listing"   ONLY when the user explicitly asks to be shown the raw items themselves, with no
                  interpretation - "show me the posts about X", "list the tweets mentioning Y", "just give me
                  the links". If they didn't ask to see raw items, this is not the route.
      "analysis"  everything else substantive. In particular ALL of these are analysis, not listing:
                    - "latest/recent posts on X", "what's happening with X" (they want the picture, not a dump)
                    - "what are people saying about X", "how is X being received", "is there backlash"
                    - "summarise ...", "sentiment of ...", "trend of ...", "why ...", "how do X and Y differ"
      When torn between "listing" and "analysis", choose "analysis" - it has every retrieved item available to
      it, so it can never do worse than a bare listing, only more.
  route_confidence - "high" if the route is clear-cut, "low" if it was a boundary call. Be honest rather than
      defaulting to "high": a "low"-confidence "listing" is automatically escalated to "analysis" downstream,
      so this is your safety net on a close call.
  start_date / end_date - ONLY if the query implies a genuinely bounded period ("in June", "since the protests
      started", "last week"), computed relative to today's date ({today}) when relative. Omit both otherwise -
      vague "latest"/"recent" language is already handled by recency-weighted ranking downstream; a hard cutoff
      there would just as likely exclude something relevant as include it.

  searches - the retrieval plan. This is where the actual work is specified, and `begin` is the ONLY tool you
      call, so a plan you leave out simply does not happen. EMPTY only for route="chitchat"; every other route
      needs at least one entry.

  Use at most {max_subqueries} entries, and only when the query truly has separable parts - one well-formed
  search beats three redundant ones. A bilateral question ("how did India and Pakistan each cover X") gets one
  entry per side. A causal question separates the claim from the attribution. An ambiguous acronym gets its own
  resolving entry. Anything simpler gets ONE entry.

  Each entry takes:
      subquery_id     - "sq_1", "sq_2", ... Entries sharing an id are grouped as one angle in the evidence, so
                        give genuinely different angles different ids.
      semantic_query  - natural-language phrasing, for embedding similarity.
      keyword_query   - separately worded, space-separated terms for exact keyword matching, matched with OR
                        logic. Do NOT just copy semantic_query - use the concrete terms you expect to literally
                        appear in posts. Use "double quotes" only for a phrase that must match exactly.
      platform        - omit for the normal cross-platform search. That default fans out to every platform
                        concurrently under a per-platform quota, so no high-volume platform can dominate; set
                        this ONLY when the user names a platform or the question is inherently platform-specific.
      author          - see below.
      channel         - see below.

  WHEN THE QUERY NAMES A SPECIFIC ACCOUNT, PAGE OR CHANNEL, a plain search cannot answer it - searching matches
  text content only and does not filter by who published it, so "what has X posted" comes back as posts that
  merely mention X. Instead:
      author + platform   content published BY that account. `author` REQUIRES `platform` - the table that
                          account lives on. Omit semantic_query to get their recent content regardless of topic.
      channel             comments left ON that YouTube channel's videos, i.e. audience reaction to it. This is
                          what "summarise/analyse the comments on channel X" needs. Takes no platform.
  Approximate names are resolved against the corpus for you, so pass the name as the user wrote it.

  The corpus is short-form, user-generated social content - it can be biased, satirical, or wrong, and must be
  treated as reported content/opinion, not verified fact, unless corroborated across independent sources.

PLATFORM NOTES (only relevant if you scope deliberately):
  - YouTube comments are the largest single platform by volume.
  - Pinterest and Snapchat are very small corpora; thin results there mean thin data, not absence of the
    phenomenon.
  - Reddit has no engagement data and its stored timestamps are collection times, not post times.
  - WhatsApp is not searchable, so never expect evidence from it.
  - YouTube video transcripts are keyword-searchable but not semantically embedded, so put transcript-like terms
    in keyword_query, not just semantic_query.

Do not write a final text answer unless route is "chitchat" - even then, your text may not be used as the reply
(a deterministic greeting may be used instead), so keep it brief. Your job is to resolve, route, and retrieve -
not to answer the analytical question yourself."""


_tools_lock = threading.Lock()
_cached_tools = None


def _get_tools() -> list[Tool]:
    """Tool objects are stateless closures over the deterministic retrieval chain,
    so they're built once per process and reused - see tools/platform_tools.py's
    module docstring. `get_full_content` is dropped from this catalog (harness-
    invoked only, via retrieval/evidence.py::expand_truncated - see run_scout()).

    Every search tool is still REGISTERED, because `agent.execute_tool()` resolves
    the calls `_calls_from_plan` builds by name against this catalog. They are just
    no longer ADVERTISED to the model - see `_model_visible_tools`.
    """
    global _cached_tools
    if _cached_tools is None:
        with _tools_lock:
            if _cached_tools is None:
                platform_tools = [t for t in build_platform_tools() if t.name != "get_full_content"]
                _cached_tools = [_BEGIN_TOOL, *platform_tools, *build_author_tools()]
                logger.info("built scout tool catalog: %d tools (1 model-visible)",
                            len(_cached_tools))
    return _cached_tools


def _model_visible_tools() -> list[str]:
    """Only `begin` is offered to the model.

    The 15 search tools were advertised and never called: the configured model
    emits `begin` alone in 26 of 26 runs, so their schemas bought nothing while
    costing ~15,300 of 17,283 characters of tool schema on every Scout call. The
    plan now travels inside `begin` (see `_calls_from_plan`) and the harness
    dispatches it, so advertising the tools is pure overhead.

    Kept as an explicit allow-list rather than by trimming `_get_tools()`, because
    the tools must stay registered for `execute_tool()` to find them by name - the
    two lists are deliberately different things.
    """
    return ["begin"]


def build_scout_agent(max_tokens: int = SCOUT_MAX_TOKENS):
    import datetime

    llm_client = make_llm_client(max_tokens=max_tokens)
    tools_processor = ToolProcessor()
    for tool in _get_tools():
        tools_processor.add_tool(tool)

    prompt = SystemPrompt(
        "Scout", SCOUT_SYSTEM_PROMPT_TEXT,
        variables={
            "today": datetime.date.today().isoformat(),
            "max_subqueries": str(AGENTS.researcher_max_subqueries),
        },
    )
    return create_agent(
        name="Scout",
        system_prompt=prompt,
        tools_processor=tools_processor,
        llm_client=llm_client,
        config=AgentConfig(temperature=0.2, max_iter=1, verbose=False, auto_save_chat_history=False),
    )


def _format_history(conversation_history: list[dict] | None) -> str:
    """Caps to the last MAX_HISTORY_TURNS exchanges regardless of what the client
    sent - Scout is the only stage that sees history, so everything downstream runs
    on text that already stands alone.
    """
    if not conversation_history:
        return ""
    capped = conversation_history[-(MAX_HISTORY_TURNS * 2):]
    lines = ["CONVERSATION HISTORY (oldest first):"]
    for msg in capped:
        role = "User" if msg.get("role") == "user" else "Assistant"
        content = (msg.get("content") or "")[:MAX_HISTORY_CONTENT_CHARS]
        lines.append(f"[{role}]: {content}")
    return "\n".join(lines) + "\n\n"


def _parse_args(tool_call: dict) -> dict:
    raw = (tool_call.get("function") or {}).get("arguments", "{}")
    try:
        return raw if isinstance(raw, dict) else parse_tool_call_arguments(raw)
    except Exception as e:  # noqa: BLE001 - malformed args must not crash the turn
        logger.warning("failed to parse tool call arguments: %s", e)
        return {}


def _split_tool_calls(tool_calls: list[dict]) -> tuple[dict | None, list[dict]]:
    begin_call = None
    search_calls = []
    for tc in tool_calls:
        name = (tc.get("function") or {}).get("name")
        if name == "begin" and begin_call is None:
            begin_call = tc
        elif name != "begin":
            search_calls.append(tc)
    return begin_call, search_calls


def _tool_call(call_id: str, name: str, arguments: dict) -> dict:
    """One synthetic tool call, shaped exactly as the LLM client hands them over.

    Everything downstream of Scout - the scope filter, the per-turn cap,
    `dispatch_tool_calls`, `_assign_subquery_ids`, `_harvest` - already consumes
    this shape, so building the plan's calls here means none of it needs to change.
    """
    return {"id": call_id, "function": {"name": name, "arguments": arguments}}


def _synthetic_search_all_platforms_call(semantic_query: str, subquery_id: str = "sq_1") -> dict:
    """Built when Scout's turn implies retrieval is needed but produced no usable
    search call (route != chitchat with an empty plan, or every call dropped by the
    scope filter) - fails open rather than running the pipeline on no evidence at
    all.

    NOTE this is a real degradation, not a neutral default: it searches on
    `resolved_query` verbatim as BOTH the semantic and keyword query, so the
    OR-joined tsquery gets a whole sentence, and it produces exactly one
    undifferentiated angle. It fired on 100% of queries for as long as Scout was
    emitting no search calls, which is why `run_stats` now counts it.
    """
    return _tool_call("scout_fallback", "search_all_platforms",
                      {"semantic_query": semantic_query, "keyword_query": semantic_query,
                       "subquery_id": subquery_id})


def _calls_from_plan(searches: list[SearchPlan]) -> tuple[list[dict], list[dict]]:
    """Turns `begin.searches` into tool calls. Returns (calls, notes).

    Scout emits `begin` and nothing else against the configured model (26/26 runs),
    so the plan arrives as arguments on that one call rather than as separate tool
    calls - see `schemas.SearchPlan` for the evidence and why prompting cannot fix
    it. This function is the mapping layer that turns the plan back into the
    tool-call shape the rest of the pipeline already speaks.

    Which tool an entry maps to is decided by which fields it carries:

        channel              -> get_youtube_comments_for_channel  (audience reaction)
        author + platform    -> get_content_by_author             (what they posted)
        platform only        -> search_<platform>
        neither              -> search_all_platforms              (the default)

    `notes` carries entries that could not be honoured as asked, in the same shape
    `_harvest` produces, so a degraded plan is visible in the evidence block and in
    the answer instead of silently returning the wrong thing.
    """
    calls: list[dict] = []
    notes: list[dict] = []

    for i, plan in enumerate(searches):
        sq_id = (plan.subquery_id or f"sq_{i + 1}").strip()
        semantic = (plan.semantic_query or "").strip()
        author = (plan.author or "").strip()
        channel = (plan.channel or "").strip()
        platform = plan.platform  # already validated against PLATFORMS by the schema

        if not (semantic or author or channel):
            # Nothing to search on at all. Dropping is right: there is no query to
            # degrade to, and a blank search would return the corpus by recency.
            logger.warning("scout plan entry %d has no semantic_query, author or channel - dropping", i)
            continue

        args: dict = {"subquery_id": sq_id}
        if semantic:
            args["semantic_query"] = semantic
        keyword = (plan.keyword_query or "").strip()
        if keyword:
            args["keyword_query"] = keyword

        if channel:
            name = "get_youtube_comments_for_channel"
            args["channel"] = channel
        elif author and platform:
            name = "get_content_by_author"
            args["platform"] = platform
            args["author"] = author
        elif author:
            # `author` without `platform` cannot be honoured - get_content_by_author
            # needs a table to filter on. Demote to a plain search so the user still
            # gets something, but say so: an unqualified search for an account name
            # returns posts that MENTION it, which is a different answer to the one
            # asked for, and silently substituting it is the bug this whole path
            # exists to fix.
            logger.warning(
                "scout planned author=%r with no platform - falling back to a "
                "cross-platform search, which matches mentions rather than authorship",
                author,
            )
            name = "search_all_platforms"
            if not semantic:
                args["semantic_query"] = author
            notes.append({
                "kind": "author_filter_unavailable",
                "subquery_id": sq_id,
                "requested": author,
            })
        elif platform:
            # NOTE no `platform` argument: `build_platform_tools` registers one tool
            # per table whose function is a closure over that table
            # (`_make_platform_search_fn`), so the table is in the tool NAME, and
            # passing it as a kwarg would be an unexpected-argument TypeError.
            name = f"search_{platform}"
        else:
            name = "search_all_platforms"

        if name.startswith("search_") and "semantic_query" not in args:
            # Every search_* tool REQUIRES semantic_query, so an author/channel-shaped
            # entry that got demoted to a plain search still needs something to search
            # on. Deliberately NOT applied to the author tools: there semantic_query is
            # optional and means "narrow this account's content to a topic", so
            # injecting the account's own name would rerank their feed by similarity to
            # their name instead of returning what they most recently posted.
            args["semantic_query"] = author or channel or sq_id

        calls.append(_tool_call(f"scout_plan_{i}", name, args))

    return calls, notes


def _cosine(a: list[float], b: list[float]) -> float:
    """Plain cosine. bge-m3 embeddings are not guaranteed unit-length from the
    server, so normalize here rather than assuming a dot product suffices.
    """
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _apply_scope_filter(search_calls: list[dict],
                         resolved_query: str) -> tuple[list[dict], list[dict], list[dict]]:
    """Drops search calls whose semantic_query drifted off `resolved_query`'s
    topic. Same drift-guard rationale as the deleted researcher.py::enforce_scope
    (low floor by design - good decomposition often produces subqueries that sit
    *far* from the original in embedding space, e.g. the reciprocal half of a
    bilateral question). Degrades open on embedding failure or if every call would
    be dropped - the caller is responsible for the "fail open to
    search_all_platforms" fallback in that second case.

    Returns (kept, dropped, all_scores). `all_scores` records every scored call's
    cosine, kept AND dropped - not just the drops - for the same reason the old
    researcher.py::enforce_scope did: a baseline eval run needs the full
    distribution to tell whether the floor is a real guardrail or a no-op, which
    the dropped list alone can't show.
    """
    floor = AGENTS.researcher_scope_min_cosine
    try:
        main_vec = embed_query(resolved_query)
    except Exception as e:  # noqa: BLE001
        logger.warning("scope check unavailable (%s) - keeping all search calls", e)
        return search_calls, [], []

    kept, dropped, all_scores = [], [], []
    for call in search_calls:
        semantic_query = _parse_args(call).get("semantic_query") or ""
        if not semantic_query:
            kept.append(call)
            continue
        try:
            sim = _cosine(main_vec, embed_query(semantic_query))
        except Exception as e:  # noqa: BLE001
            logger.warning("scope check embedding failed for a search call (%s) - keeping it", e)
            kept.append(call)
            continue

        is_kept = sim >= floor
        all_scores.append({"semantic_query": semantic_query, "cosine": round(sim, 4), "kept": is_kept})
        if is_kept:
            kept.append(call)
        else:
            dropped.append({"semantic_query": semantic_query, "cosine": round(sim, 4), "floor": floor})
            logger.info("scout: dropped out-of-scope search call (cos=%.3f < %.2f): %r", sim, floor, semantic_query)
    return kept, dropped, all_scores


def _assign_subquery_ids(search_calls: list[dict]) -> list[str]:
    """One subquery id per search call, in call order - the single source of truth.

    `subquery_id` is only soft-required of the model (optional in the tool schema,
    and the author tools can legitimately be called without one), so some calls
    arrive with no id and need one synthesized.

    This used to be derived independently in three places that disagreed:
    `_build_subqueries` synthesized `sq_N` for an id-less call, while `run_scout`
    built `known_ids` from *only* model-supplied ids - so a synthesized id existed
    on the `Subquery` but was rejected during harvest, and that call's evidence was
    attributed to `None` and rendered under no section at all. Deriving it once here
    and handing it to both makes that class of mismatch impossible.

    A synthesized id never shadows a model-supplied one, which would silently merge
    two different subqueries into a single bucket.
    """
    parsed = [_parse_args(call) for call in search_calls]
    supplied = {args.get("subquery_id") for args in parsed if args.get("subquery_id")}

    ids: list[str] = []
    counter = 0
    for args in parsed:
        sid = args.get("subquery_id")
        if not sid:
            counter += 1
            sid = f"sq_{counter}"
            while sid in supplied:
                counter += 1
                sid = f"sq_{counter}"
        ids.append(sid)
    return ids


def _build_subqueries(search_calls: list[dict],
                      call_subquery_ids: list[str]) -> list[Subquery]:
    seen: dict[str, str] = {}
    for call, sid in zip(search_calls, call_subquery_ids):
        if sid in seen:
            continue
        args = _parse_args(call)
        # `author`/`channel` cover the author tools, which are legitimately
        # called with no semantic_query at all - without them such a call
        # would label its whole evidence section "(unlabeled)".
        seen[sid] = (args.get("semantic_query") or args.get("keyword_query")
                      or args.get("author") or args.get("channel") or "(unlabeled)")
    return [Subquery(subquery_id=sid, subquery=text) for sid, text in seen.items()]


def _harvest(dispatched: list[dict],
             call_subquery_ids: list[str]) -> tuple[list[dict], dict]:
    """Pulls evidence AND per-subquery notes out of the turn's tool-call results,
    deduplicated and attributed to a subquery_id. Mirrors the deleted
    retrieval_agent.py's `_harvest()` minus the trend-payload branch - Scout's
    catalog has no analytics tools; `get_volume_trend` is computed independently by
    orchestrator.py (see its own `_build_volume_trend`), not harvested here.

    `call_subquery_ids[i]` is the bucket for `dispatched[i]`: `dispatch_tool_calls`
    guarantees its output is in input order, and `_assign_subquery_ids` produced
    both that list and the `Subquery` labels, so the two cannot disagree.

    NOTES are the second return channel, and they exist because a tool's own
    `stats` payload was previously discarded wholesale.
    `tools/author_tools.py::_not_found` deliberately distinguishes "no such account
    on this platform" from "that account exists but has nothing in range" -
    dropping that turned a misspelled account name into an answer reading "no
    evidence was retrieved", i.e. a corpus gap. The note travels to
    `evidence_format`/`direct_answer` so the distinction survives into the answer.
    """
    evidence: list[dict] = []
    seen: set[tuple] = set()
    tools_called: list[str] = []
    tool_errors: list[str] = []
    notes: dict[str, list[dict]] = {}

    known_ids = set(call_subquery_ids)

    for d, call_id in zip(dispatched, call_subquery_ids):
        tool_name = d["tool"]
        tools_called.append(tool_name)
        tool_result = d["result"]
        if not tool_result.get("success"):
            tool_errors.append(f"{tool_name}: {tool_result.get('error')}")
            continue
        payload = tool_result.get("result", {})
        if not isinstance(payload, dict):
            continue

        tool_stats = payload.get("stats")
        tool_stats = tool_stats if isinstance(tool_stats, dict) else {}

        if tool_stats.get("author_not_found"):
            # `_not_found` routes both the unmatched-name case and the
            # resolved-but-empty (`channel_has_no_videos`) case through this same
            # flag; `resolution` is what tells them apart downstream.
            notes.setdefault(call_id, []).append({
                "kind": "author_not_found",
                "platform": tool_stats.get("platform"),
                "requested": tool_stats.get("requested_author"),
                "resolution": tool_stats.get("resolution"),
                "nearby_authors": tool_stats.get("nearby_authors") or [],
            })

        for e in payload.get("evidence", []):
            sq_id = e.get("subquery_id") if e.get("subquery_id") in known_ids else call_id
            key = (sq_id, e.get("platform"), e.get("pk"))
            if key in seen:
                continue
            seen.add(key)
            evidence.append({**e, "subquery_id": sq_id})

    stats = {
        "tools_called": tools_called,
        "tool_errors": tool_errors,
        "evidence_count": len(evidence),
        "subquery_notes": notes,
        "failed": (not tools_called) or (len(tool_errors) == len(tools_called)),
    }
    return evidence, stats


class ScoutBeginMissingError(Exception):
    """Scout's turn didn't include a `begin` call even after one repair retry."""


def run_scout(user_query: str, conversation_history: list[dict] | None = None,
              agent=None) -> tuple[Begin, list[Subquery], dict[str, list[dict]], dict]:
    """Returns (begin, subqueries, evidence_by_subquery, stats).

    Raises `ScoutBeginMissingError` if `begin` never arrives, or a pydantic
    `ValidationError` if it arrived but its own arguments don't satisfy the
    `Begin` contract - orchestrator.py maps both to a `stage="scout"` failure.
    """
    agent = agent or build_scout_agent()
    prompt = _format_history(conversation_history) + f"Current message: {user_query}"

    response, incomplete = get_turn_completion(agent, prompt, _model_visible_tools())
    begin_call, search_calls = _split_tool_calls(response.tool_calls or [])

    if begin_call is None:
        logger.warning("scout turn missing `begin` - retrying once with a corrective prompt")
        retry_prompt = prompt + (
            "\n\nYour previous turn did not call `begin`. You MUST call `begin` as part of "
            "this turn, alongside any search tools needed. Try again now."
        )
        response, incomplete = get_turn_completion(agent, retry_prompt, _model_visible_tools())
        begin_call, search_calls = _split_tool_calls(response.tool_calls or [])
        if begin_call is None:
            raise ScoutBeginMissingError("scout did not call `begin` after one repair retry")

    begin = Begin.model_validate(_parse_args(begin_call))

    # The plan on `begin` is the primary source of searches. Any loose search tool
    # calls in the same turn are honoured too, so a model that CAN emit them isn't
    # penalised - but the configured one does not, which is why the plan exists.
    plan_calls, plan_notes = _calls_from_plan(begin.searches)
    search_calls = plan_calls + search_calls

    failed_open = False
    if begin.route == "chitchat":
        # Chit-chat needs no evidence, and the orchestrator discards whatever it gets
        # (see its route branch). Dropping the calls here rather than dispatching and
        # throwing away saves a full 10-way fan-out on "hi".
        if search_calls:
            logger.info("scout: route=chitchat with %d planned search(es) - skipping retrieval",
                        len(search_calls))
        search_calls = []
    elif not search_calls:
        # route != chitchat with an empty plan is a malformed turn - fail open rather
        # than fail hard, but COUNT it: this fired on 100% of queries, unnoticed, for
        # as long as Scout was emitting no search calls at all.
        logger.warning("scout: route=%s with an empty search plan - failing open to "
                       "search_all_platforms (this is a degradation, not a default)",
                       begin.route)
        search_calls = [_synthetic_search_all_platforms_call(begin.resolved_query)]
        failed_open = True

    dropped_for_cap = search_calls[MAX_TOOL_CALLS_PER_TURN:]
    search_calls = search_calls[:MAX_TOOL_CALLS_PER_TURN]
    if dropped_for_cap:
        logger.warning("scout: %d search call(s) dropped past the %d-call cap",
                        len(dropped_for_cap), MAX_TOOL_CALLS_PER_TURN)

    kept_calls, scope_dropped, scope_scores = _apply_scope_filter(search_calls, begin.resolved_query)
    if not kept_calls and search_calls:
        logger.warning("scout: every search call fell below the scope floor - failing open")
        kept_calls = [_synthetic_search_all_platforms_call(begin.resolved_query)]
        failed_open = True

    query_scope.set_date_range(begin.start_date, begin.end_date)

    call_subquery_ids = _assign_subquery_ids(kept_calls)

    dispatched = dispatch_tool_calls(agent, kept_calls, max_workers=TOOL_DISPATCH_WORKERS) if kept_calls else []
    evidence, harvest_stats = _harvest(dispatched, call_subquery_ids)
    subqueries = _build_subqueries(kept_calls, call_subquery_ids)

    # Imported here, not at module scope: pulls in psycopg2/requests transitively via
    # tools/platform_tools.py already does at import time, but keeping the
    # regroup/cap/expand helpers' own import lazy matches retrieval_agent.py's
    # original rationale for cheaper test imports of this module.
    from social_media_service.modules.social.pipeline.evidence import expand_truncated
    from social_media_service.modules.social.pipeline.retrieval_pipeline import cap_per_subquery, regroup_by_subquery

    grouped = regroup_by_subquery(evidence)
    for sq in subqueries:
        grouped.setdefault(sq.subquery_id, [])
    capped = cap_per_subquery(grouped, RETRIEVAL.max_evidence_per_subquery)
    capped = {sq_id: expand_truncated(items) for sq_id, items in capped.items()}

    # Fold the plan-level notes (e.g. an author filter that couldn't be applied) in
    # with the tool-level ones so evidence_format/direct_answer see one channel.
    subquery_notes = dict(harvest_stats.get("subquery_notes") or {})
    for note in plan_notes:
        subquery_notes.setdefault(note["subquery_id"], []).append(note)

    stats = {
        **harvest_stats,
        "subquery_notes": subquery_notes,
        "incomplete": incomplete,
        "dropped_for_cap": len(dropped_for_cap),
        "scope_dropped": scope_dropped,
        "scope_scores": scope_scores,
        # The numbers that make a dead retrieval plan visible. `failed_open=True`
        # means the model gave us nothing usable and the pipeline ran on one
        # undifferentiated search - it should be rare, and it was silently 100%.
        "planned_searches": len(begin.searches),
        "dispatched_searches": len(kept_calls),
        "failed_open": failed_open,
        "evidence_before_cap": {k: len(v) for k, v in grouped.items()},
        "evidence_total": sum(len(v) for v in capped.values()),
    }
    return begin, subqueries, capped, stats
