# Trusted Sources Scraper — Teammate Technical Handoff Report

> **Generated:** 2026-11-30 05:31:01 UTC | **Latest Completed Run:** `#792` (`39b0fd8c`, `2026-11-30 06:00 IST`) | **Companion Excel Workbook:** [`TEAMMATE_FAILING_WEBSITES_HANDOFF.xlsx`](./TEAMMATE_FAILING_WEBSITES_HANDOFF.xlsx)

---

## 1. Before vs. After Architecture & Production Performance

| Dimension | Before (Legacy Flat Queue, `#781–#784`) | After (6-Batch Smart Engine, `#788–#792`) | Measured Impact (`#792` vs. `#784`) |
|---|---|---|---|
| **Execution Model** | Single flat queue, 3 workers, flat `600s` timeout per site | Dynamic **6-Batch tiered pools** (`60s` to `600s` + cooperative `soft_stop`) | Tail failures no longer stall fast newsrooms |
| **Wall-Clock Duration** | `6h 51m 23s` avg (`#783`: `7h 12m 8s`, `#784`: `6h 30m 38s`) | `1h 50m 07s` avg (`#792`: **`1h 56m 31s`**) | **`-70.2%` faster** (~3.4x speedup) |
| **Failed Websites (Total)** | `90–96` failed per run (up to `38%` portfolio failure) | `18–22` total (`#792`: **`22`** = `5` actionable + `17` Cat F) | **`-94.4%` actionable failure reduction** |
| **Deduplication & DB Writes** | Unconditional `CrawledURL` updates (`duplicates_skipped = 0`) | SHA-256 `content_hash` + `url_hash` + 24h discovery-refresh gate | **`19,771` duplicates skipped** cleanly in `#792` |
| **Budget Timeout Handling** | `FuturesTimeoutError` discarded partial work or hung threads | Cooperative `soft_stop_s` + 5-article micro-commits → `PARTIAL_SUCCESS` | Preserves extracted articles without DB stalls |
| **Error Transparency** | Seed errors masked as `EMPTY` (`37–38` sites) | Typed `failure_class` (`CF_BLOCK`, `HTTP_403`, `HTTP_429`, `HARD_TIMEOUT`, etc.) + plain-English `reason_summary` | Actionable vs. isolated sites clearly separated |

### Recent Run Ledger (`#783–#792`)

| Run # | Short UUID | Started (IST) | Architecture | Duration | Collected | Empty | Actionable Failed | Cat F Isolated | Total Failed/Blk | New | Updated | Duplicates Skipped |
|---:|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 783 | `ddcdcf16` | 2026-11-27 06:00 IST | Legacy Flat (600s / 3w) | 7h 12m 08s | 118 | 38 | 96 | 0 | 96 | 1,585 | 0 | 16,001 |
| 784 | `2d6cbad1` | 2026-11-27 14:00 IST | Legacy Flat (600s / 3w) | 6h 30m 38s | 125 | 37 | 90 | 0 | 90 | 2,501 | 0 | 13,456 |
| 785 | `0c44d605` | 2026-11-27 22:00 IST | 6-Batch Smart Engine | 1h 58m 51s | 84 | 148 | 8 | 12 | 20 | 1,213 | 90 | 22,521 |
| 786 | `d5a93a41` | 2026-11-28 06:00 IST | 6-Batch Smart Engine | 2h 04m 26s | 81 | 145 | 14 | 12 | 26 | 613 | 92 | 22,393 |
| 787 | `3f212faa` | 2026-11-28 14:00 IST | 6-Batch Smart Engine | 1h 55m 21s | 81 | 148 | 11 | 12 | 23 | 1,289 | 72 | 21,882 |
| 788 | `4cc8ea0b` | 2026-11-28 22:00 IST | 6-Batch Smart Engine | 1h 51m 13s | 71 | 162 | 3 | 16 | 19 | 969 | 29 | 21,738 |
| 789 | `da60836e` | 2026-11-29 06:00 IST | 6-Batch Smart Engine | 1h 52m 37s | 75 | 157 | 3 | 17 | 20 | 587 | 170 | 19,775 |
| 790 | `67d2ecd8` | 2026-11-29 14:00 IST | 6-Batch Smart Engine | 1h 45m 48s | 87 | 147 | 1 | 17 | 18 | 1,244 | 56 | 20,372 |
| 791 | `1fc1f850` | 2026-11-29 22:00 IST | 6-Batch Smart Engine | 1h 44m 29s | 69 | 164 | 3 | 16 | 19 | 1,012 | 19 | 21,003 |
| 792 | `39b0fd8c` | 2026-11-30 06:00 IST | 6-Batch Smart Engine | 1h 56m 31s | 75 | 155 | 5 | 17 | 22 | 507 | 154 | 19,771 |

