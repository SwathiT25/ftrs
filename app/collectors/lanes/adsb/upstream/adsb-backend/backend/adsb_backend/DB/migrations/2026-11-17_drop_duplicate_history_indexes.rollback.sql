-- Recreates the dropped duplicates (only needed if the idx_tfh_* copies are ever removed).
-- Each build takes a while on ~59M rows; run each statement on its own.
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fh_hex_ts ON flight_tracking_adsb.tactical_flight_history USING btree (hex, "timestamp" DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fh_callsign ON flight_tracking_adsb.tactical_flight_history USING btree (callsign, "timestamp" DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_fh_ts ON flight_tracking_adsb.tactical_flight_history USING btree ("timestamp" DESC);
