# v2 · Database and table separation (strangler plan)

**Where we start (v1.0, branch `main`):** the crawlers run in the crawler zone behind the egress gateway, but still
write straight into the production databases, now as per-lane non-superuser roles (`infra/db/lane_roles.sql`).
Crawl tables and app tables are mixed in the same schemas:

| Database / schema | Crawl tables | App / other tables | Also in there |
|---|---|---|---|
| `shaktidb_social.public` | 63 (`*_posts`, `*_pipeline_run(s)`, logs, `monitor_targets`) | 41 (chat sessions, summarizer, entity analytics, `users`) | backups (`monitor_targets_bak`) |
| `shaktidb_news.raw` | GDELT, SATP, trusted, ACLED (~45) | KeywordScout `users`, `url_cache` | test tables (`event_score_test`, `Gdelt_China_Myanmar_Data`, `labelled_dataset`) |
| `shaktidb_flight.flight_tracking_adsb` | live/history/registry/anomalies (~15) | users, sessions, alert prefs, rules, areas (~30) | 9 `*_backup_2026101x` tables |

**Where we end:** the crawler zone owns a **landing database** and nothing else; the air-gapped side **pulls** from it;
app databases hold app tables plus read-only copies of the crawl tables. No crawler credential can reach an app DB.

## Status 01/12/2026: S2 and S3 running locally (no production change)

Run it: `collectors/deploy/compose/landing.yml` (header has the commands). What exists now:

| Piece | Where | State |
|---|---|---|
| Kit `WRITE_MODE=landing` | `collectors/kit` | each feed's shadow overrides reused, aimed at `landing-pg`; same leak guard (production and the shadow DB refused); `PGAPPNAME=<lane>.<feed>#<run id>`; 29 tests |
| Landing DB (crawler zone) | `landing/landing-init.sh`, `envelope.sql`, `publish.sql` | production DDL + envelope filled by DEFAULTs/trigger (no crawler code change); PK on `_ingest_seq` where a table had none; lane roles; social holds only its 63 crawl tables; one publication of crawl tables per DB (news 46, social 63, ADS-B 22) |
| App side (air-gapped) | `landing/app-init.sh`, `subscribe.sh` | same DDL, envelope on replicated tables only, subscriptions it creates itself over a separate `transfer` network (pull) |
| Secrets | `collectors/tools/make_landing_secrets.py` | from the shadow secrets; random SCRAM password per lane role; the app admin password never in the crawler zone |

Verified on a laptop (news + ADS-B lanes collecting from the internet through the gateway):
- ADS-B: 271 live + 271 history rows; GDELT: 5,090 events, 14,893 mentions, 6,227 GKG rows: **identical counts on both
  sides, subscription lag < 1 s**; every row stamped `_feed` (e.g. `news.gdelt-hourly`) and `_run_id` (kit ledger).
- SATP resumes from checkpoints seeded into landing (otherwise it re-crawls from 2000, G-63).

Found on the way (fixed): password-less shadow DSNs beat the landing secrets; `PGPASSWORD` not matched by the secrets
generator; `public.tactical_flights` missing from the generated DDL (the ADS-B start-up migration needs it).

Next (S2 to production): DBA creates the landing DB on a crawler-zone host from these scripts, `wal_level=logical`
confirmed on ShaktiDB (Q-V1); app side subscribes with `copy_data = false`; 7-day parallel compare (S3).
Before the ADS-B lane can move: one-off migration scripts that `COPY ... FROM STDIN` without a column list
(`migrate_history_fast.py`, `migrate_predictions_remaining.py`) break on the envelope columns; they are not scheduled feeds.

## The mechanism: Postgres logical replication, initiated from the air-gapped side

| Option | Direction | Latency | Verdict |
|---|---|---|---|
| **Logical replication** (publication on landing, subscription on the app DB) | the **app side connects out** to landing (one firewall rule, secure → DMZ, port 5432) | seconds | **chosen**: native, per table, inserts/updates/deletes, restartable from its slot, no code |
| Batch export (COPY → Parquet + manifest + checksum, moved by a transfer service or data diode) | push or pull | minutes–hours | fallback if a hardware diode is mandated, or for OpenSearch |
| Kafka + MirrorMaker | either | seconds | more moving parts than the problem needs |

Why pull: nothing in the internet zone ever holds a credential or a route to the secure side. If the crawler host is
compromised, the attacker sees only the landing buffer.

Known limits and how they are handled:
- DDL is not replicated → schema changes become versioned migrations applied to landing first, then the app copy
  (generated from the live catalog with `collectors/tools/shadow_schema.py`, the same tool the shadow run uses).
- Every replicated table needs a replica identity (primary key). Tables without one are test/backup junk (archive) or
  get one in step S2.
