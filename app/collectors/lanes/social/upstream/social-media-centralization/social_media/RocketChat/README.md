# Rocket.Chat collector

Collects messages and attachment metadata from the channels you enable, saves them to
PostgreSQL (`rocketchat_messages`), logs every run to the shared `scraper_runs` table and writes
the JSON reports the old script produced.

## Setup

```powershell
pip install -r requirements.txt
copy .env.example .env        # fill in workspace URL, user id, token, DB settings
python utils/setup_db.py      # creates rocketchat_messages, scraper_runs (if missing), rocketchat_pipeline_run view
python rocketchat_data.py
```

Credentials accept any of `ROCKET_CHAT_BASE_URL | ROCKET_CHAT_URL | ROCKET_URL`,
`ROCKET_CHAT_AUTH_TOKEN | ROCKET_AUTH_TOKEN`, `ROCKET_CHAT_USER_ID | ROCKET_USER_ID`.
DB settings: `TARGETS_DB_*` or `DB_*`. `.env` is read from this folder, then `social_media/`, then the project root.

## Options

| Flag | Effect |
|---|---|
| (none) | full history of every enabled channel (same as the old script) |
| `--incremental` | only messages newer than the latest stored for that channel; JSON goes to `*_incremental.json` |
| `--no-images` | skip image downloads (also `DOWNLOAD_IMAGES` in `config/config.json`) |
| `--no-db` | file output only, no database and no run logging |

If the database is unreachable the collector warns and still writes its files.

## Layout

```
RocketChat/
  rocketchat_data.py      collector (was scrape_other_channels.py)
  channels.py             loads config/config.json (was a hard-coded list)
  image_downloader.py     image/attachment download (now writes to output/)
  config/config.json      CHANNELS + PAGE_SIZE / PAUSE_SECONDS / DOWNLOAD_IMAGES  <- edited by the dashboard
  utils/
    pipeline_logger.py    RocketChatPipelineRunLogger -> scraper_runs
    db_writer.py          upsert into rocketchat_messages
    db_env.py, audit_log.py, setup_db.py
    import_json.py        load an existing rocket_chat_research_data.json into the DB
    sql/rocketchat_tables.sql
  logs/rocketchat_audit.log   read by the dashboard's Logs page
  output/                 JSON reports, channel_information.log, downloaded_images/
```

Import data you already collected:
`python utils/import_json.py output/rocket_chat_research_data.json`

## Behaviour changes from the old script
- HTTP 403 on one channel now marks that channel `ACCESS_DENIED` and continues; HTTP 401 (bad token) still stops the run. No bypass is attempted in either case.
- HTTP 429 on channel history is retried (honours `Retry-After`).
- Already-downloaded images are reused instead of fetched again.
- Output files moved from the working directory into `output/`.
