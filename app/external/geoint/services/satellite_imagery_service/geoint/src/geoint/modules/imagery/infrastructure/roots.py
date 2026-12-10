"""Where scan pictures are stored: one read-write NAS folder, ``GeoInt/``.

``GeoInt/locations`` is the live-image root (``FORTRESS_LIVE_IMAGE_ROOT``): ``zoom_<z>/<place>/<date>`` for every monitored place, history and new scans together.
``GeoInt/regions`` is the border root (``FORTRESS_BORDER_IMAGE_ROOT``): ``<region>/zoom_<z>/<block>/<date>`` for border-corridor blocks (location ids from
``BORDER_ID_BASE`` up), one ``<region>`` folder per border (``region_folder``). Everything that reads or serves pictures accepts both roots.
"""
from __future__ import annotations

import os
from pathlib import Path

BORDER_ID_BASE = 1_000_000_000          # the same base the border operations use for their block-target location ids (see modules/border_blocks/infrastructure/store.py)
LIVE_DEFAULT = "/app/fortress/live-images"
BORDER_DEFAULT = "/app/fortress/border-images"


def live_root() -> Path:
    return Path(os.environ.get("FORTRESS_LIVE_IMAGE_ROOT", LIVE_DEFAULT)).expanduser()


def border_root() -> Path:
    return Path(os.environ.get("FORTRESS_BORDER_IMAGE_ROOT", BORDER_DEFAULT)).expanduser()


def is_border_location(location_id: int | None) -> bool:
    try:
        return int(location_id) >= BORDER_ID_BASE
    except (TypeError, ValueError):
        return False


def _writable(path: Path) -> bool:
    try:
        return os.access(path, os.W_OK) and not _read_only_mount(path)
    except OSError:
        return False


def _read_only_mount(path: Path) -> bool:
    """True when ``path`` sits on a mount flagged read-only (``os.access`` can say writable on a read-only bind mount of a network share)."""
    try:
        st = os.statvfs(path)
        return bool(st.f_flag & os.ST_RDONLY)
    except OSError:
        return True


NAS_MARKER = ".geoint_nas_ok"


def require_marker(root: Path) -> None:
    """When ``FORTRESS_REQUIRE_NAS_MARKER`` is on, refuse to write unless the marker file exists in the folder.

    If the NAS share is not mounted, Docker silently creates an empty local folder in its place and the pictures would be written to the
    local disk without anyone noticing. The marker file only exists on the real NAS folder, so a missing share stops the download instead.
    """
    if os.environ.get("FORTRESS_REQUIRE_NAS_MARKER", "").strip().lower() not in {"1", "true", "yes", "on"}:
        return
    if not (root / NAS_MARKER).is_file():
        raise OSError(f"The picture folder {root} is not the NAS (marker {NAS_MARKER} missing); check that the NAS is mounted.")


UNASSIGNED_GROUP = "unassigned"


def _slug(text: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-").lower()


def region_folder(params: "dict | str | None", operation_name: str | None = None, operation_id: str | None = None) -> str:
    """The folder of the border REGION an operation scans, so every scan of the same border saves into the same place.

    A border chosen by state and country (``ARUNACHAL PRADESH:CHN``) is ``arunachal-pradesh_chn`` whichever operation scans it.
    A border drawn by clicking two points has no state, so it gets its own folder named after the operation (plus the first 8 characters of its id);
    scanning the same blocks again still reuses the folder they are already in (see ``pipeline._border_group``).
    """
    import json

    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = None
    parts = []
    for state in (params or {}).get("states") or []:
        name, _, code = str(state).partition(":")
        piece = "_".join(x for x in (_slug(name), _slug(code)) if x)
        if piece:
            parts.append(piece)
    if parts:
        return "+".join(sorted(set(parts)))
    short = "".join(ch for ch in str(operation_id or "") if ch.isalnum())[:8].lower()
    folder = "_".join(x for x in (_slug(operation_name)[:60], short) if x)
    return folder or UNASSIGNED_GROUP


def region_of_path(path: str | Path) -> str | None:
    """The region folder a picture path sits in (the first folder below the border root), or ``None`` when it is not under the border root."""
    try:
        rel = Path(path).resolve().relative_to(border_root().resolve())
    except (ValueError, OSError):
        return None
    return rel.parts[0] if len(rel.parts) > 1 else None


def download_root(location_id: int | None, group: str | None = None) -> Path:
    """The folder a new download for this location is written to (created when missing).

    NAS layout (everything below ``GeoInt/``, read-write)::

        locations/zoom_15/<place>/<date>/ + mosaics/            monitored places: daily, manual and weekly scans, and the full history
        regions/<state>_<country>/zoom_15/<block>/<date>/ ...   border corridor blocks, one folder per border region

    ``locations/`` is the live-image root (``FORTRESS_LIVE_IMAGE_ROOT``) and ``regions/`` the border root (``FORTRESS_BORDER_IMAGE_ROOT``).
    A missing or read-only share is an error: pictures are never quietly written to some other disk.
    """
    border = is_border_location(location_id)
    base = (border_root() if border else live_root()).resolve()
    if not base.is_dir():
        raise OSError(f"The picture folder {base} does not exist; check that the NAS is mounted.")
    require_marker(base)
    if not _writable(base):
        raise OSError(f"The picture folder {base} is read-only; scan pictures cannot be saved.")
    root = base / (group or UNASSIGNED_GROUP) if border else base
    root.mkdir(parents=True, exist_ok=True)
    return root


def allowed_roots() -> list[Path]:
    """Every folder pictures may be served from."""
    return [live_root().resolve(), border_root().resolve()]


def within_allowed(path: Path) -> bool:
    resolved = Path(path).resolve()
    for root in allowed_roots():
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False
