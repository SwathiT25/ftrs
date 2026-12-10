"""The date an article's text refers to, and whether the event it describes is a past one.

The pipeline already extracts one date per item (frame.date / frame.date_norm). It is placed against the publication time, so an article that reports an old
event (a trial about a February killing, a 2017 decision) looks like fresh news. This module reads the extracted date with three safeguards, then compares it
with the publication date:

  * only a date that names a full day is used (a month or a year alone would be a guess);
  * a bare weekday equal to the publication weekday means that day, not the week before (the extractor took the previous week for these);
  * the text must hold a day and a month ("26 February", "Dec. 1"): phrases like "two decades" or "late 1698" are not days;
  * a date written without a year that the extractor put in the PREVIOUS year ("until December 16" read as 16 Dec last year) is read as this year's occurrence when that
    falls from 30 days before to 60 days after publication: the text is about an upcoming or very recent date, not an old one;
  * a date written with a weekday ("Friday, December 4") must fall on that weekday: when the extractor chose a year where it does not, the year that fits is used.

An OLD date counts only when it is the article's own date: in the headline or the very start of the text (a dateline such as "Srinagar, July 28:"). The same date deep in the
body is background ("the coup of 1 Feb 2021", "tabled on July 6", a citation) and says nothing about what the article reports; a date inside a photo caption
("FILE - ... on Thursday Sept. 17") is the photo's, not the story's.

EVENT DATE PRIORITY (item_event_date): the date the content names comes first, the publication date is the fallback. A day named in the text is used when it is
current (0-7 days before publication: a weekday, "yesterday", a dated line) or, when older, when it is the article's own date (see above). No date, an upcoming date,
or an old date that is only background: the publication date.

An item is PAST when its date is more than PAST_DAYS before publication. An event is past when at least half of its items are.
"""
from __future__ import annotations

import datetime as dt
import re
from statistics import median_low

PAST_DAYS = 60
_WEEKDAYS = {n: i for i, n in enumerate(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}
_WD = re.compile(r"\b(" + "|".join(_WEEKDAYS) + r")\b", re.I)
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DAY_TEXT = re.compile(rf"(?:\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}|\b{_MON}\s+\d{{1,2}}\b|\b(?:19|20)\d\d-\d\d-\d\d\b)", re.I)   # a day-and-month, not 'two decades' or 'late 1698'
_YEAR = re.compile(r"\b(?:1[0-9]|20)\d\d\b")
NEAR_PAST, NEAR_FUTURE = 30, 60
_TODAY = re.compile(r"^(today|tonight|this (?:morning|afternoon|evening)|yesterday)\b", re.I)


def _date(s) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def item_ref(frame, published) -> dt.date | None:
    """The day the text says the event happened, or None when there is no reliable full-day date. frame: the item's frame dict; published: datetime.date."""
    if not isinstance(frame, dict) or published is None:
        return None
    d = frame.get("date") or {}
    dn = frame.get("date_norm") or {}
    if (dn.get("granularity") or d.get("granularity")) not in (None, "day"):
        return None
    ref = _date(dn.get("iso_start") if dn.get("resolved", True) else None) or _date(d.get("iso_start"))
    text = (d.get("text") or "").strip()
    if ref is None:
        return None
    if text and not _TODAY.match(text) and not _WD.fullmatch(text) and not _DAY_TEXT.search(text):
        return None
    if _TODAY.match(text):
        return published if not text.lower().startswith("yesterday") else published - dt.timedelta(days=1)
    m = _WD.search(text)
    if m:
        wd = _WEEKDAYS[m.group(1).lower()]
        if re.fullmatch(r"(?i)" + m.group(1), text):                        # a bare weekday
            if wd == published.weekday() and (published - ref).days == 7:
                return published
            return ref
        if ref.weekday() != wd:                                              # "Friday, December 4" resolved to a year where it is not a Friday
            for y in (published.year, published.year + 1):                     # never the previous year: "Monday, November 24" in a 2026 article is a slip, not an old event
                try:
                    cand = ref.replace(year=y)
                except ValueError:
                    continue
                if cand.weekday() == wd:
                    return cand
            return None
    if text and not _YEAR.search(text):
        for y in (published.year, published.year + 1, published.year - 1):    # a year-less date: the occurrence that is current or upcoming, if there is one
            try:
                cand = ref.replace(year=y)
            except ValueError:
                continue
            if -NEAR_PAST <= (cand - published).days <= NEAR_FUTURE:
                return cand
    return ref


LEAD_CHARS = 60                    # a dateline ('Srinagar, July 28:') or a first-sentence date sits within the first words of the body
_CAPTION = re.compile(r"^\W*(?:file\b|in this file|photo[:\s]|pictured|image[:\s]|\(ap photo|\(reuters)", re.I)


def own_date(text: str | None, frame, headline: str | None = None) -> bool:
    """True when the date's wording is in the headline or at the very start of the article, and not inside a photo caption.
    text: the item text. It starts with '# headline' only for the article's first segment; a later segment starts mid-article, so there the date must be in `headline`."""
    d = (frame or {}).get("date") or {}
    wording = (d.get("text") or "").strip()
    if not wording:
        return False
    low = wording.lower()
    t = text or ""
    if t.startswith("# "):
        head, _, body = t.partition("\n")                                  # the first line is the '# headline'
        body = body.lstrip()
    else:
        head, body = (headline or ""), ""
    if _CAPTION.match(head.lstrip("# ").strip()):                       # the headline is a photo caption: its date is the photo's
        return False
    if low in head.lower():
        return True
    pos = body.lower().find(low)
    if pos < 0 or pos > LEAD_CHARS:
        return False
    return not _CAPTION.match(body[:pos + len(wording)])


def event_ref(items, past_days: int = PAST_DAYS) -> tuple[dt.date | None, bool]:
    """items: [(frame, published_date, text, headline)] of the event. -> (the event's referred date, is_past). The date is the median of the items' dates (None when no item has
    one); the event is past when at least half of ALL its items have an OWN date (own_date) more than `past_days` before their publication."""
    dated, past = [], 0
    for f, p, t, h in items:
        r = item_ref(f, p)
        if r is None:
            continue
        if (p - r).days > past_days:
            if not own_date(t, f, h):
                continue                                              # an old date that is only background: not this item's date
            past += 1
        dated.append(r)
    if not dated:
        return None, False
    return median_low(dated), past * 2 >= len(items)


def item_event_date(frame, published, text=None, headline=None) -> tuple[dt.date, str]:
    """(the item's event date, 'text' | 'published'). The date the content gives has priority; the publication date (a datetime.date) is the fallback."""
    ref = item_ref(frame, published)
    if ref is None or ref > published:                                    # nothing usable, or an upcoming date: the report itself is today's event
        return published, "published"
    if (published - ref).days <= 7 or own_date(text, frame, headline):
        return ref, "text"
    return published, "published"


def event_date(items) -> tuple[dt.date | None, str | None]:
    """items: [(frame, published_date, text, headline)] -> (the event's date, basis): the median of its items' event dates; 'text' when at least half of the items
    took their date from the content."""
    if not items:
        return None, None
    ds = [item_event_date(*it) for it in items]
    return median_low([d for d, _ in ds]), ("text" if sum(1 for _, b in ds if b == "text") * 2 >= len(ds) else "published")
