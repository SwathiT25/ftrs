"""
utils/common.py
===============
Small helpers shared by the scraper and the DB layer (``_first`` used to be
duplicated in two files -- review §6) plus the one parser for metric
numbers and durations.
"""

import re
from datetime import datetime, timezone


def utcnow():
    """Naive UTC 'now'. All timestamps we store are naive UTC (review §5)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def first(post, *keys, default=None):
    """First present, non-empty value among candidate field names."""
    for k in keys:
        v = post.get(k)
        if v not in (None, "", []):
            return v
    return default


_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def to_number(value):
    """Best-effort numeric coercion that returns **None for missing/unparseable**.

    The old version returned 0, which made "the actor gave us no data" look
    identical to "this video has 0 views" (review §1).  Handles 万 (10^4),
    亿 (10^8), K/M suffixes and thousands separators.  Booleans are not
    numbers.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else value
    s = str(value).strip().replace(",", "").replace("，", "").replace(" ", "")
    if not s:
        return None
    mult = 1
    for suffix, m in (("亿", 10 ** 8), ("万", 10 ** 4), ("w", 10 ** 4), ("W", 10 ** 4),
                      ("k", 1000), ("K", 1000), ("m", 10 ** 6), ("M", 10 ** 6)):
        if s.endswith(suffix):
            s, mult = s[: -len(suffix)], m
            break
    if not _NUM_RE.match(s):
        return None
    num = float(s) * mult
    return int(round(num))


def parse_duration_seconds(value):
    """'30:28' -> 1828, '1:02:03' -> 3723, '01:00' -> 60. None if unparseable."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    s = str(value).strip()
    if not s:
        return None
    parts = s.split(":")
    if not 2 <= len(parts) <= 3 or not all(p.strip().isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        nums = [0] + nums
    h, m, sec = nums
    if m >= 60 or sec >= 60:
        return None
    return h * 3600 + m * 60 + sec
