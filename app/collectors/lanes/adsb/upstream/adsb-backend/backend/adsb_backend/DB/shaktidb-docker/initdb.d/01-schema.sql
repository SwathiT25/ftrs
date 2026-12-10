-- ============================================================================
-- ShaktiDB ADSB Schema — First-boot initialisation
-- Mirrors flight_tracking_adsb schema from fortress_ntxx_db exactly.
-- This file runs ONCE on first container start against an empty pgdata.
-- ============================================================================

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

-- ─────────────────────────────────────────────────────────────────────────────
-- Schema
-- ─────────────────────────────────────────────────────────────────────────────

CREATE SCHEMA IF NOT EXISTS flight_tracking_adsb;

-- ─────────────────────────────────────────────────────────────────────────────
-- Role: app-level user (the one the backend and ingestor connect as)
-- ─────────────────────────────────────────────────────────────────────────────
-- The superuser created by POSTGRES_USER in .env is 'adsb_admin'; grant it
-- ownership of the schema so it can create tables freely.
ALTER SCHEMA flight_tracking_adsb OWNER TO adsb_admin;

-- ─────────────────────────────────────────────────────────────────────────────
-- Trigger functions
-- ─────────────────────────────────────────────────────────────────────────────

CREATE OR REPLACE FUNCTION flight_tracking_adsb.fix_indian_flights_trigger()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.hex ~* '^8[0-3]' THEN
        NEW.reg_country := 'India';
        NEW.is_foreign_military := false;
        IF NEW.hex = '800796' THEN
            NEW.registration := 'CB-8009';
            NEW.aircraft_type := 'military';
            NEW.category := 'Military';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION flight_tracking_adsb.prevent_indian_anomalies_trigger()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.hex ~* '^8[0-3]' AND NEW.anomaly_type IN ('unauthorized_entry', 'boundary_violation') THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END;
$$;

SET default_tablespace = '';
SET default_table_access_method = heap;

-- ─────────────────────────────────────────────────────────────────────────────
-- Tables
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE flight_tracking_adsb.adsb_watchlist (
    id integer NOT NULL,
    icao_hex character varying(20),
    callsign character varying(30),
    category character varying(150) DEFAULT 'Commercial'::character varying,
    sub_category character varying(255) DEFAULT 'Passenger'::character varying,
    country character varying(100),
    notes text,
    added_by character varying(100) DEFAULT 'System'::character varying,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    aircraft_type character varying(100)
);

CREATE SEQUENCE flight_tracking_adsb.adsb_watchlist_id_seq
    AS integer START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.adsb_watchlist_id_seq
    OWNED BY flight_tracking_adsb.adsb_watchlist.id;
ALTER TABLE ONLY flight_tracking_adsb.adsb_watchlist
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.adsb_watchlist_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.alert_recipients (
    id bigint NOT NULL,
    name text NOT NULL,
    email text,
    phone text,
    created_at timestamp with time zone DEFAULT now()
);

CREATE SEQUENCE flight_tracking_adsb.alert_recipients_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.alert_recipients_id_seq
    OWNED BY flight_tracking_adsb.alert_recipients.id;
