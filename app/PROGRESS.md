# Unified pipeline: task tracker

Goal: one repo (`Final_Crawler_rewamp`, branch `feat/unified-pipeline`) runs crawlers → DB → preprocessing → DB, and the unchanged Fortress app
(`Fotress_07122026`) shows the pipeline's data. Test DB: Chaisvr landing Postgres 192.168.200.15:15432.
App URL: http://10.10.180.68:8311/ (login `fortress_test_admin`, password in `deploy/app-fortress/.state.json`).

Legend: ☑ done and verified (dark tick), ☐ pending, ◐ running / partly done. This file is updated as each item completes.
Last updated: 2026-12-08 17:10 IST (tests 28/5/4; chat and social-monitoring findings; report and disk plan written)

---

## 0. Session ownership
The original session (`consolidate-crawler-processing-repo`) was stopped on 2026-12-08 ~17:08 IST. `sharan-53` now owns every item in this file.
Left running by the old session and still owned by the scheduler (`fortress_collect`, PID 4032719): evg-live tick, trending, social translate, social embed.
- Stale duplicate: a manual social-translate sample (PID 4020646, container `upbeat_wilbur`, started 16:41) overlaps the scheduler's own `translate-social` run. Stopping it was blocked by the permission classifier, so it needs the user's OK (or it ends on its own).
- Not ours: PID 1205735 (`python3 run.py --source trusted --mode translate`, cwd `/home/sherya/anjali/Translation`) belongs to someone else's work. Leave it.

## 1. Environment and safety
- ☑ Test DB chosen (Chaisvr landing) and guard added: processing jobs refuse production DB hosts (`processing/jobs/_common.sh`, test ENV-1)
- ☑ Secrets kept out of git (`processing/secrets/`, `backend.env`, `.state.json` gitignored; secret scan clean on committed files)
- ☑ OpenSearch `app-os` restarted on this server (10.10.180.68), now 5 GB limit (was OOM-killed at 4 GB)
- ☑ Docker network pinned (10.231.0.0/24) after the route overlap incident
- ☑ Old EVG tick stopped, replaced by the rewamp tick
- ☑ Disk back under the OpenSearch flood-stage (89%); read-only flags cleared on all three indices
- ☑ Disk headroom plan written (`deploy/RUNBOOK_UNIFIED.md`, "Disk headroom": 106 GB free, about 40-55 GB before OpenSearch blocks writes, full backfill adds about 10-20 GB)

## 2. Code consolidated into this repo
- ☑ Translate service (`processing/translate/service`, image `fortress/translate:dev`, :18048)
- ☑ News translation worker (`processing/translate/worker`)
- ☑ Trending engine vendored (`processing/trending`)
- ☑ GTM vendored (`processing/gtm`)
- ☑ EVG synced with the new hosted-models TME; dynamics runner and GLiNER weights link fixed
- ☑ Social translate/embed wrappers made safe for a non-owner role (skip tables without columns, bounded runs)
- ☑ Scheduler feeds file (`processing/feeds.yaml`) and job wrappers (`processing/jobs/*`)
- ☑ `fortress.sh` single entry point
- ☑ 3 local commits on `feat/unified-pipeline` (no push)
- ☑ Commit the latest changes (secret-scanned, not pushed)
- ☐ Vendor the social lane code from the two social zips: they hold the whole Social Monitoring source (`backend/`, `frontend/`, `social_media/`). NOT needed to run the app here (the Fortress image already serves it, see section 5); only needed so this repo owns that source
- ☑ `index-social-satp` feed is in `feeds.yaml` (disabled until the backfill is wanted; job script `jobs/index_social_satp.sh`)

## 3. App wiring (unchanged Fortress app in Docker)
- ☑ Backend + frontend + mail sink running (`deploy/app-fortress`), `/health` ok
- ☑ Test admin created (`fortress_test_admin`); existing `fotress_admin` untouched
- ☑ OpenSearch TLS/URL settings for all readers (summarizer, social, news) in the env generator
- ☑ Unified-chat tables created (`unified_chat_sessions`, `unified_chat_turns`)
- ☑ Trending read grants applied for `app_service` (`trending/grants_app.sql`)

