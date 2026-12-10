"""NAS and SMB/CIFS filesystem adapter."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional, Tuple

from ...platform.config import get_settings
from ...platform.errors import NotConfiguredError

logger = logging.getLogger(__name__)

_smb_sessions: set[str] = set()


def parse_unc(unc: str) -> Tuple[str, str, str]:
    """Parse a Windows UNC path (\\\\server\\share\\path) or IP-relative path (\\share\\path)
    into (host, share, relative_path).

    If an IP or host is configured in the environment (GEOINT_MOSAIC_SMB_SERVER)
    or settings, it is always used as the authoritative host, preventing stale
    or hardcoded IPs in the database from breaking connections when the NAS IP changes.
    """
    settings = get_settings()
    configured_host = (os.environ.get("GEOINT_MOSAIC_SMB_SERVER") or settings.mosaic_smb_server or "").strip()
    configured_share = (os.environ.get("GEOINT_MOSAIC_SMB_SHARE") or settings.mosaic_smb_share or "").strip()

    raw = (unc or "").strip()
    if not raw:
        return configured_host, configured_share, ""

    norm = raw.replace("/", "\\")
    is_full_unc = norm.startswith(r"\\")
    parts = [p for p in norm.lstrip("\\").split("\\") if p]

    if is_full_unc:
        # Full UNC: \\server\share\rest...
        embedded_host = parts[0] if parts else ""
        share = parts[1] if len(parts) > 1 else configured_share
        rel = "/".join(parts[2:]) if len(parts) > 2 else ""
        host = configured_host or embedded_host
    else:
        # IP-relative path (\share\rest... or share\rest... or rest...)
        host = configured_host
        if not parts:
            return host, configured_share, ""
        first_lower = parts[0].lower()
        if configured_share and first_lower == configured_share.lower():
            share = parts[0]
            rel = "/".join(parts[1:])
        elif first_lower in ("data_annotations", "nets", "satellite_nets", "geolibre-data-annotations"):
            share = parts[0]
            rel = "/".join(parts[1:])
        elif len(parts) >= 1 and parts[0].lower().startswith("all location"):
            share = configured_share or "Data_Annotations"
            rel = "/".join(parts)
        else:
            share = parts[0] if len(parts) > 1 else (configured_share or "Data_Annotations")
            rel = "/".join(parts[1:]) if len(parts) > 1 else parts[0]

    return host, share, rel


def unc_to_mount_path(unc: str, mount_root: str | Path | None = None) -> Path:
    """Translate a UNC path (full or IP-relative) to a path on a local CIFS/SMB mount.

    Deployments use two equivalent NAS representations: the older share-root
    path (``All location images/...``) and the full business path
    (``Medium_Satellite_Image/Common_Team/Tiles/...``). The mount is already
    rooted at the data directory, so strip either optional prefix when the
    direct translation is not present. Returning the direct candidate as a
    fallback keeps the function useful for callers that only need a path
    string, while file-serving callers get the existing equivalent path.
    """
    settings = get_settings()
    root = Path(mount_root or settings.mosaic_mount)

    direct_p = Path(unc)
    if direct_p.is_file():
        return direct_p

    _, _, rel = parse_unc(unc)
    direct = root / rel
    if direct.exists():
        return direct

    normalized = rel.replace("\\", "/").lstrip("/")
    prefixes = (
        "Medium_Satellite_Image/Common_Team/Tiles/",
        "Medium_Satellite_Image/Common_Team/",
        "Tiles/",
        "Data_Annotations/",
    )
    for prefix in prefixes:
        if normalized.startswith(prefix):
            candidate = root / normalized[len(prefix):]
            if candidate.exists():
                return candidate
    return direct


def ensure_smb_session(host: str) -> None:
    """Register an SMB session using configured credentials if not already registered."""
    settings = get_settings()
    if not host or host in _smb_sessions:
        return
    if not settings.mosaic_smb_user:
        return

    import smbclient

    kwargs: dict[str, Any] = {}
    if settings.mosaic_smb_domain:
        kwargs["domain"] = settings.mosaic_smb_domain

    smbclient.register_session(
        host,
        username=settings.mosaic_smb_user,
        password=settings.mosaic_smb_password,
        **kwargs,
    )
    _smb_sessions.add(host)


def fetch_via_smb(unc: str) -> bytes:
    """Fetch file bytes directly from an SMB share over network.

    This compatibility API still returns bytes for callers that explicitly
    need an in-memory object, but copies in bounded chunks rather than using a
    single unbounded ``remote.read()`` call.
    """
    settings = get_settings()
    if not settings.mosaic_smb_user:
        raise NotConfiguredError(
            "Mosaic is not on the local mount and no SMB credentials are configured."
        )

    import smbclient

    host, share, rel = parse_unc(unc)
    ensure_smb_session(host)

    with smbclient.open_file(f"//{host}/{share}/{rel}", mode="rb") as remote:
        buffer = bytearray()
        while True:
            chunk = remote.read(1024 * 1024)
            if not chunk:
                break
            buffer.extend(chunk)

    if not buffer:
        raise IOError("SMB read returned an empty file.")
    return bytes(buffer)


def fetch_via_smb_to_file(unc: str, destination: str | Path) -> Path:
    """Stream a remote SMB file to a local path without a full-memory copy.

    The temporary file is created beside the destination and atomically moved
    into place only after the transfer completes. A dropped SMB connection
    therefore cannot leave a partial PNG/COG in the cache for the next request.
    """
    settings = get_settings()
    if not settings.mosaic_smb_user:
        raise NotConfiguredError(
            "Mosaic is not on the local mount and no SMB credentials are configured."
        )

    import smbclient

    host, share, rel = parse_unc(unc)
    ensure_smb_session(host)
    target = Path(destination).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".part", dir=str(target.parent))
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with smbclient.open_file(f"//{host}/{share}/{rel}", mode="rb") as remote, temporary.open("wb") as local:
            shutil.copyfileobj(remote, local, length=1024 * 1024)
            local.flush()
            os.fsync(local.fileno())
        if temporary.stat().st_size <= 0:
            raise IOError("SMB read returned an empty file.")
        os.replace(temporary, target)
        return target
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_smb_header(unc: str, max_bytes: int = 64) -> Optional[bytes]:
    """Partially read the start of a remote file (e.g. for PNG IHDR chunk)."""
    settings = get_settings()
    if not settings.mosaic_smb_user:
        return None

    try:
        import smbclient

        host, share, rel = parse_unc(unc)
        ensure_smb_session(host)
        with smbclient.open_file(f"//{host}/{share}/{rel}", mode="rb") as remote:
            return remote.read(max_bytes)
    except Exception as exc:
        logger.debug("Partial SMB read failed for %s: %s", unc, exc)
        return None
