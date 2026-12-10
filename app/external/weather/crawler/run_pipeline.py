import argparse
import datetime as dt
import json
import shutil
from pathlib import Path
import numpy as np

from crawler.gfs_crawler import GFSIngestor
from server.grib_processor import GRIBProcessor
from server.cog_writer import write_cog
from server.db_manager import DatabaseManager

EXPORT_VARIABLES = (
    "temperature_2m",
    "relative_humidity_2m",
    "wind_u_10m",
    "wind_v_10m",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "pressure_msl",
    "cloud_cover",
    "precipitation",
    "snow_depth",
)


def evict_old_cache(cache_root: Path, profile: str, keep_days: int = 3):
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=keep_days)).strftime("%Y-%m-%d")
    profile_dir = cache_root / profile
    if not profile_dir.exists():
        return
    for var_dir in profile_dir.iterdir():
        if var_dir.is_dir():
            for date_dir in var_dir.iterdir():
                if date_dir.is_dir() and date_dir.name < cutoff:
                    shutil.rmtree(date_dir, ignore_errors=True)


def run_pipeline(profiles: list[str], hours: int):
    cfg = json.loads(Path("config/weather_config.json").read_text())
    ingestor = GFSIngestor(raw_dir=Path("data/raw_grib"), max_workers=cfg["gfs"]["max_workers"])
    processor = GRIBProcessor()
    cache_root = Path("data/cache")

    date_str, cycle = ingestor.find_latest_cycle()
    print(f"[INFO] Downloading NOAA GFS cycle {date_str} {cycle}Z for {hours} forecast hours...")
    run_dt = dt.datetime.strptime(f"{date_str}{cycle}", "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
    grib_files = ingestor.download_window(date_str, cycle, hours=hours)

    prev_apcp = None

    for fhour, grib_path in grib_files.items():
        valid_dt = run_dt + dt.timedelta(hours=fhour)
        date_key = valid_dt.strftime("%Y-%m-%d")
        hour_key = valid_dt.strftime("%H")

        global_fields = processor.decode_global_hour(grib_path, fhour)

        # De-accumulate GFS 6-hour precipitation buckets into hourly rainfall (mm)
        curr_apcp = global_fields["_raw_apcp"]
        if fhour == 0:
            hourly_precip = np.zeros_like(curr_apcp)
        elif (fhour - 1) % 6 == 0:
            hourly_precip = curr_apcp
        else:
            hourly_precip = np.clip(curr_apcp - prev_apcp, 0.0, None)
        prev_apcp = curr_apcp
        global_fields["precipitation"] = hourly_precip

        for profile_name in profiles:
            bbox = cfg["profiles"][profile_name]["bbox"]
            profile_fields = (
                global_fields
                if profile_name == "global"
                else processor.crop_to_bbox(global_fields, bbox)
            )
            lats, lons = profile_fields["_lats"], profile_fields["_lons"]

            for var in EXPORT_VARIABLES:
                cog_path = cache_root / profile_name / var / date_key / f"{hour_key}.cog.tif"
                write_cog(profile_fields[var], lats, lons, cog_path)

        print(f"[OK] Processed f{fhour:03d} -> {date_key}T{hour_key}:00Z")

    retention = cfg.get("database", {}).get("retention_days", 90)
    for profile_name in profiles:
        evict_old_cache(cache_root, profile_name, keep_days=retention)

    # Ingest into ShaktiDB with rolling retention
    if cfg.get("database", {}).get("enabled", True):
        try:
            db = DatabaseManager()
            db.init_database()
            ingested = db.ingest_from_cogs(cache_root, profiles)
            deleted = db.evict_old_records(days=retention)
            print(f"[DB] ShaktiDB sync: Ingested {ingested} records, purged {deleted} records older than {retention} days.")
        except Exception as e:
            print(f"[WARN] Database synchronization skipped: {e}")

    print("[DONE] Pipeline run completed successfully.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NOAA GFS 0.25° Weather Pipeline")
    parser.add_argument("--profiles", nargs="+", default=["india_test"], choices=["global", "india_test"])
    parser.add_argument("--hours", type=int, default=120, help="Forecast horizon in hours (default: 120 = 5 days)")
    args = parser.parse_args()
    run_pipeline(args.profiles, args.hours)
