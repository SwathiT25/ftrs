import asyncio
import datetime as dt
import logging
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from crawler.gfs_crawler import GFSIngestor
from crawler.download_manager import download_manager
from server.grib_processor import GRIBProcessor
from server.cog_writer import write_cog
from server.db_manager import DatabaseManager
from crawler.run_pipeline import EXPORT_VARIABLES, evict_old_cache
from server.ingest_local_to_db import run_postgis_ingestion
from crawler.run_sync import purge_old_data

logger = logging.getLogger("weather_scheduler")
logger.setLevel(logging.INFO)

class AutomatedWeatherScheduler:
    def __init__(self, check_interval_seconds: int = 3600):
        self.check_interval_seconds = check_interval_seconds
        self.is_running = False
        self.last_sync_cycle: str = ""
        self.last_sync_time: str = ""
        self.sync_in_progress = False

    def sync_latest_forecast(self, force: bool = False) -> dict:
        """Executes a full check and sync of the latest NOAA GFS cycle to COGs and PostGIS."""
        if self.sync_in_progress:
            return {"status": "busy", "message": "A forecast ingestion is already in progress."}

        self.sync_in_progress = True
        try:
            raw_dir = Path("data/raw_grib")
            cache_root = Path("data/cache")
            ingestor = GFSIngestor(raw_dir=raw_dir, max_workers=8)

            date_str, cycle = ingestor.find_latest_cycle()
            cycle_key = f"{date_str}_{cycle}"

            if not force and cycle_key == self.last_sync_cycle:
                return {
                    "status": "up_to_date",
                    "cycle": cycle_key,
                    "message": f"Cycle {cycle_key} is already the latest ingested cycle.",
                }

            print(f"[Scheduler] New cycle detected: {date_str} {cycle}Z. Starting 5-day ingestion...")
            run_dt = dt.datetime.strptime(f"{date_str}{cycle}", "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
            forecast_hours = list(range(0, 121, 1))

            # 1. Download
            download_manager.start_cycle(cycle_key, forecast_hours)
            grib_files = {}
            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = {pool.submit(ingestor._download_hour, date_str, cycle, h): h for h in forecast_hours}
                for fut in futures:
                    fhour, path = fut.result()
                    grib_files[fhour] = path
            download_manager.finish_cycle("completed")

            # 2. Decode into COGs
            processor = GRIBProcessor()
            profiles = ["india_test", "global"]
            prev_apcp = None

            for fhour in sorted(grib_files.keys()):
                valid_dt = run_dt + dt.timedelta(hours=fhour)
                date_key = valid_dt.strftime("%Y-%m-%d")
                hour_key = valid_dt.strftime("%H")

                fields = processor.decode_global_hour(grib_files[fhour], fhour)
                curr_apcp = fields["_raw_apcp"]
                if fhour == 0:
                    fields["precipitation"] = 0.0 * curr_apcp
                elif (fhour - 1) % 6 == 0:
                    fields["precipitation"] = curr_apcp
                else:
                    fields["precipitation"] = (curr_apcp - (prev_apcp if prev_apcp is not None else 0)).clip(min=0.0)
                prev_apcp = curr_apcp

                for prof in profiles:
                    pfields = fields if prof == "global" else processor.crop_to_bbox(fields, {"west": 60.0, "south": 0.0, "east": 102.0, "north": 40.0})
                    lats, lons = pfields["_lats"], pfields["_lons"]
                    for var in EXPORT_VARIABLES:
                        cog_p = cache_root / prof / var / date_key / f"{hour_key}.cog.tif"
                        if cog_p.exists() and cog_p.stat().st_size > 5000:
                            continue
                        write_cog(pfields[var], lats, lons, cog_p)

            # 3. Purge cache and database records older than current forecast start date
            purge_old_data(cache_root, run_dt.strftime("%Y-%m-%d"))

            # 4. Ingest into ShaktiDB (weather_rasters, weather_isobars, weather_forecasts)
            run_postgis_ingestion()

            self.last_sync_cycle = cycle_key
            self.last_sync_time = dt.datetime.now(dt.timezone.utc).isoformat()
            print(f"[Scheduler] Cycle {cycle_key} successfully synced to ShaktiDB & COGs!")

            return {
                "status": "success",
                "synced_cycle": cycle_key,
                "synced_at": self.last_sync_time,
                "horizon_hours": len(forecast_hours),
            }
        except Exception as e:
            download_manager.finish_cycle("failed")
            print(f"[Scheduler ERROR] Sync failed: {e}")
            return {"status": "error", "error": str(e)}
        finally:
            self.sync_in_progress = False

    async def start_loop(self):
        """Asynchronous background worker loop running alongside FastAPI."""
        self.is_running = True
        print(f"[Scheduler] Background weather sync worker started (Interval: {self.check_interval_seconds}s).")
        # Run an initial check 10 seconds after server startup to ensure data is current
        await asyncio.sleep(10)
        while self.is_running:
            try:
                print("[Scheduler] Performing automated forecast cycle check...")
                await asyncio.to_thread(self.sync_latest_forecast)
                print(f"[Scheduler] Next cycle check in {self.check_interval_seconds} seconds.")
                await asyncio.sleep(self.check_interval_seconds)
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[Scheduler] Worker error: {e}")
                await asyncio.sleep(60)

scheduler = AutomatedWeatherScheduler(check_interval_seconds=3600)

if __name__ == "__main__":
    asyncio.run(scheduler.start_loop())
