"""imagery_catalog: find the pictures on the NAS the database does not have yet and hand them to the owner (Fortress registers them).

This is the *discover* half of the old in-process NAS scan; the *register* half stays with the owner (it is the only database writer). Same rules as the
scan it replaces: `<root>/<Place>/mosaics/mosaic_<date>_zoom<Z>.png` + `.pgw`; a place is matched by its normalized name; only pictures the owner does not
have are read; a picture whose world file is unreadable is reported, not delivered; an unreadable image is delivered with its size left empty.

The NAS is mounted READ-ONLY into this container. Stages of one run:
   1 fetch_known      ask the owner which (place, date, zoom) it already has            (one small request; this service has no database)
   2 discover         walk the folders, read the .pgw and the PNG header of NEW pictures (stops promptly when cancelled / out of time)
   3 deliver          one unit per place with its new pictures, idempotent by key        (skipped on a dry run)
"""
from __future__ import annotations

import hashlib
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

from ..infrastructure.delivery.base import Deliverer, Sink
from ..platform.errors import NotConfigured
from ..runner.feed import RunContext, Stage
from ..runner.schedule import Manual, Schedule

NAME = "imagery_catalog"
OPTIONS = {"places": {"type": "str_list", "help": "only these places (folder names); default: every place"}}

_MOSAIC_RE = re.compile(r"mosaic_(\d{4}-\d{2}-\d{2})_zoom_?(\d+)\.png$", re.I)
EARTH_RADIUS_M = 6378137.0
_DEG_TO_M = EARTH_RADIUS_M * math.pi / 180.0


