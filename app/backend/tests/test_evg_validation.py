"""Offline tests for the EVG event validation payloads (no database)."""
import pytest
from pydantic import ValidationError

from validation_backend.evg_validation import EvgMineIn, EvgValidationIn


def test_accepts_a_full_review():
    v = EvgValidationIn(event_id=" ev-1 ", relevance="relevant", location_ok=False, location_corrected={"place": "Patna"}, taxonomy_is_correct=True,
                        expected_level=4, entities_edited={"killed": 3}, notes=" ok ", snapshot={"sev_s": 41.2})
    assert v.event_id == "ev-1" and v.notes == "ok" and v.expected_level == 4


@pytest.mark.parametrize("level", [0, 6, -1])
def test_level_must_be_1_to_5(level):
    with pytest.raises(ValidationError):
        EvgValidationIn(event_id="e", relevance="relevant", expected_level=level)


def test_relevance_is_a_closed_set():
    with pytest.raises(ValidationError):
        EvgValidationIn(event_id="e", relevance="maybe")


def test_unknown_fields_are_refused():
    with pytest.raises(ValidationError):
        EvgValidationIn(event_id="e", relevance="relevant", user_id=5)   # identity comes from the token, never the body


def test_snapshot_is_size_capped():
    with pytest.raises(ValidationError):
        EvgValidationIn(event_id="e", relevance="relevant", snapshot={"x": "a" * 70_000})


def test_mine_is_capped():
    with pytest.raises(ValidationError):
        EvgMineIn(event_ids=[str(i) for i in range(501)])
