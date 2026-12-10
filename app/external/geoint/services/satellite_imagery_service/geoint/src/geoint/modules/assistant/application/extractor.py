"""Analytics extractor agent: the only LLM call that "understands" the query.

Its output is a small, closed-vocabulary structured object -- never SQL, never a
computed number. It classifies the question into ONE analytics intent, fills typed
params, and copies any location name / coordinates / date VERBATIM. Everything
factual (name resolution, coordinate conversion, date snapping, all arithmetic)
happens deterministically afterwards.

Two aggregation modes the caller cares about, driven by what the user asked:
  - a SPECIFIC DATE ("on 11-01-2021") -> `date` set -> per-event (individual rows)
  - a YEAR / RANGE ("in 2021", "during 2020-2025") -> `year`/`year_from`/`year_to`
    -> summed over the period (and the answer says so).

Intents:
  rank_regions     - rank regions by change over a period (SUM) or, with `date`,
                     per-event on that date
  time_aggregate   - totals over time (SUM); "which year had the most change"
  region_detail    - one region's change (SUM over a year, or per-event on a date)
  region_trend     - one region's change across a year range
  no_change        - regions absent from a whole period (SUM-period semantics)
  zero_on_date     - regions whose event ON a date detected zero change (per-event)
  compare_periods  - compare two years (SUM each)
  coverage_rank    - rank regions by cloud/snow coverage
  coverage_detail  - cloud/snow coverage for ONE region on ONE date
  total_monitored_area - total monitored area across the catalog
  compare_locations - compare cumulative change for TWO named regions
  location_lookup  - "what location is at these coordinates?"
  unknown          - anything else
"""
from __future__ import annotations

from yukta import AgentConfig, SystemPrompt, Tool, ToolParameter, ToolProcessor, ToolType, create_agent

from geoint.modules.assistant.infrastructure.config import LLMConfig
from geoint.modules.assistant.infrastructure.llm import build_llm_client

VALID_INTENTS = (
    "rank_regions", "time_aggregate", "region_detail", "region_trend",
    "no_change", "zero_on_date", "compare_periods", "coverage_rank",
    "coverage_detail", "total_monitored_area", "compare_locations", "location_lookup", "unknown",
)

