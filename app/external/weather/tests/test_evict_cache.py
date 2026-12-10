import datetime as dt
from pathlib import Path
from crawler.run_pipeline import evict_old_cache

def test_eviction():
    print("=== TESTING EVICT_OLD_CACHE ===")
    cache_root = Path("test_out/test_cache_evict")
    profile = "india_test"
    var = "temperature_2m"

    now = dt.datetime.now(dt.timezone.utc)
    old_date = (now - dt.timedelta(days=5)).strftime("%Y-%m-%d")
    recent_date = (now - dt.timedelta(days=1)).strftime("%Y-%m-%d")
    today_date = now.strftime("%Y-%m-%d")

    old_dir = cache_root / profile / var / old_date
    recent_dir = cache_root / profile / var / recent_date
    today_dir = cache_root / profile / var / today_date

    for d in [old_dir, recent_dir, today_dir]:
        d.mkdir(parents=True, exist_ok=True)
        (d / "12.cog.tif").write_bytes(b"dummy")

    print(f"Created dirs: {old_date} (5 days old), {recent_date} (1 day old), {today_date} (today)")

    # Run eviction with keep_days=3
    evict_old_cache(cache_root, profile, keep_days=3)

    print(f"Old dir ({old_date}) exists: {old_dir.exists()}")
    print(f"Recent dir ({recent_date}) exists: {recent_dir.exists()}")
    print(f"Today dir ({today_date}) exists: {today_dir.exists()}")

    assert not old_dir.exists(), f"Old dir {old_dir} was NOT evicted!"
    assert recent_dir.exists(), f"Recent dir {recent_dir} was incorrectly evicted!"
    assert today_dir.exists(), f"Today dir {today_dir} was incorrectly evicted!"

    print("evict_old_cache PASSED: Only folders older than 3 days were removed.")

if __name__ == "__main__":
    test_eviction()
