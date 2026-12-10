-- SNSF single sign-on (ADDITIVE: one new table, no existing table is changed).
--
-- Authentication of these people happens in SNSF; what they may DO in GeoInt (roles, sectors) stays here, in the existing
-- user_roles / user_region_grants tables. This table links a GeoInt user to the SNSF account that signs in as them and holds
-- the approval state, so nothing that changes in SNSF (a role, a rename) can grant or remove GeoInt access by itself.
-- The primary key is the GeoInt user_id (the key of the `users` table); the SNSF numeric account id is the stable subject.
-- Statements are separated by a line ending in ';'. Do not put a ';' inside string literals.

CREATE TABLE snsf_links (
  user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
  snsf_user_id INTEGER UNIQUE,
  snsf_username TEXT NOT NULL,
  snsf_email TEXT,
  snsf_full_name TEXT,
  snsf_role_hint TEXT,
  snsf_active INTEGER NOT NULL DEFAULT 1,
  approval TEXT NOT NULL DEFAULT 'pending',
  bind_until TEXT,
  origin TEXT NOT NULL DEFAULT 'login',
  approved_by TEXT,
  approved_at TEXT,
  last_seen_at TEXT,
  last_login_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_snsf_links_username ON snsf_links(snsf_username);
CREATE INDEX idx_snsf_links_approval ON snsf_links(approval);
