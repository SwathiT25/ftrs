"""What the ui's endpoints call when JPSS_STORE=fotress: the nights and their files come from the night-light database (filled from the files on disk, both layouts of the naming
convention), instead of globbing folders on every request."""
from __future__ import annotations

import time
from datetime import date
from pathlib import Path
from typing import Any, Optional

from . import index, repository

_LAST_INDEX: dict[str, float] = {}
INDEX_EVERY_SECONDS = 30.0                   # a directory walk and a few stats: cheap, but not on every request


def refresh(outputs_dir: Path, force: bool = False) -> None:
    """Register what is new on disk (at most every INDEX_EVERY_SECONDS unless forced). A failure never reaches the caller: the ui keeps answering from what is registered."""
    key = str(outputs_dir)
    now = time.monotonic()
    if not force and now - _LAST_INDEX.get(key, -1e9) < INDEX_EVERY_SECONDS:
        return
    _LAST_INDEX[key] = now
    index.index_outputs(outputs_dir)


def dates_meta(outputs_dir: Path) -> dict[str, dict[str, Any]]:
    """{date: {date, satellites (set, upper case e.g. NOAA21), valid_cells, mean_radiance}}: the shape the ui's date list already builds from its catalogue."""
    refresh(outputs_dir)
    out: dict[str, dict[str, Any]] = {}
    for r in repository.list_nights():
        m = out.setdefault(r["date"], {"date": r["date"], "satellites": set(), "valid_cells": 0, "mean_radiance": 0.0})
        m["satellites"].add(r["satellite"].upper())
        m["valid_cells"] = max(m["valid_cells"], int(r["valid_cells"]))
        m["mean_radiance"] = max(m["mean_radiance"], float(r["mean_radiance"]))
    return out


def tif_path(outputs_dir: Path, day: str) -> Optional[Path]:
    """The radiance file that represents a night (the satellite that saw more cells; a tie goes to NOAA-21), or None when the night is not registered or the file is gone."""
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return None
    refresh(outputs_dir)
    best = repository.best_product(repository.get_night(d))
    if not best:
        return None
    f = index.resolve_stored(best["tif"], outputs_dir)
    return f if f.is_file() and f.stat().st_size > 0 else None
