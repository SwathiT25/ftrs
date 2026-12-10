-- App side, app copy of the flight DB: the MIL parity worker's account (enrich/adsb_mil_parity.py). Read-only on the
-- replicated tables it needs; its own state and would-be alerts live in schema appside. Sends nothing.
-- psql -d app_flight -v pw=... -f sql/appside_adsb.sql             (idempotent)
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE appside_adsb LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_adsb') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO appside_adsb', current_database()) \gexec
GRANT USAGE ON SCHEMA flight_tracking_adsb TO appside_adsb;
GRANT SELECT ON flight_tracking_adsb.tactical_flight_history, flight_tracking_adsb.flight_anomalies,
                flight_tracking_adsb.classification_master_aircraft_registry, flight_tracking_adsb.rules_config TO appside_adsb;
CREATE SCHEMA IF NOT EXISTS appside;
GRANT USAGE, CREATE ON SCHEMA appside TO appside_adsb;
