# fortress-appside: workers on the air-gapped side

They read the crawl tables pulled from the landing DB (logical replication, see `docs/DB_SEPARATION_PLAN.md`) and decide
what the app may use. They never connect to landing for writing, never to production, and need no internet.

| Piece | What |
|---|---|
| `fortress_sanitize` | cleans crawled text/URLs (scripts, tags, invisible/bidi characters, model-directed text, size) and flags them; G-47 |
| `importer/news.py` | `raw.scraped_articles*` -> sanitize -> `clean.news_articles`; SEVERE flags -> `appside.quarantine`; watermark on the envelope's `_ingest_seq`, one transaction per batch with its watermark |
| `importer/lagcheck.py` | landing vs app copy per published table (rows, highest `_ingest_seq`, newest row); read-only |
| `sql/appside_schema.sql` | `appside` (state), `clean` (what the app reads), role `appside_importer` |

Run (local v2 stack): `docker run --rm --network fc-shadow_secure --env-file .../appside.env fortress/appside:dev importer.news`
Tests: `PYTHONPATH=. python -m pytest tests` (9).
Verified 02/12: 1,356 articles imported clean; a synthetic hostile article written to landing was replicated, quarantined
(`prompt_injection`, `script_removed`, with its feed), never reached `clean`, and its delete replicated.
