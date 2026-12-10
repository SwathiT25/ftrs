"""Dates people read are dd-mm-yyyy; stored values stay ISO."""
from datetime import date, datetime

from geoint.platform.dates import dmy, dmy_in_text, dmy_time


def test_dates_read_dd_mm_yyyy():
    assert dmy("2026-09-25") == "25-09-2026"
    assert dmy(date(2026, 1, 5)) == "05-01-2026"
    assert dmy(None, "—") == "—" and dmy("not a date", "?") == "?"
    assert dmy_time(datetime(2026, 9, 25, 14, 5, 9)) == "25-09-2026 14:05:09"
    assert dmy_time("2026-09-05T14:05:09Z") == "05-09-2026 14:05:09"


def test_dates_inside_text_change_but_ids_do_not():
    assert dmy_in_text("none for 2026-10-06 (2026-09-25 to 2026-09-27)") == "none for 06-10-2026 (25-09-2026 to 27-09-2026)"
    assert dmy_in_text("Mugu_2026-09-25_2026-09-27_mccanet") == "Mugu_2026-09-25_2026-09-27_mccanet"
    assert dmy_in_text("09/01/2026 and 09-10-2026") == "09-01-2026 and 09-10-2026"
    assert dmy_in_text("Sep 5, 2026 and 4 February 2026") == "05-09-2026 and 04-02-2026"
