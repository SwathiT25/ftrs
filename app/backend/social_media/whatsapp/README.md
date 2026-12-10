# WhatsApp Integration — Social Monitoring Dashboard

This folder wires the `data-scraping.py` WhatsApp Channel Scraper (now
`whatsapp_scraper.py`) into the Social Monitoring Dashboard, following the
same architecture used by LinkedIn and Snapchat.

## Structure

```
social_media/whatsapp/
├── config.json                  # Scraper settings (from your original config.json, minus log_file)
├── whatsapp_scraper.py          # Your scraper, wired into the dashboard (see "What changed" below)
├── whatsapp_db_setup.py         # Creates whatsapp_posts / whatsapp_pipeline_runs tables
├── config/
│   └── whatsapp_channels.json   # Channels monitored — managed from the dashboard's Channels page
├── logs/
│   └── 2026/07/whatsapp_channel_monitor.log   # Scraper run logs (year/month/pipeline.log)
├── output/                      # whatsapp-data.json lands here (created on first run)
└── README.md
```

## Database setup (do this first)

1. Set your DB credentials in the `.env` file at the project root (see
   `.env.example` there for the format — `DB_HOST`, `DB_PORT`, `DB_NAME`,
   `DB_USER`, `DB_PASSWORD`). This is the **one place** you switch between
   your local Postgres and the shared server DB later — nothing in the
   Python code needs to change, just edit `.env`.
2. Run once to create the tables:
   ```
   python social_media/whatsapp/whatsapp_db_setup.py
   ```
   That's it — it creates `whatsapp_posts` and `whatsapp_pipeline_runs`
   using whatever `.env` currently points at. Re-run it again after you
   switch `.env` to the server so the tables exist there too.

## Running the scraper

```
python social_media/whatsapp/whatsapp_scraper.py
```

First run will prompt a WhatsApp Web QR scan (same as before) — after
that, the persistent Chrome profile (`browser_settings.user_data_dir` in
`config.json`) keeps you logged in.

## What changed vs. your original `data-scraping.py`

The scraping logic itself (Selenium selectors, channel opening, message
parsing, scheduler) is untouched. Only additions, clearly marked in the
file as "DASHBOARD INTEGRATION":

- **DB credentials from `.env`** — reads `DB_HOST` / `DB_PORT` /
  `DB_NAME` / `DB_USER` / `DB_PASSWORD` from the project-root `.env`
  (same variable names `backend/database.py` uses). If the DB is
  unreachable, the scraper logs a warning and keeps working in
  JSON-only mode — a DB outage never stops message collection.
- **Messages also written to `whatsapp_posts`** — after each
  channel's `whatsapp-data.json` write, new messages are upserted into
  Postgres too (`ON CONFLICT (message_id) DO NOTHING`), so the
  dashboard's Overview/Statistics pages show real data.
- **Pipeline runs recorded to `whatsapp_pipeline_runs`** — one row per
  crawl (start/end time, channels attempted/succeeded/failed, messages
  collected), so the dashboard's Overview/Pipelines pages show run
  history exactly like LinkedIn/Snapchat.
- **Channels read from the dashboard** — `load_channels()` reads
  `config/whatsapp_channels.json` (enabled channels only) at the start
  of every crawl, instead of a fixed list loaded once from
  `config.json`. Add/disable a channel on the dashboard's Channels page
  and it takes effect on the *next* scheduled crawl — no restart
  needed. Falls back to `config.json`'s `"whatsapp.channels"` list if
  that file is missing, so the script still runs standalone.
- **Log path** — defaults to
  `logs/<year>/<month>/whatsapp_channel_monitor.log` (computed at
  startup) instead of a flat `whatsapp_scraper.log`, matching the
  folder structure the dashboard's Logs page expects. This is why the
  `"log_file"` key was removed from `config.json` — set it explicitly
  again there if you want to override the path.
- **`output_file` resolved relative to this script's folder** — so
  `whatsapp-data.json` always lands in `social_media/whatsapp/output/`
  regardless of which directory you launch the script from.

## Why WhatsApp only has channels, no keywords

Unlike YouTube/LinkedIn/Snapchat, the scraper does not do keyword
search — it opens a fixed list of public WhatsApp Channels and scrapes
their historical messages. The dashboard mirrors this: the WhatsApp
section only exposes **Channels** management, not Keywords.

## Log format

The scraper logs in a different format than the other platforms
(second-precision timestamps, INFO/WARNING/ERROR/DEBUG levels, and raw
multi-line Python tracebacks with no per-line prefix). Because of this,
a dedicated parser was written at
`backend/utils/whatsapp_log_parser.py` instead of reusing
`backend/utils/log_parser.py` (which expects millisecond timestamps and
explicit `ERROR_START`/`ERROR_END` markers used by the YouTube/LinkedIn
pipelines).

## Database

`whatsapp_db_setup.py` creates two tables:

- **whatsapp_posts** — one row per scraped message, using your exact
  schema:

  | Column | Source (from the scraper's internal record) |
  |---|---|
  | `channel_id` | channel display name (e.g. `"BBC News"`) |
  | `message_id` | MD5 hash the scraper already computes per message |
  | `language` | detected language |
  | `caption` | message caption |
  | `text` | message text |
  | `media_link` | first non-empty of image/video/audio/document URL — the table has one combined media column, not one per type |
  | `external_link` | all external links found in the message, joined with `", "` — the table has one combined column, not a list |
  | `posted_at` | was `message_datetime` |
  | `scraped_at` | unchanged |

  `platform` and `content_language_confidence` aren't columns on
  `whatsapp_posts`, so they only exist in the local
  `whatsapp-data.json` output, not in the DB.

  **No UNIQUE constraint on `message_id`** in the schema as given, so
  by default every insert is a plain `INSERT` (duplicates are still
  avoided in practice by the scraper's own in-memory/JSON-backed dedup
  before it ever calls the DB). If you'd like the DB to also enforce
  it, run:
  ```sql
  ALTER TABLE whatsapp_posts
  ADD CONSTRAINT whatsapp_posts_message_id_key UNIQUE (message_id);
  ```
  `whatsapp_scraper.py` detects this automatically at runtime and
  switches to `ON CONFLICT (message_id) DO NOTHING` — no code changes
  needed.

- **whatsapp_pipeline_runs** — one row per scraper run, mirroring
  `linkedin_pipeline_runs` / `snapchat_pipeline_runs`, so the Overview,
  Pipelines, and Statistics pages behave identically to the other
  platforms.

Until you've run `whatsapp_db_setup.py` against whichever DB `.env`
points at, the dashboard backend gracefully falls back to empty
pipeline data (same pattern already used for LinkedIn/Snapchat) rather
than erroring out.

