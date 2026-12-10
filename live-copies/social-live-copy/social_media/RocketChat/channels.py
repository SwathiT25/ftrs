"""Channel list loader.

The channel list lives in PostgreSQL public.monitor_targets (platform
"rocketchat", target_type "channel": value = channel name, external_id = room id),
which the dashboard's Channels page edits. Collector settings (PAGE_SIZE,
PAUSE_SECONDS, DOWNLOAD_IMAGES) stay in config/config.json.
"""
import json
import sys
from pathlib import Path

_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parent.parent)   # social_media/ -> target_store
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)

from target_store import load_target_rows  # noqa: E402

CONFIG_FILE = Path(__file__).resolve().parent / "config" / "config.json"

DEFAULT_SETTINGS = {
    "PAGE_SIZE": 100,
    "PAUSE_SECONDS": 1,
    "DOWNLOAD_IMAGES": True,
}


def _load_config():
    if not CONFIG_FILE.exists():
        raise ValueError(f"{CONFIG_FILE} not found.")
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{CONFIG_FILE} is not valid JSON: {error}") from error


def load_settings():
    """Collector settings from config.json, falling back to defaults."""
    # config.json only holds these optional settings now (channels are in the DB): defaults if it is absent.
    config = _load_config() if CONFIG_FILE.exists() else {}
    settings = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if key in config:
            settings[key] = config[key]
    return settings


def get_enabled_channels():
    """Validate and return the enabled channels from monitor_targets (rocketchat/channel)."""
    channels = load_target_rows("rocketchat", "channel")

    enabled = []
    seen_ids = set()
    seen_names = set()

    for index, item in enumerate(channels, start=1):
        name = str(item.get("value") or "").strip()
        channel_id = str(item.get("external_id") or "").strip()

        if not name or not channel_id:
            raise ValueError(f"Channel entry {index} needs name and channel_id.")
        if name.lower() == "general":
            continue
        if channel_id in seen_ids:
            raise ValueError(f"Duplicate channel_id: {channel_id}")
        if name.lower() in seen_names:
            raise ValueError(f"Duplicate channel name: {name}")

        seen_ids.add(channel_id)
        seen_names.add(name.lower())
        enabled.append({
            "id": item.get("id", index),
            "name": name,
            "channel_id": channel_id,
            "enabled": True,
        })

    return enabled
