"""Emails and notifications use the platform date format: dd/mm/yyyy, 24-hour, zone label."""
from datetime import date, datetime, timezone

import pytest


def test_summarizer_email_times_and_days():
    emailer = pytest.importorskip("summarizer_backend.services.emailer")
    assert emailer._to_ist("2026-09-21T09:02:00Z") == "21/09/2026 14:32 IST"
    assert emailer._to_ist("2026-09-21T09:02:00Z", "UTC") == "21/09/2026 09:02 UTC"
    assert emailer._to_ist("2026-09-21T09:02:00Z", "Not/AZone") == "21/09/2026 14:32 IST"
    assert emailer._to_ist("garbage") is None
    assert emailer._day("2026-10-09") == "09/10/2026"
    assert emailer._day("today") == "today"


def test_s2_alert_email_time():
    service = pytest.importorskip("s2grid_backend.service")
    assert service._to_ist(datetime(2026, 9, 21, 13, 35, tzinfo=timezone.utc)) == "21/09/2026 19:05 IST"
    assert service._to_ist(None) is None


def test_feedback_notifier_dates():
    notifier = pytest.importorskip("feedback_backend.notifier")
    assert notifier._format_date(date(2026, 10, 9)) == "09/10/2026"
    assert notifier._format_date(datetime(2026, 10, 9, 8, 35, tzinfo=timezone.utc)) == "09/10/2026 14:05 IST"
    assert notifier._format_date("2026-10-09T14:05") == "09/10/2026 14:05"
    assert notifier._format_date("2026-10-09") == "09/10/2026"
    assert notifier._format_date("") == "—"
