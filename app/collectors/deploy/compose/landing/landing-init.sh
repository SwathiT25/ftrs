#!/bin/sh
# v2 landing DB (crawler zone): the only database the crawlers can reach. Same DDL as production (generated read-only
# from the live catalogs, tools/shadow_schema.py), plus the envelope, real keys, the lane roles and one publication.
# Social keeps only its 63 crawl tables (app tables never live in the crawler zone). ADS-B keeps all its tables because
# the v1 ingestor still reads its rules/areas (exception E3), but publishes only crawl tables.
set -e
. /run/secrets/landing-pg.env
P="psql -v ON_ERROR_STOP=1 -U $POSTGRES_USER -q"
for db in landing_news landing_social landing_flight landing_imagery; do $P -d postgres -c "CREATE DATABASE $db"; done
$P -d landing_news   -f /shadow-schema/shadow_news_raw.sql
$P -d landing_social -f /shadow-schema/shadow_social_public.sql
$P -d landing_social -f /landing/social_functions.sql   # helpers the triggers call (until the DDL is regenerated)
$P -d postgres -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='adsb_admin') THEN CREATE ROLE adsb_admin NOLOGIN; END IF; END\$\$"
$P -d postgres -c "ALTER DATABASE landing_flight SET search_path = flight_tracking_adsb, public"
$P -d landing_flight -f /shadow-schema/shadow_flight.sql

# social: drop everything that is not a crawl table
TABLES="$(cat /landing/social_tables.regex)"; EXCL="$(cat /landing/social_exclude.regex)"
$P -d landing_social -v t="$TABLES" -v x="$EXCL" <<'SQL'
SELECT format('DROP TABLE IF EXISTS public.%I CASCADE', relname) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='public' AND c.relkind IN ('r','p') AND NOT c.relispartition AND (c.relname !~ :'t' OR c.relname ~ :'x') \gexec
SQL

# envelope first, so the lane roles' sequence grants cover the new identity sequences
$P -d landing_news   -v lane_schema=raw -f /landing/envelope.sql
$P -d landing_social -v lane_schema=public -f /landing/envelope.sql
$P -d landing_flight -v lane_schema=flight_tracking_adsb -f /landing/envelope.sql
# imagery (v2): what SICD delivers through the relay, as units (lanes/imagery/landing_relay)
$P -d postgres -c "CREATE ROLE collector_imagery LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"
$P -d landing_imagery -v lane_role=collector_imagery -f /landing/imagery_schema.sql
$P -d landing_imagery -v lane_schema=imagery_in -f /landing/envelope.sql
$P -d landing_imagery -c "GRANT USAGE ON SCHEMA landing TO collector_imagery; GRANT USAGE ON ALL SEQUENCES IN SCHEMA imagery_in TO collector_imagery"

# production also has the compatibility view public.tactical_flights (the ingestor re-creates it at start); the DDL
# generator covers the lane schema only, so create it here, before lane_roles hands it to the owner group
$P -d landing_flight -c "CREATE OR REPLACE VIEW public.tactical_flights AS SELECT * FROM flight_tracking_adsb.tactical_flights"

# lane roles exactly as on production (lane_roles.sql), then their landing passwords
$P -d landing_news   -v lane_schema=raw -v lane_role=collector_news -f /landing/lane_roles.sql
$P -d landing_social -v lane_schema=public -v lane_role=collector_social -v lane_tables="$TABLES" -v lane_exclude="$EXCL" \
   -v lane_owner_group=social_crawl_owner -v 'lane_functions=^(clean_text_content|trg_clean_.*)$' -f /landing/lane_roles.sql
$P -d landing_flight -v lane_schema=flight_tracking_adsb -v lane_role=collector_adsb \
   -v lane_owner_group=adsb_crawl_owner -v 'lane_extra_views=^public\.tactical_flights$' -f /landing/lane_roles.sql
