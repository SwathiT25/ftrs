"""Heals a NAS folder that went "stale" inside the container.

A folder bind-mounted from the host's network share can start answering ``Stale file handle`` (errno 116) after the NAS reconnects, even though
the same folder is fine on the host. Every scan, review and admin call that touches it then fails ("Something went wrong on the server") until the
container is started again, which attaches the mounts afresh.

Every ``GEOINT_NAS_WATCH_SECONDS`` (default 30) the watched folders are checked. When any of them is stale on two checks in a row, the main API process
is asked to stop; the container entrypoint then exits and Compose (``restart: unless-stopped``) starts the container again. Only the stale-handle error
counts (a NAS that is simply down is left alone), and at most ``GEOINT_NAS_WATCH_MAX_RESTARTS`` (default 3) restarts happen per hour, so a
folder that is still stale after a restart cannot cause a restart loop. Scans that were running are put back in the queue at the next start.

Watched folders: ``GEOINT_NAS_WATCH_PATHS`` (comma separated) or, by default, the Fortress picture, change-output and backup folders.
"""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import signal
import time
from pathlib import Path

logger = logging.getLogger("geoint.nas_watch")

DEFAULT_ENV_PATHS = ("FORTRESS_LIVE_IMAGE_ROOT", "FORTRESS_BORDER_IMAGE_ROOT", "FORTRESS_CHANGE_OUTPUT_ROOT", "GEOINT_BACKUP_DIR")


def watched_paths() -> list[str]:
    explicit = [p.strip() for p in os.environ.get("GEOINT_NAS_WATCH_PATHS", "").split(",") if p.strip()]
    found = explicit or [os.environ.get(name, "").strip() for name in DEFAULT_ENV_PATHS]
    return [p for p in dict.fromkeys(found) if p]


def stale_paths(paths: list[str] | None = None) -> list[str]:
    """The watched folders that answer ``Stale file handle`` right now."""
    out: list[str] = []
    for path in paths if paths is not None else watched_paths():
        try:
            os.stat(path)
        except OSError as exc:
            if exc.errno == errno.ESTALE:
                out.append(path)
    return out


def _state_file() -> Path:
    db = os.environ.get("GEOINT_MASTER_DB_PATH", "/app/db/geoint_master.duckdb")
    return Path(db).parent / ".nas_watch.json"


def restart_allowed(history: list[float], now: float, limit: int) -> bool:
    """True when fewer than ``limit`` restarts were made in the last hour."""
    return len([t for t in history if now - t < 3600]) < limit


def _record_restart(now: float) -> None:
    path = _state_file()
    try:
        history = [t for t in json.loads(path.read_text()) if now - t < 3600] if path.is_file() else []
        path.write_text(json.dumps(history + [now]))
    except (OSError, ValueError):
        logger.warning("Could not record the NAS restart in %s", path)


def _history() -> list[float]:
    try:
        return [float(t) for t in json.loads(_state_file().read_text())]
    except (OSError, ValueError, TypeError):
        return []


def heal(stale: list[str], now: float | None = None) -> bool:
    """Ask the main API process to stop so the container restarts. Returns True when the stop was requested."""
    now = time.time() if now is None else now
    limit = int(os.environ.get("GEOINT_NAS_WATCH_MAX_RESTARTS", "3"))
    if not restart_allowed(_history(), now, limit):
        logger.error("NAS folders are stale (%s) but %d restarts already happened in the last hour: not restarting again. Restart the backend by hand.", ", ".join(stale), limit)
        return False
    logger.error("NAS folders are stale (%s): restarting the backend so they are attached again", ", ".join(stale))
    _record_restart(now)
    os.kill(os.getppid(), signal.SIGTERM)       # the gunicorn master; the entrypoint then exits and Compose restarts the container
    return True


async def nas_watch_loop() -> None:
    interval = max(5.0, float(os.environ.get("GEOINT_NAS_WATCH_SECONDS", "30")))
    if os.environ.get("GEOINT_NAS_WATCH", "on").strip().lower() in {"0", "off", "false", "no"}:
        return
    bad = 0
    while True:
        await asyncio.sleep(interval)
        try:
            stale = await asyncio.wait_for(asyncio.to_thread(stale_paths), timeout=20)
        except asyncio.TimeoutError:
            continue                               # a hung share is not the stale-handle fault; leave it alone
        except Exception:  # noqa: BLE001
            logger.exception("NAS watch check failed")
            continue
        bad = bad + 1 if stale else 0
        if bad >= 2:
            heal(stale)
            bad = 0
