# Running the scrapers from this folder

This folder is a self-contained copy of the scrapers (code, venvs, sessions, logs) configured to use the
**main database**. Targets (keywords / channels / profiles / hashtags) come from `public.monitor_targets`;
run logs go to the per-platform monthly files **and** to `scraper_runs` / `platform_log_entries`.

## Run everything
    cd <this folder>
    .venv/bin/python run_all_scrapers.py          # all platforms, one after another
    RUN_ONLY="Reddit,TikTok" SKIP_DEPENDENCY_INSTALL=1 .venv/bin/python run_all_scrapers.py   # a subset

## Run one scraper
Launch commands that differ from `python <file>` are listed in `LAUNCH` in `run_all_scrapers.py`
(Snapchat/TikTok/Twitter use `-m`, WhatsApp/Weibo/Discord run from their own folder).

## Where things are
- DB settings: each platform's `.env` (DB_* / PG_* / <PLATFORM>_DB_*). `target_store.py` and the central
  logger read `DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD` from the environment.
- Logs: `<platform>/logs/<platform>_YYYY-MM.log` (JSON lines, appended by every run) plus each scraper's own
  log files. DB retention is 180 days (`CENTRAL_LOG_RETENTION_DAYS`).
- Sessions / browser profiles (Instagram, WhatsApp, Discord, Pinterest, Snapchat, Element, Telegram): kept in
  each platform's folder. Never run two copies of a logged-in scraper at the same time (WhatsApp Web, Telegram).
- Targets are edited in the UI (or `monitor_targets`); the old `config/*.json` target files are no longer read.
  Keep non-target settings files (`config.json`, `Mastodon_Social/config/hashtag.json`, ...).

## Before the first production run
Apply `python tools/import_config_targets.py --root <old scraper folder> --apply` once, so `monitor_targets`
holds every target from the old config files (it only inserts missing rows). `--root` without `--apply` is a dry run.
