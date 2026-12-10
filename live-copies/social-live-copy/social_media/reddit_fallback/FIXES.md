# What was fixed

Based on analyzing the run log you shared, here's everything that was wrong
and what changed.

## 0a. Disconnected scripts: `yars_schema.py` and `rss_client.py` never ran
Both files existed but were never imported by `main.py` or `collector.py` -
they were dead code you'd have to run by hand as separate scripts to get
any value from. Now:
- `collectors/collector.py` imports `core.yars_schema.normalize()` and runs
  every post - from BOTH the primary search.rss fetch and the fallback
  below - through it, so every saved post has one consistent schema
  (`id`, `platform`, `title`, `body`, `url`, `author`, `source`,
  `scrapedAt`→renamed `collected_at`) regardless of which source it came
  from.
- `collectors/collector.py` also now imports `sources.rss_client.RedditRSSClient`
  and instantiates it once in `YARSCollector.__init__`. In
  `collect_keyword()`, if the primary `search.rss` fetch returns zero posts
  for a keyword (rate-limited, no matches, etc.), the collector
  automatically falls back to `RedditRSSClient.search()` against a
  keyword-mapped subreddit before giving up. One `python main.py` run now
  drives both paths automatically - nothing needs to be run manually.

## 0b. `save_posts()` overwrote history instead of merging
`collectors/collector.py`'s `save_posts(self, keyword, posts)` wrote
`json.dump(posts, ...)` straight over the existing `output/<keyword>.json`
every run, so any post collected in a previous run that didn't reappear in
this run's results (e.g. it scrolled off Reddit's RSS window) was silently
deleted.

Fixed: `save_posts()` now reads the existing file (if any), merges this
run's posts into it keyed by `id` (falling back to `url`/`link`/`title` if
an entry is missing an id), and writes the deduplicated union back. The
value it returns is now the count of genuinely NEW posts this run (not
re-fetched duplicates), which `collect_keyword()`'s `collected` /
`stale_no_new_data` / `failed` status now reflects more accurately than
before.

## 1. No logging - only `print()`
Nothing was ever saved anywhere; if a run failed overnight, that output was
gone. Added `utils/logger.py`: every run now writes a full timestamped log
file to `logs/yars_run_<timestamp>.log` (plus `logs/latest.log`, a copy of
the most recent run for convenience) AND still prints to the console like
before. `main.py` and `collectors/collector.py` now use `logging.getLogger`
instead of `print()`. A structured `logs/last_run_summary.json` is also
written each run, with per-keyword status - easier to diff runs than
parsing the text log.

## 2. Missing `requests` dependency
`collectors/collector.py` imports `requests` directly, but it was never
listed in `requirements.txt` - only `feedparser`, `fastapi`, `uvicorn`,
`pandas` were. It happened to work for you because `requests` was already
installed from something else. A clean `pip install -r requirements.txt`
on a fresh machine would have crashed with `ModuleNotFoundError`. Fixed.

## 3. `terror attack` / `security incident` collected 0 posts - root cause
Your run log showed both keywords hit a 429 and immediately gave up:
```
[WARN] 429 RATE LIMITED -> sleeping 15s
[WARN] No RSS entries from source
```
The old code slept once after a 429 and then returned `[]` for that URL -
no retry. `fetch_rss()` now retries up to 2 times with increasing backoff
(15s, then 30s) before giving up, since Reddit's RSS 429s are usually a
short cooldown, not a hard block.

## 4. Silent stale output files
`save_posts()` only writes a file when there ARE new posts - so a
rate-limited keyword's OLD output file from a previous run just sits there
untouched, with nothing telling you it wasn't actually refreshed. This is
likely why your `output/terror_attack.json` and `output/security_incident.json`
have content even though this run collected 0 for both.

Fixed: `collect_keyword()` now checks whether an output file already
existed before the run, and tags each keyword's result as one of:
- `collected` - fresh data saved this run
- `stale_no_new_data` - 0 new posts this run, but an old file is still there
- `failed` - 0 posts and no prior file either

`main.py`'s final summary now explicitly lists which keywords are stale, so
you never mistake old data for a successful refresh again.

## 5. Deprecated `datetime.utcnow()`
Python 3.12+ deprecates `datetime.utcnow()` (you're on 3.14). Replaced with
`datetime.now(timezone.utc)` in `collectors/collector.py` and
`core/yars_schema.py`.

## 6. Dead code cleaned up
`sources/rss_client.py` and `core/yars_schema.py` aren't imported by
`main.py` at all today (`collectors/collector.py` does its own RSS
fetching against reddit's `/search.rss` endpoint). Left in place since they
might be used later, but converted to `logging` and documented with a note
explaining they're currently unused, so nobody's confused about which code
path is actually running.

## Verified
Ran the full pipeline against mocked network responses covering all four
outcomes (success, retry-then-success, permanent-429-with-no-prior-file,
permanent-429-with-a-stale-prior-file) - all four are now labeled and
logged correctly, and `main.py` runs start-to-finish without crashing.
