"""Turn whatever time text Facebook shows into a real UTC timestamp.

    "Just now", "5m", "23h", "23 hrs", "4 days ago", "2w", "3 months ago", "Yesterday at 3:15 PM",
    "Tuesday at 9:30 AM", "14 July 2026", "July 14", "Oct 27 at 9:30 AM",
    "Tuesday, October 27, 2026 at 9:30 AM", "27/10/2026" ...

Result = ParsedTime(dt, exact, raw):
    exact=True   a complete date AND time was shown (e.g. the hover tooltip)  -> reliable
    exact=False  computed from a relative or partial text ("23h", "14 July")   -> estimate
The browser runs in UTC, so absolute times shown on the page are UTC.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MONTHS = {m: i for i, names in enumerate(
    ["jan january", "feb february", "mar march", "apr april", "may", "jun june", "jul july",
     "aug august", "sep sept september", "oct october", "nov november", "dec december"], 1)
    for m in names.split()}
WEEKDAYS = {d: i for i, names in enumerate(
    ["mon monday", "tue tues tuesday", "wed wednesday", "thu thur thurs thursday", "fri friday",
     "sat saturday", "sun sunday"]) for d in names.split()}

_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "wk": 604800, "wks": 604800, "week": 604800, "weeks": 604800,
    "mo": 2592000, "mos": 2592000, "month": 2592000, "months": 2592000,   # 30 days
    "y": 31536000, "yr": 31536000, "yrs": 31536000, "year": 31536000, "years": 31536000,  # 365 days
}
_NUMWORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}

_TIME = r"(?:\s*(?:at|@|,)?\s*(?P<hh>\d{1,2})[:.](?P<mm>\d{2})(?:[:.]\d{2})?\s*(?P<ap>[ap]\.?m\.?)?)?"
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))
_DAY = "|".join(sorted(WEEKDAYS, key=len, reverse=True))

_RE_REL = re.compile(r"^(?P<n>\d+|an?|one|two|three)\s*(?P<u>[a-z]+)$")
_RE_YDAY = re.compile(rf"^(?P<w>yesterday|today){_TIME}$")
_RE_WEEKDAY = re.compile(rf"^(?P<d>{_DAY}){_TIME}$")
_RE_DMY = re.compile(rf"^(?:(?:{_DAY})[,\s]+)?(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m>{_MON})\.?(?:,?\s+(?P<y>\d{{4}}))?{_TIME}$")
_RE_MDY = re.compile(rf"^(?:(?:{_DAY})[,\s]+)?(?P<m>{_MON})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{{4}}))?{_TIME}$")
_RE_NUM = re.compile(rf"^(?P<a>\d{{1,2}})[/.-](?P<b>\d{{1,2}})[/.-](?P<y>\d{{4}}){_TIME}$")
_RE_ISO = re.compile(rf"^(?P<y>\d{{4}})-(?P<m>\d{{2}})-(?P<d>\d{{2}})(?:[t\s]+(?P<hh>\d{{2}}):(?P<mm>\d{{2}}))?")


@dataclass(frozen=True)
class ParsedTime:
    dt: datetime
    exact: bool
    raw: str

    @property
    def iso(self) -> str:
        return self.dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(text: str) -> str:
    t = re.sub(r"[\u202f\u00a0\u2009\s]+", " ", text or "").strip().lower()
    t = t.replace("·", " ").replace("•", " ")
    # Facebook appends audience/privacy icons (for example a globe) to the
    # visible timestamp line: "14 hours ago · 🌐". Remove those symbols while
    # retaining date/time punctuation before applying the time grammar.
    t = re.sub(r"[^\w\s:/.,@+\-]", " ", t, flags=re.UNICODE)
    t = re.sub(r"\b(ago|about|edited|updated|posted|on|the)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.-")
    return t


def _hm(m: re.Match) -> tuple[int, int] | None:
    if not m.groupdict().get("hh"):
        return None
    hh, mm, ap = int(m["hh"]), int(m["mm"]), (m.groupdict().get("ap") or "").replace(".", "")
    if ap == "pm" and hh < 12:
        hh += 12
    elif ap == "am" and hh == 12:
        hh = 0
    return (hh, mm) if hh < 24 and mm < 60 else None


def _build(year: int | None, month: int, day: int, hm: tuple[int, int] | None, now: datetime, raw: str):
    inferred_year = year is None
    y = year or now.year
    try:
        dt = datetime(y, month, day, *(hm or (0, 0)), tzinfo=timezone.utc)
    except ValueError:
        return None
    if inferred_year and dt > now + timedelta(days=1):       # "October 27" read in January -> last year
        dt = dt.replace(year=y - 1)
    return ParsedTime(dt, exact=bool(hm) and not inferred_year, raw=raw)


def parse_fb_time(text: str | None, now: datetime | None = None) -> ParsedTime | None:
    """Return a ParsedTime, or None if the text is not a recognisable time."""
    if not text:
        return None
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    raw = text
    t = _clean(text)
    if not t:
        return None

    # Facebook accessibility text can prepend a weekday to an ISO timestamp,
    # for example: "Tuesday 2026-10-01 00:00:00". Remove only that weekday
    # prefix before applying the normal ISO parser.
    t = re.sub(rf"^(?:{_DAY})[,:\s]+(?=\d{{4}}-\d{{2}}-\d{{2}})", "", t)

    if t in ("just now", "now", "moments", "a moment"):
        return ParsedTime(now, False, raw)

    m = _RE_REL.match(t)
    if m and m["u"] in _UNIT_SECONDS:
        n = _NUMWORDS.get(m["n"]) or int(m["n"])
        return ParsedTime(now - timedelta(seconds=n * _UNIT_SECONDS[m["u"]]), False, raw)

    m = _RE_YDAY.match(t)
    if m:
        base = now - timedelta(days=1 if m["w"] == "yesterday" else 0)
        hm = _hm(m)
        if hm:
            return ParsedTime(base.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0), False, raw)
        return ParsedTime(base, False, raw)

    m = _RE_WEEKDAY.match(t)
    if m:
        back = (now.weekday() - WEEKDAYS[m["d"]]) % 7 or 7        # Facebook shows weekday names for 2-6 days ago
        base = now - timedelta(days=back)
        hm = _hm(m) or (0, 0)
        return ParsedTime(base.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0), False, raw)

    m = _RE_ISO.match(t)
    if m:
        hm = (int(m["hh"]), int(m["mm"])) if m["hh"] else None
        return _build(int(m["y"]), int(m["m"]), int(m["d"]), hm, now, raw)

    for rx in (_RE_DMY, _RE_MDY):
        m = rx.match(t)
        if m:
            return _build(int(m["y"]) if m["y"] else None, MONTHS[m["m"]], int(m["d"]), _hm(m), now, raw)

    m = _RE_NUM.match(t)
    if m:
        a, b = int(m["a"]), int(m["b"])
        day, month = (a, b) if a > 12 else (b, a) if b > 12 else (b, a)   # d/m/y unless clearly m/d/y
        if a <= 12 and b <= 12:                                            # ambiguous -> English (US) m/d/y
            month, day = a, b
        return _build(int(m["y"]), month, day, _hm(m), now, raw)

    return None


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_cutoff(value: str | datetime | None) -> datetime | None:
    """Parse an ISO/date cutoff as a timezone-aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------- quality rank
