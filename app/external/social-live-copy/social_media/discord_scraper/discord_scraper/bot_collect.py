#!/usr/bin/env python3
"""
Compliant alternative: official bot API, for servers whose admin added YOUR bot
(Message Content intent enabled in the developer portal). Same keywords / dedup / logs / JSON output.

  export DISCORD_BOT_TOKEN=...
  python bot_collect.py [--hours 24]
"""
import argparse, asyncio, logging, os
from datetime import datetime, timezone, timedelta
import discord

from dscrape.common import ROOT, load_config, load_keyword_groups, msg_text, central_run, report_run
from dscrape.logsetup import setup_logging
from dscrape.matcher import Matcher
from dscrape.output import make_record, write_output
from dscrape.store import Store

log = logging.getLogger("bot")

async def collect(client, cfg, matcher, store):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg["window_hours"])
    records, stats = [], {"channels": 0, "threads": 0, "messages_seen": 0, "dups": 0}
    for g in client.guilds:
        if cfg["server_ids"] != "all" and str(g.id) not in cfg["server_ids"]:
            continue
        sources = []   # (messageable, kind, parent)
        for ch in g.channels:
            if isinstance(ch, discord.TextChannel):
                sources.append((ch, "text", None))
                try:
                    async for t in ch.archived_threads(limit=None):
                        if t.archive_timestamp < cutoff: break
                        sources.append((t, "thread", ch))
                except discord.Forbidden: pass
            elif isinstance(ch, discord.ForumChannel):
                for t in ch.threads: sources.append((t, "forum_post", ch))
                try:
                    async for t in ch.archived_threads(limit=None):
                        if t.archive_timestamp < cutoff: break
                        sources.append((t, "forum_post", ch))
                except discord.Forbidden: pass
        for t in g.threads:   # active threads under text channels
            if t.parent and isinstance(t.parent, discord.TextChannel):
                sources.append((t, "thread", t.parent))
        seen_ids = set()
        for src, kind, parent in sources:
            if src.id in seen_ids: continue
            seen_ids.add(src.id)
            stats["threads" if kind != "text" else "channels"] += 1
            try:
                async for m in src.history(after=cutoff, limit=None, oldest_first=True):
                    stats["messages_seen"] += 1
                    d = {"content": m.content, "embeds": [e.to_dict() for e in m.embeds],
                         "attachments": [{"filename": a.filename} for a in m.attachments]}
                    text = msg_text(d)
                    if kind == "forum_post" and m.id == src.id:
                        text = src.name + "\n" + text
                    hits = matcher.match(text)
                    if not hits: continue
                    new, why = store.check(str(m.id), text)
                    if not new: stats["dups"] += 1; continue
                    records.append(make_record(
                        server_id=str(g.id), server_name=g.name, channel_id=str(src.id),
                        channel_name=src.name, kind=kind, parent_id=str(parent.id) if parent else None,
                        msg_id=str(m.id), author=m.author.name, timestamp=m.created_at.isoformat(),
                        content=m.content, matched=hits, attachments=[a.url for a in m.attachments],
                        embeds=len(m.embeds)))
            except discord.Forbidden:
                log.warning("[%s #%s] no access", g.name, src.name)
    run_file = write_output(ROOT / "output", records, {"source": "bot_api", "stats": stats})
    log.info("done %s -> %s", stats, run_file)
    report_run(targets_processed=stats["channels"] + stats["threads"], items_processed=stats["messages_seen"],
               items_saved=len(records), duplicates=stats["dups"])

@central_run("discord", "discord_bot_collector", target_type="SERVER")
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--hours", type=float)
    a = ap.parse_args()
    cfg = load_config()
    if a.hours: cfg["window_hours"] = a.hours
    setup_logging(ROOT / "logs")
    matcher = Matcher(load_keyword_groups())
    store = Store(ROOT / "data" / "seen.db", cfg["dedup_content_min_len"])
    intents = discord.Intents.default(); intents.message_content = True; intents.guilds = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready():
        try: await collect(client, cfg, matcher, store)
        finally: await client.close()

    client.run(os.environ["DISCORD_BOT_TOKEN"], log_handler=None)

if __name__ == "__main__":
    main()
