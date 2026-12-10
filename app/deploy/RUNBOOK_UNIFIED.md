# Runbook: crawl → DB → preprocess → DB → Fortress app (test environment)

Test DB = Chaisvr landing Postgres `192.168.200.15:15432` (reached from containers through `fc-shadow-links-1`, alias `links`).
Production hosts (10.10.180.241 and local :13366) are refused by `processing/jobs/_common.sh` and the shadow guard.

## Where things run
| Piece | Host | Started by |
|---|---|---|
| GDELT / trusted-sites (KeywordScout) / SATP / social crawlers | Chaisvr | `collectors/deploy/server/README.md` (lane compose files) |
| Processing scheduler, `app-os` (OpenSearch), translate service, trending, EVG tick | GPU server (10.10.180.68) | `./fortress.sh processing up` |
| Fortress app (unchanged), backend :8310, frontend :8311 | GPU server | `./fortress.sh app up` |

## Start (from stopped)
```bash
./fortress.sh processing env      # builds processing/secrets/*.env from collectors/deploy/secrets-landing (gitignored)
./fortress.sh processing images   # only after appside/vendor/trending/translate code changes
./fortress.sh processing up       # app-os, translate service, scheduler (log: processing/state/scheduler.log, API :8780)
./fortress.sh app env && ./fortress.sh app up
./fortress.sh processing status ; ./fortress.sh app status
```
Login to the app at `http://<gpu-host>:8311` (test admin created through `auth.user_store`; the bootstrap seed has an app bug that needs an email).

## Stop
`./fortress.sh app down` · `./fortress.sh processing down` (stops scheduler, translate, trending, app-os). Nothing is migrated: all state is in the DB, the `fc-preproc_indexer-state` volume and `processing/state/`.

## Daily operations
- Feeds and schedules: `processing/feeds.yaml` (validate with `./fortress.sh processing validate`; one-off `./fortress.sh processing run-once --feeds index-news`).
- Jobs run in `fortress/appside:dev`; rebuild with `processing images` after any change under `appside/`.
- OpenSearch: `app-os` is capped at 5 GB (`processing/compose/app-os-small.yml`, k-NN breaker: absolute `2gb`, see below). If it restarts under load, the indexers' own guard stops them rather than overload it; give it more RAM or a separate host before a full index backfill.
- Flood-stage "read-only" flag on an index: free disk, then clear `index.blocks.read_only_allow_delete`.

## Cutover and rollback
- **EVG**: `./fortress.sh cutover evg` (stop the old `Complete_pipeline_test/evg_worker` tick first); `evg-live` continues from the DB watermark. Rollback: stop `evg-live`, restart the old supervisor.
- **GTM**: only ONE supervisor per database. Stop the old one (`./gtm.sh supervisor stop` on its host), then `enabled: true` for `gtm` in `processing/feeds.yaml`, restart the scheduler, and check `tmc.run_log` shows only our cycles. Rollback: disable the feed, restart the old supervisor.

## DBA steps on Chaisvr (one-time, as the table owner)
1. `infra/db/processing_grants.sql -v part=news` on `landing_news` (unblocks `trusted-pubmeta` and news translation; then enable those feeds).
2. `infra/db/satp_pipeline_runs_grants.sql` on `landing_news` (proper fix for News Monitoring SATP "Not reporting": `collector_news` lacked USAGE on `raw.pipeline_runs_run_id_seq1`). Until then feed `satp-run-bridge` fills `raw.pipeline_runs` from the crawler logs (negative run_id; undo with `DELETE FROM raw.pipeline_runs WHERE run_id < 0;`). After the grant, disable the feed.
3. Optional: `GRANT SELECT, INSERT ON public.translation_logs TO preproc`.
4. Restart KeywordScout (trusted crawl stalled since 2026-12-07); Instagram/Element re-login; TikTok quota.

## Social NER (entities) and the shared GPU
- Feed `ner-social` (`processing/jobs/ner_social.sh`, every 30 min) runs on the shared GPU by default (`fortress/ner:gpu`, built by `./fortress.sh processing images`; the image is 10.4 GB). `NER_DEVICE=cpu` uses the CPU image (0.5 rows/s).
- The GPU is shared with other teams (about 12 GB used by others of 32 GB). The job caps itself (batch 8, `NER_MAX_CHARS=3000`, about 6 GB). Do not raise the batch size or remove the cap without checking `nvidia-smi --query-compute-apps=pid,used_memory --format=csv`.
- Forward-only: only rows from the last `PROC_SINCE_HOURS` (24) are processed; set `NER_SINCE=<ISO time>` for a wider window. `bash processing/jobs/ner_social.sh status|audit` are read-only.
- Restarting the scheduler: `kill -TERM <pid>`, stop any leftover job container (`docker ps --filter ancestor=fortress/appside:dev`; the scheduler does not kill containers of timed-out jobs), then start it with the command in `fortress.sh processing up` (do not use `processing down`/`up` on a live system: it recreates the translate and trending containers).

