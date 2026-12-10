#!/bin/sh
# Create the scratch DBs and load the DDL generated read-only from production by tools/shadow_schema.py
# (stock pg_dump cannot read ShaktiDB 18.4.1.0). DDL files are placed in deploy/shadow-schema/ at deploy (gitignored).
set -e
for db in shadow_news shadow_social shadow_flight; do psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE $db" || true; done
[ -f /shadow-schema/shadow_news_raw.sql ]       && psql -U "$POSTGRES_USER" -d shadow_news   -v ON_ERROR_STOP=1 -q -f /shadow-schema/shadow_news_raw.sql
[ -f /shadow-schema/shadow_social_public.sql ]  && psql -U "$POSTGRES_USER" -d shadow_social -v ON_ERROR_STOP=1 -q -f /shadow-schema/shadow_social_public.sql
# the ADS-B DDL hands its schema to adsb_admin (prod superuser); here a NOLOGIN owner role is enough
psql -U "$POSTGRES_USER" -d postgres -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='adsb_admin') THEN CREATE ROLE adsb_admin NOLOGIN; END IF; END\$\$"
psql -U "$POSTGRES_USER" -d postgres -c "ALTER DATABASE shadow_flight SET search_path = flight_tracking_adsb, public"
[ -f /shadow-schema/shadow_flight.sql ]         && psql -U "$POSTGRES_USER" -d shadow_flight -v ON_ERROR_STOP=1 -q -f /shadow-schema/shadow_flight.sql
# production also has the compatibility view public.tactical_flights (the ingestor re-creates it at start); the DDL
# generator covers the lane schema only, so create it here, before lane_roles hands it to the owner group
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -q -d shadow_flight -c "CREATE OR REPLACE VIEW public.tactical_flights AS SELECT * FROM flight_tracking_adsb.tactical_flights"

# the lanes connect as the production lane roles (non-owner, own schema only), so the shadow run proves them too
psql -U "$POSTGRES_USER" -d shadow_news   -q -v lane_schema=raw    -v lane_role=collector_news   -f /docker-entrypoint-initdb.d/lane_roles.sql.inc
psql -U "$POSTGRES_USER" -d shadow_social -q -v lane_schema=public -v lane_role=collector_social \
  -v lane_tables="$(cat /docker-entrypoint-initdb.d/social_tables.regex.inc)" -v lane_exclude="$(cat /docker-entrypoint-initdb.d/social_exclude.regex.inc)" \
  -v lane_owner_group=social_crawl_owner -v 'lane_functions=^(clean_text_content|trg_clean_.*)$' \
  -f /docker-entrypoint-initdb.d/lane_roles.sql.inc
psql -U "$POSTGRES_USER" -d shadow_flight -q -v lane_schema=flight_tracking_adsb -v lane_role=collector_adsb \
  -v lane_owner_group=adsb_crawl_owner -v 'lane_extra_views=^public\.tactical_flights$' -f /docker-entrypoint-initdb.d/lane_roles.sql.inc
echo "shadow schemas loaded"
