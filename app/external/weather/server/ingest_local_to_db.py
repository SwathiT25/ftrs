import sys
import os

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass

import datetime as dt
from pathlib import Path
import psycopg2
import rasterio
import numpy as np
import contourpy
from concurrent.futures import ThreadPoolExecutor, as_completed

from server.db_manager import DatabaseManager

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "weather_config.json"
db_mgr = DatabaseManager(str(CONFIG_PATH))

CACHE_ROOT = Path("data/cache")
PROFILES = ["india_test", "global"]
VARIABLES = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "wind_u_10m",
    "wind_v_10m",
    "pressure_msl",
    "cloud_cover",
    "precipitation",
    "snow_depth",
]

def ingest_raster_worker(profile: str, var: str, date_str: str, hour_str: str, cog_path: Path):
    try:
        valid_time = dt.datetime.strptime(f"{date_str} {hour_str}:00:00+0000", "%Y-%m-%d %H:%M:%S%z")
        fhour = int(hour_str)
        cog_bytes = cog_path.read_bytes()
        
        conn = db_mgr.get_connection()
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO weather_rasters (model, profile, variable, valid_time, forecast_hour, rast)
            VALUES ('gfs', %s, %s, %s, %s, ST_FromGDALRaster(%s))
            ON CONFLICT (model, profile, variable, valid_time) DO UPDATE
            SET rast = EXCLUDED.rast, forecast_hour = EXCLUDED.forecast_hour, created_at = NOW();
            """,
            (profile, var, valid_time, fhour, psycopg2.Binary(cog_bytes)),
        )
        cur.close()
        conn.close()
        return True
    except Exception as e:
        print(f"Error ingesting {profile}/{var}/{date_str}/{hour_str}: {e}")
        return False

def ingest_isobar_worker(profile: str, date_str: str, hour_str: str, msl_path: Path):
    try:
        valid_time = dt.datetime.strptime(f"{date_str} {hour_str}:00:00+0000", "%Y-%m-%d %H:%M:%S%z")
        with rasterio.open(msl_path) as src:
            msl = src.read(1)
            bounds = src.bounds
            h, w = msl.shape

        if profile == "global" or w > 500:
            msl = msl[::2, ::2]
            lons = np.linspace(bounds.left, bounds.right, msl.shape[1])
            lats = np.linspace(bounds.top, bounds.bottom, msl.shape[0])
        else:
            lons = np.linspace(bounds.left, bounds.right, w)
            lats = np.linspace(bounds.top, bounds.bottom, h)

        levels = np.arange(960, 1048, 4)
        cg = contourpy.contour_generator(x=lons, y=lats, z=msl)

        conn = db_mgr.get_connection()
        conn.autocommit = True
        cur = conn.cursor()

        count = 0
        for level in levels:
            lines = cg.lines(float(level))
            if not lines:
                continue
            line_parts = []
            for line in lines:
                if len(line) < 2:
                    continue
                coords_str = ", ".join(f"{pt[0]:.4f} {pt[1]:.4f}" for pt in line)
                line_parts.append(f"({coords_str})")
            if not line_parts:
                continue
            mls_wkt = f"MULTILINESTRING({', '.join(line_parts)})"
            cur.execute(
                """
                INSERT INTO weather_isobars (model, profile, valid_time, pressure_hpa, geom)
                VALUES ('gfs', %s, %s, %s, ST_GeomFromText(%s, 4326))
                ON CONFLICT (model, profile, valid_time, pressure_hpa) DO UPDATE
                SET geom = EXCLUDED.geom;
                """,
                (profile, valid_time, int(level), mls_wkt),
            )
            count += 1

        cur.close()
        conn.close()
        return count
    except Exception as e:
        print(f"Error ingesting isobars for {profile}/{date_str}/{hour_str}: {e}")
        return 0

def run_postgis_ingestion():
    db = db_mgr
    cutoff_dt = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=db.retention_days)
    cutoff_str = cutoff_dt.strftime("%Y-%m-%d")
    today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    print(f"\n==================================================================")
    print(f"  POSTGIS ENTERPRISE RASTER & VECTOR INGESTION (Preserving since {cutoff_str})")
    print(f"==================================================================")

    # 1. Gather all COGs for dates >= cutoff_str (past 5 days + future forecast)
    tasks = []
    isobar_tasks = []
    for profile in PROFILES:
        for var in VARIABLES:
            var_dir = CACHE_ROOT / profile / var
            if not var_dir.exists():
                continue
            for date_dir in sorted(var_dir.iterdir()):
                if not date_dir.is_dir() or date_dir.name < cutoff_str:
                    continue
                for cog_file in sorted(date_dir.glob("*.cog.tif")):
                    hour_str = cog_file.stem.replace(".cog", "")
                    tasks.append((profile, var, date_dir.name, hour_str, cog_file))
                    if var == "pressure_msl":
                        isobar_tasks.append((profile, date_dir.name, hour_str, cog_file))

    print(f"Found {len(tasks)} rasters and {len(isobar_tasks)} isobar slices to ingest into PostGIS.")

    # 2. Ingest rasters in parallel
    print("\nIngesting rasters into weather_rasters table...")
    success_rasters = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(ingest_raster_worker, *t): t for t in tasks}
        for fut in as_completed(futures):
            if fut.result():
                success_rasters += 1
                if success_rasters % 50 == 0 or success_rasters == len(tasks):
                    print(f"  [PostGIS Raster] Ingested {success_rasters}/{len(tasks)} rasters...")

    # 3. Ingest isobars in parallel
    print("\nGenerating & ingesting isobar vector contours into weather_isobars table...")
    total_isobars = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(ingest_isobar_worker, *t): t for t in isobar_tasks}
        for fut in as_completed(futures):
            total_isobars += fut.result()

    # 4. Ingest station forecasts
    print("\nUpdating weather_forecasts point station table...")
    st_count = db.ingest_from_cogs(CACHE_ROOT, PROFILES)
    print(f"  [PostGIS Stations] Ingested {st_count} station forecast rows.")

    # 5. Report status
    status = db.get_status()
    print("\n==================================================================")
    print(f"  POSTGIS INGESTION COMPLETED SUCCESSFULLY!")
    print(f"  Total Weather Rasters:    {status.get('total_rasters')}")
    print(f"  Total Isobar Contours:    {status.get('total_isobars')}")
    print(f"  Total Forecast Records:   {status.get('total_forecast_records')}")
    print(f"  Total Weather Stations:   {status.get('total_stations')}")
    print(f"  PostGIS Version:          {status.get('postgis_version')}")
    print(f"==================================================================\n")

if __name__ == "__main__":
    run_postgis_ingestion()
