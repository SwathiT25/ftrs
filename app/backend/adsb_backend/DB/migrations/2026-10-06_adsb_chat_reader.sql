-- ADS-B chatbot Stage 3 read layer (docs/ADSB_HYBRID_DB_HARNESS_CHATBOT_REVAMP.md §8, §14).
-- Creates:
--   adsb_chat_owner  NOLOGIN, non-superuser owner of the approved views (owner-privilege views)
--   adsb_chat_reader LOGIN, non-superuser; SELECT on the adsb_chat views ONLY, no base-table grants
--   schema adsb_chat with explicit-column views over flight_tracking_adsb tables
-- The reader's password is set separately at apply time (never stored in this file):
--   ALTER ROLE adsb_chat_reader PASSWORD '<generated>';
-- Rollback: 2026-10-06_adsb_chat_reader.rollback.sql
BEGIN;

CREATE ROLE adsb_chat_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
CREATE ROLE adsb_chat_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION CONNECTION LIMIT 8;

-- Reader session policy: read-only by default, short timeouts, small sort/hash memory, no parallel
-- workers, bounded temp files, and a search_path that only contains the approved schema.
ALTER ROLE adsb_chat_reader SET default_transaction_read_only = on;
ALTER ROLE adsb_chat_reader SET statement_timeout = '5s';
ALTER ROLE adsb_chat_reader SET lock_timeout = '500ms';
ALTER ROLE adsb_chat_reader SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE adsb_chat_reader SET work_mem = '8MB';
ALTER ROLE adsb_chat_reader SET hash_mem_multiplier = 1;
ALTER ROLE adsb_chat_reader SET max_parallel_workers_per_gather = 0;
ALTER ROLE adsb_chat_reader SET temp_file_limit = '128MB';
ALTER ROLE adsb_chat_reader SET search_path = adsb_chat;

-- The owner can read the base tables the views expose; the reader cannot.
GRANT USAGE ON SCHEMA flight_tracking_adsb TO adsb_chat_owner;
GRANT SELECT ON flight_tracking_adsb.tactical_flights, flight_tracking_adsb.tactical_flight_history,
                flight_tracking_adsb.flight_anomalies, flight_tracking_adsb.border_zone_events,
                flight_tracking_adsb.pol_aircraft_profiles, flight_tracking_adsb.tactical_flight_predictions,
                flight_tracking_adsb.master_airport_locations,
                flight_tracking_adsb.classification_master_aircraft_registry
      TO adsb_chat_owner;

CREATE SCHEMA adsb_chat AUTHORIZATION adsb_chat_owner;
REVOKE ALL ON SCHEMA adsb_chat FROM PUBLIC;
GRANT USAGE ON SCHEMA adsb_chat TO adsb_chat_reader;

SET LOCAL ROLE adsb_chat_owner;

CREATE VIEW adsb_chat.live_aircraft AS
SELECT hex, callsign, registration, flight_number, aircraft_type, icao_type_code, aircraft_model,
       manufacturer, operator_code, aircraft_category, aircraft_subcategory, is_foreign_military,
       reg_country, is_country_predicted, lat, lon, alt_baro, alt_geom, ground_speed, heading,
       vertical_rate, squawk, emergency, origin_airport_icao, destination_airport_icao,
       origin_country_code, destination_country_code, border_zone, border_proximity_km,
       nearest_border_country, current_airspace, in_inner_zone, in_restricted_zone,
       "timestamp" AS observed_at, updated_at
FROM flight_tracking_adsb.tactical_flights;

CREATE VIEW adsb_chat.history_observation AS
SELECT hex, callsign, registration, flight_number, aircraft_type, icao_type_code, aircraft_model,
       manufacturer, operator_code, aircraft_category, aircraft_subcategory, is_foreign_military,
       reg_country, lat, lon, alt_geom, ground_speed, heading, vertical_rate, squawk, emergency,
       origin_airport_icao, destination_airport_icao, border_zone, border_proximity_km,
       nearest_border_country, current_airspace, in_inner_zone, "timestamp" AS observed_at
FROM flight_tracking_adsb.tactical_flight_history;

CREATE VIEW adsb_chat.recorded_anomaly AS
SELECT id, hex, callsign, registration, aircraft_type, reg_country, anomaly_type, severity_level,
       description, rule_triggered, detected_lat, detected_lon, in_india_airspace, altitude_ft,
       ground_speed, origin_airport, destination_airport, detected_at, anomaly_start_time,
       anomaly_end_time, duration_seconds, alert_status
FROM flight_tracking_adsb.flight_anomalies;

CREATE VIEW adsb_chat.border_event AS
SELECT id, hex, zone, distance_km, entered_at, exited_at, status
FROM flight_tracking_adsb.border_zone_events;

CREATE VIEW adsb_chat.pol_profile AS
SELECT hex, standard_weekdays, typical_departure_hours, min_cruise_altitude, max_cruise_altitude,
       last_profiled_at
FROM flight_tracking_adsb.pol_aircraft_profiles;

CREATE VIEW adsb_chat.prediction AS
SELECT hex, callsign, source_timestamp, prediction_generated_at, model_run_tag, horizon_minutes,
       current_lat, current_lon, predicted_lat, predicted_lon
FROM flight_tracking_adsb.tactical_flight_predictions;

CREATE VIEW adsb_chat.airport AS
SELECT ident, name, type, iata_code, gps_code, iso_country, iso_region, municipality, is_military,
       latitude_deg, longitude_deg
FROM flight_tracking_adsb.master_airport_locations;

CREATE VIEW adsb_chat.aircraft_registry AS
SELECT icao24, registration, manufacturer, model, typecode, icao_aircraft_type, operator, country,
       category
FROM flight_tracking_adsb.classification_master_aircraft_registry;

RESET ROLE;

GRANT SELECT ON ALL TABLES IN SCHEMA adsb_chat TO adsb_chat_reader;

COMMIT;
