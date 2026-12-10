from datetime import datetime, timezone

from jpss_live.auth import mask_token
from jpss_live.time_window import night_id


def test_token_mask_never_returns_full_value():
    token = "abcdefghijklmnop"
    masked = mask_token(token)
    assert token not in masked
    assert masked == "abcd…mnop"


def test_midnight_window_assigns_after_midnight_to_start_date():
    when = datetime(2026, 8, 20, 18, 30, tzinfo=timezone.utc)
    assert night_id(when, "23:00", "04:00", utc_offset_hours=6.0) == "2026-08-20"


def test_outside_midnight_window_is_unknown():
    when = datetime(2026, 8, 21, 6, 30, tzinfo=timezone.utc)
    assert night_id(when, "23:00", "04:00", utc_offset_hours=6.0) is None
