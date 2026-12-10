# Trusted Source (Website Scraper) integration

The monitoring backend talks to the Website Scraper API (`WEBSITE_SCRAPER_API`, port **8020**;
8021 is only the scraper's own web page) using a service login (`TS_API_EMAIL` / `TS_API_PASSWORD`).

## What it does
- **Read:** overview, pipeline health, per-website table (articles, last scraped, status), runs, logs, statistics.
- **Write (Manage page):** add / edit / enable-disable / delete **URLs** and **keywords** in the scraper's
  own configuration, using the scraper's `/api/ts/sources` and `/api/ts/keywords` routes.
- **Crawl on add:** a new **URL** is sent to the scraper's single-website collect route
  (`POST /api/ts/multi-article/collect`, fields read from the scraper's own OpenAPI) as a background job,
  limited to `TS_CRAWL_MAX_ARTICLES` articles. The dialog reports started / failed with the reason, and
  `GET /api/website-scraper/crawl-jobs` lists recent jobs. A new **keyword** is saved to the scraper's
  keyword config and used in its next scheduled run (set `TS_KEYWORD_SEARCH_NOW=1` to also start a search now).
- It never starts, stops or restarts the scraper service itself.

## Logs
Set `TS_LOG_DIR` to the scraper's logs folder (contains `2026/10/TrustedSources.log`). If the folder is not
readable the Logs page falls back to the scraper's API run summaries and says so.

## Reliability
If the scraper is slow or briefly unreachable, the last good answer is shown for up to 15 minutes
instead of "Not reporting". After that the real error is shown. Nothing is invented or sampled.

## Diagnostics
`GET /api/website-scraper/diagnostics` shows login status, resolved routes, the crawl route found, and a
sample record from the scraper (use it first when something looks empty).

## Known limits (be honest with the client)
- **Size of data** is not in the scraper API. `tools/ts_size_cache.py` adds up the stored article text per website
  from the scraper's Postgres table (read-only, limited query) and writes `backend/data/ts_size_cache.json`; the
  table reads that file. Run it on a schedule (see README). **Buffer count, parsed %, HTTP status** are not
  provided by the scraper API today; those columns show "—".
- Article counts come from `/api/ts/stats/sources`.
- The immediate crawl depends on the scraper's collect route accepting the request; if it refuses, the UI says
  why and the website is crawled in the scraper's next scheduled run. Verify it once on a harmless test site.
- Write routes of this backend are not password-protected: run it on a trusted network only
  (bind to `127.0.0.1` and use the SSH tunnel, as in README).

## Websites saved in the database (optional, `TS_SITES_STORE=db`)

The Sources tab can save the website list in the news database instead of sending it to the scraper's API. The scraper
then reads the list from the database and crawls new websites by itself. Steps, in this order:

1. **Scraper side** (repo `website-scraper`, see its CLAUDE.md checkpoint of 2026-11-29): deploy that version.
2. **Seed once**, using the `config/urls.json` from the machine where the scraper runs:
   `NEWS_DB_URL=... python tools/seed_trusted_sites.py /path/to/urls.json` shows what would be copied and writes nothing;
   add `--apply` to create `raw.trusted_source_sites` / `raw.trusted_source_groups` and copy the websites.
3. Start the scraper with `TS_SOURCES_STORE=db` and this backend with `TS_SITES_STORE=db` (and `NEWS_DB_URL`, `DB_SOURCES=ts,...`).
4. In the dashboard open Trusted Source → Sources → Add website. The row shows "Waiting for the scraper", then "Crawling now", then the
   first result. If it still says "Scraper hasn't picked this up" after 10 minutes, the scraper is not running the database version.

Rolling back: unset both switches. The scraper keeps a mirror of the list in `config/urls.json`.
Deleting a website only marks it deleted; its articles and past runs stay.