### Latest Run (`#792`) Batch 1–6 Breakdown

| Batch | Name | Cat(s) | Timeout / Soft Stop | Concurrency | Retry Policy | Sites | Collected | Empty | Failed/Blk | New | Updated | Duplicates | Wall Time |
|---:|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| B1 | Batch 1: Fast Core | A | 120s / 100s | 8 | max 2 (5s/10s transient only) | 42 | 19 | 23 | 0 | 114 | 19 | 220 | 6m 38s |
| B2 | Batch 2: Normal Core | B | 240s / 210s | 6 | max 2 (5s/15s transient only) | 42 | 16 | 24 | 2 | 174 | 78 | 297 | 13m 32s |
| B3 | Batch 3: Slow & Heavy Tail | C+D | 600s / 560s | 4 | max 1 (15s/20s transient only) | 39 | 8 | 30 | 1 | 37 | 3 | 778 | 39m 33s |
| B4 | Batch 4: Clean Empty Sweep | G | 90s / 75s | 6 | 0 retries on clean EMPTY | 15 | 1 | 14 | 0 | 1 | 0 | 10 | 1m 38s |
| B5 | Batch 5: Blocked / Dead Fail-Fast | F | 60s / 50s | 4 | 0 retries (fail-fast) | 17 | 0 | 0 | 17 | 0 | 0 | 0 | 2m 35s |
| B6 | Batch 6: Unstable / Bounded Triage | E | 300s / 260s | 5 | max 2 (10s/20s exp backoff) | 97 | 31 | 64 | 2 | 222 | 8 | 1152 | 52m 28s |

**Active Config Optimizations (`config/urls.json`):** `252` enabled sites · `33` repaired seed URLs · `46` upgraded/overridden adapters · `7` custom `ssl_mode` fixes · `6` Playwright SPA configs · `17` isolated in Cat F (`60s`).

---

## 2. Codebase & Configuration Architecture Map

### How Dynamic Config Reload Works (Zero Service Restart Needed)
- **[`config/urls.json`](./config/urls.json)** is read dynamically from disk in three key places:
  1. [`backend/services/trusted_sources_config.py`](./backend/services/trusted_sources_config.py) (`load_sources()`) reads `config/urls.json` under a thread lock at dispatch time.
  2. [`backend/site_policy.py`](./backend/site_policy.py) (`_reload_if_needed()`) checks `os.stat(config/urls.json).st_mtime` and hot-reloads `ssl_mode`, `render_mode` (`http` vs `playwright`), `access_status`, `network_flag`, and category tier fields without restarting Uvicorn.
  3. [`backend/adapters/registry.py`](./backend/adapters/registry.py) (`_load_all_specs_with_source()`) re-reads `config/site_adapters/*.json` (20 adapter spec files) and merges `adapter`, `adapter_override`, and `feed_url` fields from `config/urls.json` on every domain lookup.
- **When a restart IS required:** Edits to `.py` files (`queue_manager.py`, `dispatch.py`, `crawler.py`, `transport.py`, etc.) or `frontend/src/` builds wait — note FastAPI serves `static/` dynamically from disk once `vite build` runs, whereas Python worker edits require restarting `website-scraper.service` between scheduled 8-hour runs.

