"""annotations: read the change annotations (zips or unzipped folders on the NAS, read-only) and hand each change pair's shapes to the owner.

The *parse* half of the old in-process scan; the owner keeps the database half. A pair is `<Place>/<Place>_<before>_<after>.zip` (or an unzipped folder
with `past/`, `present/`, `json/`): the drawn polygons in the JSON are turned into map shapes with the same maths as the scan it replaces (pixel -> map
through the world file, or the tile box when there is none; area from the pixel area and the tile's ground area). A pair is opened only when BOTH its
pictures are in the database and it has no shapes yet (the owner tells us), so a run does not unzip the whole NAS.

Stages: fetch_known (pictures + pairs already done, from the owner) -> discover (walk, parse; stops promptly when cancelled) -> deliver (one unit per
pair, idempotent) -> report (optional: unreadable zips).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator, Optional

from ..infrastructure.delivery.base import Deliverer, Sink
from ..platform.errors import NotConfigured
from ..runner.feed import RunContext, Stage
from ..runner.schedule import Manual, Schedule
from .imagery_catalog import Known, normalize_name, read_pgw

NAME = "annotations"
OPTIONS = {"places": {"type": "str_list", "help": "only these places (folder names); default: every place"}}

COLOR_MAP = {"#ca8a04": "Road", "#b91c1c": "Infrastructure", "#15803d": "Military Deployment", "#1d4ed8": "Others"}
EARTH_RADIUS_M = 6378137.0
_COORD_RE = re.compile(r"_(\d+)_(\d{5})_(\d{5})(?:_|\.|$)")


def parse_date_flexible(value: str) -> Optional[date]:
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    return None


def _extract_coords(filename: str) -> Optional[str]:
    m = _COORD_RE.search(filename)
    return f"{m.group(1)}_{m.group(2)}_{m.group(3)}" if m else None


def tile_area_m2(x: int, y: int, z: int) -> float:
    n = 2**z
    min_lon, max_lon = x / n * 360.0 - 180.0, (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return EARTH_RADIUS_M**2 * math.radians(max_lon - min_lon) * (math.sin(math.radians(max_lat)) - math.sin(math.radians(min_lat)))


def resolve_annotations_root(root: str) -> Optional[Path]:
    import os
    base = Path(root)
    if not base.is_dir():
        return None
    if base.name in ("annotations", "annotations_unzipped"):
        return base
    for want in ("annotations", "annotations_unzipped"):
        for dp, dn, _fn in os.walk(base):
            dn.sort()
            if len(Path(dp).parts) - len(base.parts) >= 4:
                dn[:] = []
            if want in dn:
                return Path(dp) / want
    return None


@contextlib.contextmanager
def pair_source_dir(pair_item: Path) -> Iterator[Path]:
    """A real folder for one pair: the folder itself, or the zip extracted to a temp folder that is removed afterwards. Raises zipfile.BadZipFile."""
    if pair_item.is_dir():
        yield pair_item
        return
    with tempfile.TemporaryDirectory(prefix="ingest-annotation-") as tmp:
        with zipfile.ZipFile(pair_item) as zf:
            for member in zf.infolist():                      # never write outside the temp folder (a crafted zip)
                target = (Path(tmp) / member.filename).resolve()
                if not str(target).startswith(str(Path(tmp).resolve())):
                    raise zipfile.BadZipFile(f"unsafe path in zip: {member.filename!r}")
            zf.extractall(tmp)
        yield Path(tmp)


def pair_shapes(pair_dir: Path) -> "list[dict[str, Any]]":
    """Every drawn polygon of a pair as {feature_class, area_sq_m, geometry_wkt} (same rules and maths as the in-process scan)."""
    from shapely.geometry import Polygon          # imported here: a problem with the geometry library must stop only this feed, never the whole service

    past_dir, present_dir, json_dir = pair_dir / "past", pair_dir / "present", pair_dir / "json"
    if not json_dir.is_dir():
        return []

    def index(d: Path, suffix: str) -> "dict[str, Path]":
        out: dict[str, Path] = {}
        if d.is_dir():
            for f in d.iterdir():
                if f.suffix.lower() == suffix:
                    c = _extract_coords(f.name)
                    if c:
                        out[c] = f
        return out

    past_pngs, past_pgws = index(past_dir, ".png"), index(past_dir, ".pgw")
    present_pngs, present_pgws = index(present_dir, ".png"), index(present_dir, ".pgw")
    shapes: list[dict[str, Any]] = []
    for json_file in sorted(json_dir.glob("*.json")):
        coords = _extract_coords(json_file.name)
        if not coords or coords not in past_pngs or coords not in present_pngs:
            continue
        try:
            data = json.loads(json_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        annotations = [a for key in ("annotations_b", "annotations_a") for a in data.get(key, []) if a.get("color", "").lower() in COLOR_MAP]
        if not annotations:
            continue
        pgw = read_pgw(present_pgws[coords]) if coords in present_pgws else None
        if pgw is None and coords in past_pgws:
            pgw = read_pgw(past_pgws[coords])
        zoom, tile_x, tile_y = (int(x) for x in coords.split("_"))
        if pgw is None:
            n = 2.0**zoom
            left, right = tile_x / n * 360 - 180, (tile_x + 1) / n * 360 - 180
            top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * tile_y / n))))
            bottom = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (tile_y + 1) / n))))
            pgw = [(right - left) / 256, 0, 0, -(top - bottom) / 256, left, top]
        px_x, rot_y, rot_x, px_y, origin_x, origin_y = pgw
        t_area = tile_area_m2(tile_x, tile_y, zoom)
        for ann in annotations:
            label = COLOR_MAP.get(ann["color"].lower()) or (ann.get("label", "").strip() or "Unclassified")
            for ring in ann.get("points", []):
                if len(ring) < 3:
                    continue
                px_points = [(p["x"], p["y"]) for p in ring]
                geo = [(origin_x + x * px_x + y * rot_x, origin_y + x * rot_y + y * px_y) for x, y in px_points]
                polygon = Polygon(shell=geo)
                if not polygon.is_valid:
                    polygon = polygon.buffer(0)
                if polygon.is_empty or polygon.area < 1e-10:
                    continue
                pixel_area = 0.0
                for i in range(len(px_points)):
                    j = (i + 1) % len(px_points)
                    pixel_area += px_points[i][0] * px_points[j][1] - px_points[j][0] * px_points[i][1]
                pixel_area = abs(pixel_area) / 2
                area = round(pixel_area / (256 * 256) * t_area, 2) if t_area > 0 else round(pixel_area * 4.7 * 4.4, 2)
                shapes.append({"feature_class": label, "area_sq_m": area, "geometry_wkt": polygon.wkt})
    return shapes


@dataclass
class AnnotationScanner:
    root: str
    errors: list[str] = field(default_factory=list)

    def places(self, only: "Optional[list[str]]" = None) -> "list[Path]":
        base = resolve_annotations_root(self.root)
        if base is None:
            raise NotConfigured(f"no 'annotations' or 'annotations_unzipped' folder found under {self.root!r}")
        wanted = {normalize_name(n) for n in only} if only else None
        return sorted(d for d in base.iterdir() if d.is_dir() and (wanted is None or normalize_name(d.name) in wanted))

    @staticmethod
    def pairs(place_dir: Path) -> "list[tuple[Path, date, date]]":
        out = []
        for item in sorted(d for d in place_dir.iterdir() if d.is_dir() or (d.is_file() and d.suffix.lower() == ".zip")):
            name = item.stem if item.suffix.lower() == ".zip" else item.name
            parts = name.rsplit("_", 2)
            before = parse_date_flexible(parts[-2]) if len(parts) >= 3 else None
            after = parse_date_flexible(parts[-1]) if len(parts) >= 3 else None
            if before and after:
                out.append((item, before, after))
        return out

    def shapes_of(self, place: str, item: Path) -> "list[dict[str, Any]]":
        try:
            with pair_source_dir(item) as d:
                return pair_shapes(d)
        except (zipfile.BadZipFile, OSError) as exc:
            self.errors.append(f"{place}/{item.name}: {type(exc).__name__}: {exc}")
            return []


def unit_for(place: str, before: date, after: date, shapes: "list[dict[str, Any]]") -> "dict[str, Any]":
    digest = hashlib.sha1(f"{len(shapes)}".encode()).hexdigest()[:8]
    return {"key": f"annotations:{normalize_name(place)}:{before.isoformat()}:{after.isoformat()}:{digest}",
            "payload": {"place": place, "before": before.isoformat(), "after": after.isoformat(), "shapes": shapes}}


@dataclass
class AnnotationsFeed:
    scanner: AnnotationScanner
    pictures_source: Known           # owner: which (place, date, zoom) pictures exist
    pairs_source: Known              # owner: which pairs already have shapes
    sink: Sink
    attempts: int = 5
    base: float = 2.0
    cap: float = 900.0
    name: str = NAME
    schedule: Schedule = field(default_factory=Manual)

    def sinks(self) -> "dict[str, Sink]":
        return {self.name: self.sink}

    def stages(self) -> list[Stage]:
        def fetch_known(ctx: RunContext) -> None:
            ctx.state["dates"] = {k: {str(d) for d, _z in v} for k, v in self.pictures_source.get().get("places", {}).items()}
            ctx.state["done"] = {k: {(a, b) for a, b in v} for k, v in self.pairs_source.get().get("places", {}).items()}

        def discover(ctx: RunContext) -> None:
            self.scanner.errors = []
            units, opened, pairs_new, shapes_n = [], 0, 0, 0
            for place_dir in self.scanner.places(ctx.options.get("places")):
                norm = normalize_name(place_dir.name)
                have_dates, done = ctx.state["dates"].get(norm, set()), ctx.state["done"].get(norm, set())
                for item, before, after in self.scanner.pairs(place_dir):
                    ctx.check()
                    b, a = before.isoformat(), after.isoformat()
                    if (b, a) in done or b not in have_dates or a not in have_dates:
                        continue                       # already stored, or its pictures are not in the database (the scan skips it too)
                    opened += 1
                    shapes = self.scanner.shapes_of(place_dir.name, item)
                    if shapes:
                        units.append(unit_for(place_dir.name, before, after, shapes))
                        pairs_new += 1
                        shapes_n += len(shapes)
            ctx.state.update(units=units, errors=list(self.scanner.errors), opened=opened)
            ctx.rows_in = shapes_n

        def deliver(ctx: RunContext) -> None:
            if ctx.dry_run:
                return
            delivered, _s, dead = Deliverer(self.name, ctx.ledger, self.sink, ctx.run_id, self.attempts, self.base, self.cap).deliver(ctx.state["units"], batch_size=5)
            ctx.rows_out = sum(len(u["payload"]["shapes"]) for u in ctx.state["units"][:delivered]) if delivered else 0
            if dead:
                raise RuntimeError(f"{dead} change pair(s) could not be delivered (dead letters)")

        def report(ctx: RunContext) -> None:
            if ctx.state.get("errors"):
                raise RuntimeError(f"{len(ctx.state['errors'])} pair(s) could not be read: " + "; ".join(ctx.state["errors"][:5]))
        return [Stage("fetch_known", fetch_known), Stage("discover", discover), Stage("deliver", deliver), Stage("report", report, required=False)]
