import os
import psycopg2

targets = {
    "baidu_tieba": ["keyword"],
    "baidu_video": ["keyword"],
    "facebook": ["keyword", "profile"],
    "instagram": ["hashtag", "profile"],
    "linkedin": ["keyword", "source"],
    "mastodon": ["hashtag"],
    "pinterest": ["keyword"],
    "reddit": ["keyword", "hashtag", "source"],
    "snapchat": ["keyword"],
    "telegram": ["aggression_keyword", "channel"],
    "tiktok": ["keyword"],
    "truthsocial": ["keyword"],
    "twitter": ["username"],
    "whatsapp": ["channel"],
    "youtube": ["keyword", "channel"],
}

conn = psycopg2.connect(
    host=os.environ["DB_HOST"],
    port=os.environ["DB_PORT"],
    dbname=os.environ["DB_NAME"],
    user=os.environ["DB_USER"],
    password=os.environ["DB_PASSWORD"],
    connect_timeout=10,
)

try:
    with conn.cursor() as cur:
        total = 0
        for platform, types in targets.items():
            for target_type in types:
                cur.execute(
                    """
                    SELECT value
                    FROM public.monitor_targets
                    WHERE LOWER(platform) = LOWER(%s)
                      AND LOWER(target_type) = LOWER(%s)
                      AND enabled = TRUE
                      AND NULLIF(BTRIM(value), '') IS NOT NULL
                    ORDER BY sort_order NULLS LAST, id
                    """,
                    (platform, target_type),
                )
                values = [row[0] for row in cur.fetchall()]
                total += len(values)
                print(f"{platform:15} {target_type:20} count={len(values)}")
                if values:
                    print("  Sample:", ", ".join(str(v) for v in values[:3]))
        print(f"\nTOTAL ENABLED TARGETS FETCHED: {total}")
finally:
    conn.close()
