SET search_path = flight_tracking_adsb;
DROP TABLE IF EXISTS mil_track_state;
ALTER TABLE classification_master_aircraft_registry
    DROP COLUMN IF EXISTS category_source,
    DROP COLUMN IF EXISTS category_updated_at;
-- The rules_config text/array edits are not reverted (previous wording: SEED_RULES in git before 2026-10-11).
