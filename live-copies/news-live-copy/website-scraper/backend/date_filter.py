"""
India Standard Time (IST, UTC+5:30) Date Filtering and Scheduling Utilities.

Implements current-day IST publication date filtering, boundary checks,
classification (ACCEPTED, PRIOR_DAY, FUTURE_DATE, UNKNOWN_DATE),
and 12-hour AM/PM IST timestamp formatting.
"""

from datetime import datetime, date, time as dt_time, timedelta, timezone
from typing import Optional, Tuple, Dict, Any, Union, List
import math

try:
    from zoneinfo import ZoneInfo
    IST_TZ = ZoneInfo("Asia/Kolkata")
except Exception:
    IST_TZ = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")

IST_OFFSET = timedelta(hours=5, minutes=30)
DEFAULT_INTERVAL_HOURS = 8


def now_ist() -> datetime:
    """Returns current datetime in Asia/Kolkata (IST)."""
    return datetime.now(timezone.utc).astimezone(IST_TZ)


def get_ist_day_bounds(target_date: Optional[Union[date, datetime]] = None) -> Tuple[datetime, datetime, datetime, datetime]:
    """
    Returns (ist_start, ist_end, utc_start, utc_end) for the given date (default today).
    Interval is half-open: [ist_start, ist_end).
    ist_start: YYYY-MM-DD 00:00:00+05:30
    ist_end:   (YYYY-MM-DD + 1 day) 00:00:00+05:30
    utc_start: ist_start converted to UTC
    utc_end:   ist_end converted to UTC
    """
    if target_date is None:
        t_date = now_ist().date()
    elif isinstance(target_date, datetime):
        if target_date.tzinfo is None:
            # Assume UTC if naive
            target_date = target_date.replace(tzinfo=timezone.utc)
        t_date = target_date.astimezone(IST_TZ).date()
    else:
        t_date = target_date

    ist_start = datetime(t_date.year, t_date.month, t_date.day, 0, 0, 0, tzinfo=IST_TZ)
    ist_end = ist_start + timedelta(days=1)
    utc_start = ist_start.astimezone(timezone.utc)
    utc_end = ist_end.astimezone(timezone.utc)
    return ist_start, ist_end, utc_start, utc_end


def normalize_to_aware_datetime(dt_val: Optional[Union[datetime, str, int, float]]) -> Optional[datetime]:
    """
    Safely normalizes any datetime representation into a timezone-aware datetime.
    Returns None if missing or unparseable.
    """
    if dt_val is None:
        return None
    if isinstance(dt_val, datetime):
        if dt_val.tzinfo is None:
            return dt_val.replace(tzinfo=timezone.utc)
        return dt_val
    if isinstance(dt_val, (int, float)):
        try:
            return datetime.fromtimestamp(dt_val, tz=timezone.utc)
        except Exception:
            return None
    if isinstance(dt_val, str):
        cleaned = dt_val.strip()
        if not cleaned or cleaned.lower() in ("null", "none", "unknown", "—", "-"):
            return None
        # Try standard ISO formats
        try:
            parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except Exception:
            pass
        # Try dateutil parser if available
        try:
            from dateutil import parser
            parsed = parser.parse(cleaned)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except Exception:
            return None
    return None


def classify_publication_date(
    pub_date: Optional[Union[datetime, str, int, float]],
    target_date: Optional[Union[date, datetime]] = None,
    slot_hour: Optional[int] = None,
    is_midnight_run: Optional[bool] = None,
) -> Tuple[str, bool, str]:
    """
    Classifies an article publication date against India Standard Time (IST) publication policies.

    Policies:
    - 12:00 AM IST overnight lookback exception (is_midnight_run=True or slot_hour==0):
      Allows articles published within the approved overnight window [ist_start - 1 day, ist_end).
    - Daytime IST runs:
      Strict current-calendar-day-only restriction [ist_start, ist_end).
      Rejects prior-day articles as PRIOR_DAY.
    - All runs:
      Rejects future dates (>= ist_end) as FUTURE_DATE.
      Rejects missing or unparseable dates as UNKNOWN_DATE.

    Returns (classification, is_accepted, explanation):
    - ("ACCEPTED", True, explanation)
    - ("PRIOR_DAY", False, explanation)
    - ("FUTURE_DATE", False, explanation)
    - ("UNKNOWN_DATE", False, explanation)
    """
    aware_dt = normalize_to_aware_datetime(pub_date)
    if aware_dt is None:
        return "UNKNOWN_DATE", False, "Missing or unparseable publication date"

    ist_start, ist_end, _, _ = get_ist_day_bounds(target_date)
    pub_dt_ist = aware_dt.astimezone(IST_TZ)

    # Determine whether overnight exception applies
    if is_midnight_run is None:
        if slot_hour is not None:
            is_midnight_run = (slot_hour == 0)
        else:
            now_dt_ist = datetime.now(timezone.utc).astimezone(IST_TZ)
            is_midnight_run = (now_dt_ist.hour == 0)

    if is_midnight_run:
        # Overnight lookback window: previous calendar day start to today's end
        overnight_start = ist_start - timedelta(days=1)
        if pub_dt_ist < overnight_start:
            return "PRIOR_DAY", False, f"Published before overnight lookback window ({format_ist_datetime(pub_dt_ist)} < {format_ist_datetime(overnight_start)})"
        elif pub_dt_ist >= ist_end:
            return "FUTURE_DATE", False, f"Published after IST day end ({format_ist_datetime(pub_dt_ist)} >= {format_ist_datetime(ist_end)})"
        else:
            return "ACCEPTED", True, f"Valid overnight publication: {format_ist_datetime(pub_dt_ist)}"
    else:
        # Daytime runs: strictly current calendar day only
        if pub_dt_ist < ist_start:
            return "PRIOR_DAY", False, f"Published before IST day start ({format_ist_datetime(pub_dt_ist)} < {format_ist_datetime(ist_start)})"
        elif pub_dt_ist >= ist_end:
            return "FUTURE_DATE", False, f"Published after IST day end ({format_ist_datetime(pub_dt_ist)} >= {format_ist_datetime(ist_end)})"
        else:
            return "ACCEPTED", True, f"Valid current-day publication: {format_ist_datetime(pub_dt_ist)}"



