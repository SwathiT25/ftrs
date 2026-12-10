from datetime import datetime, timezone

import pytest

from adsb_backend import geofence_schedule as gs

UTC = timezone.utc
FEEDBACK = {"dates": ["2026-10-20", "2026-10-21"], "start": "10:00", "end": "13:00", "tz": "IST"}      # the customer's example


def at(y, mo, d, h, mi, tz=UTC):
    return datetime(y, mo, d, h, mi, tzinfo=tz)


def test_customer_example_active_only_in_the_ist_windows_of_both_days():
    s = gs.clean(FEEDBACK)
    assert gs.describe(s) == "20/10/2026 – 21/10/2026, 10:00–13:00 IST"
    assert gs.is_active(s, at(2026, 10, 20, 4, 30)) and gs.is_active(s, at(2026, 10, 20, 7, 29))          # 10:00 and 12:59 IST on the 20th
    assert not gs.is_active(s, at(2026, 10, 20, 7, 30)) and not gs.is_active(s, at(2026, 10, 20, 4, 29))  # 13:00 IST is already over, 09:59 not yet
    assert gs.is_active(s, at(2026, 10, 21, 5, 0)) and not gs.is_active(s, at(2026, 10, 22, 5, 0))
    assert not gs.is_active(s, at(2026, 10, 19, 5, 0)) and not gs.is_active(s, at(2026, 10, 20, 12, 0))   # evening of the 20th, no window


def test_no_time_means_the_whole_dates_in_the_chosen_zone():
    s = gs.clean({"dates": "20/10/2026 to 21/10/2026", "tz": "IST"})
    assert s["dates"] == ["2026-10-20", "2026-10-21"] and s["start"] is None
    assert gs.describe(s) == "20/10/2026 – 21/10/2026, whole days (IST)"
    assert gs.is_active(s, at(2026, 10, 19, 18, 30)) and gs.is_active(s, at(2026, 10, 21, 18, 29))        # 00:00 IST on the 20th ... 23:59 IST on the 21st
    assert not gs.is_active(s, at(2026, 10, 19, 18, 29)) and not gs.is_active(s, at(2026, 10, 21, 18, 30))
    u = gs.clean({"dates": ["2026-10-20"], "tz": "UTC"})
    assert gs.is_active(u, at(2026, 10, 20, 0, 0)) and not gs.is_active(u, at(2026, 10, 21, 0, 0))


def test_a_window_past_midnight_belongs_to_the_day_it_starts():
    s = gs.clean({"dates": ["2026-10-20"], "start": "22:00", "end": "02:00", "tz": "UTC"})
    assert gs.is_active(s, at(2026, 10, 20, 23, 0)) and gs.is_active(s, at(2026, 10, 21, 1, 59))
    assert not gs.is_active(s, at(2026, 10, 21, 2, 0)) and not gs.is_active(s, at(2026, 10, 20, 1, 0))


def test_status_and_next_change():
    s = gs.clean(FEEDBACK)
    assert gs.status(s, at(2026, 10, 19, 0, 0)) == "upcoming" and gs.status(s, at(2026, 10, 20, 5, 0)) == "active"
    assert gs.status(s, at(2026, 10, 20, 12, 0)) == "between" and gs.status(s, at(2026, 10, 22, 0, 0)) == "expired"
    assert gs.status(None) == "always" and gs.is_active(None)
    assert gs.next_change(s, at(2026, 10, 20, 5, 0)) == at(2026, 10, 20, 7, 30)
    assert gs.next_change(s, at(2026, 10, 22, 0, 0)) is None


def test_windows_in_utc():
    w = gs.windows(gs.clean(FEEDBACK))
    assert w == [(at(2026, 10, 20, 4, 30), at(2026, 10, 20, 7, 30)), (at(2026, 10, 21, 4, 30), at(2026, 10, 21, 7, 30))]


@pytest.mark.parametrize("text,expect", [
    ("20/10/2026, 21/10/2026", ["2026-10-20", "2026-10-21"]),
    ("2026-10-20; 2026-10-22", ["2026-10-20", "2026-10-22"]),
    ("20/10/2026 - 22/10/2026", ["2026-10-20", "2026-10-21", "2026-10-22"]),
    ("20.10.2026 to 21.10.2026, 25/10/2026", ["2026-10-20", "2026-10-21", "2026-10-25"]),
    ("21/10/2026, 20/10/2026, 20/10/2026", ["2026-10-20", "2026-10-21"]),
])
def test_dates_text_formats(text, expect):
    assert gs.parse_dates_text(text) == expect


@pytest.mark.parametrize("raw,expect", [("10:00", "10:00"), ("1000", "10:00"), ("0930", "09:30"), ("9:05", "09:05"), ("13", "13:00"), ("10.30", "10:30"), ("1300 hrs", "13:00"), ("", None), (None, None)])
def test_time_formats(raw, expect):
    assert gs.parse_time(raw) == expect


@pytest.mark.parametrize("bad,msg", [
    ({"dates": []}, "at least one"),
    ({"dates": ["2026-10-20"], "start": "10:00"}, "both"),
    ({"dates": ["2026-10-20"], "start": "10:00", "end": "10:00"}, "same"),
    ({"dates": ["2026-10-20"], "start": "25:00", "end": "26:00"}, "Cannot read the time"),
    ({"dates": ["2026-13-45"]}, "Cannot read the date"),
    ({"dates": ["2026-10-20"], "tz": "PST"}, "IST or UTC"),
    ({"dates": "22/10/2026 to 20/10/2026"}, "ends before"),
])
def test_bad_schedules_are_refused_with_a_message(bad, msg):
    with pytest.raises(gs.ScheduleError, match=msg):
        gs.clean(bad)


def test_empty_schedule_is_none_and_dates_are_grouped_in_text():
    assert gs.clean(None) is None and gs.clean({}) is None
    s = gs.clean({"dates": ["2026-10-20", "2026-10-21", "2026-10-23"], "start": "10:00", "end": "13:00", "tz": "IST"})
    assert gs.describe(s) == "20/10/2026 – 21/10/2026, 23/10/2026, 10:00–13:00 IST"


def test_kml_time_span_becomes_a_schedule():
    one_day = gs.from_kml_span("2026-10-20T04:30:00Z", "2026-10-20T07:30:00Z", "IST")
    assert one_day == {"dates": ["2026-10-20"], "start": "10:00", "end": "13:00", "tz": "IST"}
    across = gs.from_kml_span("2026-10-20T04:30:00Z", "2026-10-21T07:30:00Z", "IST")
    assert across["dates"] == ["2026-10-20", "2026-10-21"] and across["start"] is None                   # across days: the dates, whole days
    only_dates = gs.from_kml_span("2026-10-20", "2026-10-22", "UTC")
    assert only_dates["dates"] == ["2026-10-20", "2026-10-21", "2026-10-22"]
    assert gs.from_kml_span("", "", "IST") is None
