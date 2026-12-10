-- Imagery landing (v2): what the SICD ingestion_service delivers, kept as the units it sends (endpoint + key + payload).
-- Run on landing_imagery AND on app_imagery (same structure, so the subscription maps 1:1), then envelope.sql with
-- lane_schema=imagery_in. Grants (landing only): -v lane_role=collector_imagery.
\set ON_ERROR_STOP on
\if :{?lane_role}
\else
  \set lane_role ''
\endif
CREATE SCHEMA IF NOT EXISTS imagery_in;
CREATE TABLE IF NOT EXISTS imagery_in.units (
  endpoint    text NOT NULL CHECK (endpoint IN ('osm-events', 'osm-status', 'nightlight', 'mosaics', 'annotations')),
  unit_key    text NOT NULL CHECK (length(unit_key) BETWEEN 1 AND 512),
  payload     jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
  received_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (endpoint, unit_key)
);
SELECT format('GRANT USAGE ON SCHEMA imagery_in TO %I', :'lane_role'),
       format('GRANT SELECT, INSERT, UPDATE ON imagery_in.units TO %I', :'lane_role')
WHERE :'lane_role' <> '' \gexec