def format_ist_datetime(
    dt_val: Optional[Union[datetime, str]],
    include_seconds: bool = True,
    db_format: bool = False,
) -> str:
    """
    Formats a datetime in 12-hour India Standard Time (IST).
    Examples:
    - Default (seconds): "06:30:15 PM IST"
    - Without seconds:   "06:30 PM IST"
    - DB format:         "16-Oct-2026 12:00:00 AM IST"
    """
    if not dt_val:
        return "—"
    aware_dt = normalize_to_aware_datetime(dt_val)
    if not aware_dt:
        return "—"
    dt_ist = aware_dt.astimezone(IST_TZ)

    # Manual format to guarantee 12-hour format with AM/PM (never 13 PM or 15 PM)
    hour_24 = dt_ist.hour
    hour_12 = hour_24 % 12
    if hour_12 == 0:
        hour_12 = 12
    am_pm = "AM" if hour_24 < 12 else "PM"
    h_str = f"{hour_12:02d}"
    m_str = f"{dt_ist.minute:02d}"
    s_str = f"{dt_ist.second:02d}"

    if db_format:
        d_str = f"{dt_ist.day:02d}"
        month_str = dt_ist.strftime("%b")
        y_str = f"{dt_ist.year}"
        return f"{d_str}-{month_str}-{y_str} {h_str}:{m_str}:{s_str} {am_pm} IST"

    if include_seconds:
        return f"{h_str}:{m_str}:{s_str} {am_pm} IST"
    return f"{h_str}:{m_str} {am_pm} IST"


def calculate_next_interval_run(
    base_time: Optional[datetime] = None,
    interval_hours: int = DEFAULT_INTERVAL_HOURS,
) -> datetime:
    """
    Calculates the next execution datetime dynamically as `base_time + interval_hours`
    using the Asia/Kolkata timezone (never hardcoded daily clock times).
    Returns a UTC-aware datetime.
    """
    hours = max(1, int(interval_hours or DEFAULT_INTERVAL_HOURS))
    if base_time is None:
        base_time = datetime.now(timezone.utc)
    if base_time.tzinfo is None:
        base_time = base_time.replace(tzinfo=timezone.utc)

    base_ist = base_time.astimezone(IST_TZ)
    next_ist = base_ist + timedelta(hours=hours)
    return next_ist.astimezone(timezone.utc)


def generate_interval_slots_for_date(
    target_date: Optional[date],
    anchor_dt_utc: Optional[datetime],
    interval_hours: int = DEFAULT_INTERVAL_HOURS,
) -> List[Dict[str, Any]]:
    """
    Dynamically derives all scheduled cycle timestamps in Asia/Kolkata falling
    within the IST calendar day [00:00, 24:00) of `target_date` by stepping forward
    and backward in exact `interval_hours` increments from `anchor_dt_utc`.
    No daily start hours are hardcoded.
    """
    hours = max(1, int(interval_hours or DEFAULT_INTERVAL_HOURS))
    delta = timedelta(hours=hours)

    if target_date is None:
        target_date = now_ist().date()

    ist_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=IST_TZ)
    ist_end = ist_start + timedelta(days=1)

    if anchor_dt_utc is None:
        anchor_ist = now_ist().replace(minute=0, second=0, microsecond=0)
    else:
        if anchor_dt_utc.tzinfo is None:
            anchor_dt_utc = anchor_dt_utc.replace(tzinfo=timezone.utc)
        anchor_ist = anchor_dt_utc.astimezone(IST_TZ)

    # Step backward/forward from anchor_ist in exact `interval_hours` steps
    diff_sec = (ist_start - anchor_ist).total_seconds()
    k = math.floor(diff_sec / delta.total_seconds()) - 1

    slots: List[Dict[str, Any]] = []
    while True:
        candidate_ist = anchor_ist + (k * delta)
        if candidate_ist >= ist_end:
            break
        if ist_start <= candidate_ist < ist_end:
            slots.append({
                "scheduled_ist": candidate_ist,
                "scheduled_utc": candidate_ist.astimezone(timezone.utc),
                "label": format_ist_datetime(candidate_ist, include_seconds=False),
                "hour": candidate_ist.hour,
            })
        k += 1

    return slots
