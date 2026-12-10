# Fact-check pipeline -> `factchecker_db` (incremental, scheduled)

Runs on Chaisvr (192.168.200.15). Data goes to its own Postgres database `factchecker_db` on 10.10.180.241:13366
(role `factchecker`; credentials in `.env.fc`, chmod 600 - never commit it). Nothing here touches `shaktidb_social`.

| job | script | schedule (Asia/Kolkata) | what it does |
|---|---|---|---|
| articles | `run_articles.sh` -> `articles/incremental_articles.py` | hourly, :20 | per article site: scrape from (newest `published` in DB - 3 days), upsert, then Gemma-enrich the new rows that need it |
| social | `run_social.sh` -> `social_incremental.py` | every 2 h, :40 | Telegram / Instagram / WhatsApp accounts: per-platform watermark (`scrape_state.last_ok_at` - 12 h), Gemma enrichment of new posts, upsert |

Both use `flock` (no overlapping runs). Logs: `logs/articles_cron.log`, `logs/social_cron.log` (rotated at 10 MB).
Neither job goes back 3 years. A site/platform that fails (or a social scraper that exits cleanly but writes nothing)
keeps its old watermark, so the next run covers the gap. `raw_inc/` scrape output is kept 14 days.

## Table `fact_checks` (see `schema.sql`)
One row per fact-check / post. `platform` = web | instagram | telegram | whatsapp.

**`verdict_std`** is the single standard verdict for every row: `FAKE | MISLEADING | LEGIT | UNVERIFIED | NO_VERDICT`
(enforced by a CHECK constraint). `verdict_raw` keeps the publisher's own wording; `verdict_basis` says where the verdict came
from (`claimreview` = the publisher's schema.org rating, `llm:<model>` = Gemma, `category/tag/title heuristic` = keyword guess).
Likewise `claim_basis` (`claimreview | title | llm:<model> | none`). `claim` is NULL when a post is not a fact-check.
Missing text is always NULL (never ''), `lang` is ISO 639-1, `org/country/source_tier` are filled per site (`db.SITE_META`).

Other tables: `scrape_state` (watermark per source `web:<site>` / `social:<platform>`), `scrape_runs` (one row per job run).

## Enrichment
- Social posts: `llm_enrich.py` (as before) - claim / verdict / claimant extracted by Gemma from the post text.
- Article rows: `web_enrich.py` - only rows whose claim/verdict is a guess: `full` (keyword-heuristic verdict: Alt News, Factly,
  DFRAC, FactCheck.org, PolitiFact), `claim` (ClaimReview verdict but the claim is just the headline), `verdict` (ClaimReview prose
  ratings the keyword rules could not classify, e.g. Full Fact). Rows with a clear publisher verdict are never sent to the LLM.
  Done rows carry `llm:<model>` in the basis columns and are skipped from then on; a re-scrape never overwrites LLM fields.

## Scrapers
- `articles/fc_collect.py`, `articles/fc_scrape.py` - copied from T2 (`.../Interface/tools`). One local patch: `run_wp` tolerates
  non-dict term groups (FactCheck.org crashed on it). `incremental_articles.py` imports the adapters unchanged, disables the
  Common Crawl backfill, caps archive-listing pages at 8 and skips `pib_factcheck` (PIB Telegram is scraped by the social job).
- `run_telegram.py`, `run_instagram.py`, `run_whatsapp.py`, `llm_enrich.py`, `common.py` - the existing social scrapers.
  `incremental.py` (JSONL-diff version) is superseded by `social_incremental.py`.

## Operations
```
cd "/home/pazil/Social Media/factcheck_scrape"
./run_articles.sh            # run the website job now          ./run_social.sh   # social job now (~10 min)
../fortress_env/bin/python init_db.py                          # create tables (idempotent)
../fortress_env/bin/python load_jsonl.py FILE.jsonl            # bulk-load JSONL (upsert by id)
../fortress_env/bin/python web_enrich.py [--limit N] [--sample N]   # enrich article rows manually
crontab -l | grep factcheck_scrape
```
Health: `select * from scrape_state order by source;`  `select * from scrape_runs order by id desc limit 10;`
`select site, max(published) from fact_checks group by 1 order by 2;` (a stale site = broken scraper).

## Known limits
- PolitiFact is not scraped (its site returns 403); only the 67 historical rows from the DB export exist.
- No Facebook scraper exists in this codebase; the social sources are Telegram, Instagram and WhatsApp.
- WhatsApp channels only serve ~30 days of history; Instagram media URLs are signed and expire.