### Core Files Reference
| File | Responsibility |
|---|---|
| [`config/urls.json`](./config/urls.json) | Source of truth for all 252 websites (`id`, `url`, `category` A–G, `batch_num`, `adapter`, `adapter_override`, `feed_url`, `ssl_mode`, `render_mode`, `access_status`). |
| [`config/site_adapters/`](./config/site_adapters) | 20 JSON adapter definitions mapping bare domains to `wordpress`, `feed`, `quintype`, `declarative` CSS selectors, or `bespoke` Python classes. |
| [`backend/services/execution_config.py`](./backend/services/execution_config.py) | Centralizes connect/read timeouts (`10s`/`25s`, discovery `4s`/`10s`), retry limits (max `3`), exponential backoff, `600s` checkpoints, and DB session cap (`<=20`). |
| [`backend/failure_classifier.py`](./backend/failure_classifier.py) | Defines `BATCH_EXECUTION_TIERS` (Batches 1–6), `TIER_BY_CATEGORY`, `classify_failure_code()`, `resolve_site_tier()`, `extract_applied_optimizations()`, and `build_human_reason_summary()`. |
| [`backend/queue_manager.py`](./backend/queue_manager.py) | Batch-wise `ThreadPoolExecutor` orchestrator; enforces per-site hard/soft timeouts, `20`-link depth-`1` generic fallback cap, and retries only transient codes in non-Cat-F tiers. |
| [`backend/adapters/dispatch.py`](./backend/adapters/dispatch.py) | `try_adapter_crawl()` runner: normalizes timezone cutoffs, commits in 5-article micro-batches, updates cursors, and classifies adapter outcomes (`inserted`, `updated`, `duplicates`). |
| [`backend/adapters/registry.py`](./backend/adapters/registry.py) | Dynamically resolves bare domain -> `SiteAdapter` (`wordpress`, `quintype`, `feed`, `declarative`, `bespoke`, or `generic`) from disk on every lookup. |
| [`backend/adapters/platforms/feed.py`](./backend/adapters/platforms/feed.py) | `FeedAdapter`: RSS/Atom + XML sitemap discovery, threaded article fetch, RSS `<description>`/`<content:encoded>` fallback on HTTP fetch errors, and root sitemap skip when `feed_urls` succeed. |
| [`backend/adapters/transport.py`](./backend/adapters/transport.py) | `curl_cffi` TLS impersonation (`chrome124` with `safari184` fallback on `403`), exponential backoff on `403/429/5xx`, and dynamic `get_ssl_mode()` support. |
| [`backend/crawler.py`](./backend/crawler.py) | Generic pipeline fetcher + `analyze_page()` extractor: checks `robots.txt`, handles Playwright rendering, applies `ssl_mode` (`strict`/`relaxed`/`http1`/`http_fallback`), and detects `CF_BLOCK`/`403`/`404` pages via `is_error_page()`. |
| [`backend/site_policy.py`](./backend/site_policy.py) | Thread-safe mtime-cached loader for `config/urls.json` plus bounded Chromium Playwright renderer (`fetch_rendered_html_playwright()`, max 2 concurrent Chromium contexts). |
| [`backend/article_upsert.py`](./backend/article_upsert.py) | Canonical URL/content SHA-256 hashing (`compute_url_hash()`, `compute_article_content_hash()`), 24h discovery-refresh gating (`should_recheck_discovered_url()`), and `upsert_crawled_article()` (`inserted` / `updated` / `skipped_unchanged`). |

---

## 3. Actionable Failing Websites — Teammate Priority Queue (Group A)

In latest completed run **`#792` (`39b0fd8c`)**, only **5** websites outside Batch 5 (`Cat F`) failed, plus **2** additional intermittent website(s) across the last `5` runs (`#788–#792`).

