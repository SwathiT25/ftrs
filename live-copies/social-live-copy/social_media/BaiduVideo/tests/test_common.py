import pytest

from utils.common import parse_duration_seconds, to_number


@pytest.mark.parametrize("value,expected", [
    (None, None), ("", None), ("abc", None), (True, None),
    (0, 0), ("0", 0), (12, 12), ("12,345", 12345),
    ("1.2万", 12000), ("3亿", 300000000), ("2.5K", 2500), (7.0, 7),
])
def test_to_number_missing_is_none_zero_is_zero(value, expected):
    assert to_number(value) == expected


@pytest.mark.parametrize("value,expected", [
    ("30:28", 1828), ("01:00", 60), ("1:02:03", 3723), ("00:00", 0),
    (None, None), ("", None), ("abc", None), ("12", None), ("10:99", None),
])
def test_duration(value, expected):
    assert parse_duration_seconds(value) == expected
