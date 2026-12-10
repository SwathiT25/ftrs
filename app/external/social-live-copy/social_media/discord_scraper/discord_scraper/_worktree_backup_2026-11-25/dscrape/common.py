import json, re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "window_hours": 24, "server_ids": "all", "exclude_server_ids": [],
    "headless": True, "profile_dir": "data/browser_profile",
    "delay_seconds": [1.5, 3.5], "max_scrolls_per_channel": 60,
    "max_channels_per_server": 300, "visit_threads": True,
    "matched_only": True, "dedup_content_min_len": 40, "dedup_prune_days": 90,
}

def load_config(path=None):
    cfg = dict(DEFAULTS)
    p = Path(path) if path else ROOT / "config" / "config.json"
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    return cfg

def snowflake_dt(sf):
    return datetime.fromtimestamp(((int(sf) >> 22) + 1420070400000) / 1000, tz=timezone.utc)

def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

def msg_text(m):
    """All searchable text of a Discord API message dict."""
    parts = [m.get("content") or ""]
    for e in m.get("embeds") or []:
        parts += [e.get("title", ""), e.get("description", ""), (e.get("author") or {}).get("name", "")]
        for f in e.get("fields") or []:
            parts += [f.get("name", ""), f.get("value", "")]
    for a in m.get("attachments") or []:
        parts.append(a.get("filename", ""))
    for s in m.get("message_snapshots") or []:
        parts.append((s.get("message") or {}).get("content", ""))
    return "\n".join(p for p in parts if p)
