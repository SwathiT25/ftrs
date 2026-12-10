"""Import an existing rocket_chat_research_data.json into the database.

    python utils/import_json.py output/rocket_chat_research_data.json
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.db_writer import RocketChatDB  # noqa: E402


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python utils/import_json.py <rocket_chat_research_data.json>")

    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    db = RocketChatDB()

    total_inserted = total_updated = 0
    for channel in data.get("channels", []):
        inserted, updated = db.save_messages(
            channel.get("channel_name"),
            channel.get("channel_id"),
            channel.get("messages", []),
        )
        total_inserted += inserted
        total_updated += updated
        print(f"{channel.get('channel_name')}: {inserted} new, {updated} already present")

    print(f"Done. {total_inserted} inserted, {total_updated} updated.")


if __name__ == "__main__":
    main()
