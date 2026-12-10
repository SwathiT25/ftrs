-- Access Engine schema v1 (portable between SQLite and PostgreSQL: TEXT/INTEGER only, ISO-8601 UTC timestamps).
-- Statements are separated by a line ending in ';'. Do not put a ';' inside string literals.

CREATE TABLE users (
  user_id TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  full_name TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'invited',
  password_hash TEXT,
  password_changed_at TEXT,
  must_change_password INTEGER NOT NULL DEFAULT 0,
  auth_provider TEXT NOT NULL DEFAULT 'local',
  external_id TEXT,
  attributes_json TEXT NOT NULL DEFAULT '{}',
  grants_version INTEGER NOT NULL DEFAULT 1,
  locked_until TEXT,
  last_login_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  deleted_at TEXT
);

CREATE TABLE password_history (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  hash TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_password_history_user ON password_history(user_id);

CREATE TABLE mfa_totp (
  user_id TEXT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
  secret_enc TEXT NOT NULL,
  enabled_at TEXT,
  last_used_step INTEGER
);

CREATE TABLE mfa_recovery_codes (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL,
  used_at TEXT
);
CREATE INDEX idx_mfa_recovery_user ON mfa_recovery_codes(user_id);

CREATE TABLE one_time_tokens (
  token_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  purpose TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  created_by TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE login_challenges (
  challenge_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  expires_at TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  used_at TEXT,
  ip TEXT,
  user_agent TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE roles (
  role_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  label TEXT,
  description TEXT,
  source TEXT NOT NULL DEFAULT 'module',
  is_system INTEGER NOT NULL DEFAULT 0,
  region_scope TEXT NOT NULL DEFAULT 'granted'
);

CREATE TABLE permissions (
  permission_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  category TEXT NOT NULL,
  description TEXT
);

CREATE TABLE role_permissions (
  role_id TEXT NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
  permission_id TEXT NOT NULL REFERENCES permissions(permission_id) ON DELETE CASCADE,
  PRIMARY KEY (role_id, permission_id)
);

CREATE TABLE user_roles (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  role_id TEXT NOT NULL REFERENCES roles(role_id) ON DELETE CASCADE,
  expires_at TEXT,
  granted_by TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, role_id)
);

CREATE TABLE role_grant_requests (
  request_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  role_id TEXT NOT NULL,
  requested_by TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  decided_by TEXT,
  created_at TEXT NOT NULL,
  decided_at TEXT
);

CREATE TABLE region_groups (
  group_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  description TEXT,
  source TEXT NOT NULL DEFAULT 'admin'
);

CREATE TABLE region_group_members (
  group_id TEXT NOT NULL REFERENCES region_groups(group_id) ON DELETE CASCADE,
  location_id INTEGER NOT NULL,
  PRIMARY KEY (group_id, location_id)
);

CREATE TABLE user_region_grants (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  location_id INTEGER NOT NULL,
  expires_at TEXT,
  granted_by TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, location_id)
);

CREATE TABLE user_group_grants (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  group_id TEXT NOT NULL REFERENCES region_groups(group_id) ON DELETE CASCADE,
  expires_at TEXT,
  granted_by TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (user_id, group_id)
);

CREATE TABLE sessions (
  session_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  csrf_token TEXT NOT NULL,
  auth_time TEXT NOT NULL,
  mfa_verified_at TEXT,
  step_up_until TEXT,
  restricted TEXT,
  grants_version INTEGER NOT NULL,
  ip TEXT,
  user_agent TEXT,
  created_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked_at TEXT,
  revoked_reason TEXT
);
CREATE INDEX idx_sessions_user ON sessions(user_id);

CREATE TABLE login_attempts (
  id TEXT PRIMARY KEY,
  identifier_hash TEXT NOT NULL,
  ip TEXT,
  success INTEGER NOT NULL,
  reason TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_login_attempts_ident ON login_attempts(identifier_hash, created_at);
CREATE INDEX idx_login_attempts_ip ON login_attempts(ip, created_at);

CREATE TABLE service_accounts (
  sa_id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  token_prefix TEXT NOT NULL UNIQUE,
  token_hash TEXT NOT NULL,
  permissions_json TEXT NOT NULL,
  region_scope TEXT NOT NULL DEFAULT 'granted',
  locations_json TEXT,
  expires_at TEXT,
  last_used_at TEXT,
  created_by TEXT,
  created_at TEXT NOT NULL,
  revoked_at TEXT
);

CREATE TABLE alert_reads (
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  alert_id TEXT NOT NULL,
  read_at TEXT NOT NULL,
  PRIMARY KEY (user_id, alert_id)
);

CREATE TABLE audit_log (
  seq INTEGER PRIMARY KEY,
  event_id TEXT NOT NULL UNIQUE,
  user_id TEXT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_id TEXT,
  outcome TEXT NOT NULL DEFAULT 'success',
  details_json TEXT,
  ip TEXT,
  created_at TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  row_hash TEXT NOT NULL
);
CREATE INDEX idx_audit_created ON audit_log(created_at);
CREATE INDEX idx_audit_action ON audit_log(action);

CREATE TABLE audit_head (
  id INTEGER PRIMARY KEY,
  last_seq INTEGER NOT NULL,
  last_hash TEXT NOT NULL
);

CREATE TABLE audit_anchor (
  anchor_date TEXT PRIMARY KEY,
  last_seq INTEGER NOT NULL,
  last_hash TEXT NOT NULL,
  exported_at TEXT
);

CREATE TABLE kv (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
