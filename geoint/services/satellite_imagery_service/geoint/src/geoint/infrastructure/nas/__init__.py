"""NAS and SMB infrastructure package."""

from .client import (
    ensure_smb_session,
    fetch_via_smb,
    fetch_via_smb_to_file,
    parse_unc,
    read_smb_header,
    unc_to_mount_path,
)

__all__ = [
    "parse_unc",
    "unc_to_mount_path",
    "ensure_smb_session",
    "fetch_via_smb",
    "fetch_via_smb_to_file",
    "read_smb_header",
]
