# processing/trending — the Trending (News Engine) ingest service

Vendored from `MetricsCritique.zip` (engine only: `scripts/`, requirements, publisher registry; the dashboard UI is not used — Fortress carries its
own `backend/trending_backend`). Reads `tmc.article_label` / `tmc.taxonomy_node` / `tmc.a0_ground_truth` (ids only) and OpenSearch `full-articles`;
writes only schema `news_engine` (the engine creates it; role `preproc` has CREATE on the database). It runs as a long-lived service with its own
schedule (`news_service.py run`, every `NEWS_INTERVAL_MINUTES`, default 60), non-overlapping via a file lock and a PG advisory lock.

* `fetch_data.sh` — unpacks Natural Earth (gitignored, 54 MB) from MetricsCritique.zip and verifies sha256.
* `Dockerfile` — `docker build -t fortress/trending:dev processing/trending`.
* `grants_app.sql` — run by `preproc` once the schema exists: read access for `app_service`, plus the `bell_feedback` table the app writes.
* `scripts/lib/news_sources.py` — NOT in the zip (only its .pyc); taken from Fortress `backend/trending_backend/lib/news_sources.py`, verified
  bytecode-identical to the .pyc.
* Tests: `cd scripts && python -m pytest tests` — 65 pass; 8 modules + 2 dashboard-API modules are skipped (`conftest.collect_ignore`) because the zip
  lacks their helper `news_testutil.py` and `UI/news_api.py`.
* Never point this at the production DB (10.10.180.241) or reuse the `news-ingest` container/`news_engine_state` volume of the other deployment.
- news_sources.ReadOnlyPG.query: rollback on a non-connection SQL error (optional tmc.a0_ground_truth absent on the Chaisvr test DB).
