"""Manual one-off: rebuilds entity_tracking_summary in the social database. DROPS AND RECREATES THE TABLE.

Connection from the same DB_HOST / DB_PORT / DB_NAME / DB_USER / DB_PASSWORD keys as socialmon_backend/database.py
(backend/.env); nothing is hardcoded. Run from backend/: python -m socialmon_backend.populate_entities
"""
import os
import time

import psycopg2


def _env(key: str) -> str:
    value = os.environ.get(key, "").strip()
    if not value:
        raise SystemExit(f"{key} is not set (see backend/.env.template)")
    return value


conn = psycopg2.connect(
    host=_env("DB_HOST"),
    port=int(_env("DB_PORT")),
    dbname=_env("DB_NAME"),
    user=_env("DB_USER"),
    password=_env("DB_PASSWORD"),
)
cur = conn.cursor()

# Drop and recreate entity_tracking_summary with TEXT columns
print("Setting up entity_tracking_summary table...")
cur.execute('''
    DROP TABLE IF EXISTS entity_tracking_summary CASCADE;
    CREATE TABLE entity_tracking_summary (
        id SERIAL PRIMARY KEY,
        platform TEXT NOT NULL,
        entity_name TEXT NOT NULL,
        category TEXT NOT NULL,
        subcategory TEXT NOT NULL,
        post_date DATE,
        mention_count INT NOT NULL DEFAULT 1,
        avg_score REAL NOT NULL DEFAULT 0.0
    );
''')
conn.commit()

platform_date_cols = {
    'twitter_posts': 'posted_at',
    'x_posts': 'posted_at',
    'instagram_posts': 'posted_at',
    'facebook_posts': 'posted_time',
    'facebook_profile_posts': 'posted_time',
    'tiktok_posts': 'create_time_local',
    'youtube_videos': 'video_published_at',
    'youtube_comments': 'published_at',
    'reddit_posts': 'posted_at',
    'baidu_tieba_posts': 'posted_time',
    'baidu_video_posts': 'posted_time',
    'mastodon_posts': 'created_at',
    'truthsocial_posts': 'created_at',
    'whatsapp_posts': 'posted_at',
    'telegram_posts': 'posted_at',
    'linkedin_posts': 'posted_at',
    'pinterest_posts': 'posted_at',
    'snapchat_posts': 'posted_at',
    'snap_spotlight_metadata': 'posted_at',
    'weibo_posts': 'posted_at',
    'chirpwire_posts': 'posted_at',
    'kashmirfight_posts': 'posted_at',
    'rocketchat_messages': 'posted_at',
    'discord_posts': 'timestamp',
    'baidu_images': 'created_at'
}

total_inserted = 0
for table, time_col in platform_date_cols.items():
    t0 = time.time()
    try:
        cur.execute(f'''
            SELECT 1 FROM information_schema.columns 
            WHERE table_schema = 'public' AND table_name = '{table}' AND column_name = '{time_col}';
        ''')
        has_time = cur.fetchone() is not None
        time_expr = f'DATE({time_col})' if has_time else 'NULL'

        insert_sql = f'''
            INSERT INTO entity_tracking_summary (platform, entity_name, category, subcategory, post_date, mention_count, avg_score)
            SELECT 
                '{table}' as platform,
                LOWER(TRIM(e->>'entity')) as entity_name,
                CASE 
                    WHEN e->>'entity_type' IN ('political_leader', 'civilian', 'military_personnel', 'journalist_analyst', 'legal_actor') THEN 'PERSON'
                    WHEN e->>'entity_type' IN ('country', 'geographic_location', 'conflict_zone', 'disputed_border', 'military_installation', 'naval_base_port', 'strategic_corridor', 'restricted_operational_zone', 'territorial_waters', 'refugee_camp_displacement_zone') THEN 'LOCATION'
                    WHEN e->>'entity_type' IN ('government_body', 'political_party', 'commercial_company', 'military_branch_coalition', 'militant_group_non_state', 'ngo', 'military_hardware', 'naval_vessel') THEN 'ORGANIZATION'
                    WHEN e->>'entity_type' IN ('military_exercise', 'protest_demonstration') THEN 'EVENT'
                    ELSE 'OTHER'
                END as category,
                COALESCE(e->>'entity_type', 'unknown') as subcategory,
                {time_expr} as post_date,
                SUM(COALESCE((e->>'count')::int, 1)) as mention_count,
                AVG((e->>'score')::float) as avg_score
            FROM \"{table}\",
            LATERAL jsonb_array_elements(entities->'entities') as e
            WHERE entities IS NOT NULL 
              AND jsonb_typeof(entities) = 'object'
              AND jsonb_typeof(entities->'entities') = 'array'
              AND LENGTH(TRIM(e->>'entity')) >= 3
              AND (e->>'score')::float >= 0.40
            GROUP BY 1, 2, 3, 4, 5;
        '''
        cur.execute(insert_sql)
        c = cur.rowcount
        conn.commit()
        total_inserted += c
        print(f'{table}: {c} rows inserted in {time.time()-t0:.2f}s')
    except Exception as ex:
        print(f'{table}: error {ex}')
        conn.rollback()

print("Creating high performance indexes...")
cur.execute('CREATE INDEX idx_ets_cat_sub ON entity_tracking_summary(category, subcategory);')
cur.execute('CREATE INDEX idx_ets_date ON entity_tracking_summary(post_date);')
cur.execute('CREATE INDEX idx_ets_name ON entity_tracking_summary(entity_name);')
cur.execute('CREATE INDEX idx_ets_plat ON entity_tracking_summary(platform);')
cur.execute('CREATE INDEX idx_ets_compound ON entity_tracking_summary(category, post_date, mention_count DESC);')
conn.commit()

print(f"COMPLETE! Successfully aggregated {total_inserted} rows across all platforms into entity_tracking_summary.")
cur.close()
conn.close()
