#!/usr/bin/env bash
# Processing roles (preproc, proc_evg, proc_adsb) may reach and read EVERY landing DB; preproc may also update the news/social
# tables (translation, publication metadata, embeddings) and create its own schemas there (e.g. trending). Asked 08/12/2026:
# processing is our own code and never browses the web, so it is not locked per lane. Crawler roles stay locked per lane.
# Our own landing DB only (fc-shadow-landing-pg-1). Idempotent; roles that do not exist yet are skipped (re-run after creating them).
# Run from the repo root on the crawler host:  bash collectors/deploy/compose/landing/processing_open.sh
# deploy/stack.sh runs it after: wire, processing, preproc, evg.
set -euo pipefail
C=${LANDING_CONTAINER:-fc-shadow-landing-pg-1}
RUN=(); [ "${DRY_RUN:-0}" = 1 ] && RUN=(echo "+")
U=$(docker exec "$C" printenv POSTGRES_USER)
HBA=$(docker exec "$C" psql -U "$U" -d postgres -Atc "show hba_file")
PSQL=(docker exec -i "$C" psql -U "$U" -v ON_ERROR_STOP=1 -q)

roles=$(docker exec "$C" psql -U "$U" -d postgres -Atc \
  "select string_agg(quote_ident(rolname), ', ') from pg_roles where rolname in ('preproc','proc_evg','proc_adsb')")
if [ -z "$roles" ]; then echo "processing_open: no processing role exists yet (nothing to do)"; exit 0; fi

# pg_hba: the lan network (app host side, Docker picks its range per server) and fc-processing (172.32.0.0/24)
lan=$(docker network inspect fc-shadow_lan -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null || true)
rej='/^host *all *all *0.0.0.0\/0 *reject/'
for net in $lan 172.32.0.0/24; do
  line="host  all  preproc,proc_evg,proc_adsb  $net  scram-sha-256"
  if docker exec "$C" grep -qF "$line" "$HBA"; then continue; fi
  "${RUN[@]}" docker exec "$C" sed -i "${rej}i $line" "$HBA"
  echo "pg_hba: processing roles from $net -> all landing DBs"
done

dbs=$(docker exec "$C" psql -U "$U" -d postgres -Atc "select datname from pg_database where datname like 'landing\_%' order by 1")
for db in $dbs; do
  sql=$(cat <<SQL
GRANT CONNECT, TEMPORARY ON DATABASE $db TO $roles;
DO \$\$ DECLARE s text; o text; BEGIN
  FOR s IN SELECT nspname FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA %I TO $roles', s);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO $roles', s);
    EXECUTE format('GRANT SELECT ON ALL SEQUENCES IN SCHEMA %I TO $roles', s);
    FOR o IN SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c WHERE c.relnamespace = s::regnamespace LOOP
      EXECUTE format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA %I GRANT SELECT ON TABLES TO $roles', o, s);
    END LOOP;
  END LOOP; END \$\$;
SQL
)
  if [[ "$roles" == *preproc* ]] && { [ "$db" = landing_news ] || [ "$db" = landing_social ]; }; then
    sql+=$'\n'"GRANT CREATE ON DATABASE $db TO preproc; GRANT UPDATE ON ALL TABLES IN SCHEMA public TO preproc;"
  fi
  if [ "${DRY_RUN:-0}" = 1 ]; then echo "+ grants on $db for $roles"; else printf '%s\n' "$sql" | "${PSQL[@]}" -d "$db"; fi
done
# PR #5's own grant files (column-level writes for translation/pubmeta, SATP run sequence), when this checkout has them
G=infra/db/processing_grants.sql; S=infra/db/satp_pipeline_runs_grants.sql
if [[ "$roles" == *preproc* ]] && [ -f "$G" ] && [ "${DRY_RUN:-0}" != 1 ]; then
  "${PSQL[@]}" -d landing_news -v part=news < "$G" >/dev/null && "${PSQL[@]}" -d landing_social -v part=social < "$G" >/dev/null
fi
[ -f "$S" ] && [ "${DRY_RUN:-0}" != 1 ] && "${PSQL[@]}" -d landing_news < "$S" >/dev/null
# Cap the processing accounts so leftover/orphaned processing sessions can never use up Postgres' connection slots and
# starve the app (08/12/2026: 23 idle preproc sessions pushed it to 207/200). Our own landing DB only; limits are per role.
for r in preproc:${PREPROC_CONN_LIMIT:-40} proc_evg:20 proc_adsb:60; do
  case ",$(echo "$roles" | tr -d '" '), " in *",${r%%:*},"*) "${RUN[@]}" docker exec "$C" psql -U "$U" -d postgres -Atc "ALTER ROLE ${r%%:*} CONNECTION LIMIT ${r##*:}" >/dev/null ;; esac
done
"${RUN[@]}" docker exec "$C" psql -U "$U" -d postgres -Atc "select pg_reload_conf()" >/dev/null
bad=$(docker exec "$C" psql -U "$U" -d postgres -Atc "select count(*) from pg_hba_file_rules where error is not null")
[ "$bad" = 0 ] || { echo "processing_open: pg_hba has $bad bad line(s) - check $HBA"; exit 1; }
echo "processing_open: $roles can read every landing DB ($(echo $dbs | wc -w)); preproc writes news/social"
