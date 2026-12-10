import json
from datetime import datetime, timezone
from pathlib import Path

def write_output(out_dir, records, meta):
    """output/YYYY-MM/run_<ts>.json (this run) + output/YYYY-MM/all.jsonl (monthly append-only)."""
    now = datetime.now(timezone.utc)
    mdir = Path(out_dir) / now.strftime("%Y-%m"); mdir.mkdir(parents=True, exist_ok=True)
    run_file = mdir / f"run_{now.strftime('%Y%m%d_%H%M%S')}.json"
    payload = {"meta": {**meta, "generated_at": now.isoformat(), "record_count": len(records)}, "records": records}
    run_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if records:
        with open(mdir / "all.jsonl", "a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return run_file

def make_record(*, server_id, server_name, channel_id, channel_name, kind, parent_id, msg_id,
                author, timestamp, content, matched, attachments, embeds):
    return {
        "server_id": server_id, "server_name": server_name,
        "channel_id": channel_id, "channel_name": channel_name,
        "kind": kind,                       # text | forum_post | thread
        "parent_channel_id": parent_id,
        "message_id": msg_id, "author": author, "timestamp": timestamp,
        "url": f"https://discord.com/channels/{server_id}/{channel_id}/{msg_id}",
        "content": content, "matched": matched,
        "attachments": attachments, "embed_count": embeds,
    }
