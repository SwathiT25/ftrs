-- Drops the verification queue and FR24 recovery tables. DESTROYS pending verifications, the FR24 audit trail and the
-- stored credit balance; back them up first. Only for undoing a fresh install.
DROP TABLE IF EXISTS flight_tracking_adsb.aircraft_verification_requests;
DROP TABLE IF EXISTS flight_tracking_adsb.fr24_recovery_audit_log;
DROP TABLE IF EXISTS flight_tracking_adsb.fr24_credit_balance;
