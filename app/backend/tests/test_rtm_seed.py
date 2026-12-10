"""RTM seed and completion-day checks. No database."""

import json
from datetime import date
from pathlib import Path

from feedback_backend.rtm_store import _test_cases, completion_days

_SEED = Path(__file__).resolve().parents[1] / "feedback_backend" / "data" / "rtm_seed.json"
_MIGRATION = Path(__file__).resolve().parents[1] / "feedback_backend" / "migrations" / "011_rtm.sql"


def test_seed_matches_the_compliance_matrix():
    data = json.loads(_SEED.read_text(encoding="utf-8"))
    items = data["items"]
    assert len(items) == 111
    assert [item["rtm_no"] for item in items] == list(range(1, 112))
    m1 = {item["rtm_no"] for item in items if item["phase"] == "M1"}
    assert m1 == set(data["m1_numbers"])
    assert len(m1) == 34
    assert 1 not in m1
    assert {9, 10, 65, 97} <= m1
    chatbot = next(item for item in items if item["rtm_no"] == 9)
    assert "chatbot" in chatbot["feature"].lower()
    assert chatbot["developer_remarks"]
    assert chatbot["general_remarks"]
    plain = next(item for item in items if item["rtm_no"] == 1)
    assert plain["phase"] is None
    assert plain["developer_remarks"] == ""


def test_completion_days_is_the_span_from_open_to_close():
    assert completion_days(date(2026, 1, 1), date(2026, 1, 15)) == 14
    assert completion_days(date(2026, 1, 15), date(2026, 1, 1)) == 0
    assert completion_days(None, date(2026, 1, 1)) is None
    assert completion_days(date(2026, 1, 1), None) is None


def test_migration_seeds_phases_and_status_flags_once():
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "applies_to_feedback" in sql
    assert "applies_to_rtm" in sql
    assert "NOT EXISTS (SELECT 1 FROM feedback_statuses WHERE applies_to_rtm)" in sql
    for code in ("M1", "M2", "M3", "M4", "M5"):
        assert f"'{code}'" in sql
    assert "in progress" in sql.lower()
    assert "ADD COLUMN IF NOT EXISTS test_cases" in sql


def test_rtm_workbook_matches_the_grid():
    from io import BytesIO

    from openpyxl import load_workbook

    from feedback_backend.rtm_store import build_workbook

    content, name = build_workbook([{
        "rtm_no": 9,
        "rsqr_ref": "R1",
        "feature": "Chatbot",
        "category": "C1",
        "requirement_text": "Answer with sources",
        "delivery_notes": "",
        "phase_code": "M1",
        "development_status": "Open",
        "status_started_on": "2026-11-18",
        "deadline_date": "2026-12-01",
        "developer_remarks": "=cmd",
        "general_remarks": "",
        "test_cases": "59, 60, 61",
    }])
    assert name.startswith("rtm_") and name.endswith(".xlsx")
    sheet = load_workbook(BytesIO(content)).active
    headers = [cell.value for cell in sheet[1]]
    assert headers[0] == "RTM #"
    assert "Test cases" in headers
    assert "Days to complete" not in headers
    assert sheet.cell(2, 1).value == 9
    assert sheet.cell(2, headers.index("Status start") + 1).value == "18/11/2026"
    assert sheet.cell(2, headers.index("Test cases") + 1).value == "59, 60, 61"
    assert str(sheet.cell(2, headers.index("Developer remarks") + 1).value).startswith("'")


def test_test_cases_keep_a_comma_separated_list():
    assert _test_cases(" 59,  60,61 , ") == "59, 60, 61"
    assert _test_cases("") == ""
    assert _test_cases(None) == ""
