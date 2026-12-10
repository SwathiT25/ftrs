# Continuous monitoring and historical tweet preservation

## What changed

- `python main.py` now revisits configured profile handles and configured post URLs, including known IDs.
- Existing tweets/replies are upserted by tweet ID so metrics and `last_seen_at` refresh instead of silently skipping known rows.
- Profile metadata/counts are refreshed each pass.
- Configured post threads are rescanned for replies when `scrape_replies` is enabled.
- Missing replies are checked individually only after the focal post was found. A row is marked `deleted` only if X explicitly displays a deletion notice. Ambiguous or inaccessible checks are recorded as `unavailable` and retried on later runs.
- Existing tweet/reply rows are never deleted by this crawler. If a previously deleted item is seen again, its availability flag is reset to `available`.
- The additive migration adds `first_seen_at`, `last_seen_at`, `is_deleted`, `deletion_detected_at`, `availability_status`, `last_checked_at`, `missing_since_at`, and `missing_observations`.

## Setup

1. Keep your existing `.env` private. If setting up a new copy, copy `.env.example` to `.env` and fill in credentials.
2. Install dependencies: `pip install -r requirements.txt`.
3. Install Playwright Chromium if needed: `playwright install chromium`.
4. Back up PostgreSQL before changing schema. The crawler also runs the same additive `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migration at startup; the SQL is in `migrations/001_create_x_crawler_tables.sql` for review/manual execution.
5. Test one pass with `python main.py`.
6. Start continuous five-minute monitoring with `python run_scheduler.py`. Stop with Ctrl+C. The scheduler waits for a crawl to finish before starting another, so runs never overlap. If a crawl takes over five minutes, the next pass begins immediately after it completes.

## Important semantics / limits

- `first_seen_at` for pre-existing rows is initialized to the migration time; the crawler cannot infer when it originally scraped records before this feature existed.
- `deletion_detected_at` is when the crawler first observed explicit evidence of deletion, not necessarily the user's exact deletion time.
- X often shows a generic unavailable page rather than an explicit deletion reason. Such cases remain `unavailable`, are not falsely labeled deleted, and are retried.
- Reply collection is bounded by `max_replies_per_post` and page/pagination behavior. Missing replies beyond the current crawl window are individually checked; a generic or failed check does not mark them deleted.
- Profile reply crawling is bounded by `reply_max_posts`, `reply_min_count`, and the per-post reply limit. Increase these only if your access/rate limits and run duration allow it.
- This project uses PostgreSQL (`PG_*` variables). `DB_PATH` does not configure this database connection.


## Database tables

This version creates and uses only two crawler-owned tables: `x_crawler_posts` (posts, replies, reposts and deletion history) and `x_crawler_profiles` (profile snapshots). It does not write to or migrate `twitter_posts`, `twitter_profiles`, or `twitter_pipeline_runs`; existing tables and their records are left untouched.
