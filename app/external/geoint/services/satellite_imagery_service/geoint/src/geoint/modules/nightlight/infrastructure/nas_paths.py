"""Where the night-light products are, and the one door that turns a stored relative path into a real file. Read-only: this module never writes."""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..domain import BadNight, safe_relative

_LEGACY_TIF = re.compile(r"^nightly/\d{4}/\d{2}/vnl_([a-z0-9]+)_(\d{4})(\d{2})(\d{2})_radiance\.tif$")
_LEGACY_QA = re.compile(r"^qa/qa_([a-z0-9]+)_(\d{4})(\d{2})(\d{2})\.json$")


def _unified_fallback(base: Path, rel: str) -> Path | None:
    m = _LEGACY_TIF.match(rel)
    if m:
        sat, y, mo, d = m.groups()
        cand = base / "nights" / y / f"{y}-{mo}-{d}" / f"{sat}_{y}-{mo}-{d}_radiance.tif"
        if cand.is_file():
            return cand
    m = _LEGACY_QA.match(rel)
    if m:
        sat, y, mo, d = m.groups()
        cand = base / "nights" / y / f"{y}-{mo}-{d}" / f"{sat}_{y}-{mo}-{d}_qa.json"
        if cand.is_file():
            return cand
    return None


class NotConfigured(RuntimeError):
    pass


def root() -> Path:
    value = os.environ.get("GEOINT_NIGHTLIGHT_ROOT", "").strip()
    if not value:
        raise NotConfigured("GEOINT_NIGHTLIGHT_ROOT is not set: the night-light products are not mounted into this container")
    return Path(value)


def link_roots() -> list[Path]:
    """Folders a symlink inside the night-light folder may point into (GEOINT_NIGHTLIGHT_LINK_ROOTS, colon separated, mounted read-only at the same path).
    Empty by default: a symlink that leaves the root is refused unless its target is under one of these."""
    return [Path(p).resolve() for p in os.environ.get("GEOINT_NIGHTLIGHT_LINK_ROOTS", "").split(":") if p.strip()]


def resolve(relative: str) -> Path:
    """Stored relative path -> absolute file under the root. A path that would leave the root ('..', or a symlink to somewhere else) is refused,
    except into a folder the operator named in GEOINT_NIGHTLIGHT_LINK_ROOTS (the NAS folder a product tree is symlinked to)."""
    base = root().resolve()
    target = (base / safe_relative(relative, "path")).resolve()
    if base == target or base in target.parents:
        if not target.is_file():
            fb = _unified_fallback(base, relative)
            if fb is not None:
                return fb
        return target
    if any(r == target or r in target.parents for r in link_roots()):
        return target
    raise BadNight("path leaves the night-light folder")


def exists(relative: str) -> bool:
    try:
        return resolve(relative).is_file()
    except (BadNight, NotConfigured):
        return False
