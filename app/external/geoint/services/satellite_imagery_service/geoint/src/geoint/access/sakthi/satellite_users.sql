-- GeoInt ("satellite") people who sign in with an SNSF account. One row per person, linked to SNSF's own user table.
-- username / password / e-mail / role / active flag are NOT stored here: they stay in app_users and are read through the link.
-- Everything else about the person that GeoInt's own `users` table (DuckDB) holds is kept here, so the two line up column for column.
-- The primary key is the GeoInt user id: the key that GeoInt's roles, sector grants, sessions and audit (DuckDB) are written against.
-- Deleting an SNSF account removes this row too (ON DELETE CASCADE), so SNSF can delete users exactly as it does today.
-- Statements are separated by a line ending in ';' (do not put one inside a string literal).

CREATE TABLE IF NOT EXISTS satellite_users (
  user_id              TEXT PRIMARY KEY,
  snsf_user_id         BIGINT NOT NULL UNIQUE REFERENCES app_users(id) ON UPDATE CASCADE ON DELETE CASCADE,
  customer_id          TEXT NOT NULL,
  full_name            TEXT NOT NULL,
  status               TEXT NOT NULL DEFAULT 'invited' CHECK (status IN ('invited', 'active', 'disabled', 'deleted')),
  password_changed_at  TIMESTAMPTZ,
  must_change_password BOOLEAN NOT NULL DEFAULT FALSE,
  auth_provider        TEXT NOT NULL DEFAULT 'snsf',
  external_id          TEXT,
  attributes_json      JSONB NOT NULL DEFAULT '{}'::jsonb,
  grants_version       INTEGER NOT NULL DEFAULT 1,
  locked_until         TIMESTAMPTZ,
  last_login_at        TIMESTAMPTZ,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at           TIMESTAMPTZ,
  snsf_active          BOOLEAN NOT NULL DEFAULT TRUE,
  approval             TEXT NOT NULL DEFAULT 'pending' CHECK (approval IN ('pending', 'approved', 'denied')),
  origin               TEXT NOT NULL DEFAULT 'login',
  approved_by          TEXT,
  approved_at          TIMESTAMPTZ,
  last_seen_at         TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS satellite_users_approval_idx ON satellite_users (approval);
COMMENT ON TABLE satellite_users IS 'GeoInt (satellite) profile and access state of people who sign in with an SNSF account; identity stays in app_users';
