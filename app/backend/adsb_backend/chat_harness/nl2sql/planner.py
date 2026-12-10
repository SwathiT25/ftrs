"""One constrained LLM call -> typed plan + candidate SQL (untrusted). The server resolves the window itself."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from . import catalog as cat

IST = ZoneInfo("Asia/Kolkata")
PLAN_VERSION = "adsb-nl2sql-plan-v1"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_NONE_WINDOW = timedelta(hours=24)

PLAN_SCHEMA = {
    "type": "object",
    "required": ["intent"],
    "properties": {
        "intent": {"type": "string", "enum": ["aggregate", "not_aggregate"]},
        "time_window": {
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "amount": {"type": "number"},
                "unit": {"type": "string"},
                "start_date": {"type": "string"},
                "end_date": {"type": "string"},
            },
        },
        "metric": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "definition": {"type": "string"}, "unit": {"type": "string"}},
        },
        "sql": {"type": "string"},
        "binds": {"type": "array"},
        "explanation_unit": {"type": "string"},
    },
}


class PlanError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    label: str


@dataclass(frozen=True)
class Plan:
    window: Window
    window_kind: str
    metric_name: str
    metric_definition: str
    unit: str
    sql: str
    binds: tuple


_UNITS = {**{k: "minutes" for k in ("minute", "minutes", "min", "mins", "m")},
          **{k: "hours" for k in ("hour", "hours", "hr", "hrs", "h")},
          **{k: "days" for k in ("day", "days", "d")},
          **{k: "weeks" for k in ("week", "weeks", "w", "wk", "wks")},
          **{k: "months" for k in ("month", "months", "mo", "mon")}}


def resolve_window(tw: Optional[dict], as_of: datetime) -> tuple:
    """Server-side window resolution (half-open UTC). Returns (Window, kind). Raises PlanError."""
    as_of = as_of.astimezone(timezone.utc)
    tw = tw if isinstance(tw, dict) else {}
    kind = tw.get("kind") or "none"
    now_ist = as_of.astimezone(IST)
    midnight = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "last_n":
        try:
            amount = float(tw.get("amount"))
        except (TypeError, ValueError):
            raise PlanError("window_amount") from None
        unit = _UNITS.get(str(tw.get("unit") or "").strip().lower())
        mult = {"minutes": 1 / 60, "hours": 1, "days": 24, "weeks": 168, "months": 720}.get(unit)
        if mult is None or not (0 < amount <= 100000):
            raise PlanError("window_amount")
        hours = amount * mult
        if hours > 24 * 365:
            raise PlanError("window_amount")
        label = f"last {amount:g} {unit}"
        return Window(as_of - timedelta(hours=hours), as_of, label), kind
    if kind == "today":
        return Window(midnight.astimezone(timezone.utc), as_of, "today (IST calendar day so far)"), kind
    if kind == "yesterday":
        return Window((midnight - timedelta(days=1)).astimezone(timezone.utc), midnight.astimezone(timezone.utc),
                      "yesterday (IST calendar day)"), kind
    if kind == "dates":
        s, e = tw.get("start_date"), tw.get("end_date") or tw.get("start_date")
        if not (isinstance(s, str) and isinstance(e, str) and _DATE.match(s) and _DATE.match(e)):
            raise PlanError("window_dates")
        try:
            d0 = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=IST)
            d1 = datetime.strptime(e, "%Y-%m-%d").replace(tzinfo=IST) + timedelta(days=1)  # end date inclusive
        except ValueError:
            raise PlanError("window_dates") from None
        start, end = d0.astimezone(timezone.utc), min(d1.astimezone(timezone.utc), as_of)
        if start >= as_of or end <= start:
            raise PlanError("window_future")
        return Window(start, end, f"{s} to {e} (IST calendar dates, inclusive)"), kind
    return Window(as_of - MAX_NONE_WINDOW, as_of, "default last 24 hours (no window given)"), "none"


_MONTH_NUM = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")], start=1) for m in names}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_C_ISO = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
_C_REL_MONTH = re.compile(r"\b(last|previous|this|current)\s+month\b", re.I)
_C_REL_WEEK = re.compile(r"\b(last|previous|this|current)\s+week\b", re.I)
_C_N_MONTHS = re.compile(r"\b(?:last|past|previous)\s+(\d{1,2})\s+months?\b", re.I)
_C_N_WEEKS = re.compile(r"\b(?:last|past|previous)\s+(\d{1,2})\s+weeks?\b", re.I)
_C_DAY_MON = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\b(?:,?\s+(20\d\d))?", re.I)
_C_MON_DAY = re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*(?:hours?|days?|h|d)\b)(?:,?\s+(20\d\d))?", re.I)
_C_MONTH = re.compile(r"\b(?:(?:in|during|for|of|since|throughout|over|on)\s+(?:the\s+month\s+of\s+)?)?" + _MON
                      + r"\b(?:\s+(20\d\d))?", re.I)


def _month_start(year: int, month: int) -> datetime:
    return datetime(year, month, 1, tzinfo=IST)


def _add_months(d: datetime, n: int) -> datetime:
    y, m = divmod(d.month - 1 + n, 12)
    return d.replace(year=d.year + y, month=m + 1)


def question_window(question: str, as_of: datetime) -> Optional[tuple]:
    """The window the question states, resolved by the server: rolling ("last 6 hours"), today/yesterday, or a
    calendar phrase. None when it states none (or conflicting ones): then the planner's time_window is used."""
    from ..classifier import parse_window
    w, ok = parse_window(" ".join(question.split()), as_of, max_hours=366 * 24)
    cal = calendar_window(question, as_of)
    if not ok or (w is not None and cal is not None):
        return None
    if w is not None:
        return Window(w[0], w[1], w[2]), ("today" if w[2].startswith("today") else "yesterday" if w[2].startswith("yesterday") else "last_n")
    return cal


