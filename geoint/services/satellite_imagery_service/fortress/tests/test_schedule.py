"""Daily, weekly and monthly scans: the rule, persisted settings and scheduler."""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from geoint import sdk
from fortress.modules.medium_resolution.daily_scan.application import pipeline
from fortress.modules.medium_resolution.daily_scan.domain import schedule
from geoint.modules.medium_resolution.store import schema
from fortress.api.routes import router
from geoint.sdk import ModuleManifest


# ------------------------------------------------------------------------------------------------ the rule
def test_daily_is_due_every_day():
    assert all(schedule.due_on("daily", [], date(2026, 10, 12) + (date(2026, 10, 13) - date(2026, 10, 12)) * i) for i in range(10))


def test_weekly_is_due_only_on_the_chosen_days():
    monday, tuesday = date(2026, 10, 19), date(2026, 10, 20)           # 19 Oct 2026 is a Monday
    assert schedule.due_on("weekly", [0], monday) and not schedule.due_on("weekly", [0], tuesday)
    assert schedule.due_on("weekly", "0,2,4", date(2026, 10, 21)) and not schedule.due_on("weekly", "0,2,4", date(2026, 10, 22))


def test_an_empty_or_unknown_setting_never_switches_the_scan_off():
    assert schedule.due_on("weekly", [], date(2026, 10, 20)) and schedule.due_on(None, None, date(2026, 10, 20))


def test_validate_and_describe():
    assert schedule.validate("daily", [3]) == ("daily", [0, 1, 2, 3, 4, 5, 6])
    assert schedule.validate("weekly", ["4", 1, 1, 9, "x"]) == ("weekly", [1, 4])
    for bad in (("weekly", []), ("yearly", [1])):
        with pytest.raises(ValueError):
            schedule.validate(*bad)
    assert schedule.describe("weekly", [0, 3]) == "every week, on Monday, Thursday" and schedule.describe("daily", []) == "every day"


def test_monthly_is_due_on_one_day_of_the_month_and_the_last_day_works_in_every_month():
    assert schedule.due_on("monthly", [], date(2026, 11, 5), 5) and not schedule.due_on("monthly", [], date(2026, 11, 6), 5)
    assert schedule.due_on("monthly", [], date(2026, 2, 28), -1) and schedule.due_on("monthly", [], date(2028, 2, 29), -1)     # 2028 is a leap year
    assert schedule.due_on("monthly", [], date(2026, 12, 31), -1) and not schedule.due_on("monthly", [], date(2026, 12, 30), -1)
    assert schedule.due_on("monthly", [], date(2026, 3, 1), 99)                                                                 # an impossible day falls back to the 1st
    assert schedule.validate_monthday("monthly", 28) == 28 and schedule.validate_monthday("monthly", -1) == -1
    for bad in (0, 32, -2, "x"):
        with pytest.raises(ValueError):
            schedule.validate_monthday("monthly", bad)
    assert schedule.describe("monthly", [], 5) == "every month, on day 5" and schedule.describe("monthly", [], -1) == "every month, on the last day"
    assert schedule.next_due("monthly", [], date(2026, 10, 21), monthday=5) == date(2026, 11, 5)


@pytest.mark.parametrize("monthday", [29, 30, 31])
@pytest.mark.parametrize("year,month,last", [(2026, 2, 28), (2028, 2, 29), (2026, 4, 30), (2026, 12, 31)])
def test_late_month_dates_run_once_even_in_shorter_months(monthday, year, month, last):
    expected = date(year, month, min(monthday, last))
    assert schedule.validate_monthday("monthly", monthday) == monthday
    due = [date(year, month, day) for day in range(1, last + 1) if schedule.due_on("monthly", [], date(year, month, day), monthday)]
    assert due == [expected]
    assert schedule.next_due("monthly", [], date(year, month, 1), monthday=monthday) == expected


def test_late_month_next_due_crosses_short_months_and_the_year_end():
    assert schedule.next_due("monthly", [], date(2026, 1, 31), include_today=False, monthday=31) == date(2026, 2, 28)
    assert schedule.next_due("monthly", [], date(2028, 2, 29), include_today=False, monthday=30) == date(2028, 3, 30)
    assert schedule.next_due("monthly", [], date(2026, 12, 31), include_today=False, monthday=31) == date(2027, 1, 31)
    assert schedule.describe("monthly", [], 31) == "every month, on day 31 (or the last day in shorter months)"


def test_next_due_looks_ahead():
    assert schedule.next_due("weekly", [0], date(2026, 10, 20)) == date(2026, 10, 26)
    assert schedule.next_due("weekly", [1], date(2026, 10, 20)) == date(2026, 10, 20)
    assert schedule.next_due("weekly", [1], date(2026, 10, 20), include_today=False) == date(2026, 10, 27)


