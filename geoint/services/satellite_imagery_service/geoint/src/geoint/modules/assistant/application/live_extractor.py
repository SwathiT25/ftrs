"""Extractor agent: the only LLM call that "understands" the query.

Its output is a small, closed-vocabulary structured object — never free text,
never a computed date. It cannot invent a date because it's structurally only
allowed to copy one from the query (explicit_range), and it cannot pick the
wrong mosaic because it never sees the database or mosaic rows at all.
Everything after this step is deterministic (resolver.py, db.py) or a second,
narrowly-scoped LLM call (summarizer.py) that never originates a number either.
"""
from __future__ import annotations

from yukta import AgentConfig, SystemPrompt, Tool, ToolParameter, ToolProcessor, ToolType, create_agent

from geoint.modules.assistant.infrastructure.live_config import LLMConfig
from geoint.modules.assistant.infrastructure.llm import build_llm_client

VALID_TIME_INTENTS = ("recent", "relative_window", "explicit_range", "unknown")

EXTRACTOR_SYSTEM_PROMPT = """You are a query-understanding assistant for a satellite \
change-detection system. You have NO database access and you must never invent, \
compute, or guess any date — only copy dates that literally appear in the query.

For every question you MUST call `extract_query_intent` exactly once. Never answer in
plain text.

### Rules

- `location_name`: copy the region name EXACTLY as written in the query. Do not correct
  spelling, expand abbreviations, or guess a canonical/full name — matching it to the
  database happens in a later step, not by you.
- `latitude` / `longitude`: if the query gives a location as a pair of numeric
  coordinates (e.g. "33.408499, 79.777243" or "lat 33.4 lon 79.7") instead of, or in
  addition to, a region name, copy the two numbers verbatim as floats into `latitude`
  and `longitude`. Do not round, swap, or convert them. Leave `location_name` empty if
  no region name is also given. If no coordinates are present, leave both unset.
- `time_intent`: classify into exactly one of:
  - "recent": the user asks about the latest/most recent change, with no explicit
    time window. Example: "what is the recent area change in Khurnak region".
  - "relative_window": the user asks about change over a relative period, e.g.
    "in the last 6 months", "last 30 days", "last 3 years", "past 2 weeks". Set `window_unit` ("days", "weeks", "months" or "years")
    and `window_n` (integer) from the query. Do not compute or output any actual date.
  - "explicit_range": the user gives two literal dates, e.g.
    "between 2020-10-06 and 2020-10-28". Set `date_from` and `date_to` to exactly
    those dates, formatted YYYY-MM-DD, copied verbatim from the query. If the
    query gives month/day endpoints without a year (e.g. "May 26 and June 26"),
    copy them as "May 26" and "June 26"; never invent or infer a year.
  - "unknown": the query doesn't fit any of the above, or no region is named. In this
    case set only `time_intent="unknown"` and leave every other field unset.
- Never output a date for "recent" or "relative_window" — only "explicit_range" ever
  carries dates, and only dates copied verbatim from the query.
- Output only the tool call. No prose, no explanation, no extra commentary.
"""


def build_extractor_tool() -> Tool:
    def extract_query_intent(
        location_name: str = "",
        time_intent: str = "unknown",
        window_unit: str = None,
        window_n: int = None,
        date_from: str = None,
        date_to: str = None,
        latitude: float = None,
        longitude: float = None,
    ):
        return {
            "location_name": location_name,
            "time_intent": time_intent,
            "window_unit": window_unit,
            "window_n": window_n,
            "date_from": date_from,
            "date_to": date_to,
            "latitude": latitude,
            "longitude": longitude,
        }

    return Tool(
        name="extract_query_intent",
        description=(
            "Record the structured intent extracted from the user's question: the "
            "location name (copied verbatim) and a closed-vocabulary time intent. "
            "This is the ONLY output of this step — no SQL, no dates beyond what's "
            "literally present in the query."
        ),
        parameters=[
            ToolParameter(
                name="location_name", type="string",
                description=(
                    "Region name copied exactly as written in the query. Leave empty if "
                    "the location is given only as latitude/longitude coordinates."
                ),
                required=False,
            ),
            ToolParameter(
                name="latitude", type="number",
                description="Latitude, copied verbatim as a float, only if the query gives numeric coordinates.",
                required=False,
            ),
            ToolParameter(
                name="longitude", type="number",
                description="Longitude, copied verbatim as a float, only if the query gives numeric coordinates.",
                required=False,
            ),
            ToolParameter(
                name="time_intent", type="string",
                description="One of: recent, relative_window, explicit_range, unknown.",
                required=True, enum=list(VALID_TIME_INTENTS),
            ),
            ToolParameter(
                name="window_unit", type="string",
                description="Only for relative_window: 'days', 'weeks', 'months' or 'years'.",
                required=False, enum=["days", "weeks", "months", "years"],
            ),
            ToolParameter(
                name="window_n", type="integer",
                description="Only for relative_window: the number of units (e.g. 6 for 'last 6 months').",
                required=False,
            ),
            ToolParameter(
                name="date_from", type="string",
                description="Only for explicit_range: start date copied verbatim. Use YYYY-MM-DD when a year is present; preserve month/day text when the year is omitted.",
                required=False,
            ),
            ToolParameter(
                name="date_to", type="string",
                description="Only for explicit_range: end date copied verbatim. Use YYYY-MM-DD when a year is present; preserve month/day text when the year is omitted.",
                required=False,
            ),
        ],
        tool_type=ToolType.CUSTOM,
        function=extract_query_intent,
        required_permission="basic",
        trust_level="trusted",
    )


def build_extractor_agent(llm_config: LLMConfig):
    # Intent classification + param extraction, not prose -- temperature=0 so the
    # same question always yields the same intent (see DispatchAgent for the same reasoning).
    llm_client = build_llm_client(llm_config, temperature=0.0)

    tools = ToolProcessor()
    tools.add_tool(build_extractor_tool())

    prompt = SystemPrompt("ExtractorAgent", EXTRACTOR_SYSTEM_PROMPT)

    return create_agent(
        name="ExtractorAgent",
        system_prompt=prompt,
        llm_client=llm_client,
        tools_processor=tools,
        config=AgentConfig(
            temperature=0.0,
            max_iter=3,
            verbose=False,
            auto_save_chat_history=False,
        ),
    )
