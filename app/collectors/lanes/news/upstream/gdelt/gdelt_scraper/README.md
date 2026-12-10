# GDELT Article Scraper

Multi-stage, multi-sheet scraper that pulls article content from a large
list of URLs (spread across multiple Excel sheets), falls back to a real
browser for JS-heavy sites, tags topics with a local Gemma model, and
exports clean JSON + Excel per sheet.

## Folder contents

```
gdelt_scraper/
├── code_safe_resume_fast_export.py # primary scraper/launcher target
├── code.py              # legacy scraper entry point
├── requirements.txt     # Python dependencies
├── run.sh               # launches the primary scraper with nohup
├── gdelt_daily_pipeline/ # GDELT hourly ingestion/scrape pipeline
└── README.md            # this file
```

Generated at runtime (not included, created as it runs):

```
progress_<sheet>.db          # SQLite progress store, one per sheet
articles_output_<sheet>.json # final extracted articles, one per sheet
articles_output_<sheet>.xlsx # same data as a 3-tab Excel file
run.log                      # nohup output log
```

## How it works

**Legacy workbook input:** one `.xlsx` workbook with multiple sheets (e.g. `URLs_001` ...
`URLs_010`), each with a `sourceurl` column listing URLs to scrape.

**Stage 1 - fast pass:** plain `requests` + `trafilatura`, pooled
sessions, up to `STAGE1_MAX_WORKERS` parallel threads. Anything that
comes back thin, blank, or errored is left `PENDING` for Stage 2.

**Stage 2 - Playwright fallback:** a real headless Chromium browser for
whatever Stage 1 couldn't get (JS-rendered pages, etc). Politeness delay
per domain so you don't hammer one site with concurrent tabs.

**Stage 3 - topic tagging:** sends each extracted article's title +
excerpt to a local Gemma/Ollama endpoint and stores a short topic label.

**Export:** writes `articles_output_<sheet>.json` (everything) and
`articles_output_<sheet>.xlsx` (3 tabs: Done / Pending / Failed).

Legacy workbook sheets are processed **one at a time, in order** — a sheet runs through
every requested stage and exports before the next sheet starts.

Progress is stored in **SQLite** (`progress_<sheet>.db`), not JSON. Each
completed URL is a single indexed row update, so speed doesn't degrade
as the sheet fills up — this matters a lot once you're past a few
hundred thousand URLs per sheet.

## Setup (one-time, on a fresh server)

```bash
cd gdelt_scraper
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
playwright install-deps chromium   # needs sudo, installs system libs
```

If you get `externally-managed-environment` errors, that means you
tried to `pip install` outside the venv — always `source venv/bin/activate`
first.

## Configuration

For the current launcher, edit the top of `code_safe_resume_fast_export.py`:

| Setting | Meaning |
|---|---|
| `INPUT_XLSX` | Full path to your workbook |
| `SHEET_COLUMN_NAME` | Header name of the URL column (default `sourceurl`) |
| `STAGE1_MAX_WORKERS` | Parallel Stage 1 threads (launcher default: 1000) |
| `STAGE1_COMMIT_EVERY` | How often Stage 1 commits to sqlite |
| `STAGE2_MAX_CONCURRENT` | Parallel Playwright tabs |
| `GEMMA_ENDPOINT` / `GEMMA_MODEL` | Your local Gemma/Ollama server |
| `ENABLE_TOPIC_TAGGING` | Set `False` to skip Stage 3 entirely |

## Running it

**Foreground (testing, one sheet):**
```bash
python -u code_safe_resume_fast_export.py --sheet URLs_001 --stage1
```

**Background, all sheets, fast Stage 1 plus export (the default launcher):**
```bash
chmod +x run.sh     # first time only
./run.sh
tail -f run.log
```

**Just re-export current progress to JSON/Excel without re-scraping:**
```bash
python -u code_safe_resume_fast_export.py --all-sheets --export
```

**All stages:** `./run.sh --all-sheets --all`

**GDELT hourly automation:** `gdelt_daily_pipeline/run_hourly_pipeline.sh`
processes completed IST hourly windows, checkpoints successful windows, and
catches up missed windows on later invocations.

**Stopping it:** `kill <pid>` (shown when `run.sh` launches, or via
`jobs -l`). Progress is committed to sqlite continuously, so nothing is
lost — rerunning resumes exactly where it left off.

## Migrating from an older JSON-based run

If you have old `progress_<sheet>.json` files from before the SQLite
switch, import them once per sheet so you don't lose completed work:

```bash
python -u code.py --migrate-json --sheet URLs_001
python -u code.py --migrate-json --all-sheets   # or do all sheets at once
```

## A note on worker count vs. rate limits

The launcher’s `STAGE1_MAX_WORKERS = 1000` is aggressive. If many URLs share the same
domain, that many simultaneous hits can trigger rate-limiting or IP
blocks from those sites. If you see a spike of `HTTP error` / timeout
entries in a sheet's `.db` after raising this, that's likely why —
The per-domain cap starts at 4 and can grow to 32 in the safer current
configuration; tune the global worker count only after observing remote rate limits.

## Surviving SSH disconnects vs. reboots

`nohup` + `disown` (what `run.sh` does) survives your SSH session
closing. It does **not** survive a server reboot. For that, use `tmux`/
`screen`, or set this up as a systemd service.
