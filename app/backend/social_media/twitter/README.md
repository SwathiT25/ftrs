# Twitter (X) Data Collector — EnsembleData API

A modular Python tool that reads a list of X/Twitter usernames from an Excel
file, pulls their latest tweets via the [EnsembleData](https://ensembledata.com/)
API, and saves the results as raw JSON, a clean Excel sheet, and a deduped
SQLite database.

## Project layout

```
twitter_collector/
├── src/
│   ├── config.py         # endpoints, paths, retry/rate-limit + scheduler settings (no secrets)
│   ├── collector.py       # generic EnsembleData HTTP client (retries, backoff, pagination)
│   ├── parser.py           # raw JSON -> flat row dicts (defensive field lookups)
│   ├── database.py         # SQLite schema + dedup-safe inserts
│   ├── username_reader.py  # reads + cleans usernames.json (enabled entries only)
│   ├── batch_state.py       # round-robin batching: picks the next BATCH_SIZE usernames per run
│   ├── excel_writer.py       # writes data/tweets.xlsx
│   ├── json_writer.py         # writes data/tweets.json (full deduped dataset)
│   ├── postgres_writer.py      # optional: pushes tweets into your Postgres/Supabase twitter_posts table
│   ├── logger.py             # console + rotating file logging
│   ├── main.py                # orchestrates one full pipeline run
│   └── scheduler.py            # runs main.py forever, every RUN_INTERVAL_HOURS
├── start.sh               # launches scheduler.py in the background (nohup)
├── stop.sh                # gracefully stops the background scheduler
├── install-systemd.sh      # zero-touch alternative: survives reboots too (recommended)
├── uninstall-systemd.sh    # removes the systemd service
├── usernames.json       # your input list (sample data included)
├── requirements.txt
├── .env.example         # copy to .env, add your token + run interval + batch size
├── data/
│   ├── tweets.xlsx       # final parsed dataset (generated)
│   ├── tweets.json        # final parsed dataset as JSON (generated)
│   ├── tweets.db          # SQLite database (generated)
│   ├── batch_state.json   # round-robin rotation cursor (generated)
│   └── raw_json/          # one JSON file per API page (generated)
└── logs/                  # rotating collector.log (generated)
```

## 1. Setup

```bash
cd twitter_collector
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Copy the env template and add your real API token:

```bash
cp .env.example .env
# then edit .env:
# ENSEMBLEDATA_TOKEN=your-real-token-here
```

Get a token from your EnsembleData dashboard (free trial available, no
credit card required at signup).

## 2. Add usernames

Edit `usernames.json` — a JSON array of objects, each with an `id`, a
`username`, and an `enabled` flag:

```json
[
  {"id": 1, "username": "elonmusk", "enabled": true},
  {"id": 2, "username": "OpenAI", "enabled": true},
  {"id": 3, "username": "nasa", "enabled": false},
  {"id": 4, "username": "BBCWorld", "enabled": true}
]
```

Entries with `"enabled": false` are skipped without being removed from the
file — handy for toggling accounts on/off (e.g. from an external dashboard
that edits this file) without losing the entry. `usernames.json` is re-read
fresh on every run, so a toggle takes effect starting the very next cycle,
no restart needed. `id` is just a stable row identifier for your own
tooling; the pipeline itself doesn't use it.

The `@` prefix is tolerated if present, and duplicates are automatically
removed.

## 3. Run

```bash
python src/main.py
```

You'll see a `tqdm` progress bar as each username is processed, plus live
log output. A full run:

1. Calls `twitter/user/info` for the username to get profile fields and
   the numeric user id (`user_tweets` needs the id, not the handle).
2. Calls `twitter/user/tweets`, following pagination via the returned
   cursor until there are no more pages or `MAX_PAGES_PER_USER` (default
   20, see `config.py`) is hit.
3. Saves every raw page as JSON under `data/raw_json/`.
4. Parses each page into flat rows and inserts them into SQLite
   (`data/tweets.db`), where `tweet_id` is the primary key — re-running
   the tool never creates duplicate rows.
5. At the end, re-exports the **entire** deduped dataset from SQLite into
   `data/tweets.xlsx`.

Re-running `main.py` later (e.g. daily) is safe and incremental: old
tweets are skipped, only new ones get added, and the Excel file always
reflects the full accumulated dataset.

## 4. Round-robin batching (large username lists)

If you have a lot of enabled usernames, each run doesn't have to process
all of them. `BATCH_SIZE` in `.env` (default `10`) controls how many
enabled usernames get processed **per run** — the next run picks up right
where the last one left off, wrapping back to the start once it reaches
the end of the enabled list. So with 500 enabled usernames and
`BATCH_SIZE=10`, it takes 50 runs to cycle through everyone once, then it
loops back to the beginning.

- If your enabled username count is `<= BATCH_SIZE`, every run just
  processes all of them — no rotation, same as before this feature existed.
- The rotation position is tracked by each username's `id` (from
  `usernames.json`), not by list position — so toggling `enabled` on/off
  from a dashboard between runs, or adding/removing usernames, doesn't
  throw the rotation off. It just picks up right after whichever `id` it
  last processed, or restarts from the top if that `id` isn't in the
  enabled list anymore.
- The cursor is stored in `data/batch_state.json` (`{"last_processed_id":
  ...}`), generated automatically — delete it if you ever want to force the
  rotation back to the very beginning.
- This only changes *which* usernames get selected for a given run — the
  actual collection logic (pagination, incremental stop-early, dedup,
  retries) works exactly the same either way, per username, regardless of
  batching.

## 5. How re-runs stay fast (incremental collection)

The collector does **not** re-download the same tweets every cycle. Per
username, it walks pages of tweets newest-first and stops the moment it
hits a page where every tweet is already in the database:

- **First time collecting a username** — the database starts empty, so it
  keeps paginating and does a full backfill (up to `MAX_PAGES_PER_USER`).
- **Every run after that** — it only fetches however many pages contain
  genuinely new tweets, then stops. If the account posted nothing new
  since the last cycle, that's a **single API call**, and it immediately
  moves on to the next username. If it posted 3 new tweets, that's usually
  just 1 page, not all 20.

This is why `collector.log` sometimes shows `(up to date, stopped early)`
next to a username — that's expected and means it's working correctly, not
an error. You can see it in the numbers too:

```
@nasa: saw 3 tweet(s) across 1 page(s), 0 new after dedup (up to date, stopped early)
@bbcworld: saw 47 tweet(s) across 3 page(s), 12 new after dedup
```

No configuration needed — this is always on. It also means your API unit
usage naturally drops a lot after the first run, since most cycles only
touch the newest handful of tweets per account instead of re-walking full
histories.

## 6. Output fields

**User profile** (`data/profiles.json` / `data/profiles.xlsx`): `username`, `display_name`, `bio`, `location`, `join_date`, `verified`, `followers_count`, `following_count`

**Tweet** (`data/tweets.json` / `data/tweets.xlsx`): `tweet_id`, `tweet_text`, `created_at`, `language`, `tweet_url`, `conversation_id`

**Engagement:** `likes_count`, `replies_count`, `retweets_count`, `quotes_count`, `views_count`

**Content:** `hashtags` (plain, e.g. `Neet`), `keyword` (same tags with `#`, e.g. `#Neet`), `mentions`, `urls`, `media_urls`, `media_type`

**Metadata:** `is_reply`, `is_retweet`, `is_quote`

> **Not available:** EnsembleData's Twitter API only exposes 3 endpoints — `User Info`, `User Tweets`, `Post Info`. There is no Followers list, Following list, or Post Comments endpoint for Twitter on this provider (unlike TikTok/Instagram/Reddit, which do have those). So this tool can't produce a followers/following list or full tweet-reply threads without adding a different data provider for just those fields.

## 7. Postgres / Supabase sync

If `DATABASE_URL` is set in `.env`, every collected tweet is **also** pushed
into an existing `twitter_posts` table in your Postgres/Supabase database —
in addition to (not instead of) the local SQLite/JSON/Excel output, which
always still happens regardless. This module (`postgres_writer.py`) does
**not** create the table — it assumes you already have one.

### One-time setup required

`ON CONFLICT (tweet_id)` (used to upsert instead of duplicate) needs a
UNIQUE constraint on `tweet_id`. Run this once in your Supabase/Postgres SQL
editor if it's not already there:

```sql
ALTER TABLE twitter_posts ADD CONSTRAINT twitter_posts_tweet_id_key UNIQUE (tweet_id);
```

Then set `DATABASE_URL` in `.env` (Supabase: Project Settings → Database →
Connection string → URI):

```
DATABASE_URL=postgresql://user:password@host:5432/dbname
```

### How each column is filled in

| Column | Source |
| --- | --- |
| `tweet_id`, `post_url`, `keyword`, `text`, `language` | direct from the parsed tweet |
| `content_type` | derived: `"quote"` \| `"retweet"` \| `"reply"` \| `"tweet"` (priority order when more than one applies) |
| `author_id`, `author_username`, `author_name`, `author_url`, `author_profile_picture`, `is_verified` | fetched once per username per cycle (the same `User Info` call already made), denormalized onto every tweet row |
| `hashtags`, `mentions`, `external_links`, `attachments` | real `jsonb` arrays, e.g. `["Neet","Education"]` / `[{"type":"photo","url":"..."}]` — not the CSV strings used in the local Excel/JSON export |
| `is_video` | `true` if any attachment is `video`/`animated_gif` |
| `like_count`, `retweet_count`, `reply_count`, `impression_count`, `bookmark_count`, `quote_count` | direct counts (`bookmark_count` is `NULL`, not `0`, if the API response doesn't include it) |
| `is_reply`, `parent_tweet_id` | reply flag + the actual tweet id being replied to |
| `is_ad` | best-effort — see note below, will realistically almost always be `false` |
| `posted_at` | tweet's `created_at`, parsed into a real `timestamptz` |
| `scraped_at` | the moment this pipeline run fetched it |
| `entities` | one combined `jsonb` bundle of hashtags/mentions/urls/media, for flexibility beyond the individual columns |

### What's intentionally NOT written by this code

- **`id`** — Postgres generates it (identity/serial column)
- **`inserted_at`** — Postgres' own `DEFAULT now()` handles this on first insert
- **`embedding`** — needs a real AI embedding-model call (separate cost/API key) per tweet for semantic search. Left `NULL` for now. If you want this added later, tell me which embedding provider/model and I'll wire it in.
- **`text_search`** — assumed to be a `GENERATED`/trigger-maintained `tsvector` column in your table. Writing to it directly isn't something the app should do (and would error if it's actually `GENERATED`) — Postgres should derive it from `text` on its own.
- **`is_ad`** — EnsembleData's `User Tweets` endpoint reflects a normal profile timeline, which X doesn't generally populate with promoted tweets (those come through separate ad-placement surfaces). The check is there defensively, but expect this to be `false` almost always.

### Re-scraping the same tweet updates it, not duplicates it

If a tweet gets fetched again in a later cycle (e.g. it showed up on a page
alongside genuinely new tweets), its engagement numbers (`like_count`,
`retweet_count`, `reply_count`, `impression_count`, `bookmark_count`,
`quote_count`) and `scraped_at` get refreshed via `ON CONFLICT ... DO
UPDATE`. Everything else about that row (text, author, hashtags, etc.)
is left untouched.

### If Postgres is unreachable

A failed Postgres write (bad credentials, network issue, database down) is
logged as an error and skipped for that page — it never crashes the run or
loses local data. Your SQLite database and `tweets.json`/`tweets.xlsx`
always get written regardless of whether Postgres sync succeeded.

## 8. Error handling

`main.py` catches and logs each failure mode per-username without
stopping the batch:

| Situation                    | Behavior                                                                  |
| ---------------------------- | ------------------------------------------------------------------------- |
| Invalid/nonexistent username | Logged as`invalid_username`, run continues                              |
| Private/suspended account    | Logged as`private_or_suspended`, run continues                          |
| Network timeout              | Retried with exponential backoff, then logged as`timeout`               |
| HTTP errors (5xx, etc.)      | Retried with exponential backoff, then logged as`http_error`            |
| API quota / rate limit (429) | Retried honoring`Retry-After` header, then logged as `quota_exceeded` |

A final summary of all failed usernames (and why) is printed at the end
of the run and written to `logs/collector.log`.

## 9. Adding new EnsembleData endpoints later

The client is intentionally generic. To add, say, `twitter/post/info`:

1. Add an entry to `ENDPOINTS` in `config.py`:

   ```python
   "post_info": {
       "path": "/twitter/post/info",
       "method": "GET",
       "target_param": "id",
       "cursor_param": None,
   },
   ```
2. Call it anywhere with:

   ```python
   collector.call_endpoint("post_info", tweet_id)
   ```

   or, if it paginates, iterate `collector.call_endpoint_paginated(...)`.
3. Add a matching `parse_post_info()` function to `parser.py` and a table/
   columns to `database.py` if you want it persisted.

No changes to `collector.py` itself are required.

## 10. Notes on the EnsembleData response shape

EnsembleData's Twitter payloads closely mirror X's internal GraphQL
structure, and the exact nesting can shift slightly between endpoint
versions. `parser.py` looks up fields defensively across several likely
key paths (e.g. `legacy.full_text` vs `text`) and returns `None` for
anything it can't find rather than crashing. If you notice a field is
consistently empty in `data/tweets.xlsx`:

1. Open one file from `data/raw_json/` for that username.
2. Find the real key path for the missing field.
3. Adjust the corresponding lookup in `parser.py`.

Because every raw response is saved to disk, you never lose data while
you tune the parser — you can always re-parse the JSON files without
re-hitting the API.

## 11. Running it fully automated on a server (every N hours, forever)

`scheduler.py` wraps the pipeline in `main.py` and re-runs it on a repeating
interval, forever, so you start it once and it just keeps collecting.

**Two ways to keep it running — pick one:**
- **nohup** (`start.sh`/`stop.sh`) — quick, no sudo needed, but stops if the server reboots.
- **systemd** (`install-systemd.sh`) — recommended. Survives reboots and auto-restarts on crash. See "Zero-touch automation" below.

**Change the interval:** open `.env` and set:

```
RUN_INTERVAL_HOURS=3
```

Change `3` to whatever you want (e.g. `1`, `6`, `24`). No code edits, no
restarts needed until you actually change this value — then just restart
(`./stop.sh` then `./start.sh`) so it picks up the new setting.

### Start it in the background with nohup

```bash
chmod +x start.sh stop.sh   # first time only
./start.sh
```

This runs `nohup python3 src/scheduler.py` for you, writes its process id to
`scheduler.pid`, and keeps it alive after you log out of the server.

If you'd rather do it by hand instead of `start.sh`:

```bash
nohup python3 src/scheduler.py > logs/nohup.out 2>&1 &
echo $! > scheduler.pid
disown          # optional: fully detaches it from this shell session
```

### Where the logs go

Two log files, both under `logs/`:

| File | What's in it |
| --- | --- |
| `collector.log` | **Main log.** Every cycle start/end, per-username progress, errors — structured, timestamped. Auto-rotates at 5MB (keeps 5 backups). |
| `nohup.out` | Raw stdout/stderr catch-all. Usually mirrors `collector.log`, but also catches any crash that happens before logging itself starts up. |

### Check on it

```bash
tail -f logs/collector.log   # watch it live
ps aux | grep scheduler.py          # confirm the process is alive
cat scheduler.pid                    # its process id
```

Every cycle logs a clear `CYCLE START` / `CYCLE END` banner with timestamps,
so you can see exactly when each run happened and how long it took. A live
tail looks like this:

```
2026-08-05 10:00:00 | INFO | scheduler | CYCLE START  2026-08-05 10:00:00
2026-08-05 10:00:01 | INFO | main      | @nasa: saw 45 tweet(s) across 3 page(s), 12 new after dedup
2026-08-05 10:00:45 | INFO | scheduler | CYCLE END    2026-08-05 10:00:45  (took 0.8 min)
2026-08-05 10:00:45 | INFO | scheduler | Sleeping ~179.2 min. Next cycle starts around 2026-08-05 13:00:00.
```

### Stop it

```bash
./stop.sh
```

This sends a graceful shutdown signal — the current cycle (if one is running)
finishes normally instead of being cut off mid-write, then the process exits.

### What you get each cycle

- `data/raw_json/*.json` — one raw JSON file per API page (never overwritten, kept as a permanent audit trail)
- `data/tweets.json` — **the full, deduped dataset as a single JSON file**, rewritten every cycle
- `data/tweets.xlsx` — the same full dataset as Excel
- `data/profiles.json` / `data/profiles.xlsx` — one row per username with bio, location, join date, verified status, follower/following counts
- `data/tweets.db` — the SQLite database everything is deduped against
- `logs/collector.log` — full run history, rotates automatically at 5MB

Because dedup happens on `tweet_id` in SQLite, re-running every 3 hours (or
whatever you set) never creates duplicates — `tweets.json` / `tweets.xlsx`
always reflect the complete accumulated dataset, and each cycle only adds
what's genuinely new.

### Zero-touch automation: survives server reboots too (recommended)

`nohup` (via `start.sh`) keeps the collector running after you close your
terminal — but if the **server itself** restarts (reboot, crash, host
maintenance), the process stops and stays stopped until someone manually
runs `./start.sh` again.

For true "never touch it again" automation — auto-starts on every boot,
auto-restarts if it ever crashes — use systemd instead. Run this **once**:

```bash
sudo ./install-systemd.sh
```

It detects your folder path, your user, and your Python install
automatically and sets everything up. Don't run this alongside `start.sh` —
pick one method, not both, or you'll end up with two schedulers running and
duplicate API calls.

```bash
sudo systemctl status twitter-collector    # is it running right now?
journalctl -u twitter-collector -f          # live systemd-level logs
tail -f logs/collector.log            # same structured app logs as before
sudo systemctl restart twitter-collector     # restart (e.g. after editing .env)
sudo ./uninstall-systemd.sh                   # remove the service entirely
```

## 12. Rate limits & tuning

Adjust these in `config.py` if EnsembleData's limits for your plan
differ:

- `REQUEST_DELAY_SECONDS` — fixed pause between consecutive API calls
- `MAX_RETRIES` / `BACKOFF_BASE_SECONDS` / `BACKOFF_MAX_SECONDS` — retry behavior
- `MAX_PAGES_PER_USER` — safety cap on pagination depth per user
