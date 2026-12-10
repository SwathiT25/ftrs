# Truth Social Keyword Collector

Keyword-based collector for Truth Social, built to match the JSON-output /
config-driven pattern used in the Reddit, YouTube, Twitter, and Pinterest
collectors in this pipeline.

## Important note on "official API"

Truth Social does **not** publish a public developer API the way Reddit
(PRAW), YouTube (Data API), or Twitter (v2 API) do. This project uses
[`truthbrush`](https://github.com/stanfordio/truthbrush), which authenticates
as a real logged-in account and calls the same internal REST endpoints the
official app/web client uses (Truth Social runs a modified Mastodon backend).
This is the most direct and reliable route currently available, but:

- It sits outside Truth Social's terms of service around automated access —
  same caveat that would apply to browser-automation scraping.
- Truth Social rate-limits and bans aggressively. Use a dedicated/throwaway
  account, not a primary one.
- There's no published rate-limit documentation, so the sleep/page settings
  in `collector.py` are conservative defaults — tune them empirically the
  way you tuned the EnsembleData quota for the Twitter collector.

## Setup

```bash
python -m venv venv
venv\Scripts\activate        # Windows
pip install -r requirements.txt

copy .env.example .env       # Windows (cp on Mac/Linux)
# then edit .env: TRUTHSOCIAL_TOKEN is the preferred auth method (a session
# token extracted from an already-logged-in browser session -- see
# CLOUDFLARE_BYPASS.md); TRUTHSOCIAL_USERNAME / PASSWORD is the fallback.
```

A `.gitignore` is included so `.env` (which holds live credentials) can
never be accidentally committed once this project becomes a git repo.

## Run

```bash
python collector.py
```

Output JSON lands in `data/truth_social_<mode>_<timestamp>.json`. A per-run
summary is written to `logs/run_summary_<timestamp>.json`, and a running
log to `logs/collector.log`.

### Incremental persistence + run status

Per-topic results are now written to `output/<topic>/posts.json` **as each
topic finishes** (live leg) or right after the RSS leg completes, instead
of only once at the very end of the whole run. If the process is killed
partway through, everything scraped up to that point is already on disk.

`run_summary_*.json` now includes a `"status"` field:
- `"ok"` — got posts normally.
- `"blocked"` — the live leg's circuit breaker tripped (too many
  consecutive failed variants, almost always a Cloudflare challenge or a
  banned account/IP) and aborted early rather than grinding through the
  full keyword list at full sleep cost. Check `logs/audit_trail.jsonl` for
  the `circuit_breaker_tripped` / `live_leg_aborted` events.
- `"empty"` — the run finished normally but returned zero posts.

Tunable via env vars (see `.env.example`): `PAGE_LIMIT`,
`MAX_PAGES_PER_VARIANT`, `SLEEP_BETWEEN_PAGES`, `SLEEP_BETWEEN_VARIANTS`,
`CIRCUIT_BREAKER_THRESHOLD`, `DATA_RETENTION_KEEP` (old timestamped
dump/summary files beyond this count are pruned automatically at the start
of each run).

## Configuring keywords

`config/keywords.json` maps a stable **topic label** to a list of **search
variants** to try for it:

```json
{
  "cjp": ["cjp", "chief justice pakistan", "chief justice of pakistan"],
  "politics": ["politics"]
}
```

This matters because several requested topics (`cjp`, `neet scam`,
`kpsc scam`) are short, ambiguous, or India-specific terms that are unlikely
to get direct hits on a platform where Truth Social's user base skews
US-political. The collector tries every variant for a topic, deduplicates
results by `post_id`, and tags each post with both the stable `topic` label
and the specific `matched_variant` that found it — so low-recall topics are
visible in the run summary rather than silently returning nothing.

To add a plain flat list instead (no variants), `keywords.json` also accepts:
```json
["india navy", "politics", "finance"]
```

## Output JSON shape

Both collection legs (`truthbrush` live search and RSS) now build every
post through the same `common.make_post_record()` schema, so **every key
below is present on every record regardless of source** — fields a leg
can't populate (e.g. `author_id`/`text_html`/`media` on RSS-sourced posts)
are explicit `None`/`[]`/`0` rather than omitted, so downstream code can
safely do `post["engagement"]["replies"]` on any record without a
`KeyError`.

```json
{
  "post_id": "...",
  "author_handle": "...",
  "author_display_name": "...",
  "author_id": "...",
  "created_at": "...",
  "text_html": "<p>...</p>",
  "text_plain": "...",
  "url": "...",
  "topic": "cjp",
  "matched_variant": "chief justice pakistan",
  "topic_score": 0.62,
  "media": [
    {"type": "video", "url": "...", "duration": 12.4, "width": 1280, "height": 720}
  ],
  "engagement": {"replies": 0, "reblogs": 0, "favourites": 0},
  "source": "truthbrush",
  "collected_at": "..."
}
```

`engagement.replies` is a **count only** — the actual reply content isn't
fetched (no code path here calls `truthbrush`'s thread/context endpoints).
If reply-level text/sentiment/authorship is needed downstream, that's a
separate collection path to scope deliberately (it would meaningfully
multiply request volume and rate-limit exposure), not something bolted on
here.

## Wiring into the existing pipeline

- `run_summary` returned by `run_collection()` matches the shape of your
  `twitter_pipeline_runs` / `pinterest_pipeline_runs` tables (`posts_total`
  instead of `tweets_new`/`tweets_seen`, but same intent) — insert it via
  `database.fetch_posts` or your existing DB module instead of relying on
  the JSON log files.
- `text_html` is kept alongside a stripped `text_plain` field so you don't
  need to add a BeautifulSoup dependency just for this collector, but feel
  free to swap in your existing HTML-cleaning util if you have one.
- Video URLs are direct download links (`media[].url`); downloading and
  storing the actual video files isn't done here — add that step if your
  pipeline needs local copies rather than just links.

## Getting blocked by Cloudflare?

See `CLOUDFLARE_BYPASS.md` in this folder. Currently only the Cloudflare
WARP proxy profile is actually implemented in `docker-compose.yml` —
`docker compose --profile warp up --build`, no code changes needed. (An
earlier revision of this doc also described a Botasaurus + Xvfb
real-browser fallback profile; that service doesn't currently exist in
`docker-compose.yml`, so that command is a no-op until it's built. See
`CLOUDFLARE_BYPASS.md` for other options if WARP alone doesn't clear the
block.)

## Known limitations

- The zero-result-first-page short-circuit in `search_variant()` means a
  topic with genuinely no hits fails fast rather than retrying — useful for
  not wasting requests on `cjp`/`kpsc scam`-type niche terms, but check
  `logs/run_summary_*.json`'s `per_topic_counts` if a topic you expect
  data on comes back at 0.
- `truthbrush`'s `search()` offset/pagination behavior isn't officially
  documented (reverse-engineered), so very deep pagination (past ~5 pages)
  may behave inconsistently — `MAX_PAGES_PER_VARIANT` is capped at 5 for
  that reason.
