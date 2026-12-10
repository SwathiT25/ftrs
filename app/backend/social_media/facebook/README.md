# Facebook Data Collection

Scrapes recent Facebook posts matching a rotating list of keywords, via the
[Apify](https://apify.com) `scraper_one/facebook-posts-search` actor, and
appends new/unique results to a local JSON store. Built for open-source
monitoring of geopolitical/security topics (China-India border, PLA
activity, regional unrest, online-fraud terms, etc.) across English, Hindi,
Assamese and Bengali keywords.

## Structure

```
facebook/
├── config/
│   └── config.json          # Apify token, actor id, keyword list, run settings
├── src/
│   ├── facebook_data.py     # single scrape run: pick next keyword, call Apify, dedupe, save
│   └── facebook_scheduler.py# runs facebook_data.py every 30 minutes (APScheduler)
├── data/
│   ├── facebook_trending_posts.json  # accumulated deduped posts
│   └── facebook_state.json           # rotation state (last_keyword_index)
├── logs/
│   └── facebook_audit.log   # per-run audit trail
├── requirements.txt
└── update.md                 # running changelog
```

## Setup

```
pip install -r requirements.txt
```

Edit `config/config.json`:
- `APIFY.TOKEN` — your Apify API token
- `APIFY.ACTOR_ID` — Apify actor to run (default `scraper_one/facebook-posts-search`)
- `FACEBOOK.MAX_POSTS` — max posts to request per run, per keyword
- `FACEBOOK.KEYWORDS_PER_RUN` — how many keywords to search per run
  (default 1). Each additional keyword is roughly one more Apify call per
  run, so raising this increases how fast you'll hit any daily/rate limit.
- `TREND_KEYWORDS` — list of `{"id", "keyword", "enabled"}`; only entries with
  `"enabled": true` are used. `KEYWORDS_PER_RUN` keywords are used per run,
  rotating in order and persisted in `data/facebook_state.json`.

## Usage

Run a single scrape:
```
python src/facebook_data.py
```

Run continuously (every 30 minutes, starting immediately):
```
python src/facebook_scheduler.py
```

Both scripts resolve `config/`, `data/`, and `logs/` relative to the project
root, so they can be run from any working directory.

## Notes

- `config/config.json` contains a live API token — it is git-ignored; do not
  commit it. Rotate the token if it is ever exposed.
- Posts are deduped by `url` across runs; only posts whose text contains all
  words of the keyword used are kept.

## Checking for Apify usage/daily limits

Every run logs `[API] RunStatus=... | StatusMessage=...` to
`logs/facebook_audit.log`. If the actor's own daily quota or Apify's account
usage/rate cap is hit, you'll see a `[LIMIT]` entry:

```
grep "[LIMIT]" logs/facebook_audit.log
```

- `[LIMIT] Apify API error starting run | StatusCode=402 ...` (ERROR) — Apify
  account usage/spend cap exceeded (`402`) or rate limit exceeded (`429`),
  raised before the actor even starts.
- `[LIMIT] Actor run did not succeed | Status=FAILED|ABORTED|TIMED-OUT ...`
  (ERROR) — the actor started but failed/aborted mid-run (e.g. hit its own
  daily quota).
- `[LIMIT] Rate limit reached | Status=SUCCEEDED | StatusMessage=Rate limit
  reached. Please upgrade your plan or try again later.` (WARNING) — the run
  reports `SUCCEEDED` but the actor's own message says the rate/daily limit
  was hit; only the `StatusMessage` text reveals it, so this case is checked
  separately and logged as a `WARNING` rather than plain `INFO`.

A run with `Status=SUCCEEDED` and a normal `StatusMessage` (or `None`) that
collected zero posts just means no matching posts were found for that
keyword — not a limit.