ALTER TABLE ONLY flight_tracking_adsb.alert_recipients
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.alert_recipients_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.alert_settings (
    id integer NOT NULL,
    smtp_server text,
    smtp_port integer DEFAULT 587,
    smtp_user text,
    smtp_password text,
    webhook_url text,
    twilio_account_sid text,
    twilio_auth_token text,
    twilio_phone text,
    CONSTRAINT alert_settings_id_check CHECK ((id = 1))
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.border_zone_events (
    id integer NOT NULL,
    hex character varying(20),
    zone character varying(100),
    distance_km double precision,
    entered_at timestamp with time zone,
    exited_at timestamp with time zone,
    resolved_by character varying(100),
    notes text,
    status character varying(50) DEFAULT 'OPEN'::character varying,
    resolution_notes text,
    resolved_at timestamp with time zone
);

CREATE SEQUENCE flight_tracking_adsb.border_zone_events_id_seq
    AS integer START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.border_zone_events_id_seq
    OWNED BY flight_tracking_adsb.border_zone_events.id;
ALTER TABLE ONLY flight_tracking_adsb.border_zone_events
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.border_zone_events_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.chat_sessions (
    id bigint NOT NULL,
    title text DEFAULT 'Untitled'::text NOT NULL,
    messages jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

CREATE SEQUENCE flight_tracking_adsb.chat_sessions_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.chat_sessions_id_seq
    OWNED BY flight_tracking_adsb.chat_sessions.id;
ALTER TABLE ONLY flight_tracking_adsb.chat_sessions
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.chat_sessions_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.classification_master_aircraft_registry (
    icao24 text NOT NULL,
    registration text,
    manufacturer text,
    model text,
    typecode text,
    serial_number text,
    owner text,
    operator text,
    icao_aircraft_type text,
    category text,
    year_built text,
    registered_until text,
    status text,
    source text DEFAULT 'system'::text,
    country text,
    is_vip boolean DEFAULT false,
    alternate_hexes text[] DEFAULT '{}'::text[],
    last_seen_date text
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.custom_rules (
    id bigint NOT NULL,
    rule_code character varying(50) NOT NULL,
    rule_name character varying(255) NOT NULL,
    category character varying(100) DEFAULT 'Custom'::character varying,
    severity character varying(50) DEFAULT 'medium'::character varying,
    description text,
    expression text,
    is_active boolean DEFAULT true,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now()
);

CREATE SEQUENCE flight_tracking_adsb.custom_rules_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.custom_rules_id_seq
    OWNED BY flight_tracking_adsb.custom_rules.id;
ALTER TABLE ONLY flight_tracking_adsb.custom_rules
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.custom_rules_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.custom_user_rules (
    rule_code character varying(32) NOT NULL,
    name character varying(128) NOT NULL,
    category character varying(64) DEFAULT 'Custom Rule'::character varying NOT NULL,
    anomaly_type character varying(64) DEFAULT 'custom_user_anomaly'::character varying NOT NULL,
    severity_level character varying(32) DEFAULT 'high'::character varying NOT NULL,
    enabled boolean DEFAULT true,
    send_email boolean DEFAULT true,
    send_notification boolean DEFAULT true,
    description text,
    logic_operator character varying(8) DEFAULT 'AND'::character varying,
    conditions jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_by character varying(128) DEFAULT 'admin'::character varying,
    created_at timestamp with time zone DEFAULT now(),
    last_updated_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.dedup_cache (
    id bigint NOT NULL,
    hex text NOT NULL,
    callsign text,
    lat double precision,
    lon double precision,
    alt_baro text,
    ground_speed real,
    heading integer,
    hash_value text,
    first_seen timestamp with time zone DEFAULT now(),
    last_seen timestamp with time zone DEFAULT now(),
    count integer DEFAULT 1
);

CREATE SEQUENCE flight_tracking_adsb.dedup_cache_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.dedup_cache_id_seq
    OWNED BY flight_tracking_adsb.dedup_cache.id;
ALTER TABLE ONLY flight_tracking_adsb.dedup_cache
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.dedup_cache_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.flight_anomalies (
    id bigint NOT NULL,
    hex text NOT NULL,
    callsign text,
    registration text,
    aircraft_type text,
    manufacturer text,
    reg_country text,
    anomaly_type text NOT NULL,
    severity_level text NOT NULL,
    description text,
    detected_lat double precision,
    detected_lon double precision,
    in_india_airspace boolean DEFAULT false,
    region_info text,
    heading integer,
    ground_speed real,
    vertical_rate integer,
    altitude_ft integer,
    origin_airport text,
    destination_airport text,
    origin_country text,
    destination_country text,
    route_code text,
    rule_triggered text,
    rule_parameters jsonb,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    anomaly_start_time timestamp with time zone,
    anomaly_end_time timestamp with time zone,
    duration_seconds integer,
    source_api text,
    alert_status text DEFAULT 'active'::text,
    alert_acknowledged_by text,
    alert_acknowledged_at timestamp with time zone,
    notes text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    alert_notified boolean DEFAULT false
);

CREATE SEQUENCE flight_tracking_adsb.flight_anomalies_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.flight_anomalies_id_seq
    OWNED BY flight_tracking_adsb.flight_anomalies.id;
ALTER TABLE ONLY flight_tracking_adsb.flight_anomalies
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.flight_anomalies_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.master_airport_locations (
    ident character varying(20) NOT NULL,
    type character varying(50),
    name character varying(255),
    latitude_deg double precision,
    longitude_deg double precision,
    elevation_ft integer,
    iso_country character varying(10),
    iso_region character varying(20),
    municipality character varying(255),
    scheduled_service character varying(10),
    gps_code character varying(20),
    iata_code character varying(10),
    local_code character varying(20),
    coordinates text,
    is_military boolean DEFAULT false,
    sources text[],
    source_count integer DEFAULT 1,
    updated_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.master_countries (
    code character varying(10) NOT NULL,
    name character varying(255) NOT NULL
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.password_reset_requests (
    id bigint NOT NULL,
    user_id bigint,
    requested_password_hash character varying(255) NOT NULL,
    requested_salt character varying(255) NOT NULL,
    status character varying(50) DEFAULT 'pending'::character varying,
    created_at timestamp with time zone DEFAULT now(),
    resolved_at timestamp with time zone
);

CREATE SEQUENCE flight_tracking_adsb.password_reset_requests_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.password_reset_requests_id_seq
    OWNED BY flight_tracking_adsb.password_reset_requests.id;
ALTER TABLE ONLY flight_tracking_adsb.password_reset_requests
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.password_reset_requests_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.pol_aircraft_profiles (
    hex character varying(6) NOT NULL,
    standard_weekdays integer[],
    typical_departure_hours integer[],
    min_cruise_altitude integer,
    max_cruise_altitude integer,
    frequent_routes jsonb,
    spatial_corridors jsonb,
    last_profiled_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.registry_sync_log (
    id integer NOT NULL,
    "timestamp" timestamp with time zone DEFAULT now(),
    trigger_type text DEFAULT 'schedule'::text,
    sources text NOT NULL,
    rows_fetched integer DEFAULT 0,
    rows_merged integer DEFAULT 0,
    newly_inserted integer DEFAULT 0,
    rows_updated integer DEFAULT 0,
    rows_skipped integer DEFAULT 0,
    status text DEFAULT 'SUCCESS'::text,
    execution_time_sec double precision DEFAULT 0.0,
    error_message text
);

CREATE SEQUENCE flight_tracking_adsb.registry_sync_log_id_seq
    AS integer START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.registry_sync_log_id_seq
    OWNED BY flight_tracking_adsb.registry_sync_log.id;
ALTER TABLE ONLY flight_tracking_adsb.registry_sync_log
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.registry_sync_log_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.role_menu_permissions (
    role character varying(50) NOT NULL,
    allowed_menus text[] NOT NULL,
    updated_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.rules_config (
    rule_code character varying(32) NOT NULL,
    name character varying(128) NOT NULL,
    category character varying(64) NOT NULL,
    anomaly_type character varying(64) NOT NULL,
    severity_level character varying(32) NOT NULL,
    enabled boolean DEFAULT true,
    send_email boolean DEFAULT true,
    send_notification boolean DEFAULT true,
    thresholds jsonb DEFAULT '{}'::jsonb,
    monitored_countries jsonb DEFAULT '[]'::jsonb,
    description text,
    last_updated_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.sent_alerts_log (
    id bigint NOT NULL,
    user_id bigint,
    alert_code integer NOT NULL,
    channel character varying(50) NOT NULL,
    recipient_address character varying(255) NOT NULL,
    subject character varying(255),
    message text NOT NULL,
    status character varying(50) DEFAULT 'sent'::character varying,
    sent_at timestamp with time zone DEFAULT now()
);

CREATE SEQUENCE flight_tracking_adsb.sent_alerts_log_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.sent_alerts_log_id_seq
    OWNED BY flight_tracking_adsb.sent_alerts_log.id;
ALTER TABLE ONLY flight_tracking_adsb.sent_alerts_log
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.sent_alerts_log_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.tactical_flight_history (
    id bigint NOT NULL,
    hex text NOT NULL,
    callsign text,
    registration text,
    aircraft_type text,
    lat double precision,
    lon double precision,
    alt_baro text,
    alt_geom integer,
    ground_speed real,
    heading integer,
    vertical_rate integer,
    squawk text,
    emergency text,
    in_inner_zone boolean,
    region_category text,
    db_flags integer DEFAULT 0,
    category text,
    registered_owner text,
    operator_code text,
    icao_type_code text,
    aircraft_model text,
    manufacturer text,
    origin_airport_icao text,
    destination_airport_icao text,
    reg_country text,
    duplicate_count integer DEFAULT 0,
    last_seen_source text,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    fr24_id text,
    flight_number text,
    painted_as text,
    operating_as text,
    eta timestamp with time zone,
    aircraft_category text,
    aircraft_subcategory text,
    border_proximity_km double precision,
    border_zone text,
    nearest_border_country text,
    zone_entered_at timestamp with time zone,
    is_foreign_military boolean DEFAULT false,
    border_closing_speed double precision,
    current_airspace text,
    is_country_predicted boolean DEFAULT false
);

CREATE SEQUENCE flight_tracking_adsb.tactical_flight_history_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.tactical_flight_history_id_seq
    OWNED BY flight_tracking_adsb.tactical_flight_history.id;
ALTER TABLE ONLY flight_tracking_adsb.tactical_flight_history
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.tactical_flight_history_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.tactical_flight_predictions (
    id bigint NOT NULL,
    hex text,
    callsign text,
    lat double precision,
    lon double precision,
    source_timestamp timestamp with time zone,
    prediction_generated_at timestamp with time zone,
    model_run_tag text,
    horizon_minutes integer,
    current_lat double precision,
    current_lon double precision,
    predicted_lat double precision,
    predicted_lon double precision,
    delta_north_m real,
    delta_east_m real,
    created_at timestamp with time zone
);

CREATE SEQUENCE flight_tracking_adsb.tactical_flight_predictions_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.tactical_flight_predictions_id_seq
    OWNED BY flight_tracking_adsb.tactical_flight_predictions.id;
ALTER TABLE ONLY flight_tracking_adsb.tactical_flight_predictions
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.tactical_flight_predictions_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.tactical_flights (
    hex text NOT NULL,
    callsign text,
    registration text,
    aircraft_type text,
    db_flags integer DEFAULT 0,
    category text,
    lat double precision,
    lon double precision,
    alt_baro text,
    alt_geom integer,
    ground_speed real DEFAULT 0,
    ias real,
    tas real,
    mach real,
    vertical_rate integer DEFAULT 0,
    geom_rate integer,
    heading integer DEFAULT 0,
    track_rate real,
    roll real,
    mag_heading real,
    true_heading integer DEFAULT 0,
    target_altitude integer,
    target_heading integer,
    nav_modes text,
    squawk text,
    emergency text DEFAULT 'none'::text,
    seen_pos real,
    seen real,
    nic integer,
    wind_direction real,
    wind_speed real,
    oat real,
    tat real,
    in_inner_zone boolean DEFAULT false,
    in_restricted_zone boolean DEFAULT false,
    region_category text,
    registered_owner text,
    operator_code text,
    icao_type_code text,
    aircraft_model text,
    manufacturer text,
    route_code text,
    origin_airport_icao text,
    destination_airport_icao text,
    origin_airport_name text,
    destination_airport_name text,
    origin_airport_iata text,
    destination_airport_iata text,
    origin_country_code text,
    destination_country_code text,
    origin_region_name text,
    destination_region_name text,
    reg_country text,
    last_seen_source text,
    duplicate_count integer DEFAULT 0,
    "timestamp" timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    fr24_id text,
    flight_number text,
    painted_as text,
    operating_as text,
    eta timestamp with time zone,
    aircraft_category text,
    aircraft_subcategory text,
    border_proximity_km double precision,
    border_zone text,
    nearest_border_country text,
    zone_entered_at timestamp with time zone,
    is_foreign_military boolean DEFAULT false,
    border_closing_speed double precision,
    current_airspace text,
    is_country_predicted boolean DEFAULT false
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.user_alert_preferences (
    user_id bigint NOT NULL,
    selected_alerts integer[] DEFAULT ARRAY[1, 2, 3, 4, 5],
    email_alerts_approved boolean DEFAULT false,
    sms_alerts_approved boolean DEFAULT false,
    requested_alerts integer[],
    email_alerts_requested boolean,
    sms_alerts_requested boolean,
    updated_at timestamp with time zone DEFAULT now()
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.user_change_requests (
    id bigint NOT NULL,
    user_id bigint,
    request_type character varying(50) NOT NULL,
    requested_data jsonb NOT NULL,
    status character varying(50) DEFAULT 'pending'::character varying,
    created_at timestamp with time zone DEFAULT now(),
    resolved_at timestamp with time zone
);

CREATE SEQUENCE flight_tracking_adsb.user_change_requests_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.user_change_requests_id_seq
    OWNED BY flight_tracking_adsb.user_change_requests.id;
ALTER TABLE ONLY flight_tracking_adsb.user_change_requests
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.user_change_requests_id_seq'::regclass);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.user_sessions (
    token character varying(64) NOT NULL,
    user_id bigint,
    created_at timestamp with time zone DEFAULT now(),
    expires_at timestamp with time zone NOT NULL
);

-- ---------------------------------------------------------------------------

CREATE TABLE flight_tracking_adsb.users (
    id bigint NOT NULL,
    email character varying(255) NOT NULL,
    password_hash character varying(255) NOT NULL,
    salt character varying(255) NOT NULL,
    full_name character varying(255),
    phone_number character varying(50),
    role character varying(50) DEFAULT 'user'::character varying,
    is_approved boolean DEFAULT false,
    created_at timestamp with time zone DEFAULT now(),
    is_active boolean DEFAULT true,
    allowed_menus text[] DEFAULT ARRAY['dashboard'::text, 'chat'::text, 'statistics'::text, 'alerts'::text]
);

CREATE SEQUENCE flight_tracking_adsb.users_id_seq
    START WITH 1 INCREMENT BY 1 NO MINVALUE NO MAXVALUE CACHE 1;
ALTER SEQUENCE flight_tracking_adsb.users_id_seq
    OWNED BY flight_tracking_adsb.users.id;
ALTER TABLE ONLY flight_tracking_adsb.users
    ALTER COLUMN id SET DEFAULT nextval('flight_tracking_adsb.users_id_seq'::regclass);

-- ─────────────────────────────────────────────────────────────────────────────
-- Primary keys & unique constraints
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE ONLY flight_tracking_adsb.adsb_watchlist
    ADD CONSTRAINT adsb_watchlist_pkey PRIMARY KEY (id);
ALTER TABLE ONLY flight_tracking_adsb.adsb_watchlist
    ADD CONSTRAINT uq_watchlist_hex_callsign UNIQUE (icao_hex, callsign);

ALTER TABLE ONLY flight_tracking_adsb.alert_recipients
    ADD CONSTRAINT alert_recipients_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.alert_settings
    ADD CONSTRAINT alert_settings_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.border_zone_events
    ADD CONSTRAINT border_zone_events_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.chat_sessions
    ADD CONSTRAINT chat_sessions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.classification_master_aircraft_registry
    ADD CONSTRAINT classification_master_aircraft_registry_pkey PRIMARY KEY (icao24);

ALTER TABLE ONLY flight_tracking_adsb.custom_rules
    ADD CONSTRAINT custom_rules_pkey PRIMARY KEY (id);
ALTER TABLE ONLY flight_tracking_adsb.custom_rules
    ADD CONSTRAINT custom_rules_rule_code_key UNIQUE (rule_code);

ALTER TABLE ONLY flight_tracking_adsb.custom_user_rules
    ADD CONSTRAINT custom_user_rules_pkey PRIMARY KEY (rule_code);

ALTER TABLE ONLY flight_tracking_adsb.dedup_cache
    ADD CONSTRAINT dedup_cache_pkey PRIMARY KEY (id);
ALTER TABLE ONLY flight_tracking_adsb.dedup_cache
    ADD CONSTRAINT dedup_cache_hash_value_key UNIQUE (hash_value);

ALTER TABLE ONLY flight_tracking_adsb.flight_anomalies
    ADD CONSTRAINT flight_anomalies_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.master_airport_locations
    ADD CONSTRAINT master_airport_locations_pkey PRIMARY KEY (ident);

ALTER TABLE ONLY flight_tracking_adsb.master_countries
    ADD CONSTRAINT master_countries_pkey PRIMARY KEY (code);

ALTER TABLE ONLY flight_tracking_adsb.password_reset_requests
    ADD CONSTRAINT password_reset_requests_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.pol_aircraft_profiles
    ADD CONSTRAINT pol_aircraft_profiles_pkey PRIMARY KEY (hex);

ALTER TABLE ONLY flight_tracking_adsb.registry_sync_log
    ADD CONSTRAINT registry_sync_log_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.role_menu_permissions
    ADD CONSTRAINT role_menu_permissions_pkey PRIMARY KEY (role);

ALTER TABLE ONLY flight_tracking_adsb.rules_config
    ADD CONSTRAINT rules_config_pkey PRIMARY KEY (rule_code);

ALTER TABLE ONLY flight_tracking_adsb.sent_alerts_log
    ADD CONSTRAINT sent_alerts_log_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.tactical_flight_history
    ADD CONSTRAINT tactical_flight_history_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.tactical_flight_predictions
    ADD CONSTRAINT tactical_flight_predictions_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.tactical_flights
    ADD CONSTRAINT tactical_flights_pkey PRIMARY KEY (hex);

ALTER TABLE ONLY flight_tracking_adsb.user_alert_preferences
    ADD CONSTRAINT user_alert_preferences_pkey PRIMARY KEY (user_id);

ALTER TABLE ONLY flight_tracking_adsb.user_change_requests
    ADD CONSTRAINT user_change_requests_pkey PRIMARY KEY (id);

ALTER TABLE ONLY flight_tracking_adsb.user_sessions
    ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (token);

ALTER TABLE ONLY flight_tracking_adsb.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);
ALTER TABLE ONLY flight_tracking_adsb.users
    ADD CONSTRAINT users_email_key UNIQUE (email);

-- ─────────────────────────────────────────────────────────────────────────────
-- Indexes
-- ─────────────────────────────────────────────────────────────────────────────

CREATE INDEX idx_anom_detected ON flight_tracking_adsb.flight_anomalies USING btree (detected_at DESC);
CREATE INDEX idx_anom_hex_type ON flight_tracking_adsb.flight_anomalies USING btree (hex, anomaly_type, detected_at DESC);
CREATE INDEX idx_anom_india ON flight_tracking_adsb.flight_anomalies USING btree (in_india_airspace, detected_at DESC);
CREATE INDEX idx_anom_severity ON flight_tracking_adsb.flight_anomalies USING btree (severity_level, detected_at DESC);
CREATE INDEX idx_anom_status ON flight_tracking_adsb.flight_anomalies USING btree (alert_status, detected_at DESC);

CREATE INDEX idx_border_events_hex ON flight_tracking_adsb.border_zone_events USING btree (hex);
CREATE INDEX idx_border_events_status ON flight_tracking_adsb.border_zone_events USING btree (status);
CREATE INDEX idx_border_events_zone ON flight_tracking_adsb.border_zone_events USING btree (zone);

CREATE INDEX idx_chat_sessions_updated ON flight_tracking_adsb.chat_sessions USING btree (updated_at DESC);

CREATE INDEX idx_dedup_hex ON flight_tracking_adsb.dedup_cache USING btree (hex);
CREATE INDEX idx_dedup_last_seen ON flight_tracking_adsb.dedup_cache USING btree (last_seen DESC);

CREATE INDEX idx_fh_callsign ON flight_tracking_adsb.tactical_flight_history USING btree (callsign, "timestamp" DESC);
CREATE INDEX idx_fh_cat_ts ON flight_tracking_adsb.tactical_flight_history USING btree (aircraft_category, "timestamp" DESC);
CREATE INDEX idx_fh_current_airspace ON flight_tracking_adsb.tactical_flight_history USING btree (lower(current_airspace), "timestamp" DESC);
CREATE INDEX idx_fh_hex_ts ON flight_tracking_adsb.tactical_flight_history USING btree (hex, "timestamp" DESC);
CREATE INDEX idx_fh_reg_country ON flight_tracking_adsb.tactical_flight_history USING btree (lower(reg_country), "timestamp" DESC);
CREATE INDEX idx_fh_ts ON flight_tracking_adsb.tactical_flight_history USING btree ("timestamp" DESC);
CREATE INDEX idx_fh_zone ON flight_tracking_adsb.tactical_flight_history USING btree (in_inner_zone, "timestamp" DESC);

CREATE INDEX idx_mal_coords ON flight_tracking_adsb.master_airport_locations USING btree (latitude_deg, longitude_deg);

CREATE INDEX idx_pred_hex ON flight_tracking_adsb.tactical_flight_predictions USING btree (hex, prediction_generated_at DESC);

CREATE INDEX idx_tf_aircraft_type ON flight_tracking_adsb.tactical_flights USING btree (aircraft_type);
CREATE INDEX idx_tf_callsign ON flight_tracking_adsb.tactical_flights USING btree (callsign);
CREATE INDEX idx_tf_db_flags ON flight_tracking_adsb.tactical_flights USING btree (db_flags);
CREATE INDEX idx_tf_updated_at ON flight_tracking_adsb.tactical_flights USING btree (updated_at DESC);
CREATE INDEX idx_tf_zone ON flight_tracking_adsb.tactical_flights USING btree (in_inner_zone);

-- ─────────────────────────────────────────────────────────────────────────────
-- Triggers
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TRIGGER trg_fix_indian_flights
    BEFORE INSERT OR UPDATE ON flight_tracking_adsb.tactical_flights
    FOR EACH ROW EXECUTE FUNCTION flight_tracking_adsb.fix_indian_flights_trigger();

CREATE TRIGGER trg_prevent_indian_anomalies
    BEFORE INSERT ON flight_tracking_adsb.flight_anomalies
    FOR EACH ROW EXECUTE FUNCTION flight_tracking_adsb.prevent_indian_anomalies_trigger();

-- ─────────────────────────────────────────────────────────────────────────────
-- Foreign keys
-- ─────────────────────────────────────────────────────────────────────────────

ALTER TABLE ONLY flight_tracking_adsb.password_reset_requests
    ADD CONSTRAINT password_reset_requests_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES flight_tracking_adsb.users(id) ON DELETE CASCADE;

ALTER TABLE ONLY flight_tracking_adsb.sent_alerts_log
    ADD CONSTRAINT sent_alerts_log_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES flight_tracking_adsb.users(id) ON DELETE CASCADE;

ALTER TABLE ONLY flight_tracking_adsb.user_change_requests
    ADD CONSTRAINT user_change_requests_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES flight_tracking_adsb.users(id) ON DELETE CASCADE;

ALTER TABLE ONLY flight_tracking_adsb.user_sessions
    ADD CONSTRAINT user_sessions_user_id_fkey
    FOREIGN KEY (user_id) REFERENCES flight_tracking_adsb.users(id) ON DELETE CASCADE;

-- ─────────────────────────────────────────────────────────────────────────────
-- Public-schema compatibility view (ingestor writes to schema-qualified tables;
-- some legacy queries use unqualified table names via search_path)
-- ─────────────────────────────────────────────────────────────────────────────

CREATE OR REPLACE VIEW public.tactical_flights AS
    SELECT * FROM flight_tracking_adsb.tactical_flights;

-- ─────────────────────────────────────────────────────────────────────────────
-- Done
-- ─────────────────────────────────────────────────────────────────────────────
