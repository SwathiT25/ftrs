-- EVG incremental event-intelligence layer: tables for testing.
-- Applied by migrate.py with search_path = evg_implementation_testing. No object here names another schema.

CREATE TABLE IF NOT EXISTS schema_version (
    version     integer PRIMARY KEY,
    applied_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- control
CREATE TABLE IF NOT EXISTS ingest_watermark (
    lane              text PRIMARY KEY,                 -- trusted | gdelt | satp_incidents | satp_updates | satp_articles
    last_ingested_at  timestamp,                        -- naive UTC, same clock as raw.*.scraped_at
    last_id           bigint,
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pipeline_run (
    run_id        bigserial PRIMARY KEY,
    kind          text NOT NULL CHECK (kind IN ('backfill', 'replay', 'live')),
    slice_from    timestamp,                            -- arrival slice processed (scraped_at)
    slice_to      timestamp,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed', 'skipped')),
    started_at    timestamptz NOT NULL DEFAULT now(),
    ended_at      timestamptz,
    params        jsonb NOT NULL DEFAULT '{}'::jsonb,   -- caps, flags (gemma on/off), lanes
    counts        jsonb NOT NULL DEFAULT '{}'::jsonb,   -- articles/items/events per lane, drops, late rows
    changed_days  jsonb NOT NULL DEFAULT '[]'::jsonb,   -- daily metrics recomputed by this run
    error         text
);

CREATE TABLE IF NOT EXISTS stage_log (
    run_id       bigint NOT NULL REFERENCES pipeline_run(run_id) ON DELETE CASCADE,
    stage        text NOT NULL,
    secs         double precision,
    items_in     integer,
    items_out    integer,
    gemma_calls  integer DEFAULT 0,
    gpu_peak_gb  double precision,
    note         text,
    PRIMARY KEY (run_id, stage)
);

-- ---------------------------------------------------------------- articles / items
CREATE TABLE IF NOT EXISTS articles (
    article_id     text PRIMARY KEY,                    -- raw.<table>:<id>
    lane           text NOT NULL CHECK (lane IN ('trusted', 'gdelt', 'satp')),
    source_table   text NOT NULL,
    url            text,
    source         text,                                -- publisher host / name
    title          text,
    published_at   timestamp,                           -- as stored (may be NULL)
    event_time     timestamptz,                         -- resolved time used for windows, velocity, map
    time_basis     text CHECK (time_basis IN ('published_date', 'mention_time', 'event_dateadded',
                                              'dateline', 'satp_date', 'ingest_fallback')),
    ingested_at    timestamp,                           -- raw scraped_at (naive UTC)
    language       text,
    globaleventid  bigint,
    status         text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'processed', 'dropped', 'failed')),
    drop_reason    text,
    late           boolean NOT NULL DEFAULT false,      -- event time older than the grouping window
    run_id         bigint REFERENCES pipeline_run(run_id)
);
CREATE INDEX IF NOT EXISTS articles_ingested_idx ON articles (lane, ingested_at);
CREATE INDEX IF NOT EXISTS articles_event_time_idx ON articles (event_time);
CREATE INDEX IF NOT EXISTS articles_status_idx ON articles (lane, status);
CREATE INDEX IF NOT EXISTS articles_url_idx ON articles (url);

CREATE TABLE IF NOT EXISTS items (
    item_uid        text PRIMARY KEY,
    article_id      text NOT NULL REFERENCES articles(article_id) ON DELETE CASCADE,
    lane            text NOT NULL,
    event_time      timestamptz,
    time_basis      text,
    headline        text,
    summary         text,
    primary_domain  text,
    topic_id        text,
    category_id     text,
    subtopic_id     text,
    zone            text,                               -- auto_d00 | in_scope | review | review_unresolved
    seg_conf        real,
    is_event        boolean,
    frame           jsonb,                              -- initiators, targets, locations, date, conf
    entities        jsonb,
    event_id        text,
    run_id          bigint REFERENCES pipeline_run(run_id)
);
CREATE INDEX IF NOT EXISTS items_event_idx ON items (event_id);
CREATE INDEX IF NOT EXISTS items_time_idx ON items (event_time);
CREATE INDEX IF NOT EXISTS items_article_idx ON items (article_id);

