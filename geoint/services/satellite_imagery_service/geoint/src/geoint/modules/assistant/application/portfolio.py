"""\"What changed in the last 7 days?\" with no place named: answer for every monitored location.

A question about change over a period that names no location is a question about the whole monitored area. It is answered here,
the same way every time, from the stored results: the locations with the most change in that period (up to 10), with the area
changed, the largest change in percent, how many comparisons showed change and the latest date. When nothing was recorded in the
period (the stored results end on a known date), the answer says so and shows the most recent stretch of the same length that has data.
No language model is involved, so the answer cannot be invented and does not depend on the model server being up.
"""
from __future__ import annotations

import re
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence

from geoint.modules.assistant.domain.semantic_layer import ALLOWED_TABLES, Snapshot
from geoint.modules.assistant.domain.sql_guard import SQLResult, execute_sql
from geoint.modules.assistant.domain.temporal import fmt, relative_period_reading, today

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
DEFAULT_DAYS = 7
MIN_CHANGE_KM2 = 0.0005        # 500 m2: the floor below which no alert is raised either

_CHANGE_RE = re.compile(r"\b(chang(?:e|es|ed|ing)|detected|difference|differences|alerts?|activity|what happened|what(?:'s| is) new|anything new)\b", re.I)
_RECENT_RE = re.compile(r"\b(recent(?:ly)?|latest|lately|these days|past few days|last few days|today|yesterday)\b", re.I)
_OTHER_QUESTION_RE = re.compile(
    r"\b(compare|comparison|versus|vs|trend|average|median|cloud|cloudy|snow|timeline|correlat|forecast|predict|why|cause|how (?:do|does|did|to)|"
    r"explain|define|what is a|per year|each year|month by month|before and after)\b", re.I)
_REFERS_BACK_RE = re.compile(r"\b(there|that (?:location|place|region|area|sector)|same (?:place|location|region|area)|here|it)\b", re.I)
_COORDS_RE = re.compile(r"-?\d{1,3}\.\d{2,}\s*[,;]\s*-?\d{1,3}\.\d{2,}")
_TOP_N_RE = re.compile(r"\b(?:top|first|best|biggest|largest|most)\s+(\d{1,2})\b|\b(\d{1,2})\s+(?:locations|places|sectors|areas|regions)\b", re.I)


def _names(text: str, location_names: Sequence[str]) -> bool:
    low = (text or "").lower()
    return any(n.lower() in low for n in location_names if n)


