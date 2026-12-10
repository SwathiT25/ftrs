from apscheduler.schedulers.blocking import BlockingScheduler
from datetime import datetime
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

SCRIPT_NAME = "video_enricher_v4.py"
PROJECT_ROOT = BASE_DIR.parent.parent


def run_video_metadata_enricher():
    print(
        f"\n[{datetime.now()}] Running Video Metadata Enricher..."
    )

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "YOUTUBE1.scripts.video_enricher_v4"
            ],
            cwd=str(PROJECT_ROOT),
            check=False
        )

        print(
            f"[{datetime.now()}] "
            f"Video Metadata Enricher finished "
            f"(exit_code={result.returncode})"
        )

    except Exception as e:
        print(
            f"Scheduler error: {e}"
        )


scheduler = BlockingScheduler()

scheduler.add_job(
    run_video_metadata_enricher,
    "interval",
    minutes=15,
    id="youtube_video_metadata_enricher_job",
    replace_existing=True,
    max_instances=1,
    coalesce=True,
    misfire_grace_time=300
)

print("Video Metadata Enricher cron started.")
print("Pipeline will run immediately once.")
print("Then every 15 minutes.")
print("Keep this terminal open.")

# Run immediately on startup
run_video_metadata_enricher()

# Continue every 15 minutes
try:
    scheduler.start()
except (KeyboardInterrupt, SystemExit):
    print("\nVideo Metadata Enricher scheduler stopped.")