CREATE TABLE IF NOT EXISTS item_embedding (
    item_uid  text PRIMARY KEY REFERENCES items(item_uid) ON DELETE CASCADE,
    vec       bytea NOT NULL                            -- float16, 1024-d BGE-M3
);

CREATE TABLE IF NOT EXISTS item_actors (
    item_uid      text NOT NULL REFERENCES items(item_uid) ON DELETE CASCADE,
    role          text NOT NULL CHECK (role IN ('initiator', 'target')),
    name          text NOT NULL,
    canonical_id  text,
    actor_type    text,
    country       text,
    conf          real,
    PRIMARY KEY (item_uid, role, name)
);
CREATE INDEX IF NOT EXISTS item_actors_canon_idx ON item_actors (canonical_id);

-- ---------------------------------------------------------------- events / tracking
CREATE TABLE IF NOT EXISTS events (
    event_id        text PRIMARY KEY,
    first_seen      timestamptz,
    last_seen       timestamptz,
    headline        text,
    summary         text,
    primary_domain  text,
    topic_id        text,
    category_id     text,
    n_items         integer NOT NULL DEFAULT 0,
    n_articles      integer NOT NULL DEFAULT 0,
    n_sources       integer NOT NULL DEFAULT 0,
    lane_mix        jsonb NOT NULL DEFAULT '{}'::jsonb,
    time_conf       text,                               -- good | mixed | low (share of ingest_fallback items)
    lat             double precision,
    lon             double precision,
    loc_level       text CHECK (loc_level IN ('point', 'admin1', 'country', 'none')),
    loc_name        text,
    country         text,
    admin1          text,
    s2_l4           text,
    s2_l6           text,
    s2_l8           text,
    s2_l10          text,
    initiators      jsonb NOT NULL DEFAULT '[]'::jsonb,
    targets         jsonb NOT NULL DEFAULT '[]'::jsonb,
    killed          integer,
    injured         integer,
    sev_s           real,                               -- severity S
    sev_level       text,
    sev_a           real,
    sev_p           real,
    sev_factors     jsonb,
    status          text NOT NULL DEFAULT 'open',       -- open | merged | retired
    updated_at      timestamptz NOT NULL DEFAULT now(),
    run_id          bigint REFERENCES pipeline_run(run_id)
);
CREATE INDEX IF NOT EXISTS events_last_seen_idx ON events (last_seen);
CREATE INDEX IF NOT EXISTS events_updated_idx ON events (updated_at);
CREATE INDEX IF NOT EXISTS events_s2_l6_idx ON events (s2_l6);
CREATE INDEX IF NOT EXISTS events_domain_idx ON events (primary_domain);

CREATE TABLE IF NOT EXISTS event_members (
    event_id  text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    item_uid  text NOT NULL REFERENCES items(item_uid) ON DELETE CASCADE,
    PRIMARY KEY (event_id, item_uid)
);
CREATE INDEX IF NOT EXISTS event_members_item_idx ON event_members (item_uid);

CREATE TABLE IF NOT EXISTS event_locations (
    event_id     text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    rank         smallint NOT NULL,
    name         text,
    level        text,
    country      text,
    admin1       text,
    lat          double precision,
    lon          double precision,
    resolved_by  text,                                  -- gazetteer | admin1_centroid | country_centroid | satp_hint
    PRIMARY KEY (event_id, rank)
);

CREATE TABLE IF NOT EXISTS event_timeline (
    event_id   text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    run_id     bigint NOT NULL REFERENCES pipeline_run(run_id) ON DELETE CASCADE,
    ts         timestamptz NOT NULL DEFAULT now(),
    n_items    integer,
    n_sources  integer,
    sev_s      real,
    PRIMARY KEY (event_id, run_id)
);

