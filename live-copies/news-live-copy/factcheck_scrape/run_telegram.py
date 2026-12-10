"""Telegram: PIB_FactCheck, last 3 years. Reuses the vendored telegram_pipeline._scrape_channel
(unchanged) with no message cap. Own session copy; writes only to raw/telegram_*.jsonl."""
import asyncio, json, logging, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "vendor" / "telegram"))

import common
import telegram_pipeline as tp   # vendored copy; no DB connection at import
from telethon import TelegramClient

log = logging.getLogger("fc-telegram")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(HERE / "logs" / "telegram.log", encoding="utf-8"),
                              logging.StreamHandler()])
logging.getLogger("telethon").setLevel(logging.WARNING)


async def main():
    api = json.load(open(HERE / "vendor" / "telegram" / "api.json"))
    start = common.start_date_utc()
    client = TelegramClient(str(HERE / "vendor" / "telegram" / "session"), api["api_id"], api["api_hash"])
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Telegram session not authorised")
    for platform, site, handle in common.SOURCES:
        if platform != "telegram":
            continue
        recs = await tp._scrape_channel(client, handle, {"message_limit": None}, start, set(), log)
        out = []
        for r in recs:
            text = r["text"] or ""
            if not text and not r["media"]:
                continue   # service/empty messages
            ext = r["urls"]
            out.append(common.build_record(
                platform="telegram", site=site, native_id=r["message_id"], url=r["post_url"],
                text=text, published=r["posted_at"], lang=r["language"] if r["language"] != "unknown" else "",
                author=handle, external_links=ext,
                extra={"views": r["views"], "forwards": r["forwards"], "has_media": r["media"].get("type", "")},
                scraped_at=r["scraped_at"]))
        p = common.write_raw(f"telegram_{site}", out)
        log.info("%s: %d records -> %s", handle, len(out), p)
    await client.disconnect()


asyncio.run(main())
