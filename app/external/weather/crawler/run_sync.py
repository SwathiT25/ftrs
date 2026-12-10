import os
import sys
from pathlib import Path

# Ensure root dir and PROJ_LIB are configured
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
proj_path = Path(r"C:\Users\LENOVO\AppData\Local\Programs\Python\Python314\Lib\site-packages\rasterio\proj_data")
if proj_path.exists():
    os.environ["PROJ_LIB"] = str(proj_path)

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

import datetime as dt
import json
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import psycopg2

from crawler.gfs_crawler import GFSIngestor
from server.grib_processor import GRIBProcessor
from server.cog_writer import write_cog
from server.db_manager import DatabaseManager
from crawler.run_pipeline import EXPORT_VARIABLES

def purge_old_data(cache_root: Path, today_str: str, retention_days: int = 90):
    """Purges data older than retention_days (retaining 90 days of past history) from cache and ShaktiDB."""
    cutoff_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=retention_days)
    cutoff_str = cutoff_dt.strftime("%Y-%m-%d")
    print(f"\n--- ROLLING {retention_days}-DAY RETENTION PURGE (Preserving history since {cutoff_str}) ---")
    
    # 1. Purge disk cache
    for prof in ["india_test", "global", "india"]:
        for var in EXPORT_VARIABLES:
            var_dir = cache_root / prof / var
            if not var_dir.exists():
                continue
            for d in var_dir.iterdir():
                if d.is_dir() and d.name < cutoff_str:
                    print(f"  [Cache Purge] Removing {d}")
                    shutil.rmtree(d, ignore_errors=True)

    # 2. Purge PostgreSQL / ShaktiDB records
    try:
        from server.db_manager import DatabaseManager
        cfg_p = Path(__file__).resolve().parent.parent / "config" / "weather_config.json"
        db_mgr = DatabaseManager(str(cfg_p))
        conn = db_mgr.get_connection()
        conn.autocommit = True
        cur = conn.cursor()
        
        cur.execute("DELETE FROM weather_rasters WHERE valid_time < %s::timestamptz;", (cutoff_str,))
        r_del = cur.rowcount
        cur.execute("DELETE FROM weather_isobars WHERE valid_time < %s::timestamptz;", (cutoff_str,))
        i_del = cur.rowcount
        cur.execute("DELETE FROM weather_forecasts WHERE valid_time < %s::timestamptz;", (cutoff_str,))
        f_del = cur.rowcount
        
        print(f"  [DB Purge] Deleted {r_del} rasters, {i_del} isobars, {f_del} forecast rows older than {cutoff_str}.")
        cur.close()
        conn.close()
    except Exception as e:
        print(f"  [DB Purge] Notice: {e}")

def main():
    cfg = json.loads(Path("config/weather_config.json").read_text())
    raw_dir = Path("data/raw_grib")
    cache_root = Path("data/cache")
    ingestor = GFSIngestor(raw_dir=raw_dir, max_workers=10)
    processor = GRIBProcessor()

    # Determine latest cycle
    try:
        date_str, cycle = ingestor.find_latest_cycle()
    except Exception:
        # Check local folders
        local_runs = sorted(
            [d.name for d in raw_dir.iterdir() if d.is_dir() and "_" in d.name],
            reverse=True,
        )
        if local_runs:
            date_str, cycle = local_runs[0].split("_")
        else:
            raise

    print(f"Active NOAA GFS cycle: {date_str} {cycle}Z")
    run_dt = dt.datetime.strptime(f"{date_str}{cycle}", "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
    today_str = run_dt.strftime("%Y-%m-%d")

    # Purge yesterday's / old data
    purge_old_data(cache_root, today_str)

    # 1-hour increments up to 120 hours (5 full days from current cycle)
    forecast_hours = list(range(0, 121, 1))
    print(f"\n=== PROCESSING 5-DAY NOAA GFS FORECAST ({len(forecast_hours)} HOURLY steps, f000 to f120) ===")

    # 1. Download or verify missing slices in parallel via HTTP byte ranges
    print("Checking / Downloading GRIB2 byte ranges from NOAA AWS S3...")
    grib_files = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {
            pool.submit(ingestor._download_hour, date_str, cycle, h): h
            for h in forecast_hours
        }
        for fut in as_completed(futures):
            fhour, path = fut.result()
            grib_files[fhour] = path

    grib_files = dict(sorted(grib_files.items()))
    print(f"Verified all {len(grib_files)} raw GRIB2 forecast slices.")

    # 2. Decode & write COGs for each forecast slice
    profiles = ["india_test", "global"]
    prev_apcp = None

    print("\nDecoding GRIB2 variables and generating Cloud-Optimized GeoTIFFs (COGs)...")
    for fhour, grib_path in grib_files.items():
        valid_dt = run_dt + dt.timedelta(hours=fhour)
        date_key = valid_dt.strftime("%Y-%m-%d")
        hour_key = valid_dt.strftime("%H")

        global_fields = processor.decode_global_hour(grib_path, fhour)

        # De-accumulate GFS 6-hour precipitation buckets
        curr_apcp = global_fields["_raw_apcp"]
        if fhour == 0:
            hourly_precip = np.zeros_like(curr_apcp)
        elif (fhour - 1) % 6 == 0:
            hourly_precip = curr_apcp
        else:
            hourly_precip = np.clip(curr_apcp - (prev_apcp if prev_apcp is not None else 0), 0.0, None)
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
                if cog_path.exists() and cog_path.stat().st_size > 5000:
                    continue
                write_cog(profile_fields[var], lats, lons, cog_path)

        if fhour % 12 == 0 or fhour == 120:
            print(f"  [COG] Processed f{fhour:03d} -> Valid {date_key}T{hour_key}:00Z")

    # 3. Ingest into PostgreSQL & PostGIS (Rasters, Isobars, Stations)
    print("\nStarting PostGIS database ingestion for all 5-day horizon rasters and vectors...")
    from server.ingest_local_to_db import run_postgis_ingestion
    run_postgis_ingestion()

    print("\n=======================================================")
    print("5-DAY NOAA GFS PIPELINE & POSTGIS INGESTION COMPLETE!")
    print(f"Forecast Horizon: {today_str} to {(run_dt + dt.timedelta(days=5)).strftime('%Y-%m-%d')}")
    print("=======================================================\n")

if __name__ == "__main__":
    main()