# 2 = exact (utime / full date+time)   1 = estimated from relative or partial text
# 0 = fallback (page showed nothing parseable -> scrape time)   -1 = missing
TS_ESTIMATED = "timestamp estimated"
TS_UNAVAILABLE = "timestamp unavailable"


def is_ts_warning(w: str) -> bool:
    return str(w).startswith((TS_ESTIMATED, TS_UNAVAILABLE))


def ts_rank(timestamp: str | None, warnings: list[str] | None) -> int:
    if not timestamp:
        return -1
    ws = warnings or []
    if any(str(w).startswith(TS_UNAVAILABLE) for w in ws):
        return 0
    if any(str(w).startswith(TS_ESTIMATED) for w in ws):
        return 1
    return 2


def set_timestamp(record: dict, iso: str | None, exact: bool, raw_text: str | None) -> bool:
    """Set record['timestamp'] only if the new value is better than what is there."""
    if not iso:
        return False
    warnings = record["extraction"]["warnings"]
    new_rank = 2 if exact else 1
    if ts_rank(record.get("timestamp"), warnings) >= new_rank:
        return False
    record["timestamp"] = iso
    warnings[:] = [w for w in warnings if not is_ts_warning(w)]
    if not exact:
        warnings.append(f"{TS_ESTIMATED} from '{(raw_text or '').strip()[:40]}'")
    return True


def ensure_timestamp(record: dict, fallback_iso: str) -> None:
    """Guarantee a non-null timestamp (scrape time, flagged) when nothing better was found."""
    if record.get("timestamp"):
        return
    record["timestamp"] = fallback_iso
    record["extraction"]["warnings"].append(f"{TS_UNAVAILABLE} on the page - set to scrape time")
