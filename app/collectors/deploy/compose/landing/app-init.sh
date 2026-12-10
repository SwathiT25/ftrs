#!/bin/sh
# v2 app side (air-gapped zone): stands in for the production app databases in the local run. Same DDL as production
# (app tables included), the envelope on the replicated tables only, and NO route to the crawler network: it reaches
# landing-pg only over the transfer network, as the puller, through a subscription it creates itself (pull).
set -e
P="psql -v ON_ERROR_STOP=1 -U $POSTGRES_USER -q"
for db in app_news app_social app_flight app_imagery; do $P -d postgres -c "CREATE DATABASE $db"; done
$P -d app_news   -f /shadow-schema/shadow_news_raw.sql
$P -d app_social -f /shadow-schema/shadow_social_public.sql
$P -d app_social -f /landing/social_functions.sql
$P -d postgres -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='adsb_admin') THEN CREATE ROLE adsb_admin NOLOGIN; END IF; END\$\$"
$P -d postgres -c "ALTER DATABASE app_flight SET search_path = flight_tracking_adsb, public"
$P -d app_flight -f /shadow-schema/shadow_flight.sql
# the same envelope (columns, keys) on exactly the tables that landing publishes
$P -d app_news   -v lane_schema=raw \
   -v envelope_exclude='^(event_score_test|Gdelt_China_Myanmar_Data|labelled_dataset|china_myanmar_.*|users|url_cache)$' -f /landing/envelope.sql
$P -d app_social -v lane_schema=public -v envelope_tables="$(cat /landing/social_tables.regex)" \
   -v envelope_exclude="$(cat /landing/social_exclude.regex)|(_bak|_backup.*)$" -f /landing/envelope.sql
$P -d app_flight -v lane_schema=flight_tracking_adsb \
   -v envelope_tables='^(tactical_.*|flight_anomalies|border_zone_events|emergency_.*|watch_sightings|mil_track_state|zone_alert_state|flight_day_summary|daily_ingest_stats|classification_master_aircraft_registry|registry_sync_log|aircraft_area_visits|area_tracker_state|pol_aircraft_profiles|fr24_.*|master_.*|airport_country)$' \
   -v envelope_exclude='_backup_[0-9]+$' -f /landing/envelope.sql
# control tables (structure only: the subscription fills them with what the app side wrote to landing)
$P -d app_imagery -f /landing/imagery_schema.sql
$P -d app_imagery -v lane_schema=imagery_in -f /landing/envelope.sql
for db in app_news app_social app_flight app_imagery; do $P -d $db -v structure_only=1 -f /landing/control.sql; done
touch "$PGDATA/app-ready"
echo "app DB ready"