def portfolio_request(query: str, location_names: Sequence[str], history: Optional[Sequence[Dict[str, Any]]] = None,
                      now: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """Return ``{"start", "end", "limit", "phrase", "note"}`` when ``query`` asks about change over a period for no particular
    location, else ``None`` (the normal assistant handles it)."""
    text = (query or "").strip()
    if not text or len(text) > 300:
        return None
    if not _CHANGE_RE.search(text) and not _RECENT_RE.search(text):
        return None
    if _OTHER_QUESTION_RE.search(text) or _COORDS_RE.search(text) or _names(text, location_names):
        return None
    if history and _REFERS_BACK_RE.search(text) and any(_names(str(t.get("content") or ""), location_names) for t in history if t.get("role") == "user"):
        return None                                   # "and there in the last 7 days?": a follow-up about the place already discussed
    now = now or today()
    period = relative_period_reading(text, now)
    if period is not None:
        start, end, phrase, note = period["start"], period["end"], period["phrase"], period["note"]
    else:
        recent = _RECENT_RE.search(text)
        if not recent:
            return None                               # a change question with no time at all is left to the assistant
        word = recent.group(1).lower()
        if word == "today":
            start = end = now
        elif word == "yesterday":
            start = end = now - timedelta(days=1)
        else:
            start, end = now - timedelta(days=DEFAULT_DAYS), now
        phrase = recent.group(0)
        note = f"**Period read as:** “{phrase}” = {fmt(start)} → {fmt(end)}."
    limit = DEFAULT_LIMIT
    m = _TOP_N_RE.search(text)
    if m:
        limit = max(1, min(MAX_LIMIT, int(m.group(1) or m.group(2))))
    return {"start": start, "end": end, "limit": limit, "phrase": phrase, "note": note}


def _ranking_sql(start: date, end: date, limit: int) -> str:
    return (
        "SELECT location_name, ROUND(SUM(changed_area_km2), 4) AS changed_km2, ROUND(MAX(changed_area_pct), 4) AS largest_change_pct, "
        "COUNT(*) AS comparisons_with_change, MAX(after_date) AS latest_change "
        f"FROM v_change_events WHERE has_change AND changed_area_km2 >= {MIN_CHANGE_KM2} "
        f"AND after_date BETWEEN DATE '{start.isoformat()}' AND DATE '{end.isoformat()}' "
        f"GROUP BY location_name ORDER BY changed_km2 DESC, location_name LIMIT {int(limit)}"
    )


def _count_sql(start: date, end: date) -> str:
    return (
        "SELECT COUNT(DISTINCT location_name) AS locations_with_change FROM v_change_events "
        f"WHERE has_change AND changed_area_km2 >= {MIN_CHANGE_KM2} "
        f"AND after_date BETWEEN DATE '{start.isoformat()}' AND DATE '{end.isoformat()}'"
    )


def _as_date(value: Any) -> Optional[date]:
    """A date from a result cell (the SQL layer may hand dates back as ISO text)."""
    if isinstance(value, date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10]):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _cell(value: Any) -> str:
    when = _as_date(value)
    if when is not None:
        return fmt(when)
    if isinstance(value, float):
        return f"{value:g}"
    return "" if value is None else str(value)


def _table(result: SQLResult) -> str:
    head = ["#", "Location", "Changed area (km²)", "Largest change (%)", "Comparisons with change", "Latest change"]
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    for i, r in enumerate(result.rows, 1):
        lines.append("| " + " | ".join([str(i), _cell(r["location_name"]), _cell(r["changed_km2"]), _cell(r["largest_change_pct"]),
                                          _cell(r["comparisons_with_change"]), _cell(r["latest_change"])]) + " |")
    return "\n".join(lines)


