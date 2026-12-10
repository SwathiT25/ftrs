# Truecaller (phone-number module)

Collects phone numbers listed on the dashboard's **Phone Numbers** page and
stores one analysed record per unique number. It uses libphonenumber metadata
only: validity, country, region, original carrier, line type and timezones.
It does not identify the owner of a number.

## Layout

```
social_media/Truecaller/
  config/config.json            PHONE_NUMBERS list (edited from the dashboard)
  src/truecaller_data.py        collector (entry point)
  src/phone_lookup.py           offline number analysis
  src/truecaller_logger.py      monthly log writer
  src/truecaller_run_logger.py  scraper_runs logging (same pattern as Baidu Tieba)
  sql/create_truecaller_tables.sql
  logs/   truecaller_YYYY-MM.log     one file per month
  output/ truecaller_YYYY-MM.jsonl   new numbers only, one file per month
          seen_numbers.json          dedupe index when no database is configured
```

## Run

```
pip install -r requirements.txt
python src/truecaller_data.py                       # numbers from config.json
python src/truecaller_data.py --numbers +919876543210 +14155552671
python src/truecaller_data.py --no-db               # file-only dedupe, no scraper_runs
```

Database settings are read from `social_media/.env` or `Truecaller/.env`
(`TARGETS_DB_*` or `DB_*`, see `.env.example`). Without them the collector
still runs and dedupes through `output/seen_numbers.json`.

## Deduplication

The key is the E.164 form, so `98765 43210`, `+91-9876543210` and
`919876543210` are the same number.

* inside one run: a repeated number is skipped
* across runs: `truecaller_numbers.e164` is unique (`ON CONFLICT` bumps
  `last_seen_time` / `lookup_count` instead of inserting again)
* the Phone Numbers page and `config.json` also reject duplicates on save

## Logs

`logs/truecaller_YYYY-MM.log`, one line per event:
`2026-11-29 23:10:05 | INFO | [a1b2c3d4] [SAVED] New number saved: +91...`
The dashboard Logs page reads only the month you select.

## Dashboard wiring

| Where | What |
| --- | --- |
| API | `/api/platforms/truecaller/{overview,pipeline-runs,numbers,logs,statistics}` |
| Overview page | pipeline status + **Content Collected** (numbers, valid, countries, this month, recent, top countries) |
| Phone Numbers page | add / edit / delete / enable numbers (replaces the Keywords page) |
| Runs | shared `scraper_runs` table, `platform = 'truecaller'` |