def calendar_window(question: str, as_of: datetime) -> Optional[tuple]:
    """Deterministic IST resolution of calendar phrases (a named month, "last month", "this week", "15 sept",
    ISO dates, "last 3 months"). Returns (Window, "dates") or None when there is none or it is ambiguous, in
    which case the planner's own time_window is used. A month with no year is the most recent one that has
    started. Windows are clipped at as_of."""
    as_of = as_of.astimezone(timezone.utc)
    now = as_of.astimezone(IST)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hits: list = []

    def day(y, m, d):
        try:
            return datetime(y, m, d, tzinfo=IST)
        except ValueError:
            return None

    def past_year(m, d=1):
        return now.year if (m, d) <= (now.month, now.day) else now.year - 1

    isos = _C_ISO.findall(question)
    if isos:
        ds = [datetime.strptime(x, "%Y-%m-%d").replace(tzinfo=IST) for x in isos[:2]]
        hits.append((min(ds), max(ds) + timedelta(days=1), " to ".join(sorted(set(isos[:2]))) + " (IST)"))
    for m in _C_REL_MONTH.finditer(question):
        first = _month_start(now.year, now.month)
        if m.group(1).lower() in ("last", "previous"):
            hits.append((_add_months(first, -1), first, "last calendar month (IST)"))
        else:
            hits.append((first, None, "this month so far (IST)"))
    for m in _C_REL_WEEK.finditer(question):
        monday = today - timedelta(days=today.weekday())
        if m.group(1).lower() in ("last", "previous"):
            hits.append((monday - timedelta(days=7), monday, "last calendar week, Mon-Sun (IST)"))
        else:
            hits.append((monday, None, "this week so far (IST)"))
    for m in _C_N_MONTHS.finditer(question):
        n = int(m.group(1))
        hits.append((_add_months(now, -n), None, f"last {n} months"))
    for m in _C_N_WEEKS.finditer(question):
        n = int(m.group(1))
        hits.append((now - timedelta(weeks=n), None, f"last {n} weeks"))
    rest = _C_ISO.sub(" ", question)
    for rx, order in ((_C_DAY_MON, "dm"), (_C_MON_DAY, "md")):
        for m in rx.finditer(rest):
            d, mon = (m.group(1), m.group(2)) if order == "dm" else (m.group(2), m.group(1))
            mon_i = _MONTH_NUM[mon.lower()[:4] if mon.lower().startswith("sept") else mon.lower()[:3]]
            y = int(m.group(3)) if m.group(3) else past_year(mon_i, int(d))
            start = day(y, mon_i, int(d))
            if start is not None:
                hits.append((start, start + timedelta(days=1), f"{start:%Y-%m-%d} (IST day)"))
        rest = rx.sub(" ", rest)
    for m in _C_MONTH.finditer(rest):
        word = m.group(1).lower()
        if word == "may" and not (m.group(2) or re.match(r"\s*(?:in|during|for|of|since|throughout|over|on)\b", m.group(0), re.I)):
            continue  # modal "may"
        mon_i = _MONTH_NUM[word[:4] if word.startswith("sept") else word[:3]]
        y = int(m.group(2)) if m.group(2) else past_year(mon_i)
        first = _month_start(y, mon_i)
        hits.append((first, _add_months(first, 1), f"{first:%B %Y} (IST calendar month)"))
    if len(hits) != 1:
        return None
    start, end, label = hits[0]
    start_u = start.astimezone(timezone.utc)
    end_u = min(end.astimezone(timezone.utc), as_of) if end is not None else as_of
    if start_u >= as_of or end_u <= start_u:
        return None
    return Window(start_u, end_u, label), "dates"


