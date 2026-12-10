# CLAUDE.md - fact-check scraping pipeline (Chaisvr: `/home/pazil/Social Media/factcheck_scrape`)

Standing rule: every session that changes code/config appends a dated line to **Change log** at the bottom.
Detailed operations guide: `README_DB.md`. Never print or commit `.env.fc` (DB credentials).

## What this is
Incremental scrapers for fact-checker websites and social accounts. Rows go to Postgres `factchecker_db` on 10.10.180.241:13366
(table `fact_checks`, `platform` = web | instagram | telegram | whatsapp; `verdict_std` = FAKE | MISLEADING | LEGIT | UNVERIFIED | NO_VERDICT).
Website jobs run hourly (:20), social jobs every 2 h (:40), both via cron (`run_articles.sh`, `run_social.sh`, `flock`-guarded).
Gemma (http://10.10.180.241:30004, `web_enrich.py`) classifies / extracts claims for rows without a publisher verdict and translates
non-English titles/claims into `title_en` / `claim_en`. `lang` (ISO 639-1) is on every row; text language is also detected from script.

## Websites scraped (`articles/fc_collect.py` + `articles/new_sites.py`; slug = `fact_checks.site`)
Adapter: wp = WordPress REST API, web = section/sitemap listings + article parse, tg = Telegram. "browser" = needs the Botasaurus fetch service (below).

### India
| slug | site | adapter | lang | note |
|---|---|---|---|---|
| pibfactcheck / pib_factcheck | PIB Fact Check (govt) | Telegram | en | PIB is scraped by the social telegram job; the article job skips it |
| boomlive | BOOM | web | en | |
| newsmeter | NewsMeter | web | en | |
| quint_webqoof | The Quint WebQoof | web | en | |
| vishvasnews | Vishvas News | web | hi/en | |
| altnews | Alt News | wp | en | IFCN badge expired |
| factly | Factly | wp | en | |
| dfrac | DFRAC | wp | en | IFCN badge expired |
| factcrescendo (+ `factcrescendo_<edition>`) | FactCrescendo and regional editions (afghanistan, assamese, bangla, bangladesh, gujarati, manipuri, marathi, odia, srilanka, tamil, thailand, myanmar, english, malayalam). hindi/urdu/telugu/kannada/punjabi/nepali subdomains do not exist (removed 2026-11-14) | wp | many | |
| digiteye | Digiteye India | wp | en | |
| telugupost | Telugu Post (all `*-factcheck` sections incl. AI / English / Kannada) | web | te/en/kn | |
| medicaldialogues | Medical Dialogues Fact Check | web | en | health |
| manorama | Manorama Online Fact Check | web | ml | |
| lallantop | The Lallantop Fact Check | web | hi | |
| newsmobile | NewsMobile (NM Fact Checker) | web | en | REST API blocked (418), uses category pages |
| firstcheck | First Check | web | en | health; sitemap, not every page is a fact-check (Gemma sets `is_fact_check`) |
| thip | THIP Media | wp, browser | en/hi | |
| youturn | YouTurn | web, browser | ta | JS-rendered site |
| ptinews | PTI Fact Check | web, browser | en | JS-rendered site, listing loaded by scrolling |
### India's neighbours
| slug | site | country | adapter | lang |
|---|---|---|---|---|
| sochfactcheck | Soch Fact Check | PK | wp | en/ur |
| dismislab | Dismislab | BD | wp | en |
| boombd | BOOM Bangladesh | BD | web | bn |
| rumorscanner | Rumor Scanner (IFCN expired) | BD | wp | bn |
| nepalfactcheck | Nepal Fact Check | NP | wp | ne |
| factcheck_lk | FactCheck.lk (Verité Research, IFCN expired) | LK | wp | en |
(Afghanistan / Myanmar / Sri Lanka / Thailand / Bangladesh are also covered by the FactCrescendo regional editions. Bhutan, Maldives: no fact-checking site exists.)
### International
| slug | site | country | adapter | lang |
|---|---|---|---|---|
| snopes | Snopes | US | web | en |
| fullfact | Full Fact | GB | web | en |
| factcheck_org | FactCheck.org | US | wp | en |
| leadstories | Lead Stories | US | web (sitemap.txt) | en |
| correctiv | CORRECTIV Faktencheck | DE | wp | de |
| chequeado | Chequeado (articles are in the WP custom post type `nota`, filtered to Chequeo Diario / Mitos / Quien lo dijo / Hilando fino) | AR | wp (`rest="nota"`) | es |
| afp_factcheck | AFP Fact Check (all regional editions are in one sitemap) | FR | web, browser | many |
| africacheck | Africa Check (English + French) | ZA | web, browser | en/fr |
| teyit | Teyit | TR | web, browser | tr |
| reuters_factcheck | Reuters Fact Check | GB | web, browser | en |
Not scraped: PolitiFact (403, only 67 historical rows), Science Feedback (domain not reachable), EUvsDisinfo / Bellingcat (historical rows only).
Social accounts (Telegram / Instagram / WhatsApp): see `common.py` and `run_telegram.py`, `run_instagram.py`, `run_whatsapp.py`.

## Verdict policy (`verdict_std`)
1. The publisher's own short rating (ClaimReview label: False, Half true, Misleading ...) wins and is mapped by keyword (`std_verdict`); a Gemma audit on 240 random rated rows
   showed Gemma is NOT better there (it moved publisher "False" on old-media posts to MISLEADING).
2. Long prose ratings (> 35 chars, e.g. Full Fact: "This isn't true...") are never keyword-mapped: `NO_VERDICT` until Gemma reads the article (`web_enrich` mode `verdict`).
3. Rows without a publisher rating (WordPress sites, Telegram etc.: category/tag/title guess) are judged by Gemma from the article text (`full` mode).
4. Gemma's scale (user decision 2026-11-13): FAKE = false / fabricated / AI / doctored / scam; MISLEADING = out of context, old or unrelated media shown as new, partly false, exaggerated.
   Consequence: a publisher "False" on an old photo is FAKE, while an unrated article about the same kind of post is MISLEADING.
5. 'unproven' (Snopes) = UNVERIFIED.

## Compliance notes (decided by the user)
- Reuters: robots.txt says automated collection needs Reuters' prior written consent. The user chose to include it anyway (2026-11-13) and accepts that
  risk. Low volume, one page at a time, no model training.
- Teyit: Content-Signal `search=yes, ai-train=no, use=reference`. The content is stored as reference data and used for classification / translation, never for training.
- AFP, Africa Check, THIP, YouTurn, PTI robots.txt allow article crawling.

## Browser route (Botasaurus)
Sites that return 401/403 or render only in JavaScript are fetched through `bt_service.py` (headful Chrome inside Xvfb, listens on 127.0.0.1:8802,
runs in `bt_env/`, one page at a time, exits after 30 min idle; `new_sites.bt_get` starts it on demand). Hosts are listed in `new_sites.BROWSER_HOSTS`.
No captcha solving or proxy rotation: if a site starts challenging, mark it blocked instead of escalating.

## Server pressure guard
`new_sites.guarded_get` wraps every article fetch: it waits (20 s steps) while load per CPU > 0.70 (`FC_MAX_LOAD`) or free memory < 12 % (`FC_MIN_MEM`).
Backfill runs under `nice 15 / ionice idle`, 2 workers, sites in batches of 4 with a 30 s pause.

## 3-year backfill of the new sites (no DB needed)
`./run_backfill.sh [site ...] [--redo site]` (detached, flock) writes `articles/out/<site>.jsonl` and `articles/out/_state.json`.
Resumable: rows already in the JSONL are never refetched, a re-run continues. Load into the DB when it is up:
`../fortress_env/bin/python load_jsonl.py articles/out/*.jsonl` then `../fortress_env/bin/python web_enrich.py` (classification + translation).
After loading, the hourly job continues from `max(published) - 3 days` per site.

## Status / pending
- 2026-11-13: DB host refused connections (port 13366 and the Gemma port 30004) from ~17:30 IST. Cron lines are commented out with `#PAUSED(db down)`
  (backup `~/crontab.pre-pause.*`). Re-enable: `crontab -e`, remove the `#PAUSED(db down) ` prefixes, after the DB is back, the JSONL is loaded and `init_db.py` has been run
  (adds `title_en`, `claim_en`).

## Change log
- 2026-11-13: added ~35 sites (`articles/new_sites.py`), Botasaurus fetch service (`bt_service.py`, `bt_env/`), pressure guard, resumable backfill
  (`articles/backfill_new_sites.py`, `run_backfill.sh`), `title_en` / `claim_en` columns + translation pass in `web_enrich.py`, script-based `lang`
  detection in `db.py`, `incremental_articles.py` imports `new_sites`. Hourly + social cron paused (DB down).
- 2026-11-14: Chequeado fixed (wp adapter takes `rest` base; its articles are in `nota`, `posts` has only 86 items); removed 6 dead FactCrescendo editions; backups articles/*.bak1114.
- 2026-11-14: backfill loaded into DB (92k rows). Standalone web_enrich (8 workers) classifies then translates; auto_resume.sh (detached, log logs/auto_resume.log) waits for it, restarts it if it stops with work left (max 6), then re-enables the two cron lines. After that every hourly run scrapes, then enriches + translates its own new rows (incremental_articles.py -> web_enrich.run(limit=400)).
- 2026-11-15: enrichment + translation finished (pending=15); cron re-enabled automatically by auto_resume.sh. The hourly job enriches and translates its own new rows (web_enrich.run limit=400 after each scrape).
- 2026-11-15: quality pass after the backfill load. Teyit ratings were all UNVERIFIED (Turkish labels): db.py now maps Yanlış/Doğru/Karma/Yanıltıcı/Sonuçlandırılamadı (_TR_VERDICT, backup db.py.bak1115) and the 499 rows were corrected by SQL; Teyit claims are queued for extraction (claim_basis=title, hourly enrich picks them up). OPEN: ~571 Reuters rows are empty shells (title reuters.com, no body/date: bot challenge), ~464 NewsMobile rows have no published date, AFP 32 / Africa Check 6 undated.


## Change log, 2026-11-15 (afternoon)
- **NewsMobile hourly fix** (`articles/new_sites.py`): the incremental run read all ~60 sitemap pages every hour and held the job lock for over an hour. It now reads only the newest `NM_INCREMENTAL_PAGES` (3) sub-sitemaps. The backfill still reads them all.
- **Back-off after failure** (`articles/incremental_articles.py`, `BACKOFF`): a site listed there (NewsMobile, 6 h) is skipped after a failed run, logged as "skipped ... backing off".
- **Skip-list of too-old URLs** (`articles/fc_collect.py` `run_web`, dir `articles/state/<site>.old.txt`): URLs fetched and rejected as older than the window are recorded and not fetched again. Active only in the hourly job (env `FC_REJECT_DIR`, set by `incremental_articles.py`); the backfill ignores it. AFP's hourly run dropped from ~17-22 min to under 3 min. Delete a file to make a site re-check its old URLs.
- **Reuters shell rows:** 571 rows with title/claim "reuters.com" and no body were deleted (not re-fetched). Reuters has 1,028 rows.
- **Lallantop:** the site shows only its latest 18 fact-checks (no pagination, no fact-check URLs in the sitemaps), and all 18 are stored. PTI and YouTurn have no sitemap and render in JavaScript; they stay at their small counts.
- **Translations:** 101 non-English rows have `title_en == title`; these are English text mislabelled by language (mostly PIB posts tagged 'hi', some Vishvas/FactCrescendo), so no translation was needed.
- Open: 464 NewsMobile rows (plus AFP 32, Africa Check 6) have no published date.