## Fake news and propaganda (Evidence Desk)
- Runs beside the app: `fc-app-evidence-desk-1`, `fc-app-evidence-desk-semantic-1` (`deploy/app-fortress/compose.yml`), reads the Chaisvr landing DBs as `app_factcheck`, labels not written (`FACTCHECK_LABELS_PG=0`). The frontend's `FACTCHECK_UPSTREAM` must be `http://evidence-desk:8767`: the image default is the team's PRODUCTION engine (192.168.200.23:8767).
- Models are shared services reached over HTTP (bge-m3 .22:11450, re-ranker .23:8772, propaganda encoder .241:8771, Gemma .241:30004), not run here. The encoder checkpoint `prop_span_v1/model.pt` is not in any folder given. Tests: `./fortress.sh test fnp`.

## Tests
`./fortress.sh test` (contracts, crawl freshness, processing, API e2e). Report: `tests/report.txt` (gitignored); summary in `deploy/TEST_REPORT_UNIFIED.md`.

## Known limits (accepted for the test environment)
- Full backfills (GDELT, social, SATP index, wider translation windows, 6-hour soak) were waived; sample/dry-run validation only.
- Social Monitoring needs no separate app: Fortress serves `/social-app/` as static files and `/api/socialmon/*` from the main backend. Entity Tracking and the social-analytics pages read tables made by `processing/social_analytics` (grants: `infra/db/social_analytics_grants.sql`; see `M3_DEPLOY.md`). Two user-action tables are still missing (`MISSING_ARTIFACTS.md`).
- Chat answers depend on the shared Gemma endpoint (10.10.180.241:30004) and are slow under load.

## Disk headroom (GPU server root disk)
Measured 2026-12-08: `/` 937 GB, 89% used, 106 GB free. OpenSearch: `full-articles-v1` 8.0 GB (314k docs), `social-posts` 9.6 GB (419k docs, about 23 KB per doc), `satp-v1` 6 MB.
Cluster settings in force: high watermark 93%, flood stage at the default 95%, `knn.memory.circuit_breaker.limit` **2gb**. A percentage (35%) is computed against host memory (31 GB), far above the container limit, so the breaker never trips before the kernel OOM-kills the container (seen 2026-12-08 17:31 on the first vector search). Re-apply after recreating `app-os`: `PUT _cluster/settings {"persistent":{"knn.memory.circuit_breaker.limit":"2gb"}}`.
- **Room before writes are blocked:** about 40-55 GB. A full social + SATP backfill adds roughly 10-20 GB of index data (the baidu tables alone are about 270k rows); the GDELT backfill adds a few GB. That fits, but only once.
- **Where the space is:** Docker images 304 GB (177 GB reclaimable), volumes 56 GB (24 GB reclaimable), build cache 3 GB. `docker image prune` / `docker volume prune` on this shared server is the owner's call; do not run it blindly.
- **If the flood stage trips again:** free space first, then clear the flag: `PUT <index>/_settings {"index.blocks.read_only_allow_delete": null}`. Indexer jobs retry from their checkpoint.
- **Memory:** about 31 GB total, under 1 GB free during sample runs; OpenSearch (5 GB limit) is the first casualty. Run backfills one lane at a time.

## Second app stack from Crawler_rewamp (:8320 API, :8321 UI)

`docker compose -p fc-cr -f deploy/app-fortress/compose.crawler-rewamp.yml up -d` runs the Crawler_rewamp code (images `fortress-app-*:crawler-rewamp`) beside the Fortress-based app (:8310/:8311). Same `backend.env`, accounts and test databases; its Fake News page goes to our `evidence-desk`. Needs the networks `fc-cr_app` (create it, connect `fc-app-evidence-desk-1` with alias `evidence-desk`), `fc-app_app` and `fc-shadow_lan`. Stop: `... down`.
Probe on 2026-12-08: same result as :8311 (all modules answer except Social analytics tables and News translation data, both listed in MISSING_ARTIFACTS.md).