## 4. Pipelines running
- ☑ GDELT/news index → `full-articles` (314,037 docs; scraped 12-04 → 12-08)
- ☑ EVG live tick every :00/:30 (run 30 ok; window 7 days)
- ☑ Trending engine (2-day sample: 1,758 stories, 12-04 → 12-08)
- ☑ Social language detection (sample, last 6 h + newest 150 rows per table)
- ☑ Social translation (sample)
- ☑ Social embedding sample (embedded for the app's platforms; cap `EMBED_MAX_ROWS_PER_TABLE` now baked into the image)
- ◐ Social/SATP index (local `app-os`, 09/12/2026): `social-posts` / `satp-v1` use a faiss hnsw fp16 vector field (`processing/tools/create_social_satp_indices_fp16.sh`). Capped real run (8.5 min, `indexer.social_satp` with `SOCIAL_TABLES` + `INDEX_ONLY`, real checkpoint in `fc-preproc_indexer-state`): 52,271 social + 24,411 SATP docs; recall vs exact 78-79/80; app query code + Social summarizer lane verified. `fortress/appside:dev` and the job script now scoped; `search_satp` verified with the real reranker. Remaining ~52k social + ~314k SATP rows (resume from the checkpoint; ~1 h); native kNN memory ~1 GB of ~2 GB cap
- ☐ Trusted publication metadata (`trusted-pubmeta`): blocked by news grants
- ☐ News translation (`translate-news` → `gdelt_translated` / `trustedsource_translated`): blocked by news grants
- ☐ GTM takeover (`gtm` feed): waiting for the old supervisor to be stopped
- ◐ All jobs in the `fortress_collect` scheduler: all 10 feeds are defined and the scheduler is running; `trusted-pubmeta`, `translate-news` (DBA grants), `gtm` (old supervisor) and `index-social-satp` (backfill) stay disabled on purpose

## 4b. Stability
- ◐ OpenSearch restarts under load (4 times; 5 GB limit): root cause found 2026-12-08 17:31, the k-NN breaker was a percentage of HOST memory (35% of 31 GB) so it never tripped before the cgroup OOM. Set to an absolute `2gb` (persistent, reversible). Social chat then ran two vector searches without a restart (graph memory 1.66 GiB). Keep watching; container sits at 4.4 of 5 GiB
- ☑ Social embed job no longer ignores the per-table cap (image rebuilt)
- ☑ Trending container memory 2 GB (1 GB was too small)

## 4c. Lock pile-up on `landing_social` (found 2026-12-08 17:27 IST, FIXED 17:31, user-approved)
- Symptom: 7 `app_service` queries (Social chat search, Social Monitoring overview counts, `COUNT(*)` on `youtube_comments`) stuck in `Lock` waits for up to 31 min; Social chat `/api/query` never answers.
- Chain: our `preproc` social translate/embed/detect jobs keep `idle in transaction` sessions open for about 16 min (read transactions on whatsapp/mastodon/truthsocial/youtube tables, left open while translating). The crawler (`collector_social`, `social.pipeline#23`) wants `ACCESS EXCLUSIVE` on those tables (per-table DDL at pipeline start), waits behind them, and its queued request blocks every later reader and writer: app reads, our own `UPDATE ... SET translated_text = text` and embed cursors, and probably the crawler's own inserts.
- Cause in code: `appside/vendor/social_translation/db.py` opens psycopg2 connections without autocommit and does not end the read transaction before the slow translate calls.
- Fix applied with the user's go-ahead: (1) `conn.rollback()` after each `fetchall()` in `vendor/social_translation/run.py` and `language_detector.py`; (2) `PGOPTIONS` (`idle_in_transaction_session_timeout=300000`, `lock_timeout=60000`) in `translate_social.sh` and `social_embed.sh`; (3) image `fortress/appside:dev` rebuilt; (4) the old-image translate and embed containers were stopped (including the stale duplicate `upbeat_wilbur`), the queue drained to 0 lock waits within seconds. Social chat then answered in 5-15 s. VERIFIED 17:41-17:46: the scheduler relaunched the jobs on the new image with `PGOPTIONS` set; six samples show 0 lock waiters and at most one `idle in transaction` session (6 s old); OpenSearch did not restart.

## 4d. Social translation failing about a third of calls (found 2026-12-08 17:50 IST, fix applied 17:54, result pending)
- Symptom: PR-2 `detected_language` coverage stuck at 62-76% (bar 90%) while the jobs ran. In a 12-minute window of the translate job: 34 translated, 15 failed after 3 attempts, 54 HTTP 502 from the translate service.
- Cause: the translator engine's Gemma client timeout defaults to 3 s (`gemma_client_timeout_s`, `translator_backend/engine/core/config.py`); Gemma on the shared server needs longer, so calls time out within about a second, the chain falls to Qwen (not deployed here, breaker open) and the service answers 502. Rows whose translation fails keep `detected_language` NULL, so waiting alone does not clear PR-2.
- Fix (env only, our container): `TRANSLATE_GEMMA_CLIENT_TIMEOUT_S=25` in `fortress.sh processing up`; `fc-processing-translate` recreated 17:54. Direct tests pass (Hindi via IndicTrans2, emoji-heavy text via Gemma).
- Check: `docker logs --since 10m fc-processing-translate | grep -c "Request timed out"` should be about 0, and `./fortress.sh test proc` PR-2 should rise each 30-minute cycle. If it does not reach 90%, the bar needs a rethink (posts that can never be classified).

## 4e. Social analytics (Social-Media-Centralization zip) and Fake news / propaganda (fnpEngine fork), 2026-12-08
Security: the pasted social-analytics env and `fnpEngine-binujafork/backend.env` point at PRODUCTION (10.10.180.241: `shaktidb_social`, `shaktidb_news`, `factchecker_db`). Not used, not stored, not copied. Both modules run on the Chaisvr landing DBs only; `processing/tools/make_processing_env.py` refuses production hosts/DB names.
- ☑ **Fake news / propaganda (Evidence Desk, fnpEngine @ fe81ff2).** `apps/factcheck/upstream` is byte-identical to the fork (checked with `diff -r`), so no code change. **Found: our test frontend sent `/api/factcheck` to `192.168.200.23:8767`, the team's PRODUCTION Evidence Desk (reads production, writes its labels).** Fixed in `deploy/app-fortress/compose.yml`: engine + vector service run beside the app (`fc-app-evidence-desk-1`, `fc-app-evidence-desk-semantic-1`, 1 GB / 1.5 GB limits, ~250 MB used), frontend `FACTCHECK_UPSTREAM=http://evidence-desk:8767`. DB role `app_factcheck` (read-only; settings `processing/secrets/factcheck.env` generated by `make_processing_env.py`). Labels not written from here (`EDUI_LABELS_PG=0`: Chaisvr is the one writer). Models: bge-m3 `.22:11450`, re-ranker `.23:8772`, encoder `.241:8771`, Gemma `.241:30004`; 0 failures. Synced: 718 fact-checks, 17,487 trusted articles, 61,963 social posts. Tests FNP-1..FNP-10 (`./fortress.sh test fnp`): 16 pass, FNP9 (news/feed vectors caught up) is red while the first embedding pass runs (feed 11k/62k when measured, news starts after).
- ☑ **Social NER** (stage 6 of the zip's pipeline) wired: `appside/vendor/social_ner` (unchanged, 26 offline unit tests pass), image `fortress/ner:dev` (CPU torch, model baked in, 2.97 GB), `processing/jobs/ner_social.sh`, feed `ner-social` (every 1800 s, forward-only from the last 24 h, `NER_SINCE` to widen), test PR-9. All 26 configured tables/columns match `landing_social` (checked); `preproc` may UPDATE `entities`. Dry run on telegram: sensible entities (people, countries, organisations, hardware; Cyrillic/Chinese too).
- ☑ **NER on the GPU (user-approved 12-08 13:00 UTC).** CPU measured 0.5 rows/s (3 h for the 4 main tables); GPU (shared RTX 5000 Ada, image `fortress/ner:gpu`, `Dockerfile.gpu`, 10.4 GB) did twitter+reddit+facebook+telegram (about 5.4k rows) in 90 s and the whole 24 h backlog (about 80k rows incl. baidu_images 58.9k, youtube_comments 11.5k) in about 17 min, 0 rows skipped. PR-9 passes. **GPU is shared:** first run (batch 32, no text limit) asked for 8 GB at once and took the GPU from 12.6 to 29 GB used (CUDA OOM retried row by row, no data lost, but it could have hurt other users): stopped, then capped in `jobs/ner_social.sh` (batch 8, `NER_MAX_CHARS=3000` = posts beyond ~1000 tokens are cut, `expandable_segments`). Our process now holds about 6 GB (nvidia-smi per process). `NER_DEVICE=cpu` falls back to the CPU image. Interaction found: NER row locks + translate-social's language detection caused one `DeadlockDetected` (translate failed that cycle and retries on the next); NER now fetches 32 rows per transaction and only runs seconds per cycle once the backlog is gone. Watch `grep -c DeadlockDetected processing/state/scheduler.log`
- ☑ Zip stages already covered here: translation (`social_translate`), embedding (`social_embed`; the zip's FAISS index is superseded by the OpenSearch `social-posts` index), ingestion = the Chaisvr social crawlers. DB-cleaning triggers (`db_scripts/auto_clean_triggers.sql`) are a crawler-side DB change on `landing_social`: not applied (owner role needed), listed for the DBA.
- ☐ **Not possible with what was given (see `deploy/MISSING_ARTIFACTS.md`):** (1) Entity Tracking: four of the five tables have no DDL anywhere, so every page still returns 500; (2) `/api/social-analytics/trending` needs `metrics_daily`/`post_enrichment`/`audience_metrics_daily`, built by a social-signal pipeline that is not in any folder (the zip's Gemma topic labelling writes local parquet only); (3) the zip's `backend/` + `frontend/` (the standalone dashboard, Baidu Tieba add-on) are NOT used: the unchanged Fortress app already serves Social Monitoring at `/social-app/` and `/api/socialmon`.
- ☑ **Scheduler restarted (user-approved 12-08 12:58 UTC):** old PID 4032719 stopped (SIGTERM, trending container went with it and came back), the orphaned `translate-social` container from a timed-out run stopped (the scheduler's timeout kills the `docker run` client but not the container, which is how duplicates arose), new scheduler PID 496978 started with the `fortress.sh processing up` command and environment. Feeds `satp-run-bridge` and `ner-social` now run (verified in `processing/state/scheduler.log`). Previous log: `processing/state/scheduler.log.prev-*`. Known scheduler weakness (not changed): a job that exceeds `timeout_s` leaves its container running; check `docker ps --filter ancestor=fortress/appside:dev` for more than one translate/embed container.

## 5. Features visible in the app
- ☑ Instability analysis, Classic GDELT (`/api/s2/*` 200)
- ☑ Instability analysis, All-sources (`/api/evg/*` 200)
- ☑ Summarizer, news (`date-bounds` 2025-12-10 → 2026-12-09, 313,737 articles)
- ☑ News monitoring (dashboard 200)
- ☑ Trending News (`trending_meta` 200, 1,758 stories)
- ◐ Chatbot: **News chat (`/api/chat`) works end to end**: real answer, 8 cited articles dated 2026-12-07, retrieval 0.4 s. It took 308 s with the legacy planner (planner timed out at the hard-coded 60 s, fell back to a deterministic plan); with `RAG_PLANNER_V3_ENABLED=true` (set in `deploy/app-fortress/make_backend_env.py`, test instance only) it takes 98 s, planner 23.6 s, real plan. Gemma itself is fine (about 43 tokens/s). One branch showed a one-off reranker `ExternalServiceError` (reranker healthy on direct tests). **Social chat (`/api/query`) works** after the lock fix (section 4c) and the OpenSearch breaker fix: 15 s, 7 citations from real tweets, evidence "sufficient". **Hybrid unified chat (`/api/unified-chat/turns`, mode hybrid) works**: 28.5 s, status `complete`, 16 citations mixing news (N-) and social (S-), 91% of sentences grounded. Intermittent `reranker:ExternalServiceError` on some branches: the reranker has a 512-token limit and returns 400 for the whole batch if one document is longer (the app truncates to 1,800 chars, which is too long for token-dense text such as non-Latin scripts or URLs); the app degrades gracefully and the setting is not env-configurable
- ☑ Summarizer, social: `/api/social-summarizer/generate-report` (keyword Pakistan, last 3 days, depth summary) returned a situation report with numbered source references in 22 s
- ☑ Translation, social: verified on data (2026-12-08): Bengali (telegram), Nepali (twitter) and Hindi/Bengali (whatsapp) posts carry `detected_language` and an English `translated_text`; the translate service (`/api/translator`) test passes. A browser view of a translated post in the UI is still not done (no browser tool in this session)
- ☐ Translation, news (blocked by news grants)
- ◐ Social monitoring: already served by the deployed Fortress app, no separate :8082 app is needed (an earlier note saying so was wrong: `nginx.conf` serves `/social-app/` as static files and its API is `/api/socialmon/*` on the main backend). Verified 2026-12-08 on test data: `/social-app/` 200, Telegram 3,198 posts / 33 channels, Reddit 10,765, Facebook 24,834, Twitter 9,793, post-viewer 200, taxonomy 200. Instagram 0 posts (account re-login pending), YouTube pipeline has no run. **Entity tracking returns 500**: the test DB has none of `entity_aggregate_rollup`, `user_entity_watchlist`, `entity_risk_profiles`, `entity_corrections_audit`, `entity_tracking_summary`, and no folder given holds code that creates or fills them (see `deploy/MISSING_ARTIFACTS.md`). `social-analytics/trending` also 500 (the Social analytics dashboard was left out of scope)
- ☐ UI pass in the browser for all features, screenshots

## 6. Tests (`./fortress.sh test`)
- ☑ Test suites written: env, crawl, processing, API (`tests/`)
- ☑ Baseline run: 22 passed, 11 failed, 4 skipped (before fixes)
- ☑ Re-run after the fixes and embed sample: 31 passed, 6 failed (`tests/report.txt`)
- ☑ CR-4b (SATP run rows recorded) passes via the bridge; CR-4c (real crawler-written runs) is the acceptance test for the DBA grant and stays red until then
- ☑ Latest run 17:35: 30 passed, 8 failed, 0 skipped (11 s now that nothing waits on locks; the 4 earlier skips are real tests again). Failures: CR-3 trusted crawl stale (Chaisvr), CR-4b SATP run rows (DBA grant), PR-1 news translation (DBA grants), PR-2 social `detected_language` (twitter 494/750, telegram 86/109, youtube 2024/2727, facebook 220/284) and PR-3 twitter embedding (674/750, passes at 17:46): processing catch-up, the jobs were restarted and are running (latest PR-2: twitter 519/723, telegram 95/122, youtube 1785/2301, facebook 240/304)

## 7. Needs the DBA (Chaisvr)
- ☑ `landing_social` access for `preproc` (pg_hba) and `translated_*` columns
- ☐ `processing_grants.sql` with `-v part=news` on `landing_news`
- ☑ SATP "Not reporting" / no logs in News Monitoring: **fixed and verified in the API (12-08).** Root cause: `raw.pipeline_runs.run_id` defaults to `nextval('raw.pipeline_runs_run_id_seq1')`; `collector_news` has INSERT on the table but no USAGE on that sequence, so the crawler's `start_run()` returns -1, `raw.pipeline_runs` stays empty and every SATP log row has `run_id` NULL; News Monitoring (`load_satp()`) builds SATP only from `raw.pipeline_runs`. **Fix applied:** `processing/enrich/satp_run_bridge.py` rebuilds runs from the crawler's own `Starting <name>` / `Finished <name> - N new row(s)` log lines and inserts them into `raw.pipeline_runs` with the role the DBA already granted INSERT to (`app_service`). 22 runs for 5 pipelines (12-04 to 12-08) inserted; ids are NEGATIVE (-log_id), so they never touch the sequence, can't collide with real runs, are idempotent and are clearly synthetic; removal: `DELETE FROM raw.pipeline_runs WHERE run_id < 0;`. Once real runs (run_id>0) cover a window the bridge skips it. Verified through the backend: `/api/newsmon/api/satp/overview` aggregate HEALTHY, all 5 pipelines HEALTHY (last activity 12-08 00:30-00:31 UTC), `/satp/pipelines/incidents/runs` lists the runs (57 new rows), `/satp/logs` total 23. Tests: BR1-BR10 (offline, `tests/contracts/test_satp_bridge.py`), CR-4b now passes. Automation: feed `satp-run-bridge` (every 1800 s, `jobs/satp_run_bridge.sh`, secret `processing/secrets/satp_bridge.env`) added to `processing/feeds.yaml`; **the running scheduler must be restarted to load it** (no hot reload), until then run `bash processing/jobs/satp_run_bridge.sh` after each daily SATP run (06:00 IST). Still open for the DBA: `infra/db/satp_pipeline_runs_grants.sql` as `landing` on `landing_news` is the proper fix; CR-4c (crawler writes its own run_id>0 rows) stays red until then, after which the bridge goes quiet and the feed can be disabled
- ☐ Optional: `GRANT SELECT, INSERT ON public.translation_logs TO preproc`
- ☐ Trusted-source crawl stalled since 2026-12-07 (KeywordScout hung): restart on Chaisvr
- ☐ Instagram and Element account re-login; TikTok quota

## 7b. Defects in the production app (left unchanged, as instructed)
- ☐ `summarizer_backend/services/satp_lane.py:164` and `summarizer_service.py:659` pass `connect_timeout` twice (`app/config.py:119` already sets it): summarizer source stats for `satp` and `trusted` fail with `TypeError`. Needs a one-line fix in the app
- ☐ Chat planner read timeout is fixed at 60 s (`planner.py` `QueryPlannerConfig`), not configurable by env

## 8. Needs the user
- ☐ Stop the old GTM supervisor (then the `gtm` feed is enabled and checked for a single writer)
- ☑ Full backfills: not needed, dry-run/sample testing is enough (user decision 2026-12-08)

## 9. Full run (waived: sample/dry-run testing is enough)
- ➖ Full GDELT/news index backfill from the checkpoint to newest — waived
- ➖ Full social + SATP index and full social embedding (no 150-row cap) — waived
- ➖ Trusted backfill after pubmeta works — waived
- ➖ Trending back to its 4-day window — waived
- ➖ Social translation window widened (and `translation_logs` grant if wanted) — waived
- ➖ 6-hour soak: every feed succeeds on schedule, freshness moves on each page — waived

## 10. Documentation and handover
- ☑ `deploy/RUNBOOK_UNIFIED.md` (start/stop, cutover, rollback)
- ☑ Final test report: `tests/FINAL_REPORT.md`
- ☑ List of missing artifacts from the zips (`deploy/MISSING_ARTIFACTS.md`)
- ☐ Follow-up: reconcile the rewamp's own `backend/` and `src/` with Fortress
