"""The keyword-tagged change store and the daily download limiter."""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from geoint.modules.medium_resolution.store import change_items, download_quota, schema


@pytest.fixture
def ops(tmp_path, monkeypatch):
    path = tmp_path / "items.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    schema._SCHEMA_READY.discard(path.resolve())
    schema.ensure_schema(path)
    return path


def test_results_and_fixes_share_one_keyword_tagged_store(ops):
    result = change_items.store_item(
        keyword="border", owner="user:alice", location_id=7, location_name="Ladakh",
        title="Border corridor", payload={"tiles": 42}, geojson={"type": "FeatureCollection", "features": []},
    )
    assert result["keyword"] == "border" and result["owner"] == "user:alice"
    fix = change_items.add_fix(result["item_id"], owner="user:alice", payload={"note": "removed a cloud"})
    assert fix["keyword"] == "fix" and fix["parent_item_id"] == result["item_id"]
    assert fix["location_id"] == 7 and fix["location_name"] == "Ladakh"
    assert json.loads(fix["payload_json"]) == {"note": "removed a cloud"}
    assert [row["item_id"] for row in change_items.list_items(owner="user:alice")["items"]] == [fix["item_id"], result["item_id"]]
    assert change_items.list_items(keyword="fix")["total"] == 1
    assert change_items.list_items(keyword="border")["total"] == 1
    assert change_items.list_items(visible=frozenset({8}))["total"] == 0
    assert change_items.list_items(visible=frozenset({7}))["total"] == 2


def test_a_limited_person_still_sees_their_own_unlocated_results(ops):
    change_items.store_item(keyword="processing", owner="user:alice", title="Unlocated result")
    change_items.store_item(keyword="scan", owner="user:alice", location_id=7, title="Placed result")
    assert change_items.list_items(owner="user:alice", visible=frozenset({7}))["total"] == 2
    assert change_items.list_items(owner="user:alice", visible=frozenset())["total"] == 1
    assert change_items.list_items(visible=frozenset({7}))["total"] == 1


def test_keywords_are_normalised(ops):
    assert change_items.normalize_keyword(" SCAN ") == "scan"
    assert change_items.normalize_keyword("") == "processing"
    item = change_items.store_item(keyword="SCN", owner="user:alice")
    assert item["keyword"] == "scn"
    assert change_items.list_items(keyword="scn")["total"] == 1


def test_an_existing_ops_db_gains_the_new_tables_without_losing_rows(ops):
    schema.with_ops_write(lambda c: c.execute(
        "INSERT INTO monitoring_locations (location_id, location_key, location_name, active, created_at, updated_at) VALUES (9, 'k9', 'Old Place', true, now(), now())"))
    conn = duckdb.connect(str(ops))
    for table in ("monitoring_change_items", "monitoring_download_quota_config", "monitoring_download_usage"):
        conn.execute(f"DROP TABLE {table}")                       # a database made by the previous build
    conn.commit()
    conn.close()
    schema._SCHEMA_READY.discard(Path(ops).resolve())
    schema.ensure_schema(ops)                                     # the deployment upgrade path
    assert schema.with_ops_read(lambda c: c.execute("SELECT location_name FROM monitoring_locations WHERE location_id = 9").fetchone()) == ("Old Place",)
    assert change_items.list_items()["total"] == 0
    assert download_quota.get_limit("global") == 100
    assert change_items.store_item(keyword="scan", owner="user:alice", location_id=9)["location_id"] == 9


def test_download_quota_defaults_to_100_per_person_and_overall(ops):
    assert download_quota.get_limit("global") == 100
    assert download_quota.get_limit("user:alice") == 100
    assert download_quota.list_limits() == [{"scope_key": "global", "daily_limit": 100}]
    for _ in range(100):
        download_quota.check_and_record("user:alice")
    assert download_quota.usage_today("user:alice") == {"date": download_quota._today().isoformat(), "user": 100, "global": 100}
    with pytest.raises(download_quota.QuotaExceeded) as raised:
        download_quota.check_and_record("user:alice")
    assert raised.value.scope_key == "user:alice"
    # another person is still under their own allowance, but the site-wide cap is used up
    with pytest.raises(download_quota.QuotaExceeded) as raised:
        download_quota.check_and_record("user:bob")
    assert raised.value.scope_key == "global"


def test_admins_can_raise_and_reset_individual_and_overall_limits(ops):
    download_quota.set_limit("user:alice", 3)
    download_quota.set_global_limit(4)
    for _ in range(3):
        download_quota.check_and_record("user:alice")
    with pytest.raises(download_quota.QuotaExceeded):
        download_quota.check_and_record("user:alice")
    download_quota.set_limit("user:alice", 5)
    download_quota.set_global_limit(10)
    used = download_quota.check_and_record("user:alice")
    assert used["user"] == 4 and used["global"] == 4
    assert download_quota.list_limits() == [
        {"scope_key": "global", "daily_limit": 10},
        {"scope_key": "user:alice", "daily_limit": 5},
    ]
