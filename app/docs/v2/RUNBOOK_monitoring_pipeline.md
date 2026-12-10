# Runbook: Monitoring pipeline (Social + News) on Chaisvr

Written 08/12/2026. Applies to the compose project `fc-shadow` (UI http://192.168.200.15:8301/). No secrets in this file.

## What feeds the two dashboards

| Dashboard | Backend | Reads | Written by |
|---|---|---|---|
| Social Monitoring (`/monitoring/social`, self-hosted build at `/social-app/`) | `backend/socialmon_backend` at `/api/socialmon/api/...` | landing_social: `platform_log_entries` (partitioned), `platform_log_files`, `scraper_runs`, per-platform `*_pipeline_run` tables, post tables | the social crawlers in `fc-shadow-social-1` (`social_media/main12.py` starts one subprocess per platform) |
| News Monitoring (`/monitoring/news/*`) | `backend/newsmon_backend` at `/api/newsmon/api/...` | landing_news: `raw.gdelt_pipeline_runs/steps` (GDELT), `raw.pipeline_runs/logs` (SATP), `raw.website_scraper_logs` (Trusted Source) | `fc-shadow-news-1` (gdelt hourly, satp, trusted-sites) |

## Rules the dashboards follow (so numbers match what happened)

- **Day = the data's day, not the run's day.** A GDELT run is shown under the IST day of the hour window it covers (`window_start`). A window processed late (back-fill / catch-up) appears under its own day and is marked `processed_late`.
- **A later success replaces an earlier failure of the same window** (GDELT); earlier failed attempts are kept as `earlier_attempts`, not counted as failures.
- **Trusted Source:** each site counts once per run by its **last** `SITE ... status=` line (so a retry that passed is a pass). `PARTIAL_SUCCESS` shows as success, `BLOCKED` as failed. Articles are credited to the run until the next run starts. Skipped schedule slots arrive as `SLOT MISSED` lines of pipeline `trusted_sources_scheduler` and are listed in `missed_slots` of `/website-scraper/day`; those lines are never counted as runs.
- **Social Logs need three database functions** in landing_social (`ensure_log_partition`, `prune_central_pipeline_logs`, `close_stale_scraper_runs`, SECURITY DEFINER, owner `social_crawl_owner`, EXECUTE for `collector_social`). Source: `collectors/deploy/compose/landing/social_functions.sql`. If Logs go empty again, check these exist and that next month's partition `platform_log_entries_YYYY_MM` exists.

## Deploy a monitoring code change (backend)

The backend image bakes the code; only `backend/data` is mounted.

1. Tag the running image: `docker tag fortress-app-backend:v1 fortress-app-backend:pre-<name>-<ddmm>`.
2. Build a thin overlay (no credentials, no downloads): a Dockerfile `FROM` that backup tag plus `COPY` of only the changed files to `/app/<package>/...`; `docker build -t fortress-app-backend:v1 <dir>`.
3. Recreate only the backend: `docker compose --profile app up -d --no-deps --no-build backend` (from the teamrepo root).
4. Check `/health`, then the pages (Social: Pipelines, Logs, Statistics 24h vs 7d; News: GDELT/SATP/Trusted day views).

**Rollback:** `docker tag fortress-app-backend:pre-<name>-<ddmm> fortress-app-backend:v1`, then step 3.

Tests (offline): `docker cp` `backend/newsmon_backend` and `backend/tests/newsmon` into a scratch dir in the backend container and run `python -m pytest tests/newsmon` there with `PYTHONPATH` set to it.

## Settings changed on 08/12/2026 and how to undo

| Change | Where | Undo |
|---|---|---|
| GDELT `HOURLY_MAX_WINDOWS_PER_RUN=6` | `collectors/deploy/secrets-landing/gdelt.env`, `gdelt.landing.env` | restore `*.orig-before-monfix` (written in place; the news container sees it without restart) |
| `preproc` capped at 40 connections | `processing_open.sh` (runs on every deploy) | `ALTER ROLE preproc CONNECTION LIMIT -1` and remove the loop in the script |
| WARP watchdog | `infra/egress/docker-compose.yml` (`entrypoint` of `warp`) | restore `.orig-before-monfix`, `docker compose -p fortress-egress up -d --no-deps warp` |
| Fake-news social half OFF, inline enrichment OFF | `collectors/deploy/server/news-live.yml` (`FC_SOCIAL_ENABLED`, `FC_ENRICH_INLINE`) | restore `.orig-before-monfix`, recreate service `factcheck` (do NOT turn the social half on while the sessions are copies of live logins) |
| Social: `MAIN12_SKIP_ENRICH=1`, log rotation 200 MB x 3 | `social-live.feeds.yaml`, `social_media/main.py`, `main12.py` | restore `.orig-before-monfix`; takes effect at the next `fc-shadow-social-1` restart |
| Trusted-sites: SLOT MISSED lines, 10-min stale-run sweep, writable HOME | `news-live-copy/website-scraper/backend/{__init__,scheduler}.py` | restore `.orig-before-monfix`; takes effect when trusted-sites restarts |
| Social/SATP indices on `app-os` (faiss hnsw fp16) | local `app-os` indices `social-posts`, `satp-v1`; `processing/tools/create_social_satp_indices_fp16.sh` | `DELETE` the two indices; nothing else changed |

## Social / SATP OpenSearch indices (local app-os, 09/12/2026)

`social-posts` and `satp-v1` are created by `processing/tools/create_social_satp_indices_fp16.sh` (idempotent; `OPENSEARCH_URL`, `OPENSEARCH_USER`, `OPENSEARCH_PASSWORD` from the environment, never on the command line). Fields are the team bundle's (`opensearch-test/opensearch-deployment-bundle/scripts/20-create-social-satp-indices.sh`); only the vector field differs: faiss hnsw + fp16 instead of `on_disk` 16x, because on OpenSearch 2.19.1 `on_disk` 16x returns flat 0.001 kNN scores (recall 31/50, `full-articles-v1` too). Switch back to the bundle script after `app-os` moves to 3.x.
- Scope controls in `indexer/social_satp.py` (env, both optional): `SOCIAL_TABLES=a,b` (only those tables; unknown names refused) and `INDEX_ONLY=social|satp`. A time-capped run: `timeout -s INT -k 40 <seconds> docker run ... python -m indexer.social_satp` (SIGINT stops it cleanly; the per-table checkpoint in `fc-preproc_indexer-state` resumes it). The image `fortress/appside:dev` now carries the scoped loader (a thin `COPY` layer on the old image, built with `--network=none`: the full Dockerfile cannot rebuild offline because its pip layer is not cached). Rollback: `docker tag fortress/appside:pre-scope-20261209 fortress/appside:dev`. `processing/jobs/index_social_satp.sh` now passes `SOCIAL_TABLES` (default the app's 10 tables) and `INDEX_ONLY` (backup `index_social_satp.sh.orig-before-scope`); the `index-social-satp` feed stays `enabled: false` until the backfill is finished.
- Checked end to end 09/12/2026: `search_satp` with the real embedder and reranker (`http://192.168.200.22:11451/v1/rerank`, model `bge-reranker`, no key): relevant hits at 0.38-0.99, an off-topic query returns none (0.05 floor), date scope and exclusions work.
- First capped run 09/12/2026: social ~170 docs/s (stored vectors reused), SATP ~100 docs/s (embedded); empty-text rows are skipped on purpose (e.g. telegram 31 of 3,585).
- Known app limit: the Social filtered vector query over-fetches k = 8 x size and filters afterwards, so small platforms (pinterest, twitter, youtube videos) get 0-3 vector hits as the index grows; BM25 covers them.
- The index may only hold the 10 platforms the app knows (`social_media_service/.../domain/platforms.py`): a hit from any other table makes an unfiltered search raise `DependencyError`. The vendored loader indexes 22 tables, so for a sample or backfill restrict it to those tables.
- Sample runs write at most K new docs per table through a small driver (the vendored script has no `--limit`) with a throwaway checkpoint, so the real resume state is untouched. Re-runs are safe: ids are `table:pk` / `<doc_type>-<id>` and existing ids are skipped.
- Checks used: the app's own `build_bm25_query` / `build_vector_query` / `parse_search_hits`, the SATP adapter's query bodies, the Social summarizer `_index_lane` (read-only `app_reader`, Postgres row fetch stubbed), recall against exact cosine.
- Memory: about 2.3 KB native kNN memory per fp16 doc, so ~1 GB for ~443k docs against a ~2 GB cache cap (`knn.memory.circuit_breaker.limit` 50%). The loader stops writing if the breaker trips.
- Native kNN filter (09/12/2026): `SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER=true` in the app env puts the platform/date filter inside the kNN clause; only valid on a faiss/lucene index (the local `app-os`), never on the live nmslib one. Default off. See `docs/v2/PROPOSAL_social_filtered_knn.md`.
- Shadow chat test (09/12/2026): unified chat is enabled in the shadow `backend/.env` (`UNIFIED_CHAT_ENABLED`, `UNIFIED_CHAT_HYBRID_ENABLED`, `UNIFIED_CHAT_WORKERS=1`); recreate with `docker compose --profile app up -d --no-deps --force-recreate backend`. News answers cite SATP records from `satp-v1`.
- `app_service` password: it is used by the shadow backend (including its ADS-B URL), and also by a client on the app host side through the DB gateway. Change it only together with the new `collectors/deploy/secrets-landing/app-service.env` on that host; a one-sided change locks that client out (tried and rolled back 09/12/2026).
- Mapping alignment (09/12/2026): the create script now also has `engagement_available`, `engagement.forwards` (Social) and `source_id` as keyword, `title.raw` (SATP), as on the live cluster. To change a mapping on an indexed index: create `<name>-tmp` with the script (`SOCIAL_INDEX`/`SATP_INDEX` override the names), `_reindex` into it, compare counts, delete the original, recreate the real name, `_reindex` back, delete the tmp. The checkpoint stays valid because document ids do not change; no re-embedding.
- Backfill (09/12/2026): run Social first (`INDEX_ONLY=social`), then SATP (`INDEX_ONLY=satp`), each under `timeout -s INT -k 40 <seconds>`; resumable from the real checkpoint. Progress: `_count` on both indices. Keep the `index-social-satp` feed `enabled: false` until the owner turns the schedule on.
- Backfill result (09/12/2026): `social-posts` 105,236 docs, `satp-v1` 338,874 docs (= source count; events 2000-03-07 to 2026-12-08), both green, kNN graph memory 0.87 GB of ~2.1 GB, heap 29%, no breaker trips. Recall@10 vs exact: social 79/80; SATP 61/80 at default ef_search (faiss reads ef_search from the query's `method_parameters`, not the index setting): 76/80 at `ef_search` 800. Open decision: send `method_parameters.ef_search` from the SATP adapter, or re-create `satp-v1` with a higher mapping `ef_search` (via `_reindex`, no re-embedding).
- Undo: `DELETE /social-posts` and `DELETE /satp-v1` (they hold only indexed copies of landing data).

## Production hand-off to a new server (10/12/2026)

Full procedure: `deploy/PROD_DEPLOY.md`. What was changed in the repo for it (all idempotent, safe on Chaisvr; backups next to the files as `*.orig-before-prod` or in the session scratch):

| Change | Files | Undo |
|---|---|---|
| `/lib/` anchored; `*.orig*`, `*.rej`, feedback exports, `*.json.gz`, model weights ignored; small model assets re-included | `.gitignore`, `collectors/.gitignore` | restore the previous file |
| Build context no longer takes secrets folders, backups, `_export`, `external` (root `.env` stays: Vite reads `VITE_*`) | `.dockerignore` | restore |
| No literal source-DB login; reads `LINKEDIN_GAP_SRC_*` | `backend/app/ingestion/migrate_linkedin_gap.py` | `.orig-before-prod` |
| Index create script has no production fallback: `OS_URL` / `OPENSEARCH_URL` must be set (`preproc.yml` sets it) | `appside/vendor/10-create-full-article-index.sh` | `.orig-before-prod` |
| `env_collect.py` also collects `sql_exporter.yml`, `app-fortress/.state.json`; skips `_export` | `deploy/env_collect.py` | restore |
| `stack.sh`: part `dbgate` (after `wire`), `wire` creates the `preproc` role when missing | `deploy/stack.sh`, `deploy/fresh_db_roles.sh` | remove the lines; a running Chaisvr is not affected unless you run `stack.sh up` / `down` |
| New: `preflight.sh`, `siblings.sh`, `export_repo.py`, `make_prod_zip.py`, `PROD_DEPLOY.md` | `deploy/` | delete |
| `DRY_RUN=1 stack.sh up` runs no role/grant script any more (wire, processing, preproc, evg, factcheck print `[dry-run]`); gtm prints its venv plan | `deploy/stack.sh` | restore |
| Export scrubs production DB passwords (`user:PASS@`, `Password:` comments) and secret keys in crawler config `.json`; the originals ride in the zip | `deploy/export_repo.py`, `deploy/make_prod_zip.py` | n/a |

Build the hand-off (on the server that has the live files): `python3 deploy/export_repo.py --root ~/fortress-v2 --out ~/fortress-v2/_export/Crawler_Preprocessing` (clean snapshot + manifest; review `<out>.manifest.tsv`),
then `python3 deploy/make_prod_zip.py --root ~/fortress-v2 --out ~/fortress-v2/_move/prod-handoff` (plain zips, mode 600, in a mode-700 folder; keep them private, delete after the install).
Nothing is pushed by these scripts. The old repo history is not reused: it is shallow, holds an old committed `backend/.env` and user feedback data.

## Do not
Touch the tower (10.10.180.68) or its containers; run the fake-news social scrapers on copied sessions; rewind the GDELT checkpoint or back-fill in bulk without the owner's OK; connect to the production databases. See `HANDOFF_TO_CHAISVR_SESSION_20261208.md`.
