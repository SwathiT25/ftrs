#!/bin/sh
# Creates app_fc_enrich: the least-privilege landing-DB account of the APP-SIDE fact-check enrichment service (factcheck-enrich in
# collectors/deploy/server/factcheck.yml) and writes its settings file collectors/deploy/secrets-landing/factcheck-enrich.env (mode 600).
# Idempotent. Run on the host that runs landing-pg. Prints no secret.
#
# Why a separate account: the crawler account (collector_factcheck) must stay in the crawler zone, and app_factcheck (Evidence Desk) is read-only
# by design. The LLM pass over fact-check articles (apps' web_enrich.py) only has to change the enrichment columns, so this account may:
#   landing_factcheck  SELECT public.fact_checks; UPDATE of exactly these columns: is_fact_check, claim, claim_basis, verdict_std, verdict_raw,
#                      verdict_basis, claimant, title_en, claim_en, updated_at   (no INSERT / DELETE, no other column, no other table)
#   pg_hba             only from the app network 172.25.0.0/16 (through `links`), at most 4 connections
set -e
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER'); P="docker exec -i $C psql -v ON_ERROR_STOP=1 -U $U"
HERE=$(cd "$(dirname "$0")" && pwd); ENVF=$HERE/../../collectors/deploy/secrets-landing/factcheck-enrich.env
EXISTS=$($P -d postgres -tAq -c "select 1 from pg_roles where rolname='app_fc_enrich'")
if [ -z "$EXISTS" ]; then
  $P -d postgres -q -c "CREATE ROLE app_fc_enrich LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 4"
fi
if [ ! -f "$ENVF" ]; then
  PW=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)
  printf "ALTER ROLE app_fc_enrich PASSWORD '%s';\n" "$PW" | $P -d postgres -q
  umask 077
  { echo "# App-side fact-check enrichment: OUR landing_factcheck through links (never production). Written by make_enrich_role.sh."
    printf 'FC_DB_HOST=links\nFC_DB_PORT=5432\nFC_DB_NAME=landing_factcheck\nFC_DB_USER=app_fc_enrich\nFC_DB_PASSWORD=%s\n' "$PW"
    printf 'FC_LLM_URL=http://links:30004/v1/chat/completions\n'
  } > "$ENVF"
  chmod 600 "$ENVF"
fi
$P -d postgres -q -c "GRANT CONNECT ON DATABASE landing_factcheck TO app_fc_enrich"
$P -d landing_factcheck -q -c "GRANT USAGE ON SCHEMA public TO app_fc_enrich; GRANT SELECT ON public.fact_checks TO app_fc_enrich; GRANT UPDATE (is_fact_check, claim, claim_basis, verdict_std, verdict_raw, verdict_basis, claimant, title_en, claim_en, updated_at) ON public.fact_checks TO app_fc_enrich"
docker exec $C sh -c 'grep -q "app_fc_enrich 172.25.0.0/16" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_factcheck app_fc_enrich 172.25.0.0/16 scram-sha-256" $PGDATA/pg_hba.conf'
$P -d postgres -tAq -c "select pg_reload_conf()" >/dev/null
docker exec $C sh -c 'grep app_fc_enrich $PGDATA/pg_hba.conf'
echo "factcheck-enrich.env: $(grep -c '=' "$ENVF") settings (values not shown)"
