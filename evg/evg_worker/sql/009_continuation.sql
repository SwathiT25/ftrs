-- Event continuation: an event that returns after a gap (up to ~90 days) keeps its id and its history (continuation.py).
--   event_centroid : the headline+summary centroid of each event (the space TME's win_events_emb.npy is in), the thing a returning article is compared with
--   event_alias    : audit trail of each link (the window event that was folded into an older event, with the score)
--   event_id_remap : may now say reason = 'continuation'
CREATE TABLE IF NOT EXISTS event_centroid (
    event_id    text PRIMARY KEY,
    vec         bytea NOT NULL,                  -- float16, 1024-d, L2-normalised
    n           integer NOT NULL DEFAULT 1,      -- members the centroid stands for
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS event_alias (
    window_id   text PRIMARY KEY,                -- the id TME gave the window event
    event_id    text NOT NULL,                   -- the older event it was folded into
    run_id      bigint REFERENCES pipeline_run(run_id) ON DELETE SET NULL,
    score       real,
    kind        text NOT NULL,                   -- archived (the older event had left the window) | window (it was still in the window)
    linked_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS event_alias_event_idx ON event_alias (event_id);
ALTER TABLE event_id_remap DROP CONSTRAINT IF EXISTS event_id_remap_reason_check;
ALTER TABLE event_id_remap ADD CONSTRAINT event_id_remap_reason_check CHECK (reason IN ('merge', 'split', 'rename', 'continuation'));
