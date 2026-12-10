"""Shared storage paths for the local project and NAS-backed data products."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def output_root(config: dict[str, Any]) -> Path:
    """Return the writable NAS output root, with the local project as fallback."""
    configured = str(config.get("nas_output_root", "")).strip()
    if configured:
        p = Path(configured).expanduser()
        if p.is_dir():
            return p
    default_root = Path(__file__).resolve().parents[2]
    return Path(str(config.get("project_root", default_root))).expanduser()


def output_path(config: dict[str, Any], relative: str) -> Path:
    return output_root(config) / relative


def report_root(project_root: Path) -> Path:
    """Reports are intentionally kept in the local project workspace."""
    return project_root / "data" / "reports"

