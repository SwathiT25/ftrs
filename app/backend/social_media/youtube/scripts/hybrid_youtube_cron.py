from apscheduler.schedulers.blocking import BlockingScheduler
from datetime import datetime
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


SCRIPT_NAME = "hybrid_youtube_scraper_v2.py"


def run_hybrid_youtube_pipeline():
    print(f"\n[{datetime.now()}] Running hybrid YouTube pipeline...")

    try:
        result = subprocess.run(
            [sys.executable, SCRIPT_NAME],
            cwd=str(BASE_DIR),
            check=False
        )

        print(
            f"[{datetime.now()}] "
            f"YouTube pipeline finished "
            f"(exit_code={result.returncode})"
        )
    except Exception as e:
        print(f"Scheduler error: {e}")


scheduler = BlockingScheduler()

scheduler.add_job(
    run_hybrid_youtube_pipeline,
    "interval",
    minutes=15,
    id="hybrid_youtube_monitoring_v2_job",
    replace_existing=True,
    max_instances=1
)

print("Hybrid YouTube cron runner started.")
print("Pipeline will run every 15 minutes.")
print("8 keywords per run.Full coverage in about every 5 hours.")
print("Keep this terminal open.")

run_hybrid_youtube_pipeline()

scheduler.start()