CREATE TABLE IF NOT EXISTS event_id_remap (
    old_id   text NOT NULL,
    new_id   text NOT NULL,
    run_id   bigint NOT NULL REFERENCES pipeline_run(run_id) ON DELETE CASCADE,
    reason   text NOT NULL CHECK (reason IN ('merge', 'split', 'rename')),
    PRIMARY KEY (old_id, new_id, run_id)
);

-- ---------------------------------------------------------------- stories
CREATE TABLE IF NOT EXISTS stories (
    story_id        text PRIMARY KEY,
    title           text,
    summary         text,
    primary_domain  text,
    phase           text,
    first_date      date,
    last_date       date,
    n_events        integer,
    n_items         integer,
    n_sources       integer,
    mean_link       real,
    top_actors      jsonb,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    run_id          bigint REFERENCES pipeline_run(run_id)
);

CREATE TABLE IF NOT EXISTS story_events (
    story_id  text NOT NULL REFERENCES stories(story_id) ON DELETE CASCADE,
    event_id  text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    link      real,
    PRIMARY KEY (story_id, event_id)
);

-- ---------------------------------------------------------------- metrics
CREATE TABLE IF NOT EXISTS metrics_hourly (
    entity_kind  text NOT NULL,                         -- global | domain | event | story | country
    entity_id    text NOT NULL,
    bucket       timestamptz NOT NULL,
    lane         text NOT NULL DEFAULT 'all',
    items        integer NOT NULL DEFAULT 0,
    sources      integer NOT NULL DEFAULT 0,
    velocity     real,
    acceleration real,
    burst_z      real,
    run_id       bigint REFERENCES pipeline_run(run_id),
    PRIMARY KEY (entity_kind, entity_id, bucket, lane)
);

CREATE TABLE IF NOT EXISTS metrics_daily (
    entity_kind  text NOT NULL,
    entity_id    text NOT NULL,
    day          date NOT NULL,
    items        integer,
    unique_sources integer,
    velocity     real,
    acceleration real,
    burst_z      real,
    burst_state  text,
    severity     real,
    killed_daily integer,
    insufficient_history boolean,
    partial_day  boolean NOT NULL DEFAULT false,
    run_id       bigint REFERENCES pipeline_run(run_id),
    PRIMARY KEY (entity_kind, entity_id, day)
);

CREATE TABLE IF NOT EXISTS top_movers (
    run_id       bigint NOT NULL REFERENCES pipeline_run(run_id) ON DELETE CASCADE,
    entity_kind  text NOT NULL,
    entity_id    text NOT NULL,
    metric       text NOT NULL,
    rank         integer NOT NULL,
    label        text,
    value        real,
    payload      jsonb,
    PRIMARY KEY (run_id, entity_kind, metric, rank)
);

-- ---------------------------------------------------------------- optional cross-checks (signal only)
CREATE TABLE IF NOT EXISTS xref_gdelt (
    event_id       text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    globaleventid  bigint NOT NULL,
    goldstein      real,
    actor1         text,
    actor2         text,
    geo            text,
    agree          jsonb,
    PRIMARY KEY (event_id, globaleventid)
);

CREATE TABLE IF NOT EXISTS xref_satp (
    event_id  text NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
    satp_id   text NOT NULL,                            -- <table>:<id>
    killed    integer,
    injured   integer,
    place     text,
    agree     jsonb,
    PRIMARY KEY (event_id, satp_id)
);

-- ---------------------------------------------------------------- view for the map
CREATE OR REPLACE VIEW v_map_events AS
SELECT e.*, (e.loc_level IS DISTINCT FROM 'point') AS approx_location
FROM events e
WHERE e.status = 'open' AND e.lat IS NOT NULL AND e.lon IS NOT NULL;