# ------------------------------------------------------------------------------------------------ settings
@pytest.fixture()
def ops(tmp_path, monkeypatch):
    db = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(db))
    monkeypatch.setenv("GEOINT_MASTER_DB_PATH", str(tmp_path / "master.duckdb"))
    schema._SCHEMA_READY.clear()
    schema.ensure_schema(db)
    sdk.set_current(sdk.CustomerRuntime(manifest=ModuleManifest(id="t", display_name="T", version="1", requires_sdk=">=1.0,<2")))
    pipeline._auto_target_providers.clear()
    pipeline._auto_due_providers.clear()
    yield db
    pipeline._auto_target_providers.clear()
    pipeline._auto_due_providers.clear()
    sdk.reset()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_settings_store_a_weekly_schedule(ops):
    c = _client()
    r = c.put("/fortress/settings", json={"frequency": "weekly", "weekdays": [3, 0]})
    assert r.status_code == 200, r.text
    assert r.json()["frequency"] == "weekly" and r.json()["weekdays"] == [0, 3] and r.json()["schedule_text"] == "every week, on Monday, Thursday"
    again = c.get("/fortress/settings").json()
    assert again["weekdays"] == [0, 3]
    back = c.put("/fortress/settings", json={"frequency": "daily"}).json()
    assert back["frequency"] == "daily" and back["weekdays"] == [0, 1, 2, 3, 4, 5, 6] and back["schedule_text"] == "every day"


def test_settings_store_a_monthly_schedule(ops):
    c = _client()
    r = c.put("/fortress/settings", json={"frequency": "monthly", "monthday": -1}).json()
    assert r["frequency"] == "monthly" and r["monthday"] == -1 and r["schedule_text"] == "every month, on the last day"
    assert c.get("/fortress/settings").json()["monthday"] == -1
    for day in (29, 30, 31):
        saved = c.put("/fortress/settings", json={"frequency": "monthly", "monthday": day})
        assert saved.status_code == 200, saved.text
        assert saved.json()["monthday"] == day
        assert c.get("/fortress/settings").json()["monthday"] == day
    assert c.put("/fortress/settings", json={"frequency": "monthly", "monthday": 32}).status_code == 422


@pytest.mark.parametrize("body", [{"frequency": "weekly", "weekdays": []}, {"frequency": "yearly"}, {"frequency": "weekly", "weekdays": [8]}])
def test_settings_refuse_a_schedule_that_makes_no_sense(ops, body):
    assert _client().put("/fortress/settings", json=body).status_code == 422


# ------------------------------------------------------------------------------------------------ the scheduler
def _switch_on(frequency: str, weekdays: list[int]):
    schema.with_ops_write(lambda c: c.execute(
        "UPDATE monitoring_scan_config SET enabled = true, frequency = ?, weekdays = ?, local_time = '00:00', timezone = 'UTC' WHERE config_id = 'default'",
        [frequency, schedule.weekdays_text(weekdays)]))


def _today() -> int:
    return datetime.now(timezone.utc).astimezone(ZoneInfo("UTC")).date().weekday()


def _place(location_id: int):
    schema.with_ops_write(lambda c: pipeline._upsert_location_and_aoi(c, location_id, f"Place {location_id}", 30.0, 78.0, 3000.0, source="ui"))


def _items(run_id: str) -> set[int]:
    return {int(r[0]) for r in schema.with_ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_scan_items WHERE run_id = ?", [run_id]).fetchall())}


def test_a_weekly_scan_waits_for_its_day(ops):
    _place(1)
    _switch_on("weekly", [(_today() + 1) % 7])
    assert pipeline.scheduler_claim_due() is None                     # tomorrow is the scan day, today is not


def test_a_weekly_scan_runs_on_its_day(ops):
    _place(1)
    _switch_on("weekly", [_today()])
    run_id = pipeline.scheduler_claim_due()
    assert run_id and _items(run_id) == {1}


def test_a_monthly_scan_runs_only_on_its_day_of_the_month(ops):
    _place(1)
    today = datetime.now(timezone.utc).date()
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET enabled = true, frequency = 'monthly', monthday = ?, local_time = '00:00', timezone = 'UTC' WHERE config_id = 'default'", [1 if today.day != 1 else 2]))
    assert pipeline.scheduler_claim_due() is None
    schema.with_ops_write(lambda c: c.execute("UPDATE monitoring_scan_config SET monthday = ?", [today.day]))
    assert pipeline.scheduler_claim_due()


def test_a_daily_scan_still_runs_every_day(ops):
    _place(1)
    _switch_on("daily", [])
    assert pipeline.scheduler_claim_due()


def test_an_operation_due_today_runs_even_on_a_day_the_places_do_not(ops):
    _place(1)
    _place(2)
    _switch_on("weekly", [(_today() + 1) % 7])                       # the places wait until tomorrow
    pipeline.register_auto_target_provider(lambda conn, day=None: [2], lambda conn, day=None: True)
    run_id = pipeline.scheduler_claim_due()
    assert run_id and _items(run_id) == {2}                           # only the operation's target, not place 1


def test_an_operation_that_is_not_due_does_not_start_a_run(ops):
    _place(1)
    _switch_on("weekly", [(_today() + 1) % 7])
    pipeline.register_auto_target_provider(lambda conn, day=None: [1], lambda conn, day=None: False)
    assert pipeline.scheduler_claim_due() is None
