# Baidu Image scraper  ->  shaktidb_social  ->  Social Monitoring UI

Lives in `social_media/BaiduImage/` next to `BaiduVideo/` and `BaiduTieba/`.
The backend finds it automatically (`backend/utils/paths.py -> BAIDU_IMAGE_ROOT`).

## Why it is two steps
Baidu is only reachable **with the VPN on**; the database (10.10.x) is only reachable **with the VPN off**.
So the scraper never touches the DB:

| Step | VPN | Command | What it does |
|------|-----|---------|--------------|
| 1. Scrape | **ON**  | `python run.py` | keywords -> Chinese -> acjson -> `outputs/YYYY-MM/baidu_images_<ts>.json` (+ live `.jsonl`) |
| 2. Push   | **OFF** | `python push_to_db.py` | 24h dedup against the DB, inserts images, writes the run row the UI shows, renames files `*.done` |

## Setup (VS Code / PowerShell)
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python setup_db.py                        # once: creates baidu_images + baidu_image_pipeline_run
python run.py --max-keywords 3 --pages 1  # smoke test (VPN on)
python push_to_db.py                      # (VPN off)
python run.py                             # full run (~426 keywords)
```
Options: `--category pakistan`, `--max-keywords N`, `--pages N`, `--workers N`, `--push`
(`--push` pushes straight after scraping - only useful if the DB is reachable, e.g. you use `BAIDU_PROXY` instead of the VPN).
Tuning is in `.env` (now actually read by `run.py`).

## Files
- `config/keywords.json` - keyword list the UI edits (Keywords page: add / edit / delete / enable-disable).
  Format `{"keywords": [{"id","keyword","category","enabled"}]}`; the original `{category: [keywords]}` format is still read.
- `config/translation_overrides.json` (manual, wins) and `translation_cache.json` (auto) - English -> Chinese.
- `logs/YYYY-MM/baidu_images_YYYY-MM.log` - one monthly log, line format `date time | LEVEL | [run-id] message` (read by the Logs page).
- `outputs/YYYY-MM/` - scrape results waiting to be pushed.
- `sql/baidu_image_tables.sql` - tables (`setup_db.py` runs it).

## What the UI reads
- **Pipelines / Overview / Statistics** - `baidu_image_pipeline_run` (one row per scrape, written by `push_to_db.py`
  with the scrape's own start/finish time and counters) and `baidu_images`.
- **Logs** - the monthly log files above.
- **Keywords** - `config/keywords.json`.
- Failed / partial runs appear in the dashboard notifications and alert emails like the other platforms.

## Notes
- 24h dedup: an image (sha1 of its URL) stored in the last 24h is skipped; after 24h it is stored again as a fresh sighting.
- Run status: `success`; `partial_success` (some blocks/errors, or aborted after `BLOCK_ABORT_AFTER` consecutive blocks);
  `failed` (no keyword produced a result).
- If a run crashes, `push_to_db.py` recovers it from the live `.jsonl` file.
- `flush_pending.py <file>` is the same as `push_to_db.py <file>` (old `pending_inserts_*.json` files).
