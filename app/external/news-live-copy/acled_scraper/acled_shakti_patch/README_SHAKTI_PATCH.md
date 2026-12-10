# ACLED -> ShaktiDB patch

Contents: scripts/ (6 patched files + migrate_local_to_shakti.sh), sql/01_acled_raw_ddl.sql.
Copy `scripts/*` over the same names in acled_scraper/scripts/ and `sql/` next to it. Keep a backup of the old scripts first.

.env additions (never commit .env; quote values with special characters):
  PGHOST=<chai-tower-05 host>
  PGPORT=5432
  PGDATABASE=shaktidb_news
  PGUSER=<your user>
  PGPASSWORD='<your password>'
  ACLED_DB_SCHEMA=raw

What changed: DB connection via PG* + schema raw (5 scripts); timestamp-guarded upsert (older data can no longer
overwrite newer, counts exact); deletions never remove an event re-uploaded after the deletion; incremental and
deletion watermarks stored in acled_pipeline_checkpoints (not local JSON); incremental overlap 24h -> 2h.
