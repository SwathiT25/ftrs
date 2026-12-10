"""Effective dates and times of a geofence (user area).

A schedule is {"dates": ["2026-10-20", "2026-10-21"], "start": "10:00" | None, "end": "13:00" | None, "tz": "IST" | "UTC"}.
No schedule at all = always active. Dates but no times = active for the whole of those dates (in the schedule's zone). Dates with a time window =
active between start and end on each date; one window for every date. A window whose end is not after its start runs past midnight and belongs to
the date it starts on. Pure logic, no database; dd/mm/yyyy appears only in text meant for people.
"""
import re
from datetime import date, datetime, timedelta, timezone

TZ_OFFSETS = {"UTC": timedelta(0), "IST": timedelta(hours=5, minutes=30)}      # IST has no daylight saving: a fixed offset is exact
MAX_DATES = 366
_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class ScheduleError(ValueError):
    """A schedule that cannot be used; the message is shown to the user."""


def _tz(tz):
    t = str(tz or "").strip().upper()
    if t in ("IST", "ASIA/KOLKATA", "INDIA", "+05:30", "UTC+05:30", "IST (UTC+05:30)"):
        return "IST"
    if t in ("UTC", "Z", "GMT", "UTC+00:00", "+00:00", ""):
        return "UTC"
    raise ScheduleError(f"Time zone must be IST or UTC, not {tz!r}")