$P -d postgres -c "CREATE ROLE app_puller LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 10"
$P -d postgres -c "CREATE ROLE app_controller LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 5"
for r in collector_news collector_social collector_adsb collector_imagery app_puller app_controller; do
  eval pw=\$LANE_PW_$r
  echo "SELECT format('ALTER ROLE %I PASSWORD %L', :'r', :'pw') \gexec" | $P -d postgres -v r="$r" -v pw="$pw" >/dev/null
done
for db in landing_news landing_social landing_flight landing_imagery; do $P -d postgres -c "GRANT CONNECT ON DATABASE $db TO app_puller"; done
$P -d postgres -c "GRANT CONNECT ON DATABASE landing_imagery TO collector_imagery"

# what crosses: news = everything but test junk and KeywordScout's own app tables; social = its crawl tables;
# ADS-B = crawl tables only (same classes as docs/crawling-analysis.html)
$P -d landing_news   -v lane_schema=raw -v publish_tables='.*' \
   -v publish_exclude='^(event_score_test|Gdelt_China_Myanmar_Data|labelled_dataset|china_myanmar_.*|users|url_cache)$' -f /landing/publish.sql
$P -d landing_social -v lane_schema=public -v publish_tables='.*' -v publish_exclude='(_bak|_backup.*)$' -f /landing/publish.sql
# G-68: enrichment columns stay app-side (never overwritten by replication); translation_logs is app-side now
$P -d landing_social -v lane_schema=public -v enrich_cols='^(language|detected_language|translated_.*|embedding)$' \
   -v enrich_tables_exclude='^translation_logs$' -f /landing/enrichment_columns.sql
$P -d landing_flight -v lane_schema=flight_tracking_adsb \
   -v publish_tables='^(tactical_.*|flight_anomalies|border_zone_events|emergency_.*|watch_sightings|mil_track_state|zone_alert_state|flight_day_summary|daily_ingest_stats|classification_master_aircraft_registry|registry_sync_log|aircraft_area_visits|area_tracker_state|pol_aircraft_profiles|fr24_.*|master_.*|airport_country)$' \
   -v publish_exclude='_backup_[0-9]+$' -f /landing/publish.sql

# control channel (control.sql): targets/requests from the app side, one lane per DB (after the publications, so the control tables are published too)
$P -d landing_news   -v lane=news   -v lane_role=collector_news   -f /landing/control.sql
$P -d landing_social -v lane=social -v lane_role=collector_social -f /landing/control.sql
$P -d landing_flight -v lane=adsb   -v lane_role=collector_adsb   -f /landing/control.sql
$P -d landing_imagery -v lane_schema=imagery_in -v publish_tables='.*' -f /landing/publish.sql
$P -d landing_imagery -v lane=imagery -v lane_role=collector_imagery -f /landing/control.sql

# lanes from the crawler network (scram); the puller only from the transfer network; nothing else
cat > "$PGDATA/pg_hba.conf" <<'HBA'
local all all trust
host  landing_news,landing_social,landing_flight,landing_imagery collector_news,collector_social,collector_adsb,collector_imagery 172.30.0.0/24 scram-sha-256
host  landing_news,landing_social,landing_flight,landing_imagery app_puller,app_controller 172.31.0.0/24 scram-sha-256
HBA
# two hosts (deploy/server): the app host reaches the published port from its own address, not the transfer network.
# APP_HOST_CIDR = that address (e.g. 10.0.5.20/32). app_service is the v1.0 shared-DB app account (deploy/server/v1_shared_db.sh).
if [ -n "${APP_HOST_CIDR:-}" ]; then
  echo "host  landing_news,landing_social,landing_flight,landing_imagery app_puller,app_controller,app_service $APP_HOST_CIDR scram-sha-256" >> "$PGDATA/pg_hba.conf"
fi
echo "host  all all 0.0.0.0/0 reject" >> "$PGDATA/pg_hba.conf"
touch "$PGDATA/landing-ready"
echo "landing DB ready"
