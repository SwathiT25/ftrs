# Project Structure

```
twitter_collector/
├── src/
│   ├── config.py            # endpoints, paths, retry/rate-limit + scheduler settings (no secrets)
│   ├── collector.py         # generic EnsembleData HTTP client (retries, backoff, pagination)
│   ├── parser.py            # raw JSON -> flat row dicts (defensive field lookups)
│   ├── database.py          # SQLite schema + dedup-safe inserts
│   ├── username_reader.py   # reads + cleans usernames.json (enabled entries only)
│   ├── batch_state.py       # round-robin batching: next BATCH_SIZE usernames per run
│   ├── excel_writer.py      # writes data/tweets.xlsx + data/profiles.xlsx
│   ├── json_writer.py       # writes data/tweets.json + data/profiles.json
│   ├── postgres_writer.py   # optional: pushes tweets into your Postgres/Supabase twitter_posts table
│   ├── logger.py             # console + rotating file logging
│   ├── main.py                # orchestrates one full pipeline run
│   └── scheduler.py            # runs main.py forever, every RUN_INTERVAL_HOURS
│
├── usernames.json          # input list of usernames to collect (plain JSON array)
│
├── start.sh                 # launches src/scheduler.py in the background (nohup)
├── stop.sh                   # gracefully stops the background scheduler
├── install-systemd.sh         # zero-touch alternative: survives reboots too (recommended)
├── uninstall-systemd.sh        # removes the systemd service
│
├── requirements.txt
├── .env.example                 # copy to .env, add your token + run interval
├── .gitignore
├── README.md                     # full usage / setup / design documentation
├── UPDATE.md                      # chronological changelog of project changes
├── STRUCTURE.md                    # this file
│
├── data/                            # generated at runtime, not checked into git
│   ├── tweets.xlsx                    # final parsed tweet dataset (generated)
│   ├── tweets.json                     # final parsed tweet dataset as JSON (generated)
│   ├── profiles.xlsx                    # one row per username: bio, followers, etc. (generated)
│   ├── profiles.json                     # same profile data as JSON (generated)
│   ├── tweets.db                          # SQLite database, single source of truth (generated)
│   ├── batch_state.json                    # round-robin rotation cursor: {"last_processed_id": ...} (generated)
│   └── raw_json/                           # one raw JSON file per API page, per username (generated, never overwritten)
│
└── logs/                             # generated at runtime, not checked into git
    ├── collector.log                   # main structured log (rotates at 5MB, keeps 5 backups)
    └── nohup.out                        # raw stdout/stderr, only if run via start.sh
```

## Module dependency flow

```
usernames.json
      │
      ▼
batch_state.py ── reads full enabled list, picks next BATCH_SIZE by rotation cursor
      │             (id-based cursor persisted in data/batch_state.json)
      ▼
main.py ── for each username in this run's batch ──▶ collector.py (EnsembleData HTTP client)
      │                              │
      │                    user_info → user_tweets (paginated)
      │                              │
      │                              ▼
      │                    save raw JSON → data/raw_json/
      │                              │
      │                              ▼
      │                    parser.py (raw JSON → flat dict rows)
      │                              │
      │                              ▼
      │                    database.py (SQLite upsert, dedup on tweet_id)
      │                              │
      │                              ▼ (optional, if DATABASE_URL set)
      │                    postgres_writer.py → Supabase/Postgres twitter_posts
      ▼
after all usernames: re-export FULL SQLite dataset
      │
      ├─▶ excel_writer.py  → data/tweets.xlsx, data/profiles.xlsx
      └─▶ json_writer.py   → data/tweets.json, data/profiles.json
```

All modules (in `src/`) import shared settings from `config.py` (endpoints, paths, retry/rate-limit tuning, scheduler interval — loaded from `.env` via `python-dotenv`) and shared logging from `logger.py`.

`scheduler.py` wraps `main.py` in an infinite loop, re-running the full pipeline above every `RUN_INTERVAL_HOURS`, until stopped via `stop.sh` or a `SIGTERM`/`SIGINT`.

Run from the project root as `python src/main.py` (or `python src/scheduler.py`) — this keeps all sibling imports inside `src/` working, and lets `config.py` resolve `BASE_DIR` as the project root (one level up from `src/`) so `.env`, `usernames.json`, `data/`, and `logs/` are all found correctly.

## Notes

- **2026-08-10 reorg:** moved from a flat, no-package layout into `src/` (code) + `data/` (generated output, was `output/`) + `logs/` (was `output/logs/`) to mirror a consistent project-structure convention. This was a structural-only move — no pipeline/business logic changed. See `UPDATE.md` for the full list of path-dependency edits this required (`config.py`'s `BASE_DIR`, `start.sh`, `install-systemd.sh`, `.gitignore`).
- **`username_reader.py` is currently unused by the live pipeline.** When `batch_state.py` was added for round-robin batching, `main.py` was switched to call `batch_state.get_next_batch()` instead of `username_reader.read_usernames()`. Rather than modify `username_reader.py` to be batch-aware (it was explicitly left untouched per instructions at the time), `batch_state.py` reads and filters `usernames.json` independently, duplicating a small amount of the same cleaning logic. `username_reader.py` still works correctly if called directly, but nothing currently imports it.
- No `tests/` directory currently exists.
