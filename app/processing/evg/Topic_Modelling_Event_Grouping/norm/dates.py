"""Event-date normalisation: free text ('Monday', 'last week', 'April 13, 2026') -> ISO range + granularity, anchored to the article's publish date."""
import re, datetime as dt
import dateparser

_MONTHS = r"jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|jun(e)?|jul(y)?|aug(ust)?|sep(t(ember)?)?|oct(ober)?|nov(ember)?|dec(ember)?"
_WD = r"mon(day)?|tue(s|sday)?|wed(nesday)?|thu(r|rs|rsday)?|fri(day)?|sat(urday)?|sun(day)?"
_NULL = {"", "null", "none", "n/a"}


def normalise_date(text, anchor=None, planned=False):
    """-> dict(iso_start, iso_end, granularity, resolved(bool)). anchor: datetime.date or ISO string (publish date); without an anchor only absolute dates resolve."""
    out = {"iso_start": None, "iso_end": None, "granularity": None, "resolved": False}
    if text is None or str(text).strip().lower() in _NULL:
        return out
    t = str(text).strip()
    if isinstance(anchor, float) or (anchor is not None and not isinstance(anchor, (str, dt.date))):
        anchor = None                                           # NaN / missing publish date
    if isinstance(anchor, str):
        try:
            anchor = dt.date.fromisoformat(anchor[:10])
        except ValueError:
            anchor = None
    tl = re.sub(r"\b(on|in|since|until|by|during|early|late|mid|around|about)\b", " ", t.lower()); tl = re.sub(r"\s+", " ", tl).strip()
    if re.search(r"\b(next|tomorrow|upcoming|coming|later this|will)\b", tl):
        planned = True                                          # future expressions resolve forward
    has_year = bool(re.search(r"\b(19|20)\d{2}\b", tl)); has_month = bool(re.search(rf"\b({_MONTHS})\b\.?", tl)); has_day_num = bool(re.search(r"\b\d{1,2}(st|nd|rd|th)?\b", tl))
    rel = bool(re.search(r"\b(today|tonight|yesterday|tomorrow|this|last|next|ago|earlier|recent|past|week|weekend|month|year|morning|evening|night|\b" + _WD + r")\b", tl))
    if not anchor and rel and not (has_year and has_month):
        return out
    base = dt.datetime.combine(anchor, dt.time(12)) if anchor else None
    st = {"PREFER_DATES_FROM": "future" if planned else "past", "RETURN_AS_TIMEZONE_AWARE": False}
    if base:
        st["RELATIVE_BASE"] = base
    d = dateparser.parse(tl, languages=["en"], settings=st)
    if d is None:
        return out
    d = d.date()
    if re.search(r"\b(last|this|next) week\b|\bweek\b", tl) and not has_day_num:
        gran, s0 = "week", d - dt.timedelta(days=d.weekday()); e0 = s0 + dt.timedelta(days=6)
    elif re.search(r"\b(last|this|next) month\b|\bnext month\b", tl):
        gran = "month"; s0 = d.replace(day=1); e0 = (s0.replace(month=s0.month % 12 + 1, day=1) if s0.month < 12 else s0.replace(year=s0.year + 1, month=1, day=1)) - dt.timedelta(days=1)
    elif has_month and not has_day_num and not re.search(r"\b" + _WD + r"\b", tl):
        gran = "month"; s0 = d.replace(day=1); e0 = (s0.replace(month=s0.month % 12 + 1, day=1) if s0.month < 12 else s0.replace(year=s0.year + 1, month=1, day=1)) - dt.timedelta(days=1)
    elif re.fullmatch(r"(19|20)\d{2}", tl) or (has_year and not has_month and not has_day_num):
        gran, s0, e0 = "year", d.replace(month=1, day=1), d.replace(month=12, day=31)
    else:
        gran, s0, e0 = "day", d, d
    # sanity: a non-planned event cannot be after the publish date (allow +1 day for timezone)
    if anchor and not planned and s0 > anchor + dt.timedelta(days=1):
        if has_year:
            return out
        s0 = s0.replace(year=s0.year - 1); e0 = e0.replace(year=e0.year - 1)
    return {"iso_start": s0.isoformat(), "iso_end": e0.isoformat(), "granularity": gran, "resolved": True}
