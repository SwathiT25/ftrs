"""Seed rocketchat/channel rows in OUR landing monitor_targets from RocketChat/config/config.json (live copy).
The live import tool skips RocketChat (its DB rows are the source of truth on production); our DB starts empty.
Idempotent: skips a channel that already exists (platform, target_type, lower(value)). DB from DB_* env."""
import json
import os

import psycopg2

cfg = json.load(open("RocketChat/config/config.json", encoding="utf-8-sig"))
conn = psycopg2.connect(host=os.environ["DB_HOST"], port=os.environ.get("DB_PORT", "5432"),
                        dbname=os.environ["DB_NAME"], user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"])
added = 0
with conn, conn.cursor() as cur:
    for i, ch in enumerate(cfg.get("CHANNELS", [])):
        name = str(ch.get("name") or "").strip()
        if not name:
            continue
        cur.execute("SELECT 1 FROM public.monitor_targets WHERE platform='rocketchat' AND target_type='channel' "
                    "AND lower(value)=lower(%s)", (name,))
        if cur.fetchone():
            continue
        cur.execute("INSERT INTO public.monitor_targets (platform, target_type, value, external_id, group_name, enabled, sort_order) "
                    "VALUES ('rocketchat','channel',%s,%s,'general',%s,%s)",
                    (name, ch.get("channel_id"), bool(ch.get("enabled", True)), i))
        added += 1
print("rocketchat channels added:", added)