def answer(snap: Snapshot, request: Dict[str, Any]) -> Dict[str, Any]:
    """Run the ranking on the (region-scoped) snapshot and build the reply dict of the assistant."""
    t0 = time.time()
    start, end, limit = request["start"], request["end"], request["limit"]
    cur = snap.cursor()
    notes: List[str] = [request["note"]]
    try:
        ranking = execute_sql(cur, _ranking_sql(start, end, limit), ALLOWED_TABLES)
        total = execute_sql(cur, _count_sql(start, end), ALLOWED_TABLES)
        shown_start, shown_end, fallback = start, end, False
        if not ranking.rows:
            latest = execute_sql(cur, "SELECT MAX(after_date) AS latest FROM v_change_events WHERE has_change", ALLOWED_TABLES).rows
            latest_day = _as_date(latest[0]["latest"]) if latest else None
            if latest_day is not None and latest_day < start:
                span = (end - start).days
                shown_end, shown_start, fallback = latest_day, latest_day - timedelta(days=span), True
                ranking = execute_sql(cur, _ranking_sql(shown_start, shown_end, limit), ALLOWED_TABLES)
                total = execute_sql(cur, _count_sql(shown_start, shown_end), ALLOWED_TABLES)
    finally:
        cur.close()
    n_total = int((total.rows[0]["locations_with_change"] if total.rows else 0) or 0)
    period_text = f"{fmt(start)} → {fmt(end)}"
    if not ranking.rows:
        text = f"No change was recorded between {period_text}."
    elif fallback:
        text = (f"No change was recorded between {period_text}: the stored results end on {fmt(shown_end)}. Here are the locations with the most "
                f"change in the latest {(shown_end - shown_start).days + 1} days that have results ({fmt(shown_start)} → {fmt(shown_end)}) — "
                f"{n_total} location{'s' if n_total != 1 else ''} showed change.")
        notes.append(f"**Results end on {fmt(shown_end)}:** nothing newer is stored, so the latest results are shown instead.")
    else:
        text = (f"{n_total} location{'s' if n_total != 1 else ''} showed change between {period_text}"
                + (f"; the {len(ranking.rows)} with the most are below." if n_total > len(ranking.rows) else "."))
    parts = [text]
    if ranking.rows:
        first = _cell(ranking.rows[0]["location_name"])
        parts += [_table(ranking), f"Ask for one of them, for example “show change at {first}”, to open its before/after review."]
    reply = "\n\n".join(parts)
    context = (f"portfolio change ranking: period={shown_start.isoformat()}..{shown_end.isoformat()}; limit={limit}; "
               f"locations={[r['location_name'] for r in ranking.rows]} | analytics SQL: {ranking.sql[:500]} (rows={ranking.row_count})")
    return {
        "flow": "analytics",
        "answer": reply,
        "answer_deterministic": None,
        "sql": ranking.sql,
        "rows": ranking.rows,
        "notes": notes,
        "intent": {
            "engine": "agent", "llm_calls": 0, "guard": {"checked": False},
            "tools": [{"tool": "portfolio_change_ranking", "args": {"start": start.isoformat(), "end": end.isoformat(), "limit": limit},
                       "ok": True, "ms": ranking.elapsed_ms}],
            "data_as_of": snap.as_of, "elapsed_ms": int((time.time() - t0) * 1000),
        },
        "context": context,
    }


# ---------------------------------------------------------------------------------------------- one place: when was the change highest?
_PEAK_RE = re.compile(r"\b(highest|biggest|largest|greatest|maximum|max|peak|most|major|top|strongest|worst)\b.{0,40}\b(chang\w*|differences?|activity)\b|"
                      r"\b(chang\w*|differences?|activity)\b.{0,40}\b(highest|biggest|largest|greatest|maximum|peak|most|strongest)\b|"
                      r"\bwhen\b.{0,50}\b(chang\w*|differences?)\b", re.I)
_MONTHS_TYPO_RE = re.compile(r"\b(?=[a-z]*t)(?=[a-z]*h)mo?n[a-z]{1,3}[ts]\b", re.I)


