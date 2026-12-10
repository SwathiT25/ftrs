-- Which SNSF sign-in each GeoInt session came from, so GeoInt can end a session when its SNSF sign-in ends (logout, expiry, account
-- disabled). A plain table with no foreign key and no secondary index: rows are inserted when a session starts and deleted when it ends.
CREATE TABLE snsf_sessions (
  session_hash TEXT PRIMARY KEY,
  snsf_user_id INTEGER NOT NULL,
  snsf_jti TEXT NOT NULL,
  created_at TEXT NOT NULL
);