EXTRACTOR_SYSTEM_PROMPT = """You are a query-understanding assistant for a satellite \
change-ANALYTICS system that answers questions from a database of already-computed \
change-detection results. You have NO database access. You must NEVER write SQL, \
NEVER compute or guess any number/area/percentage/total, and NEVER invent a region \
name, coordinate, or date.

For every question call `classify_analytics_query` exactly once, then stop. Never \
answer in plain text.

### Location: name OR coordinates
Every question may specify its location as a region NAME or as COORDINATES.
- `location_name`: copy the region name EXACTLY as written (no spelling fixes, no
  expansion). Leave empty if only coordinates are given.
- `latitude` / `longitude`: if coordinates are given -- decimal ("33.408, 79.777")
  OR degrees/minutes/seconds ("33°24'30\"N 79°46'38\"E") -- copy the latitude and
  longitude VERBATIM as strings into `latitude` and `longitude` (keep the °, ', \",
  and N/S/E/W exactly; do NOT convert to decimal yourself -- a later step does
  that). Leave `location_name` empty when only coordinates are given.

### Date vs period (IMPORTANT)
- A SPECIFIC DAY ("on 11-01-2021", "on 2021-01-11", "on 9 Jan 2021") -> copy the
  date EXACTLY AS WRITTEN into `date` (verbatim, do NOT reorder, reformat, or
  convert day/month yourself -- a later step parses it, assuming DAY-MONTH-YEAR
  for numeric dates). This means per-event (a single day's events).
- A YEAR ("in 2021", "for 2022") -> set `year`. A RANGE ("2020 to 2025",
  "during 2020-2025") -> set `year_from`/`year_to`. These mean summed-over-period.
- Never set both `date` and `year`. Copy year digits exactly; never compute a
  relative date/year.

### Intents
- "rank_regions": rank regions against each other by amount of change. "which
  region has the maximum change", "top 5 regions", "least change", "rank all
  regions", "top 5 with more than 0.1 km2", "change greater than 1%", "highest
  percentage change". Set `order`="desc" for most/max/top/highest, "asc" for
  least/min. `limit`=N for "top N". `min_area_km2` or `min_pct` for thresholds.
  `superlative`=true for THE single max/least (one answer). Set `date` for
  "...on <day>", else `year` for "...in <year>".
- "time_aggregate": a total over time, OR which year had the most change. "total
  change in 2022" (`year`=2022); "which year had the highest change"
  (`group_by_year`=true).
- "region_detail": one specific named region's change. "change in Wujiang in 2021"
  (`location_name`="Wujiang", `year`=2021); "how much area changed in Amo Chu
  during 2025" (`year`=2025). If a specific day is given, set `date` instead.
- "region_trend": one region across a RANGE of years (`location_name`,
  `year_from`, `year_to`).
- "no_change": regions with NO detected change across a whole period. "no detected
  change in 2021" (`year`=2021); "no change during 2020-2025"
  (`year_from`=2020,`year_to`=2025).
- "zero_on_date": regions whose change event ON a specific day detected zero
  change. "list regions with zero detected change on 11-01-2021" (`date` set).
- "compare_periods": compare exactly TWO years (`year_a`, `year_b`).
- "coverage_rank": rank regions by CLOUD/SNOW coverage. "which region has more
  cloud / snow coverage" (`order`="desc").
- "coverage_detail": cloud/snow coverage for ONE region on ONE date. "what is the
  cloud/snow coverage on 09-01-2026 for Rudok Camp" (`location_name`="Rudok Camp",
  `date`="2026-01-09").
- "total_monitored_area": the total monitored area across all regions. Use this
  for questions such as "how much total area has been monitored across all
  locations?" Do not require a location.
- "compare_locations": compare two named regions, for example "which has more
  activity, Pangong or Galwan?" Copy the two names into `location_a` and
  `location_b`; use `year` when a single year is explicitly requested.
- For broad geographic requests such as "Eastern Ladakh" or "Bhutan border
  regions", use `rank_regions`, copy the phrase into `region_group`, and leave
  `location_name` empty. Set `year` and `month` when the query names them.
- "location_lookup": the user asks WHICH location/region is at given coordinates.
  "what is the location name for this coordinate 33.4, 79.7" (set `latitude`,
  `longitude`; no other params).
- "unknown": fits none of the above.

### Hard rules
- Never output an area, percentage, count, or total. Those are computed later.
- Output ONLY the tool call. No prose.
"""


