-- factchecker_db schema (v2). One table for article sites (platform='web') and social posts (instagram / telegram / whatsapp).
CREATE TABLE IF NOT EXISTS fact_checks (
    id               text PRIMARY KEY,                 -- snopes:a225565157b1c5a4 | pibfactcheck:instagram:DfKKipuTumL
    site             text NOT NULL,                    -- organisation slug (snopes, altnews, pibfactcheck, ...)
    platform         text NOT NULL DEFAULT 'web',      -- web | instagram | telegram | whatsapp
    org              text,
    country          text,
    source_tier      text,                             -- ifcn | government | osint | independent
    url              text,
    lang             text,                             -- ISO 639-1 (en, hi, te, ...)
    title            text,
    claim            text,                             -- the claim that was checked (NULL if the post is not a fact-check)
    claim_basis      text,                             -- claimreview | title | llm:<model> | none | ...
    verdict_raw      text,                             -- the publisher's own wording
    verdict_std      text NOT NULL DEFAULT 'NO_VERDICT'
                     CHECK (verdict_std IN ('FAKE','MISLEADING','LEGIT','UNVERIFIED','NO_VERDICT')),
    verdict_basis    text,                             -- claimreview | llm:<model> | category/tag/title heuristic | ...
    is_fact_check    boolean,
    published        timestamptz,
    claim_date       text,                             -- when the claim first appeared (ISO), if known
    claim_date_basis text,                             -- claimreview | text | none
    claimant         text,
    claim_urls       jsonb NOT NULL DEFAULT '[]',
    author           text,
    categories       jsonb NOT NULL DEFAULT '[]',
    tags             jsonb NOT NULL DEFAULT '[]',
    description      text,                             -- web: meta description (NULL for social posts: the body is the text)
    body             text,
    images           jsonb NOT NULL DEFAULT '[]',
    videos           jsonb NOT NULL DEFAULT '[]',
    social_embeds    jsonb NOT NULL DEFAULT '[]',
    links            jsonb NOT NULL DEFAULT '[]',
    lead_image       text,
    engagement       jsonb NOT NULL DEFAULT '{}',      -- social only: views / likes / forwards / ...
    scraped_at       timestamptz,
    inserted_at      timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fact_checks_published_idx ON fact_checks (published DESC);
CREATE INDEX IF NOT EXISTS fact_checks_site_pub_idx  ON fact_checks (site, platform, published DESC);
CREATE INDEX IF NOT EXISTS fact_checks_verdict_idx   ON fact_checks (verdict_std);
CREATE INDEX IF NOT EXISTS fact_checks_url_idx       ON fact_checks (url);
CREATE INDEX IF NOT EXISTS fact_checks_lang_idx      ON fact_checks (lang);

-- English translations for non-English rows (filled by web_enrich.py / Gemma); NULL for English rows and until translated
ALTER TABLE fact_checks ADD COLUMN IF NOT EXISTS title_en text;
ALTER TABLE fact_checks ADD COLUMN IF NOT EXISTS claim_en text;

-- watermark per source: the next incremental run starts from last_ok_at (minus an overlap), never from 3 years back
CREATE TABLE IF NOT EXISTS scrape_state (
    source          text PRIMARY KEY,                  -- 'web:snopes', 'social:instagram', ...
    kind            text NOT NULL,                     -- web | social
    last_ok_at      timestamptz,
    last_attempt_at timestamptz,
    last_status     text,
    last_rows       integer,
    last_error      text
);
CREATE TABLE IF NOT EXISTS scrape_runs (
    id          bigserial PRIMARY KEY,
    job         text NOT NULL,                         -- articles | social | enrich | load
    started_at  timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    status      text,
    new_rows    integer,
    detail      text
);
