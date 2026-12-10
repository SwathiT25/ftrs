import os
import sys
import json
from apscheduler.schedulers.blocking import BlockingScheduler
import subprocess
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

# social_media/ holds target_store.py (PostgreSQL monitor_targets reader)
_SOCIAL_MEDIA_ROOT = str(BASE_DIR.parent)
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)
from target_store import load_target_rows

STATE_FILE = BASE_DIR / "linkedin_keyword_state.txt"

PIPELINE_FILE = BASE_DIR / "linkedin_pipeline_v5.py"

KEYWORDS_PER_RUN = 10


def load_keywords():
    """Enabled keywords from PostgreSQL public.monitor_targets (linkedin/keyword)."""
    return [r["value"] for r in load_target_rows("linkedin", "keyword")]


def get_next_batch():
    keywords = load_keywords()

    if not STATE_FILE.exists():
        STATE_FILE.write_text("0", encoding="utf-8")

    try:
        start_idx = int(
            STATE_FILE.read_text(encoding="utf-8").strip()
        )
    except Exception:
        start_idx = 0

    batch = []

    for i in range(KEYWORDS_PER_RUN):
        idx = (start_idx + i) % len(keywords)
        batch.append(keywords[idx])

    next_idx = (
        start_idx + KEYWORDS_PER_RUN
    ) % len(keywords)

    STATE_FILE.write_text(
        str(next_idx),
        encoding="utf-8"
    )

    return batch


def write_temp_keyword_file(batch):
    temp_file = BASE_DIR / "keywords_current_run.txt"

    with open(temp_file, "w", encoding="utf-8") as f:
        for kw in batch:
            f.write(kw + "\n")

    return temp_file


def run_pipeline(batch):
    temp_file = write_temp_keyword_file(batch)

    env = os.environ.copy()
    env["KEYWORDS_FILE"] = str(temp_file)

    print("\n" + "=" * 70)
    print(f"[{datetime.now()}] Running LinkedIn pipeline")
    print(f"Keywords this run: {len(batch)}")
    print("=" * 70)

    result = subprocess.run(
        [sys.executable, str(PIPELINE_FILE)],
        cwd=str(BASE_DIR),
        env=env,
        text=True,
    )

    if result.returncode == 0:
        print(f"[{datetime.now()}] Pipeline finished successfully.")
    else:
        print(
            f"[{datetime.now()}] Pipeline failed with code "
            f"{result.returncode}."
        )


# def main():
#     print("LinkedIn scheduler started.")
#     print("Runs every 15 minutes.")
#     print(f"Processes {KEYWORDS_PER_RUN} keywords per run.")

#     while True:
#         batch = get_next_batch()
#         run_pipeline(batch)

#         print(
#             f"\n[{datetime.now()}] "
#             f"Sleeping for 15 minutes...\n"
#         )

#         time.sleep(RUN_EVERY_SECONDS)

def run_linkedin_pipeline():
    batch = get_next_batch()
    run_pipeline(batch)

def main():
    
    scheduler = BlockingScheduler()

    scheduler.add_job(
        run_linkedin_pipeline,
        trigger="interval",
        minutes=15,
        id="linkedin_keyword_monitor_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )

    print("LinkedIn scheduler started.")
    print("Pipeline runs every 15 minutes.")
    print(f"Processes {KEYWORDS_PER_RUN} keywords per run.")
    print("Keep this terminal open.")

    # Run immediately once
    run_linkedin_pipeline()

    # Then APScheduler takes over
    scheduler.start()


if __name__ == "__main__":
    main()