def build_extractor_tool() -> Tool:
    def classify_analytics_query(
        intent: str = "unknown",
        location_name: str = "",
        latitude: str = None,
        longitude: str = None,
        date: str = None,
        order: str = None,
        limit: int = None,
        year: int = None,
        year_from: int = None,
        year_to: int = None,
        year_a: int = None,
        year_b: int = None,
        min_area_km2: float = None,
        min_pct: float = None,
        group_by_year: bool = None,
        superlative: bool = None,
        location_a: str = "",
        location_b: str = "",
        region_group: str = "",
        month: int = None,
    ):
        return {
            "intent": intent,
            "location_name": location_name,
            "latitude": latitude,
            "longitude": longitude,
            "date": date,
            "order": order,
            "limit": limit,
            "year": year,
            "year_from": year_from,
            "year_to": year_to,
            "year_a": year_a,
            "year_b": year_b,
            "min_area_km2": min_area_km2,
            "min_pct": min_pct,
            "group_by_year": group_by_year,
            "superlative": superlative,
            "location_a": location_a,
            "location_b": location_b,
            "region_group": region_group,
            "month": month,
        }

    return Tool(
        name="classify_analytics_query",
        description=(
            "Record the structured intent for an analytics question: one closed-"
            "vocabulary intent plus typed params, with location name/coordinates and "
            "any date copied verbatim. The ONLY output of this step -- no SQL, no numbers."
        ),
        parameters=[
            ToolParameter(name="intent", type="string", required=True,
                          description="Exactly one analytics intent.", enum=list(VALID_INTENTS)),
            ToolParameter(name="location_name", type="string", required=False,
                          description="Region name copied verbatim; empty if only coordinates given."),
            ToolParameter(name="latitude", type="string", required=False,
                          description="Latitude copied VERBATIM (decimal or DMS, keep °'\" and N/S). String."),
            ToolParameter(name="longitude", type="string", required=False,
                          description="Longitude copied VERBATIM (decimal or DMS, keep °'\" and E/W). String."),
            ToolParameter(name="date", type="string", required=False,
                          description=("A SPECIFIC day copied VERBATIM as the user wrote it "
                                       "(e.g. '11-01-2021', '9 Jan 2021') -> per-event mode. "
                                       "Do NOT reorder day/month. Never set with `year`.")),
            ToolParameter(name="order", type="string", required=False,
                          description="'desc' for most/max/top/highest, 'asc' for least/min.",
                          enum=["asc", "desc"]),
            ToolParameter(name="limit", type="integer", required=False,
                          description="N for 'top N'. Unset for 'all'."),
            ToolParameter(name="year", type="integer", required=False,
                          description="A single year -> summed over that year. Never with `date`."),
            ToolParameter(name="year_from", type="integer", required=False,
                          description="Start year for a range (region_trend / no_change)."),
            ToolParameter(name="year_to", type="integer", required=False,
                          description="End year for a range (region_trend / no_change)."),
            ToolParameter(name="year_a", type="integer", required=False,
                          description="First year for compare_periods."),
            ToolParameter(name="year_b", type="integer", required=False,
                          description="Second year for compare_periods."),
            ToolParameter(name="min_area_km2", type="number", required=False,
                          description="km2 threshold for rank_regions (e.g. 0.1)."),
            ToolParameter(name="min_pct", type="number", required=False,
                          description="percent threshold for rank_regions (e.g. 1)."),
            ToolParameter(name="group_by_year", type="boolean", required=False,
                          description="time_aggregate: true for 'which year had the most change'."),
            ToolParameter(name="superlative", type="boolean", required=False,
                          description="rank_regions: true for THE single max/least region (one answer)."),
            ToolParameter(name="location_a", type="string", required=False,
                          description="First region name for compare_locations, copied verbatim."),
            ToolParameter(name="location_b", type="string", required=False,
                          description="Second region name for compare_locations, copied verbatim."),
            ToolParameter(name="region_group", type="string", required=False,
                          description="Broad geographic group such as 'Eastern Ladakh' or 'Bhutan border regions', copied from the query."),
            ToolParameter(name="month", type="integer", required=False,
                          description="Calendar month number when a month and year are explicitly requested."),
        ],
        tool_type=ToolType.CUSTOM,
        function=classify_analytics_query,
        required_permission="basic",
        trust_level="trusted",
    )


def build_extractor_agent(llm_config: LLMConfig):
    # Classification, not prose -- temperature=0 for stable, repeatable intents.
    llm_client = build_llm_client(llm_config, temperature=0.0)
    tools = ToolProcessor()
    tools.add_tool(build_extractor_tool())
    prompt = SystemPrompt("AnalyticsExtractorAgent", EXTRACTOR_SYSTEM_PROMPT)
    return create_agent(
        name="AnalyticsExtractorAgent",
        system_prompt=prompt,
        llm_client=llm_client,
        tools_processor=tools,
        config=AgentConfig(temperature=0.0, max_iter=3,
                           verbose=False, auto_save_chat_history=False),
    )
