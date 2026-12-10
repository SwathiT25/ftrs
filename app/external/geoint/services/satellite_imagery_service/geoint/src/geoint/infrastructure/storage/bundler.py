"""Storage and evidence archive bundling utilities."""

from __future__ import annotations

import io
import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Optional

from ...platform.config import get_settings

logger = logging.getLogger(__name__)

_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def strip_model_suffix(file_id: str) -> str:
    """Drop the model name from a file_id (<loc>_<pre>_<post>_<model> -> <loc>_<pre>_<post>)."""
    matches = list(_ISO_DATE_RE.finditer(file_id))
    if matches:
        last = matches[-1]
        if last.end() < len(file_id) and file_id[last.end()] == "_":
            return file_id[: last.end()]
    return file_id


def find_run_dir(file_id: str, base_dir: Optional[Path | str] = None) -> Optional[Path]:
    """Find the directory containing outputs for a given change-detection file_id."""
    settings = get_settings()
    out_dir = Path(base_dir or settings.cd_output_dir)
    if not out_dir.is_dir():
        return None

    # Check direct directory matching file_id
    direct = out_dir / file_id
    if direct.is_dir():
        return direct

    # Search subdirectories for files matching the file_id prefix
    try:
        for entry in out_dir.iterdir():
            if entry.is_dir() and (entry.name == file_id or any(f.name.startswith(file_id) for f in entry.iterdir())):
                return entry
    except Exception as exc:
        logger.debug("Failed scanning output dir %s: %s", out_dir, exc)

    return None


def create_evidence_zip(
    file_id: str,
    output_dir: Path,
    pre_img_bytes: Optional[bytes] = None,
    post_img_bytes: Optional[bytes] = None,
    pre_filename: str = "pre.png",
    post_filename: str = "post.png",
) -> bytes:
    """Bundle change-detection outputs (mask, overlay, heatmap, GeoJSON, PGW, images) into a ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if output_dir.is_dir():
            for f in output_dir.iterdir():
                if f.is_file():
                    zf.write(f, arcname=f.name)

        if pre_img_bytes:
            zf.writestr(pre_filename, pre_img_bytes)
        if post_img_bytes:
            zf.writestr(post_filename, post_img_bytes)

    return buf.getvalue()

