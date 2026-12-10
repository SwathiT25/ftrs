-- Rollback for 2026-10-06_adsb_chat_reader.sql
BEGIN;
DROP SCHEMA IF EXISTS adsb_chat CASCADE;
REVOKE ALL ON ALL TABLES IN SCHEMA flight_tracking_adsb FROM adsb_chat_owner;
REVOKE ALL ON SCHEMA flight_tracking_adsb FROM adsb_chat_owner;
DROP ROLE IF EXISTS adsb_chat_reader;
DROP ROLE IF EXISTS adsb_chat_owner;
COMMIT;
