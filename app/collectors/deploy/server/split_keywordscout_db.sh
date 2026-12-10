#!/usr/bin/env bash
# One-time fix (04/12/2026): KeywordScout (trusted sites) kept its own working tables (runs, crawled URLs, schedules, ...)
# in landing_news.raw, because its DATABASE_URL pointed there. On the live server that state lives in its own SQLite
# file and only the articles go to Postgres. Its raw.pipeline_runs then took the name SATP's run log needs in prod
# (run_id, pipeline_source, pipeline_name, status, started_at, finished_at, rows_collected, error_message), so SATP's run
# tracking failed silently and News Monitoring returned 500.
# This moves KeywordScout's tables to their own database landing_keywordscout (state kept), parks the old copies in
# landing_news.ks_moved_0412 (renamed, not deleted), and creates SATP's run table as in prod.
# Run from the teamrepo root on the crawler host, with the news lane stopped. Secrets are read from files, never printed.
set -euo pipefail
PG=${PG:-fc-shadow-landing-pg-1}
S=collectors/deploy/secrets-landing
TABLES="crawled_urls discovery_cache keyword_progress notifications pipeline_run_sites pipeline_runs scheduled_execution_claims
search_queries search_schedules users validation_executions website_scraper_logs"
psql_news() { docker exec -i "$PG" psql -q -v ON_ERROR_STOP=1 -U landing -d "$1"; }

# 1. the database + its hba line (owner collector_news, the role KeywordScout already uses), from the news lane's own secret
umask 077; tmp=$(mktemp)
python3 - "$S/news-db.env" "$tmp" <<'EOF'
import sys
kv = dict(l.rstrip("\r\n").split("=", 1) for l in open(sys.argv[1]) if "=" in l)
open(sys.argv[2], "w").write(f"DB_USER={kv['PGUSER']}\nDB_PASSWORD={kv['PGPASSWORD']}\nDB_NAME=landing_keywordscout\n")
EOF
python3 collectors/deploy/server/create_lane_db.py "$tmp" --container "$PG" --hba-cidr 172.30.0.12/32
rm -f "$tmp"
echo "CREATE SCHEMA IF NOT EXISTS raw AUTHORIZATION collector_news;" | psql_news landing_keywordscout

# 2. copy the tables (data + sequences + indexes) unless already there
if [ -z "$(docker exec "$PG" psql -U landing -d landing_keywordscout -Atc "select to_regclass('raw.search_schedules')")" ]; then
  args=(); for t in $TABLES; do args+=(-t "raw.$t"); done
  docker exec "$PG" pg_dump -U landing -d landing_news --no-acl "${args[@]}" | psql_news landing_keywordscout
fi

# 3. park the old copies in landing_news, then create SATP's run table as in prod
{
  echo "CREATE SCHEMA IF NOT EXISTS ks_moved_0412 AUTHORIZATION landing;"
  for t in $TABLES; do
    echo "DO \$\$ BEGIN IF to_regclass('raw.$t') IS NOT NULL AND (SELECT count(*) FROM information_schema.columns WHERE table_schema='raw' AND table_name='$t' AND column_name='pipeline_source') = 0 THEN ALTER TABLE raw.$t SET SCHEMA ks_moved_0412; END IF; END \$\$;"
  done
  cat <<'EOF'
CREATE TABLE IF NOT EXISTS raw.pipeline_runs (
    run_id          bigserial PRIMARY KEY,
    pipeline_source varchar NOT NULL,
    pipeline_name   varchar NOT NULL,
    status          varchar NOT NULL DEFAULT 'RUNNING',
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    rows_collected  integer DEFAULT 0,
    error_message   text
);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_source ON raw.pipeline_runs (pipeline_source);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON raw.pipeline_runs (started_at DESC);
GRANT SELECT, INSERT, UPDATE, DELETE ON raw.pipeline_runs TO collector_news, app_service;
GRANT SELECT ON raw.pipeline_runs TO app_puller, preproc;
GRANT USAGE, SELECT ON SEQUENCE raw.pipeline_runs_run_id_seq TO collector_news, app_service;
EOF
} | psql_news landing_news

# 4. KeywordScout's own state now in landing_keywordscout (articles still go to landing_news.raw.scraped_articles_trusted)
python3 - "$S/website-scraper.env" <<'EOF'
import sys
p = sys.argv[1]
lines = open(p).read().splitlines()
lines = [l.replace("@landing-pg:5432/landing_news", "@landing-pg:5432/landing_keywordscout") if l.startswith("DATABASE_URL=") else l for l in lines]
open(p, "w").write("\n".join(lines) + "\n")
print("website-scraper.env: DATABASE_URL ->", [l.rsplit("/", 1)[-1] for l in lines if l.startswith("DATABASE_URL=")])
EOF
echo "done: start the news lane again"
