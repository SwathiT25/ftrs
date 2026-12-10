# import os
# import sys
# import time
# import subprocess
# from datetime import datetime
# from pathlib import Path
# from dotenv import load_dotenv, set_key


# load_dotenv()

# BASE_DIR = Path(__file__).resolve().parent
# ENV_FILE = BASE_DIR / ".env"

# BATCH_FILES = [
#     "keywords_batch_1.txt",
#     "keywords_batch_2.txt",
#     "keywords_batch_3.txt",
# ]

# STATE_FILE = BASE_DIR / "linkedin_batch_state.txt"

# PIPELINE_FILE = BASE_DIR / "linkedin_pipeline.py"

# RUN_EVERY_SECONDS = 15 * 60


# def get_next_batch():
#     if not STATE_FILE.exists():
#         STATE_FILE.write_text("0", encoding="utf-8")

#     try:
#         current_index = int(STATE_FILE.read_text(encoding="utf-8").strip())
#     except Exception:
#         current_index = 0

#     batch_file = BATCH_FILES[current_index % len(BATCH_FILES)]

#     next_index = (current_index + 1) % len(BATCH_FILES)
#     STATE_FILE.write_text(str(next_index), encoding="utf-8")

#     return batch_file


# def run_pipeline(batch_file):
#     print("\n" + "=" * 70)
#     print(f"[{datetime.now()}] Running LinkedIn pipeline")
#     print(f"Keyword batch: {batch_file}")
#     print("=" * 70)

#     set_key(str(ENV_FILE), "KEYWORDS_FILE", batch_file)

#     env = os.environ.copy()
#     env["KEYWORDS_FILE"] = batch_file

#     result = subprocess.run(
#         [sys.executable, str(PIPELINE_FILE)],
#         cwd=str(BASE_DIR),
#         env=env,
#         text=True,
#     )

#     if result.returncode == 0:
#         print(f"[{datetime.now()}] Pipeline finished successfully.")
#     else:
#         print(f"[{datetime.now()}] Pipeline failed with code {result.returncode}.")


# def main():
#     print("LinkedIn cron runner started.")
#     print("Pipeline will run every 15 minutes.")
#     print("Batches will rotate automatically.")
#     print("Keep this terminal open.")

#     while True:
#         batch_file = get_next_batch()
#         run_pipeline(batch_file)

#         print(f"\n[{datetime.now()}] Sleeping for 15 minutes...\n")
#         time.sleep(RUN_EVERY_SECONDS)


# if __name__ == "__main__":
#     main()



import os
import sys
import json
import time
import subprocess
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

KEYWORDS_FILE = BASE_DIR / "config/keywords.json"
STATE_FILE = BASE_DIR / "linkedin_keyword_state.txt"

PIPELINE_FILE = BASE_DIR / "linkedin_pipeline.py"

KEYWORDS_PER_RUN = 10
RUN_EVERY_SECONDS = 15 * 60


def load_keywords():
    with open(KEYWORDS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    return data["keywords"]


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


def main():
    print("LinkedIn scheduler started.")
    print("Runs every 15 minutes.")
    print(f"Processes {KEYWORDS_PER_RUN} keywords per run.")

    while True:
        batch = get_next_batch()
        run_pipeline(batch)

        print(
            f"\n[{datetime.now()}] "
            f"Sleeping for 15 minutes...\n"
        )

        time.sleep(RUN_EVERY_SECONDS)


if __name__ == "__main__":
    main()