| ID | Website | Domain | Seed URL | Adapter / Render / SSL | Batch (Timeout) | Latest `#792` | 5-Run Fails | Failure Class | Dur | Reason Summary | Recommended Fix Path |
|---:|---|---|---|---|---|---|---:|---|---:|---|---|
| 223 | Myanmar Now | `myanmar-now.org` | https://myanmar-now.org/en/ | `feed` / `http` / `strict` | B6 Cat E (300s) | `FAILED` | 5/5 | `HTTP_429` | 26s | Rate limited (HTTP 429) — bounded backoff applied. | Upstream HTTP 429 rate limit — throttle fetch concurrency / add request_delay_seconds (1.5-3.0s) or proxy egress. |
| 17 | News Live TV | `newslivetv.com` | https://newslivetv.com/ | `wordpress` / `http` / `strict` | B2 Cat B (240s) | `FAILED` | 2/5 | `HTTP_403` | 0s | HTTP 403 Access Forbidden — isolated fail-fast at 240s. | Blocked by robots.txt Disallow policy — inspect whether API/RSS endpoint is permitted or retain in Cat F 60s isolation. |
| 55 | northeast live tv | `northeastlivetv.com` | https://northeastlivetv.com/ | `wordpress` / `http` / `strict` | B2 Cat B (240s) | `FAILED` | 2/5 | `HTTP_403` | 2s | HTTP 403 Access Forbidden — isolated fail-fast at 240s. | Blocked by robots.txt Disallow policy — inspect whether API/RSS endpoint is permitted or retain in Cat F 60s isolation. |
| 249 | World Sikh Organization Canada | `worldsikh.org` | https://www.worldsikh.org/press_releases | `generic` / `playwright` / `strict` | B3 Cat D (600s) | `FAILED` | 2/5 | `CF_BLOCK` | 13s | Cloudflare / anti-bot 403 block — isolated at 600s. | Cloudflare block persists under headless Playwright — probe alternate RSS/Atom feeds or proxy; isolate in Cat F if Turnstile-gated. |
| 93 | Mrtv.gov.mm | `mrtv.gov.mm` | https://www.mrtv.gov.mm/mm | `generic` / `http` / `relaxed` | B6 Cat E (300s) | `FAILED` | 1/5 | `HARD_TIMEOUT` | 303s | Exceeded 303s time limit — bounded fail-safe stopped. | Generic pipeline exceeded budget — inspect HTML structure and assign feed/wordpress/declarative adapter, or move to Cat C (360s) / Playwright. |
| 210 | bubushahi.com | `bubushahi.com` | https://www.bubushahi.com | `declarative` / `http` / `strict` | B2 Cat B (240s) | `PARTIAL_SUCCESS` | 2/5 | `PARTIAL_SUCCESS` | 210s | Soft-stopped at 210s after saving 15 article(s). | Run PYTHONPATH=. .venv/bin/python tools/verify_site.py <domain> to inspect discovery & extraction path. |
| 26 | ISW | `understandingwar.org` | https://understandingwar.org | `wordpress` / `http` / `strict` | B1 Cat A (120s) | `SUCCESS` | 1/5 | `HTTP_403` | 9s | Collected cleanly (1 new). | WP REST /wp-json/ returned 403 WAF block — test /feed/ via FeedAdapter (curl_cffi chrome124/safari184) or switch to declarative/generic. |

---

## 4. Isolated Blocked / Dead Websites — Batch 5 / Cat F (Group B)

All **17** sites below are isolated in **Batch 5 (`Cat F`, `60s` timeout, `0` retries)** so permanent Cloudflare blocks, HTTP 403 WAFs, `robots.txt` disallows, and unreachable/dead origins cannot slow down active batches:

