import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("run_cycle", Path(__file__).resolve().parent.parent / "scripts" / "run_cycle.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


def test_new_docs_query_uses_ingest_window_and_ignores_reindexed_old_docs():
    q = rc.new_docs_query("2026-10-09T13:00:00+00:00", "2026-10-10T09:00:00+00:00", "2026-10-07T09:00:00+00:00")["bool"]
    assert q["filter"] == [{"range": {"ingested_at": {"gt": "2026-10-09T13:00:00+00:00", "lte": "2026-10-10T09:00:00+00:00"}}}]
    assert {"range": {"published_at": {"gte": "2026-10-07T09:00:00+00:00"}}} in q["should"]            # recently published, or ...
    assert {"bool": {"must_not": [{"exists": {"field": "published_at"}}]}} in q["should"]              # ... undated
    assert q["minimum_should_match"] == 1


def test_iso_is_utc_with_offset():
    from datetime import datetime, timezone, timedelta
    assert rc.iso(datetime(2026, 10, 10, 14, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))) == "2026-10-10T09:00:00.000000+00:00"