def parse_time(v):
    """'10:00', '1000', '10.00', '10:00 hrs', '10' -> 'HH:MM' or None for empty."""
    s = str(v if v is not None else "").strip().lower().replace("hrs", "").replace("hr", "").replace("h", "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{3,4}", s):
        s = s.zfill(4)
        s = f"{s[:2]}:{s[2:]}"
    elif re.fullmatch(r"\d{1,2}", s):
        s = f"{int(s):02d}:00"
    s = s.replace(".", ":")
    m = _TIME.match(s)
    if not m:
        raise ScheduleError(f"Cannot read the time {v!r}; write it as HH:MM (24-hour), for example 10:00 or 1300")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def parse_date(v):
    """'2026-10-20' or '20/10/2026' (also 20-10-2026, 20.10.2026) -> date. Raises ScheduleError."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s) or None
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", s)
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        pass
    raise ScheduleError(f"Cannot read the date {v!r}; write it as dd/mm/yyyy")


def parse_dates_text(text):
    """'20/10/2026, 21/10/2026' | '20/10/2026 to 22/10/2026' | '2026-10-20; 2026-10-21' | several of these -> sorted unique ISO dates."""
    out = set()
    for part in re.split(r"[;,\n|]+", str(text or "")):
        part = part.strip()
        if not part:
            continue
        rng = re.split(r"\s+(?:to|until|till|-|–|—)\s+", part, maxsplit=1) if re.search(r"\s(?:to|until|till|-|–|—)\s", part) else None
        if rng and len(rng) == 2:
            a, b = parse_date(rng[0]), parse_date(rng[1])
            if b < a:
                raise ScheduleError(f"The range {part!r} ends before it starts")
            if (b - a).days + 1 > MAX_DATES:
                raise ScheduleError(f"A date range may cover at most {MAX_DATES} days")
            out.update(a + timedelta(days=i) for i in range((b - a).days + 1))
        else:
            out.add(parse_date(part))
    if len(out) > MAX_DATES:
        raise ScheduleError(f"At most {MAX_DATES} dates")
    return sorted(d.isoformat() for d in out)


def clean(schedule):
    """Validate and normalise a schedule dict; returns None for 'no schedule'. Raises ScheduleError."""
    if not schedule:
        return None
    dates = schedule.get("dates")
    if isinstance(dates, str):
        dates = parse_dates_text(dates)
    dates = sorted({parse_date(d).isoformat() for d in (dates or [])})
    if not dates:
        raise ScheduleError("Choose at least one effective date (or remove the schedule to keep the geofence always on)")
    if len(dates) > MAX_DATES:
        raise ScheduleError(f"At most {MAX_DATES} dates")
    start, end = parse_time(schedule.get("start")), parse_time(schedule.get("end"))
    if bool(start) != bool(end):
        raise ScheduleError("Give both a start and an end time, or neither (then the geofence is on for the whole dates)")
    if start and start == end:
        raise ScheduleError("The start and end time are the same; leave both empty for the whole day")
    return {"dates": dates, "start": start, "end": end, "tz": _tz(schedule.get("tz"))}


def _hm(s):
    return int(s[:2]), int(s[3:])


def windows(schedule):
    """[(start_utc, end_utc)] one per effective date, in date order."""
    if not schedule:
        return []
    off = TZ_OFFSETS[schedule["tz"]]
    out = []
    for ds in schedule["dates"]:
        d = date.fromisoformat(ds)
        day0 = datetime(d.year, d.month, d.day)
        if schedule.get("start"):
            sh, sm = _hm(schedule["start"])
            eh, em = _hm(schedule["end"])
            a = day0 + timedelta(hours=sh, minutes=sm)
            b = day0 + timedelta(hours=eh, minutes=em)
            if b <= a:
                b += timedelta(days=1)                                # runs past midnight: belongs to the date it starts on
        else:
            a, b = day0, day0 + timedelta(days=1)
        out.append(((a - off).replace(tzinfo=timezone.utc), (b - off).replace(tzinfo=timezone.utc)))
    return out


def is_active(schedule, now=None):
    if not schedule:
        return True
    now = now or datetime.now(timezone.utc)
    return any(a <= now < b for a, b in windows(schedule))


def status(schedule, now=None):
    """'always' | 'active' | 'upcoming' (before the first window) | 'between' (between windows) | 'expired'."""
    if not schedule:
        return "always"
    now = now or datetime.now(timezone.utc)
    w = windows(schedule)
    if any(a <= now < b for a, b in w):
        return "active"
    if now < w[0][0]:
        return "upcoming"
    if now >= w[-1][1]:
        return "expired"
    return "between"


def next_change(schedule, now=None):
    """The next moment the geofence switches on or off (UTC), or None."""
    if not schedule:
        return None
    now = now or datetime.now(timezone.utc)
    ts = sorted(t for a, b in windows(schedule) for t in (a, b) if t > now)
    return ts[0] if ts else None


def _fmt_date(iso):
    d = date.fromisoformat(iso)
    return d.strftime("%d/%m/%Y")


def _group(dates):
    """['2026-10-20','2026-10-21','2026-10-23'] -> ['20/10/2026 – 21/10/2026', '23/10/2026']"""
    ds = [date.fromisoformat(d) for d in dates]
    runs, cur = [], [ds[0]]
    for d in ds[1:]:
        if (d - cur[-1]).days == 1:
            cur.append(d)
        else:
            runs.append(cur)
            cur = [d]
    runs.append(cur)
    return [(_fmt_date(r[0].isoformat()) if len(r) == 1 else f"{_fmt_date(r[0].isoformat())} – {_fmt_date(r[-1].isoformat())}") for r in runs]


def describe(schedule):
    """Plain text for people and alert e-mails: '20/10/2026 – 21/10/2026, 10:00–13:00 IST' or '… (whole days, IST)'."""
    if not schedule:
        return "always active"
    dates = ", ".join(_group(schedule["dates"]))
    if schedule.get("start"):
        return f"{dates}, {schedule['start']}–{schedule['end']} {schedule['tz']}"
    return f"{dates}, whole days ({schedule['tz']})"


def from_kml_span(begin, end, tz="IST"):
    """A KML TimeSpan (ISO instants) -> schedule hint. Within one local day: that day with its time window; across days: the dates, whole days."""
    def inst(v):
        s = str(v or "").strip()
        if not s:
            return None
        try:
            t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                t = datetime.combine(parse_date(s), datetime.min.time())
            except ScheduleError:
                return None
            return t.replace(tzinfo=timezone.utc), True
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)), len(s) <= 10
    b, e = inst(begin), inst(end)
    if not b and not e:
        return None
    zone = _tz(tz)
    off = TZ_OFFSETS[zone]
    lb = (b[0] + off) if b else None
    le = (e[0] + off) if e else lb
    lb = lb or le
    only_dates = (b and b[1]) or (e and e[1])
    if le < lb:
        lb, le = le, lb
    if lb.date() == le.date() and not only_dates:
        return clean({"dates": [lb.date().isoformat()], "start": lb.strftime("%H:%M"), "end": le.strftime("%H:%M"), "tz": zone}) if lb != le else clean({"dates": [lb.date().isoformat()], "tz": zone})
    n = (le.date() - lb.date()).days + 1
    if n > MAX_DATES:
        raise ScheduleError(f"The KML time span covers {n} days; at most {MAX_DATES}")
    return clean({"dates": [(lb.date() + timedelta(days=i)).isoformat() for i in range(n)], "tz": zone})
