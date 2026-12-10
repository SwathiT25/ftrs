"""
utils/date_parser.py
====================
ONE place that turns Baidu Video's ``publishedDate`` into a datetime
(review §1/§2/§6 -- date parsing used to live in two files with different
rules and silently failed on relative Chinese text).

The actor returns relative text such as ``1个月前`` ("1 month ago") or
``5小时前``, and sometimes absolute dates.  Relative text is resolved against
the item's ``searchTimestamp`` (when the SERP was fetched), NOT against
"now", so reprocessing an old file gives the same answer.

All returned datetimes are **naive UTC**.

parse_published(raw, reference) -> ParsedDate | None
    ParsedDate.dt         naive UTC datetime
    ParsedDate.precision  'minute' | 'hour' | 'day' | 'week' | 'month' |
                          'year' | 'date'   (how coarse the source text was)
    ParsedDate.latest     latest instant the post could have been made
                          (used by the recency filter so a date-only value
                          like "2026-10-01" is not dropped just because
                          midnight is >24h ago)
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Baidu renders absolute dates in China Standard Time.
CST = timezone(timedelta(hours=8))

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}


@dataclass(frozen=True)
class ParsedDate:
    dt: datetime
    precision: str
    latest: datetime


def _cn_to_int(s):
    """Small Chinese numerals: 三 -> 3, 十 -> 10, 十二 -> 12, 二十三 -> 23."""
    if s.isdigit():
        return int(s)
    if s == "半":
        return None
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if all(c in _CN_DIGITS for c in s):
        n = 0
        for c in s:
            n = n * 10 + _CN_DIGITS[c]
        return n
    return None


def to_naive_utc(value):
    """datetime / ISO string ('...Z' ok) / epoch seconds-or-ms -> naive UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = value / 1000 if value > 1e12 else value
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    else:
        s = str(value).strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


_UNIT_SECONDS = {
    "秒": ("minute", 1), "分钟": ("minute", 60), "分": ("minute", 60),
    "小时": ("hour", 3600), "时": ("hour", 3600),
    "天": ("day", 86400), "日": ("day", 86400),
    "周": ("week", 7 * 86400), "星期": ("week", 7 * 86400), "礼拜": ("week", 7 * 86400),
    "个月": ("month", 30 * 86400), "月": ("month", 30 * 86400),
    "年": ("year", 365 * 86400),
}

_REL_RE = re.compile(
    r"^(?P<n>\d+|[零〇一二两三四五六七八九十]+|半)\s*(?P<unit>秒|分钟|分|小时|个半小时|时|天|日|周|星期|礼拜|个月|月|年)\s*(?:前|之前|以前)$"
)
_WORD_RE = {
    "刚刚": ("minute", 0), "刚才": ("minute", 0), "刚发布": ("minute", 0), "现在": ("minute", 0),
    "今天": ("day", 0), "昨天": ("day", 1), "昨日": ("day", 1), "前天": ("day", 2),
}
_ABS_FULL_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_ABS_MD_RE = re.compile(r"^(\d{1,2})[-/月](\d{1,2})日?(?:[ T]+(\d{1,2}):(\d{2}))?$")


def parse_published(raw, reference=None):
    """Parse one ``publishedDate`` value.  Returns ParsedDate or None.

    reference: naive-UTC datetime (or anything to_naive_utc accepts) the
    relative text is measured from -- pass the item's searchTimestamp.
    Defaults to the current UTC time.
    """
    if raw is None or isinstance(raw, bool):
        return None

    ref = to_naive_utc(reference) or datetime.now(timezone.utc).replace(tzinfo=None)

    # Numeric epoch / datetime objects.
    if isinstance(raw, (int, float, datetime)):
        dt = to_naive_utc(raw)
        return ParsedDate(dt, "minute", dt) if dt else None

    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("\u3000", " ").replace(" ", " ")

    # --- relative: "N<unit>前" -----------------------------------------------
    m = _REL_RE.match(s)
    if m:
        unit = m.group("unit")
        n = _cn_to_int(m.group("n"))
        if unit == "个半小时":
            # "1个半小时前" = 1.5 hours
            seconds = (n if n is not None else 1) * 3600 + 1800
            precision = "hour"
        else:
            if n is None:  # "半小时前" / "半天前"
                n_val = 0.5
            else:
                n_val = n
            precision, unit_s = _UNIT_SECONDS[unit]
            seconds = n_val * unit_s
        dt = (ref - timedelta(seconds=seconds)).replace(microsecond=0)
        return ParsedDate(dt, precision, dt)

    # --- relative words: 刚刚 / 今天 / 昨天 / 前天 ------------------------------
    if s in _WORD_RE:
        precision, days = _WORD_RE[s]
        dt = (ref - timedelta(days=days)).replace(microsecond=0)
        return ParsedDate(dt, precision, dt)

    # --- absolute, with year ---------------------------------------------------
    m = _ABS_FULL_RE.match(s)
    if m:
        y, mo, d, hh, mi, ss = m.groups()
        try:
            local = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), tzinfo=CST)
        except ValueError:
            return None
        dt = local.astimezone(timezone.utc).replace(tzinfo=None)
        if hh is None:  # date only -> could be any time that CST day
            return ParsedDate(dt, "date", dt + timedelta(days=1) - timedelta(seconds=1))
        return ParsedDate(dt, "minute", dt)

    # --- absolute, month/day only (year inferred from the reference) -----------
    m = _ABS_MD_RE.match(s)
    if m:
        mo, d, hh, mi = m.groups()
        ref_cst = ref.replace(tzinfo=timezone.utc).astimezone(CST)
        try:
            local = datetime(ref_cst.year, int(mo), int(d), int(hh or 0), int(mi or 0), tzinfo=CST)
        except ValueError:
            return None
        if local > ref_cst + timedelta(days=1):  # "12-30" seen in January -> last year
            local = local.replace(year=local.year - 1)
        dt = local.astimezone(timezone.utc).replace(tzinfo=None)
        if hh is None:
            return ParsedDate(dt, "date", dt + timedelta(days=1) - timedelta(seconds=1))
        return ParsedDate(dt, "minute", dt)

    # --- ISO 8601 fallback -----------------------------------------------------
    dt = to_naive_utc(s)
    if dt:
        return ParsedDate(dt, "minute", dt)

    return None
