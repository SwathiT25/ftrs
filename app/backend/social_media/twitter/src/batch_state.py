"""
batch_state.py
---------------
Round-robin batching for large username lists: each run processes only
BATCH_SIZE usernames instead of the full enabled list, resuming right where
the last run left off and wrapping back to the start once the end of the
list is reached.

Reads usernames.json directly and independently of username_reader.py, so
that module -- and everything that already depends on it -- stays
completely untouched. The one real difference from username_reader.py is
that entries are kept paired with their "id" here, because the rotation
cursor tracks "last processed id" rather than a raw list position/index.
That matters because usernames.json is dashboard-editable ("enabled":
true/false can change between runs) -- a raw index would drift to a
different username if the enabled set changes shape between runs, but
"resume right after this id" stays correct regardless of what gets
toggled or added in between.

State is persisted to BATCH_STATE_FILE (data/batch_state.json) as:
    {"last_processed_id": <id or null>}
"""

import json

from config import USERNAMES_FILE, BATCH_STATE_FILE, BATCH_SIZE
from logger import get_logger

log = get_logger(__name__)


def _load_enabled_entries() -> list:
    """
    Read usernames.json and return enabled entries as a list of
    (id, username) tuples, sorted by id. Cleaned the same way
    username_reader.read_usernames() cleans plain usernames (@ stripped,
    deduped case-insensitively) -- duplicated here deliberately rather than
    imported, so username_reader.py is not touched by this feature.
    """
    if not USERNAMES_FILE.exists():
        raise FileNotFoundError(
            f"Could not find {USERNAMES_FILE}. Create it as a JSON array of "
            f'objects, e.g. [{{"id": 1, "username": "elonmusk", "enabled": true}}].'
        )

    with open(USERNAMES_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        raise ValueError(
            f"{USERNAMES_FILE} must contain a JSON array of objects. Found: {type(data).__name__}"
        )

    entries = []
    seen = set()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        if not entry.get("enabled", True):
            continue

        raw_id = entry.get("id")
        raw_username = entry.get("username")
        if raw_id is None or raw_username is None or not str(raw_username).strip():
            continue

        username = str(raw_username).strip().lstrip("@")
        if not username or username.lower() in seen:
            continue

        seen.add(username.lower())
        entries.append((raw_id, username))

    entries.sort(key=lambda pair: pair[0])
    return entries


def _load_last_processed_id():
    """Returns None if there's no saved state yet, or it can't be read."""
    if not BATCH_STATE_FILE.exists():
        return None
    try:
        with open(BATCH_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        return state.get("last_processed_id")
    except (ValueError, OSError) as exc:
        log.warning("Could not read %s (%s) -- starting the rotation from the beginning.", BATCH_STATE_FILE, exc)
        return None


def _save_last_processed_id(last_id) -> None:
    with open(BATCH_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"last_processed_id": last_id}, f, indent=2)


def get_next_batch() -> list:
    """
    Return the next BATCH_SIZE enabled usernames to process this run, as a
    plain list of strings (same shape as username_reader.read_usernames(),
    so main.py's processing loop doesn't need to change beyond which
    function it calls).

    The cursor is saved immediately, before this run's usernames are
    actually processed -- not after -- so that a run this batch's worth of
    usernames always advances the rotation forward, matching how this
    project already treats every per-username outcome (success, error, or
    crash) as "handled, logged, move on" rather than something to retry as
    a whole batch.
    """
    entries = _load_enabled_entries()
    if not entries:
        return []

    if BATCH_SIZE >= len(entries):
        # Small enabled list (or a large BATCH_SIZE) -- just process everyone,
        # every run. Still save the cursor so behavior stays consistent if
        # the enabled list grows past BATCH_SIZE later.
        _save_last_processed_id(entries[-1][0])
        return [username for _id, username in entries]

    last_id = _load_last_processed_id()
    start_index = 0
    if last_id is not None:
        for i, (entry_id, _username) in enumerate(entries):
            if entry_id == last_id:
                start_index = (i + 1) % len(entries)
                break
        # If last_id is no longer in the enabled list (disabled/removed
        # since the last run), start_index stays 0 -- restart from the top
        # rather than erroring out.

    batch = [entries[(start_index + offset) % len(entries)] for offset in range(BATCH_SIZE)]
    _save_last_processed_id(batch[-1][0])

    log.info(
        "Batch selected: %d of %d enabled username(s) (ids %s..%s)",
        len(batch), len(entries), batch[0][0], batch[-1][0],
    )
    return [username for _id, username in batch]