def place_peak_request(query: str, location_names: Sequence[str], now: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """Return ``{"location", "start", "end", "limit", "phrase", "note"}`` when ``query`` asks WHEN (or how much) the change was highest at
    one named place, else ``None``. The period is read the same way as everywhere else; no period means everything stored."""
    text = (query or "").strip()
    if not text or len(text) > 300 or not _PEAK_RE.search(text) or _COORDS_RE.search(text):
        return None
    low = text.lower()
    hits = [n for n in location_names if n and n.lower() in low]
    if not hits:
        return None
    place = max(hits, key=len)
    fixed = _MONTHS_TYPO_RE.sub(lambda m: "months" if m.group(0).lower().endswith("s") else "month", text)   # "monhts", "mnths"
    now = now or today()
    period = relative_period_reading(fixed, now)
    if period is not None:
        start, end, phrase, note = period["start"], period["end"], period["phrase"], period["note"]
    else:
        start, end, phrase, note = None, None, "", ""
    m = _TOP_N_RE.search(text)
    limit = max(1, min(MAX_LIMIT, int(m.group(1) or m.group(2)))) if m else 5
    return {"location": place, "start": start, "end": end, "limit": limit, "phrase": phrase, "note": note}


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def place_peak_answer(snap: Snapshot, request: Dict[str, Any]) -> Dict[str, Any]:
    """Rank the stored pass-by-pass comparisons of one place by changed area, so the answer names the dates when the change was highest
    (a single before/after of the whole period can read 0 while the passes in between changed)."""
    t0 = time.time()
    place, start, end, limit = request["location"], request["start"], request["end"], request["limit"]
    span = f" AND after_date BETWEEN DATE '{start.isoformat()}' AND DATE '{end.isoformat()}'" if start and end else ""
    sql = ("SELECT before_date, after_date, ROUND(changed_area_km2, 4) AS changed_km2, ROUND(changed_area_pct, 4) AS changed_pct, "
           "ROUND(cloud_union_pct, 1) AS cloud_pct FROM v_change_events "
           f"WHERE location_name = {_quote(place)} AND has_change AND changed_area_km2 >= {MIN_CHANGE_KM2}{span} "
           f"ORDER BY changed_km2 DESC, after_date DESC LIMIT {int(limit)}")
    cur = snap.cursor()
    try:
        ranking = execute_sql(cur, sql, ALLOWED_TABLES)
        count = execute_sql(cur, "SELECT COUNT(*) AS n, ROUND(SUM(changed_area_km2), 4) AS total FROM v_change_events "
                                 f"WHERE location_name = {_quote(place)} AND has_change AND changed_area_km2 >= {MIN_CHANGE_KM2}{span}", ALLOWED_TABLES)
        latest = execute_sql(cur, "SELECT MAX(after_date) AS latest FROM v_change_events "
                                  f"WHERE location_name = {_quote(place)}", ALLOWED_TABLES).rows
    finally:
        cur.close()
    n = int((count.rows[0]["n"] if count.rows else 0) or 0)
    total = (count.rows[0]["total"] if count.rows else 0) or 0
    when = f"between {fmt(start)} → {fmt(end)}" if start and end else "in the stored results"
    notes: List[str] = [request["note"]] if request.get("note") else []
    if not ranking.rows:
        last = _as_date(latest[0]["latest"]) if latest else None
        text = f"No change was recorded at {place} {when}."
        if last is not None and start and last < start:
            text += f" The stored results for {place} end on {fmt(last)}."
    else:
        top = ranking.rows[0]
        text = (f"The highest change at {place} {when} was **{_cell(top['changed_km2'])} km²** ({_cell(top['changed_pct'])}% of the area), "
                f"seen between {_cell(top['before_date'])} and {_cell(top['after_date'])}. "
                f"{n} comparison{'s' if n != 1 else ''} showed change in total ({_cell(total)} km² added up)"
                + (f"; the {len(ranking.rows)} largest are below." if n > len(ranking.rows) else "."))
    parts = [text]
    if ranking.rows:
        head = ["#", "Before", "After", "Changed area (km²)", "Change (%)", "Cloud (%)"]
        lines = ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
        for i, r in enumerate(ranking.rows, 1):
            lines.append("| " + " | ".join([str(i), _cell(r["before_date"]), _cell(r["after_date"]), _cell(r["changed_km2"]),
                                              _cell(r["changed_pct"]), _cell(r["cloud_pct"])]) + " |")
        parts += ["\n".join(lines), f"Ask for “show change at {place} from {_cell(top['before_date'])} to {_cell(top['after_date'])}” to open that before/after."]
    return {
        "flow": "analytics", "answer": "\n\n".join(parts), "answer_deterministic": None, "sql": ranking.sql, "rows": ranking.rows, "notes": notes,
        "intent": {"engine": "agent", "llm_calls": 0, "guard": {"checked": False},
                   "tools": [{"tool": "place_peak_change", "args": {"location": place, "limit": limit}, "ok": True, "ms": ranking.elapsed_ms}],
                   "data_as_of": snap.as_of, "elapsed_ms": int((time.time() - t0) * 1000)},
        "context": (f"peak change at {place}: period={start}..{end}; top={[(str(r['before_date']), str(r['after_date']), r['changed_km2']) for r in ranking.rows]}"
                    f" | analytics SQL: {ranking.sql[:400]}"),
    }
