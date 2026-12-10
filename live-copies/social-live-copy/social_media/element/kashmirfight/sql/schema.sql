-- KashmirFight archive schema (SQLite 3.31+)
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    script        TEXT NOT NULL,
    args_json     TEXT,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running','success','failed','stopped')),
    started_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    finished_at   TEXT,
    rows_added    INTEGER NOT NULL DEFAULT 0,
    rows_enriched INTEGER NOT NULL DEFAULT 0,
    error_text    TEXT,
    host          TEXT
);

CREATE TABLE IF NOT EXISTS pipeline_events (
    event_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id    INTEGER NOT NULL REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    ts        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    level     TEXT NOT NULL,
    logger    TEXT,
    message   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run ON pipeline_events(run_id);

CREATE TABLE IF NOT EXISTS rooms (
    room_pk        INTEGER PRIMARY KEY AUTOINCREMENT,
    room_name      TEXT NOT NULL,
    matrix_room_id TEXT UNIQUE,
    enabled        INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_rooms_name_noid ON rooms(room_name) WHERE matrix_room_id IS NULL;

CREATE TABLE IF NOT EXISTS users (
    user_pk  INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE
);

-- one row per chat message; id = the "id" used in the old JSON files
CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY,
    room_pk          INTEGER REFERENCES rooms(room_pk),
    user_pk          INTEGER REFERENCES users(user_pk),
    message_id       TEXT,                 -- real Matrix event id ($...), usually NULL
    message_content  TEXT,
    timestamp        TEXT,                 -- ISO 'YYYY-MM-DDTHH:MM:SS' or 'YYYY-MM-DD'
    message_type     TEXT NOT NULL DEFAULT 'text'
                     CHECK (message_type IN ('text','image','video','audio','document','link','poll')),
    time_text        TEXT,
    poll_question    TEXT,
    element_web_link TEXT,
    element_app_link TEXT,
    dedupe_key       TEXT NOT NULL UNIQUE,
    first_run_id     INTEGER REFERENCES pipeline_runs(run_id),
    last_run_id      INTEGER REFERENCES pipeline_runs(run_id),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_messages_room_ts ON messages(room_pk, timestamp);
CREATE INDEX IF NOT EXISTS idx_messages_user    ON messages(user_pk);
CREATE INDEX IF NOT EXISTS idx_messages_type    ON messages(message_type);
CREATE INDEX IF NOT EXISTS idx_messages_event   ON messages(message_id) WHERE message_id IS NOT NULL;

-- attachment of a message (image/video/audio/document)
CREATE TABLE IF NOT EXISTS media (
    media_pk        INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id_fk   INTEGER NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE,
    kind            TEXT,                  -- image / video / audio / document
    image_url       TEXT,
    video_url       TEXT,
    document_url    TEXT,
    source_url      TEXT,
    media_filename  TEXT,
    media_type      TEXT,                  -- MIME
    local_path      TEXT,
    file_size_bytes INTEGER,
    file_size_text  TEXT                   -- e.g. '7.06 MB' when only the tile text was seen
);
CREATE INDEX IF NOT EXISTS idx_media_source ON media(source_url);

CREATE TABLE IF NOT EXISTS links (
    link_pk       INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id_fk INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    url           TEXT NOT NULL,
    title         TEXT,
    UNIQUE (message_id_fk, url)
);
CREATE INDEX IF NOT EXISTS idx_links_url ON links(url);

-- rows clean_data.py removed (duplicate media URLs); full record kept as JSON
CREATE TABLE IF NOT EXISTS removed_duplicates (
    dup_pk         INTEGER PRIMARY KEY AUTOINCREMENT,
    removed_id     INTEGER,
    kept_id        INTEGER,
    reason         TEXT,
    duplicate_url  TEXT,
    removed_record TEXT,
    run_id         INTEGER REFERENCES pipeline_runs(run_id),
    UNIQUE (removed_id, duplicate_url)
);

CREATE VIEW IF NOT EXISTS v_messages AS
SELECT m.id, r.room_name, r.matrix_room_id AS room_id, u.username, m.message_id,
       m.message_content, m.timestamp, m.message_type, m.poll_question,
       md.media_filename, md.media_type, md.local_path, md.source_url,
       md.file_size_bytes, md.file_size_text,
       (SELECT group_concat(l.url, ' ') FROM links l WHERE l.message_id_fk = m.id) AS link_urls,
       m.dedupe_key, m.first_run_id, m.last_run_id
FROM messages m
LEFT JOIN rooms r ON r.room_pk = m.room_pk
LEFT JOIN users u ON u.user_pk = m.user_pk
LEFT JOIN media md ON md.message_id_fk = m.id;

CREATE VIEW IF NOT EXISTS v_user_counts AS
SELECT u.username, COUNT(*) AS messages,
       SUM(m.message_type='image') AS images, SUM(m.message_type='link') AS links
FROM messages m JOIN users u USING (user_pk) GROUP BY u.user_pk ORDER BY messages DESC;

CREATE VIEW IF NOT EXISTS v_room_counts AS
SELECT r.room_name, r.matrix_room_id, COUNT(m.id) AS messages,
       MIN(m.timestamp) AS first_msg, MAX(m.timestamp) AS last_msg
FROM rooms r LEFT JOIN messages m USING (room_pk) GROUP BY r.room_pk;

CREATE VIEW IF NOT EXISTS v_runs AS
SELECT run_id, script, status, started_at, finished_at, rows_added, rows_enriched,
       (SELECT COUNT(*) FROM pipeline_events e WHERE e.run_id = p.run_id AND e.level IN ('WARNING','ERROR','CRITICAL')) AS warnings,
       error_text
FROM pipeline_runs p ORDER BY run_id DESC;