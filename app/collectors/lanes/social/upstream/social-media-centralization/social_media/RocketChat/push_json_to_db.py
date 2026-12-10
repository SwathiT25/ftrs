import json
import sys
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from utils.db_env import load_env
load_env(BASE_DIR)

from utils.pipeline_logger import RocketChatPipelineRunLogger
from utils.db_writer import RocketChatDB

BASE_URL = "https://open.rocket.chat"
path = Path(sys.argv[1] if len(sys.argv) > 1 else BASE_DIR / "output" / "rocketchat_2026-11.json")

messages = json.loads(path.read_text(encoding="utf-8")).get("messages", [])
if not messages:
    sys.exit(f"{path.name} has 0 messages - nothing to push.")

by_channel = defaultdict(list)
for m in messages:
    by_channel[(m["channel_name"], m["channel_id"])].append(m)

run_logger = RocketChatPipelineRunLogger()
db = RocketChatDB(run_logger.engine, BASE_URL)
run_logger.start()

total_inserted = total_skipped = 0
for (name, room_id), msgs in by_channel.items():
    inserted, skipped = db.save_messages(name, room_id, msgs, run_logger.run_id)
    total_inserted += inserted
    total_skipped += skipped
    print(f"{name}: {inserted} inserted, {skipped} already stored")

run_logger.finish_success(
    items_processed=len(messages),
    items_saved=total_inserted,
    duplicates=total_skipped,
    status_message=f"Imported {path.name}",
)
print(f"Done. Inserted {total_inserted}, skipped {total_skipped}.")