| ID | Domain | Adapter | Latest `#792` | 5-Run Fails | Failure Class | Dur | Triage Category | Reason Summary | Recommended Action |
|---:|---|---|---|---:|---|---:|---|---|---|
| 41 | `bdmilitary.com` | `wordpress` | `FAILED` | 5/5 | `CONNECTION_ERROR` | 3s | Broken API / Maintenance / Transport | Non-JSON response from https://www.bdmilitary.com/wp-json/wp/v2/posts: Expecting value: line 1 column 1 (char 0) | Endpoint returned HTML instead of WP JSON — verify /wp-json/wp/v2/posts live or switch to feed/declarative adapter. |
| 162 | `mima.gov.my` | `wordpress` | `FAILED` | 5/5 | `CONNECTION_ERROR` | 5s | Broken API / Maintenance / Transport | HTTP 401 for https://www.mima.gov.my/wp-json/wp/v2/posts?per_page=100&page=1&orderby=date&order=desc&after=2026-11-27T04%3A08%3A01 | WordPress REST returned 401 rest_login_required — site disabled/restricted WP JSON API; inspect homepage or keep isolated. |
| 100 | `energymin.gov.lk` | `wordpress` | `FAILED` | 5/5 | `HARD_TIMEOUT` | 112s | Dead Origin / Unreachable / 404 | Exceeded 112s time limit — bounded fail-safe stopped. | Timed out inside 60s fail-fast isolation — verify TCP reachability from server IP; retain Cat F or decommission if dead. |
| 96 | `news.navy.lk` | `declarative` | `FAILED` | 5/5 | `HTTP_404` | 7s | Dead Origin / Unreachable / 404 | Seed URL returned HTTP 404 Not Found — isolated at 60s. | Seed URL returned HTTP 404 — locate current news/press URL on site and update 'url' in config/urls.json (or decommission). |
| 132 | `thepeninsula.org` | `generic` | `FAILED` | 5/5 | `HARD_TIMEOUT` | 64s | Dead Origin / Unreachable / 404 | Exceeded 67s time limit — bounded fail-safe stopped. | Timed out inside 60s fail-fast isolation — verify TCP reachability from server IP; retain Cat F or decommission if dead. |
| 134 | `vifindia.org` | `generic` | `FAILED` | 5/5 | `HARD_TIMEOUT` | 64s | Dead Origin / Unreachable / 404 | Exceeded 64s time limit — bounded fail-safe stopped. | Timed out inside 60s fail-fast isolation — verify TCP reachability from server IP; retain Cat F or decommission if dead. |
| 168 | `mnd.gov.tw` | `feed` | `FAILED` | 5/5 | `HTTP_403` | 2s | Robots Policy Restricted | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | Blocked by robots.txt Disallow policy — inspect whether API/RSS endpoint is permitted or retain in Cat F 60s isolation. |
| 155 | `ajouronline.com` | `generic` | `FAILED` | 5/5 | `HTTP_403` | 30s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 69 | `bakerinstitute.org` | `feed` | `FAILED` | 5/5 | `CF_BLOCK` | 9s | WAF / Cloudflare / Egress Block | Cloudflare / anti-bot 403 block — isolated at 60s. | Cloudflare TLS/JS block — probe /feed/ or /wp-json/, or test render_mode='playwright'; keep Cat F if Turnstile-gated. |
| 92 | `bangladesh.un.org` | `bespoke:bangladesh.un.org` | `FAILED` | 5/5 | `HTTP_403` | 19s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 105 | `dailynews.lk` | `declarative` | `FAILED` | 5/5 | `HTTP_403` | 26s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 118 | `en.sun.mv` | `feed` | `FAILED` | 5/5 | `CF_BLOCK` | 4s | WAF / Cloudflare / Egress Block | Cloudflare / anti-bot 403 block — isolated at 60s. | Cloudflare TLS/JS block — probe /feed/ or /wp-json/, or test render_mode='playwright'; keep Cat F if Turnstile-gated. |
| 111 | `foreign.gov.mv` | `declarative` | `FAILED` | 5/5 | `HTTP_403` | 26s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 7 | `mizzima.com` | `generic` | `FAILED` | 5/5 | `HTTP_403` | 16s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 131 | `mndf.gov.mv` | `declarative` | `FAILED` | 5/5 | `HTTP_403` | 26s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 130 | `tourism.gov.mv` | `declarative` | `FAILED` | 5/5 | `HTTP_403` | 28s | WAF / Cloudflare / Egress Block | HTTP 403 Access Forbidden — isolated fail-fast at 60s. | HTTP 403 WAF/origin block — probe RSS/WP JSON via tools/verify_site.py; retain in Cat F if server IP permanently blocked. |
| 172 | `taipeitimes.com` | `feed` | `FAILED` | 3/5 | `CONNECTION_ERROR` | 83s | Broken API / Maintenance / Transport | 9 page(s) failed during crawl. | Connection/SSL error under strict TLS — test ssl_mode='http1' or 'relaxed' via tools/verify_site.py. |

---

## 5. Safe Teammate Testing Workflow (Zero Production Interference)

1. **Verify one site in isolation without touching scheduled jobs:**
   ```bash
   cd /home/pazil/website-scraper
   PYTHONPATH=. .venv/bin/python tools/verify_site.py <domain> --keyword government
   ```
2. **Check adapter resolution and active `urls.json` policy:**
   ```bash
   PYTHONPATH=. .venv/bin/python -c "from backend.adapters.registry import get_adapter_info_for_domain; from backend.site_policy import get_site_policy; print(get_adapter_info_for_domain('<domain>')); print(get_site_policy('<domain>'))"
   ```
3. **After validating a fix:** Update `config/urls.json` (`category` / `batch_num` / `url` / `feed_url` / `adapter` / `ssl_mode` / `render_mode`) or `config/site_adapters/*.json`. Both reload automatically from disk on the next 8-hour run—do **not** restart `website-scraper.service` while `pipeline_runs.status = 'RUNNING'`.
4. **Run automated tests before merging `.py` changes:**
   ```bash
   KS_SKIP_AUTO_REPORTS=1 PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
   ```