def normalize_name(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def unc_path(*parts: str, server: str = "", share: str = "") -> str:
    share = share or "Data_Annotations"
    rel = "\\".join(p.strip("\\/") for p in parts)
    return rf"\\{server}\{share}\{rel}" if server else rf"\{share}\{rel}"


def read_pgw(path: Path) -> Optional[list[float]]:
    try:
        values = [float(line.strip()) for line in path.read_text(encoding="utf-8", errors="ignore").splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    return values[:6] if len(values) >= 6 else None


def png_size(path: Path) -> "tuple[int, int]":
    """Width and height from the PNG header (no image library, no full read). Raises OSError when it is not a readable PNG."""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise OSError("not a PNG")
    w, h = struct.unpack(">II", head[16:24])
    if w <= 0 or h <= 0:
        raise OSError("empty PNG")
    return w, h


def ground_area_sq_m(pgw: "list[float]", width: int, height: int) -> float:
    px_x, px_y = abs(pgw[0]), abs(pgw[3])
    lat_center = pgw[5] - (height / 2.0) * px_y
    dx_m = px_x * _DEG_TO_M * math.cos(math.radians(lat_center))       # same order of operations as the in-process scan: identical to the last digit
    dy_m = px_y * _DEG_TO_M
    return dx_m * dy_m * width * height


def resolve_root(root: str) -> Optional[Path]:
    """`root` is the `zoom_15` folder, or any ancestor: descend to find `.../zoom_15` (same search as the in-process scan)."""
    base = Path(root)
    if base.name == "zoom_15" and base.is_dir():
        return base
    if not base.is_dir():
        return None
    for dp, dn, _fn in _walk(base):
        if "zoom_15" in dn:
            return Path(dp) / "zoom_15"
    return None


def _walk(base: Path, max_depth: int = 4):
    import os
    base_depth = len(base.parts)
    for dp, dn, fn in os.walk(base):
        dn.sort()
        if len(Path(dp).parts) - base_depth >= max_depth:
            dn[:] = []
        yield dp, dn, fn


class Known(Protocol):
    def get(self) -> "dict[str, Any]": ...


@dataclass
class NasScanner:
    root: str
    nas_server: str = ""
    nas_share: str = ""
    unc_prefix: "tuple[str, ...]" = ()
    errors: list[str] = field(default_factory=list)

    def places(self, only: "Optional[list[str]]" = None) -> "tuple[Path, list[Path]]":
        zoom = resolve_root(self.root)
        if zoom is None:
            raise NotConfigured(f"no 'zoom_15' folder found under {self.root!r}")
        wanted = {normalize_name(n) for n in only} if only else None
        return zoom, sorted(d for d in zoom.iterdir() if d.is_dir() and not d.name.startswith(".") and (wanted is None or normalize_name(d.name) in wanted))

    def new_pictures(self, zoom_root: Path, place_dir: Path, known: "set[tuple[str, int]]") -> "list[dict[str, Any]]":
        mosaics = place_dir / "mosaics"
        if not mosaics.is_dir():
            return []
        listed: dict[tuple[str, int], str] = {}
        for f in mosaics.iterdir():
            m = _MOSAIC_RE.match(f.name)
            if m and f.is_file():
                listed[(m.group(1), int(m.group(2)))] = f.name
        out = []
        for (d, z), fname in sorted(listed.items()):
            if (d, z) in known:
                continue
            pgw = read_pgw((mosaics / fname).with_suffix(".pgw"))
            if pgw is None:
                self.errors.append(f"{place_dir.name}: no/unreadable .pgw for {fname}")
                continue
            w = h = area = None
            try:
                w, h = png_size(mosaics / fname)
                area = ground_area_sq_m(pgw, w, h)
            except OSError as exc:
                self.errors.append(f"{place_dir.name}/{fname}: unreadable image for area calc ({exc})")
            out.append({"date": d, "zoom": z, "filename": fname, "pgw": pgw, "width_px": w, "height_px": h, "total_area_sq_m": area,
                        "mosaic_path": unc_path(*self.unc_prefix, zoom_root.parent.name, "zoom_15", place_dir.name, "mosaics", fname,
                                                server=self.nas_server, share=self.nas_share)})
        return out


def unit_for(place: str, pictures: "list[dict[str, Any]]") -> "dict[str, Any]":
    digest = hashlib.sha1("|".join(f"{p['date']}:{p['zoom']}" for p in pictures).encode()).hexdigest()[:16]
    return {"key": f"mosaics:{normalize_name(place)}:{digest}", "payload": {"place": place, "pictures": pictures}}


@dataclass
class ImageryCatalogFeed:
    scanner: NasScanner
    known_source: Known
    sink: Sink                   # owner: Fortress ingestion (registers the pictures)
    attempts: int = 5
    base: float = 2.0
    cap: float = 900.0
    name: str = NAME
    schedule: Schedule = field(default_factory=Manual)       # never by itself until the cut-over is decided

    def sinks(self) -> "dict[str, Sink]":
        return {self.name: self.sink}

    def stages(self) -> list[Stage]:
        def fetch_known(ctx: RunContext) -> None:
            known = self.known_source.get().get("places", {})
            ctx.state["known"] = {k: {(str(d), int(z)) for d, z in v} for k, v in known.items()}

        def discover(ctx: RunContext) -> None:
            zoom_root, dirs = self.scanner.places(ctx.options.get("places"))
            units, scanned, new = [], 0, 0
            self.scanner.errors = []
            for d in dirs:
                ctx.check()
                scanned += 1
                pics = self.scanner.new_pictures(zoom_root, d, ctx.state["known"].get(normalize_name(d.name), set()))
                if pics:
                    units.append(unit_for(d.name, pics))
                    new += len(pics)
            ctx.state.update(units=units, scanned=scanned, errors=list(self.scanner.errors))
            ctx.rows_in = new

        def deliver(ctx: RunContext) -> None:
            if ctx.dry_run:
                return
            delivered, _skipped, dead = Deliverer(self.name, ctx.ledger, self.sink, ctx.run_id, self.attempts, self.base, self.cap).deliver(ctx.state["units"], batch_size=20)
            ctx.rows_out = sum(len(u["payload"]["pictures"]) for u in ctx.state["units"][:delivered]) if delivered else 0
            if dead:
                raise RuntimeError(f"{dead} place(s) could not be delivered (dead letters)")

        def report(ctx: RunContext) -> None:
            errs = ctx.state.get("errors") or []
            if errs:
                raise RuntimeError(f"{len(errs)} picture(s) could not be read: " + "; ".join(errs[:5]))
        return [Stage("fetch_known", fetch_known), Stage("discover", discover), Stage("deliver", deliver), Stage("report", report, required=False)]