- Sequences are not replicated → app-side copies never take ids from their own sequence for crawl rows.
- ADS-B live (`tactical_flights`, 5 s refresh): logical replication keeps up (seconds); measured in S3 before the cut.
- Large history (gkg 178 GB, flight history 60 GB): no initial copy (`copy_data = false`); the subscription starts at
  the cutover point because the app DB already has the past.
- ShaktiDB 18.4 (a Postgres 18 build): confirm `wal_level=logical` and publication support with the DB owner (Q-V1).

## What every landing row carries (envelope columns, added to the same table structure)

| Column | Type | Why |
|---|---|---|
| `_ingest_seq` | `bigint` (identity) | monotonic watermark per table: lag and gap checks |
| `_collected_at` | `timestamptz` | when the crawler fetched it (not when the source says it was published) |
| `_lane`, `_feed` | `text` | which lane/feed wrote it (also `application_name` = `PGAPPNAME`) |
| `_run_id` | `bigint` | the kit's run ledger id: every row traces to a run, its log and its egress record |
| `_content_hash` | `text` | sha256 of the normalised payload: dedupe and change detection |
| `_schema_version` | `smallint` | which mapping produced the row |

Columns are otherwise **identical** to today's tables, so the app code that reads them does not change.

## Dedupe keys to make real (today several tables rely on code, or on nothing)

| Table | Today | Landing key |
|---|---|---|
| `tactical_flight_history` | `id` only: duplicates possible across sources | `(hex, timestamp, source)` |
| `gdelt_mentions` | surrogate `id`; file-level idempotency only (`gdelt_processed_files`) | `(globaleventid, mentionidentifier, mentiontimedate)` |
| `mastodon_posts`, `baidu_images` | `id` only | `(url)` / `(image_url, keyword)` |
| `facebook_posts`, `linkedin_posts`, `instagram_posts`, `reddit_posts` | `(url, keyword)`: one post stored once **per keyword** | post key + a `post_keywords` link table (the app sees the same rows through a view) |
| `scraped_articles` / `_trusted` / `_acled` | `sourceurl` unique per table | same, plus `_content_hash` to spot the same article across the three |

## Steps (each one reversible and verified with the baseline verdict, doc 14 §6–7)

| Step | What | Done when | Rollback |
|---|---|---|---|
| **S0** | v1.0: separated, same DBs, lane roles + owner group (`main`) | doc 14 §7 green per lane | old hosts kept 2 weeks |
| **S1** | Classify every table (crawl / app / derived / junk), archive junk after DBA approval (G-52) | table map signed by owners | restore from dump |
| **S2** | Landing DB in the crawler zone: live DDL + envelope + real keys; lane roles move there | schema diff = only the envelope | drop landing |
| **S3** | Per lane, **parallel run**: crawler writes landing; subscription fills `<table>_v2` copies on the app side; old direct write continues. Compare counts, hashes and freshness for 7 days | per-table diff < 0.5 %, lag p99 < 30 s (ADS-B) / 5 min (others) | stop subscription |
| **S4** | Per lane **switch**: subscription writes the real tables, the direct write stops (lane role on the app DB revoked) | 24 h green on doc 14 §7 | re-grant the lane role (kept disabled for 2 weeks) |
| **S5** | Split app tables out of crawl schemas (`social.public` → `social_app`), compatibility views for old names | app code moved off the views | views stay |
| **S6** | Close: no route crawler → app DBs, superusers retired, passwords rotated (G-51, G-69), landing retention 14 days | network test + `gitleaks` + role audit | — |

Order of lanes: **news SATP** (small, clean keys) → **GDELT** → **social** (after the G-66 server files are in git) →
**ADS-B** (latency-sensitive, last) → **imagery** (already delivers over HTTP; it moves to the same landing pattern).

## App work that leaves the crawler on the way (exceptions E2/E3)

| Today in the crawler | Moves to | Step |
|---|---|---|
| Social translation (IndicTrans on the social server) + embedding + FAISS (needs the backend's `app` package) | app-side jobs reading the replicated tables (G-68) | S3 social |
| GDELT `opensearch_ingestion.py` (embeds, writes OpenSearch as admin) | app-side indexer reading the replicated `scraped_articles` | S3 GDELT |
| ADS-B rules engine, MIL rules, geofences, alerts (SMTP/SMS) | app-side worker on the replicated `tactical_flights` | S3 ADS-B |

## Gaps this branch closes

G-51 (superusers), G-52 (test schemas in prod), G-54 (inline DSNs), G-57 (no application_name), G-60 (opensearch-sync
config), G-61 (env file beats env), G-65 (start-up DDL: removed when migrations own the schema), G-66 (server-only
files tracked), G-67 (hardcoded DB defaults removed upstream), G-68 (app work out of the crawler), G-69 (rotation).
