"""
config.py
---------
Centralized configuration for the Twitter (X) data collection tool.

All EnsembleData endpoint definitions live here so that new endpoints
(User Info, Post Info, Followers, etc.) can be bolted on later without
touching any of the request/parsing logic in collector.py.

Nothing in this file should hardcode secrets — the API token is loaded
from the .env file via python-dotenv.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# --------------------------------------------------------------------------
# Load environment variables from .env (project root, one level up from src/)
# --------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ENSEMBLEDATA_TOKEN = os.getenv("ENSEMBLEDATA_TOKEN", "")

if not ENSEMBLEDATA_TOKEN:
    # We don't raise here so that unit-testing / linting doesn't blow up.
    # main.py performs the real "did you forget your token" check at runtime.
    pass

# --------------------------------------------------------------------------
# Postgres / Supabase sync (optional)
# --------------------------------------------------------------------------
# Full connection string, e.g. postgresql://user:password@host:5432/dbname
# (Supabase: Project Settings -> Database -> Connection string -> URI).
# Leave blank in .env to skip Postgres entirely and only use local SQLite +
# JSON/Excel output.
DATABASE_URL = os.getenv("DATABASE_URL", "")

# --------------------------------------------------------------------------
# API root + reusable endpoint registry
# --------------------------------------------------------------------------
API_ROOT = "https://ensembledata.com/apis"

# Every endpoint is described declaratively: its path, its HTTP method,
# which param the "target" (username / user id / tweet id) maps to, and
# the name of the cursor/pagination param it accepts (None if it doesn't
# paginate). collector.py's generic `call_endpoint()` reads this dict, so
# adding a new EnsembleData Twitter endpoint later is just adding a new
# entry here — no new functions required.
ENDPOINTS = {
    "user_info": {
        "path": "/twitter/user/info",
        "method": "GET",
        "target_param": "name",       # expects a username, e.g. "elonmusk"
        "cursor_param": None,          # no pagination
    },
    "user_tweets": {
        "path": "/twitter/user/tweets",
        "method": "GET",
        "target_param": "id",          # expects the numeric user id
        "cursor_param": "cursor",      # pagination cursor returned by API
    },
    # Placeholder for future endpoints — just add them here:
    # "post_info": {
    #     "path": "/twitter/post/info",
    #     "method": "GET",
    #     "target_param": "id",
    #     "cursor_param": None,
    # },
}

# --------------------------------------------------------------------------
# Collection behavior
# --------------------------------------------------------------------------
# Maximum number of pages to fetch per user (safety cap so a runaway
# cursor loop can't hammer the API indefinitely).
MAX_PAGES_PER_USER = 20

# Round-robin batching: how many enabled usernames to process per run,
# instead of the full list every time. Each run resumes right after
# whichever username it left off on last time (see batch_state.py),
# wrapping back to the start once it reaches the end of the enabled list.
# Configurable via .env without touching code, same pattern as
# RUN_INTERVAL_HOURS below.
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "10"))

# Retry / backoff settings
MAX_RETRIES = 5
BACKOFF_BASE_SECONDS = 2       # 2, 4, 8, 16, 32 ...
BACKOFF_MAX_SECONDS = 60

# Simple fixed delay (seconds) inserted between successive API calls to
# stay comfortably under EnsembleData's rate limits. Tune as needed.
REQUEST_DELAY_SECONDS = 1.5

# Network timeout (seconds) for every request
REQUEST_TIMEOUT_SECONDS = 30

# --------------------------------------------------------------------------
# Scheduler settings (used by scheduler.py, the always-on background runner)
# --------------------------------------------------------------------------
# How often the whole pipeline (all usernames) re-runs, in hours. This is
# the ONE number you'll want to change ("every 3 hours" is just the
# starting example). Change it either here, or without touching code by
# setting RUN_INTERVAL_HOURS=6 (etc.) in your .env file.
RUN_INTERVAL_HOURS = float(os.getenv("RUN_INTERVAL_HOURS", "3"))

# If True, the scheduler runs one collection cycle immediately on startup,
# then waits RUN_INTERVAL_HOURS before the next one. If False, it waits a
# full interval before the very first run.
RUN_IMMEDIATELY_ON_START = os.getenv("RUN_IMMEDIATELY_ON_START", "true").lower() in (
    "1", "true", "yes",
)

# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
DATA_DIR = BASE_DIR / "data"
RAW_JSON_DIR = DATA_DIR / "raw_json"
LOGS_DIR = BASE_DIR / "logs"

USERNAMES_FILE = BASE_DIR / "usernames.json"
BATCH_STATE_FILE = DATA_DIR / "batch_state.json"
TWEETS_EXCEL_FILE = DATA_DIR / "tweets.xlsx"
PROFILES_EXCEL_FILE = DATA_DIR / "profiles.xlsx"
TWEETS_JSON_FILE = DATA_DIR / "tweets.json"
PROFILES_JSON_FILE = DATA_DIR / "profiles.json"
SQLITE_DB_FILE = DATA_DIR / "tweets.db"

# Make sure the data/log folders exist as soon as config is imported.
for _dir in (DATA_DIR, RAW_JSON_DIR, LOGS_DIR):
    _dir.mkdir(parents=True, exist_ok=True)