_SYSTEM = """You translate ONE analytics question about ADS-B aircraft data into a single PostgreSQL SELECT.
Rules:
- Use ONLY the views and columns listed below, always schema-qualified as adsb_chat.<view>; give each view a short alias (e.g. FROM adsb_chat.history_observation h) and prefix columns with it. Never SELECT *.
- Every fact view needs: WHERE <its time column> >= $1 AND <its time column> < $2 (the server fills $1/$2 from time_window; never write dates/timestamps/now()).
- Put every other value (names, codes) in "binds" as $3, $4, ... in order, or write category values as plain quoted strings; no other literals.
- Aggregates: count, sum, avg, min, max (COUNT(DISTINCT hex) = unique aircraft). Functions: date_trunc('day'|'hour',col,'Asia/Kolkata'), extract, round, lower, upper, abs, coalesce. No subquery deeper than 2, at most 2 joins, no UNION, no window functions.
- Add ORDER BY and LIMIT (<=200; default 50). Name every output column with AS.
- Observation rows are NOT flights or unique aircraft; choose the metric that matches the question and state it exactly.
- time_window.kind: last_n (amount+unit), today, yesterday, dates (start_date/end_date YYYY-MM-DD, IST, end inclusive), none (current-state questions on live_aircraft only).
- Calendar periods use kind "dates", never a "months" unit: a named month = its 1st to its last day (the most recent past one if no year); "last month" = the previous calendar month; "this month" = the 1st of this month to today; "this week" = Monday of this week to today.
- If the question is not an aggregate/count/ranking/breakdown over this data (e.g. a lookup of one aircraft, a conversation, an explanation), return intent "not_aggregate".
Timezone for display and for relative calendar words is Asia/Kolkata (IST, UTC+05:30)."""


def build_messages(question: str, views: list, as_of: datetime, repair: Optional[tuple] = None, fixed: Optional[Window] = None) -> list:
    as_of = as_of.astimezone(timezone.utc)
    sys_text = _SYSTEM + "\n\nCATALOG " + cat.CATALOG_VERSION + "\n" + cat.render_prompt(views)
    user = (f"as_of (UTC): {as_of.strftime('%Y-%m-%d %H:%M:%S')}\nas_of (IST): {as_of.astimezone(IST).strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Question: {question.strip()[:600]}")
    msgs = [{"role": "system", "content": sys_text}, {"role": "user", "content": user}]
    if repair is not None:
        prev_sql, code = repair
        msgs.append({"role": "assistant", "content": json.dumps({"intent": "aggregate", "sql": prev_sql[:1500]})})
        msgs.append({"role": "user", "content": f"That SQL was rejected ({code}). Return the corrected plan with the same time_window; "
                                                "only use listed columns/views."})
    return msgs


async def plan_question(question: str, views: list, as_of: datetime, complete_json: Callable, *,
                        repair: Optional[tuple] = None, fixed_window: Optional[tuple] = None) -> Optional[Plan]:
    """Returns a Plan, or None when the model says the question is not an aggregate. Raises PlanError / LLMUnavailable."""
    raw = await complete_json(build_messages(question, views, as_of, repair), PLAN_SCHEMA, max_tokens=800, timeout=8.0)
    if raw.get("intent") != "aggregate":
        return None
    sql = raw.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise PlanError("no_sql")
    binds = raw.get("binds") or []
    if not isinstance(binds, list):
        raise PlanError("binds_invalid")
    if fixed_window is not None:
        window, kind = fixed_window
    else:
        window, kind = resolve_window(raw.get("time_window"), as_of)
    m = raw.get("metric") if isinstance(raw.get("metric"), dict) else {}
    def _t(v, n):  # untrusted free text: bounded, single line
        return re.sub(r"\s+", " ", str(v or "")).strip()[:n]
    return Plan(window, kind, _t(m.get("name"), 80), _t(m.get("definition"), 300),
                _t(raw.get("explanation_unit") or m.get("unit"), 80), sql.strip().rstrip(";"), tuple(binds))
