"""
username_reader.py
-------------------
Reads the list of X/Twitter usernames to collect from usernames.json.

Expected format -- a JSON array of objects, each with an "id" (dashboard
row identifier, not used by the pipeline itself), a "username", and an
"enabled" flag:

    [
      {"id": 1, "username": "elonmusk", "enabled": true},
      {"id": 2, "username": "OpenAI", "enabled": false}
    ]

Entries with "enabled": false are skipped -- toggling that flag (e.g. from
an external dashboard) takes effect on the very next run, since this file
is re-read fresh every cycle rather than cached.
"""

import json

from config import USERNAMES_FILE
from logger import get_logger

log = get_logger(__name__)

_FORMAT_HINT = (
    'a JSON array of objects, e.g. '
    '[{"id": 1, "username": "elonmusk", "enabled": true}]'
)


def read_usernames() -> list:
    """Read the enabled usernames from usernames.json, cleaned and deduped."""
    if not USERNAMES_FILE.exists():
        raise FileNotFoundError(
            f"Could not find {USERNAMES_FILE}. Create it as {_FORMAT_HINT}."
        )

    with open(USERNAMES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError(
            f"{USERNAMES_FILE} must contain {_FORMAT_HINT}. Found: {type(data).__name__}"
        )

    usernames = []
    skipped_disabled = 0
    for entry in data:
        if not isinstance(entry, dict):
            log.warning("Skipping malformed entry in %s (not an object): %r", USERNAMES_FILE, entry)
            continue

        # Default to enabled if the flag is missing, so plain entries without
        # a dashboard-managed "enabled" key still get collected.
        if not entry.get("enabled", True):
            skipped_disabled += 1
            continue

        raw_username = entry.get("username")
        if raw_username is None or not str(raw_username).strip():
            log.warning("Skipping entry with no username in %s: %r", USERNAMES_FILE, entry)
            continue

        usernames.append(str(raw_username).strip().lstrip("@"))

    # De-duplicate while preserving order
    seen = set()
    unique_usernames = []
    for u in usernames:
        if u and u.lower() not in seen:
            seen.add(u.lower())
            unique_usernames.append(u)

    log.info(
        "Loaded %d unique enabled username(s) from %s (%d disabled entries skipped)",
        len(unique_usernames), USERNAMES_FILE, skipped_disabled,
    )
    return unique_usernames
