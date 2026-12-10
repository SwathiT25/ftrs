"""Map tiles (XYZ, Web Mercator) for a catalogued mosaic, so the browser loads only what it shows.

A mosaic is the per-date folder of zoom-15 tiles (``<place>_<date>_..._15_<x>_<y>.png``) stitched into one big PNG. Sending that PNG whole is slow (10 MB and
more, decoded twice in the browser, refused over 8 MB). This module serves the tiles themselves:

* **Tiles exist** (the normal case): a zoom-15 request is answered with the original tile file, byte for byte (no copy, no re-encoding).
* **Only the stitched mosaic exists** (rare): the mosaic is cut ONCE into zoom-15 tiles that are saved in the cache (``<cache>/tiles/<key>/15/<x>/<y>.png``);
  every later request is a file read. The cut is done only when the mosaic's world file lines up with the tile grid (see ``grid_of``), so a picture can
  never be shifted by it. A mosaic that does not line up, or is too large to decode safely, reports ``source = "none"`` and the caller keeps the old way.
* **Overview levels** (zoom 12..14) are joined from the zoom-15 tiles below (2x2, 4x4 ... exact box averages, no shift), saved on first use, and a background
  worker prepares them right after the first look so the map rarely waits.

* **Any other georeferenced picture** (an uploaded picture or a comparison's picture: not part of the catalogue, any size, not on the tile grid) is handled the
  same way through ``picture_source``: it is resampled ONCE into tiles at the zoom that matches its pixel size (a half-pixel offset is applied, never ignored),
  so a 10 MB or a 100 MB picture appears as fast as a small one and nothing is decoded in the browser.

Everything derived lives under the mosaic cache and carries a key made from the source files' size and modified time: a repaired mosaic gets fresh tiles
and the old ones are simply never read again (the folder is a cache; deleting it is always safe). Writes are atomic (unique temp name, then rename), so two
workers can never leave a half-written tile.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image

from geoint.platform.config import get_settings

logger = logging.getLogger("geoint.mosaic.tiles")

TILE = 256
OVERVIEW_LEVELS = 3                     # zoom 14 .. 12 below a zoom-15 source: up to 8 x 8 source tiles per overview tile (zoom 11 would cost 2 s of CPU for a speck)
_ALIGN_TOLERANCE_PX = 0.1               # how far (in pixels) a mosaic's origin may sit from a tile corner and still count as on the grid
_MAX_CUT_PIXELS = int(float(os.environ.get("GEOINT_TILE_CUT_MAX_PIXELS", "64e6")))      # decoding a bigger mosaic just to cut it is refused
_NAME = re.compile(r"mosaic_(\d{4}-\d{2}-\d{2})_zoom(\d+)", re.IGNORECASE)
_TILE_NAME = re.compile(r"_(\d+)_(\d+)_(\d+)\.png$", re.IGNORECASE)

_build_slots = threading.Semaphore(max(1, int(os.environ.get("GEOINT_TILE_BUILD_WORKERS", "2"))))     # at most this many CPU-heavy builds at once
_cut_lock = threading.Lock()
_stripes = [threading.Lock() for _ in range(64)]
_warm_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tile-warm")                         # one low-key background worker
_warming: set[str] = set()
_warming_lock = threading.Lock()


def _transparent_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (TILE, TILE), (0, 0, 0, 0)).save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


TRANSPARENT = _transparent_png()


# --------------------------------------------------------------------------------------------- tile grid maths
def tile_lon(x: float, z: int) -> float:
    return x / 2 ** z * 360.0 - 180.0


def tile_lat(y: float, z: int) -> float:
    return math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / 2 ** z))))


def lon_to_x(lon: float, z: int) -> float:
    return (lon + 180.0) / 360.0 * 2 ** z


def lat_to_y(lat: float, z: int) -> float:
    return (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * 2 ** z


@dataclass(frozen=True)
class Grid:
    """Where a mosaic's pixel (0, 0) sits on the tile grid: its first tile column / row, and its size in pixels."""
    x0: int
    y0: int
    width: int
    height: int


def grid_of(world: tuple[float, ...], width: int, height: int, zoom: int) -> Optional[Grid]:
    """The tile grid position of a mosaic from its world file ``(A, D, B, E, C, F)`` (C, F are the centre of the first pixel), or ``None`` when the
    picture does not sit exactly on the grid (rotated, another pixel size, or an origin that is not a tile corner)."""
    if len(world) < 6 or width <= 0 or height <= 0:
        return None
    a, d, b, e, c, f = world[:6]
    if abs(b) > 1e-12 or abs(d) > 1e-12 or a <= 0 or e >= 0:
        return None
    if abs(a - 360.0 / 2 ** zoom / TILE) > a * 1e-6:                 # not one zoom-15 pixel wide
        return None
    left, top = c - a / 2.0, f - e / 2.0                            # outer edges of the first pixel
    fx, fy = lon_to_x(left, zoom), lat_to_y(top, zoom)
    x0, y0 = round(fx), round(fy)
    if abs(fx - x0) * TILE > _ALIGN_TOLERANCE_PX or abs(fy - y0) * TILE > _ALIGN_TOLERANCE_PX:
        return None
    expected_e = (tile_lat(y0 + 1, zoom) - tile_lat(y0, zoom)) / TILE   # degrees per pixel south at this latitude
    if abs(abs(e) - abs(expected_e)) > abs(expected_e) * 2e-3:
        return None
    return Grid(x0, y0, width, height)


# --------------------------------------------------------------------------------------------- finding the source
@dataclass(frozen=True)
class Source:
    mosaic_id: int
    key: str
    zoom: int
    png: Optional[Path]                # the stitched mosaic, when it can be read
    tile_dir: Optional[Path]           # the date's tile folder, when it exists
    world: Optional[tuple[float, ...]]
    picture: bool = False              # an uploaded / comparison picture, not a catalogued mosaic (its cache is pruned when old)

    @property
    def root(self) -> Path:
        return Path(get_settings().mosaic_cache) / "tiles" / self.key[:2] / self.key


_locate_cache: dict[int, tuple[float, Optional[Source]]] = {}
_index_cache: dict[str, tuple[int, dict[tuple[int, int], list[Path]]]] = {}
_info_cache: dict[str, dict] = {}


def _read_world(path: Path) -> Optional[tuple[float, ...]]:
    try:
        values = [float(line.strip()) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return None
    return tuple(values[:6]) if len(values) >= 6 else None


def _png_size(path: Path) -> Optional[tuple[int, int]]:
    try:
        with Image.open(path) as image:
            return image.size
    except Exception:  # noqa: BLE001 - an unreadable picture just cannot be cut
        return None


def locate(mosaic_id: int) -> Optional[Source]:
    """Find the mosaic's files (briefly cached): the stitched PNG, its date's tile folder and its world file."""
    now = time.monotonic()
    hit = _locate_cache.get(mosaic_id)
    if hit and now - hit[0] < 20.0:
        return hit[1]
    source = _locate_uncached(mosaic_id)
    _locate_cache[mosaic_id] = (now, source)
    if len(_locate_cache) > 2048:
        _locate_cache.clear()
    return source


def _locate_uncached(mosaic_id: int) -> Optional[Source]:
    from geoint.modules.imagery.mosaics.builder import get_mosaic_path, resolve_png
    from geoint.platform.mosaic_catalog import catalog_mosaic

    try:
        row = catalog_mosaic(mosaic_id)
    except Exception:  # noqa: BLE001
        row = None
    if row is not None:
        declared = row.get("preview_path") or row.get("mosaic_path")
        world_value = row.get("worldfile_path")
        zoom_hint = int(row.get("zoom_level") or 15)
    else:
        if mosaic_id < 0:
            return None
        try:
            declared, world_value, zoom_hint = get_mosaic_path(mosaic_id), None, 15
        except Exception:  # noqa: BLE001
            return None
    if not declared:
        return None
    candidate = str(declared)
    name = candidate.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    if not name.lower().endswith((".png", ".jpg", ".jpeg")) and "." in name:
        candidate = candidate.rsplit(".", 1)[0] + ".png"
    png: Optional[Path]
    try:
        png = resolve_png(candidate)
    except Exception:  # noqa: BLE001 - the mosaic file may be gone; the tile folder can still serve
        png = None
    match = _NAME.search(Path(str(png or candidate)).name)
    zoom = int(match.group(2)) if match else zoom_hint
    tile_dir: Optional[Path] = None
    if match and png is not None:
        guess = png.parent.parent / match.group(1)
        tile_dir = guess if guess.is_dir() else None
    world: Optional[tuple[float, ...]] = None
    for path in (Path(str(world_value)) if world_value else None, png.with_suffix(".pgw") if png else None):
        if path is not None:
            world = _read_world(path)
            if world:
                break
    stat = png.stat() if png is not None else None
    dir_stat = tile_dir.stat() if tile_dir is not None else None
    key = hashlib.sha1(f"{png}|{stat.st_size if stat else 0}|{stat.st_mtime_ns if stat else 0}|{tile_dir}|{dir_stat.st_mtime_ns if dir_stat else 0}|{world}|{zoom}".encode()).hexdigest()[:24]
    return Source(mosaic_id, key, zoom, png, tile_dir, world)


def _tile_index(directory: Path, zoom: int) -> dict[tuple[int, int], list[Path]]:
    """``{(x, y): [files]}`` of a date folder, rebuilt when the folder changes."""
    try:
        stamp = directory.stat().st_mtime_ns
    except OSError:
        return {}
    cached = _index_cache.get(str(directory))
    if cached and cached[0] == stamp:
        return cached[1]
    found: dict[tuple[int, int], list[Path]] = {}
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                item = _TILE_NAME.search(entry.name)
                if item and int(item.group(1)) == zoom:
                    found.setdefault((int(item.group(2)), int(item.group(3))), []).append(Path(entry.path))
    except OSError:
        return {}
    _index_cache[str(directory)] = (stamp, found)
    if len(_index_cache) > 512:
        _index_cache.clear()
        _index_cache[str(directory)] = (stamp, found)
    return found


# --------------------------------------------------------------------------------------------- cutting a mosaic once
def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_bytes(data)
    os.replace(temp, path)


def _cut_marker(source: Source) -> Path:
    return source.root / "cut.json"


_cut_cache: dict[str, dict] = {}


def _cut_state(source: Source) -> Optional[dict]:
    cached = _cut_cache.get(source.key)
    if cached is not None:
        return cached
    try:
        state = json.loads(_cut_marker(source).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if len(_cut_cache) > 4096:
        _cut_cache.clear()
    _cut_cache[source.key] = state
    return state


@dataclass(frozen=True)
class Plan:
    """How a picture becomes tiles: ``crop`` (it sits exactly on the grid: the very pixels are cut out) or ``resample`` (anywhere else: each tile is sampled from the
    picture with the half-pixel offsets honoured). ``x0, y0, cols, rows`` is the block of tiles it covers."""
    mode: str
    x0: int
    y0: int
    cols: int
    rows: int


_MAX_PLAN_TILES = 4096                  # a picture that would need more tiles than this (64 x 64) is refused


def plan_of(source: Source, size: tuple[int, int]) -> Optional[Plan]:
    """The plan for cutting this picture, or ``None`` when it cannot be tiled (no world file, rotated, absurdly large)."""
    world = source.world
    if world is None or len(world) < 6:
        return None
    width, height = size
    grid = grid_of(world, width, height, source.zoom)
    if grid is not None:
        return Plan("crop", grid.x0, grid.y0, math.ceil(width / TILE), math.ceil(height / TILE))
    a, d, b, e, c, f = world[:6]
    if abs(b) > 1e-12 or abs(d) > 1e-12 or a <= 0 or e >= 0:
        return None
    left, top = c - a / 2.0, f - e / 2.0
    right, bottom = left + width * a, top + height * e
    z = source.zoom
    x0, x1 = math.floor(lon_to_x(left, z)), math.floor(lon_to_x(right, z) - 1e-9)
    y0, y1 = math.floor(lat_to_y(top, z)), math.floor(lat_to_y(bottom, z) - 1e-9)
    cols, rows = x1 - x0 + 1, y1 - y0 + 1
    if cols < 1 or rows < 1 or cols * rows > _MAX_PLAN_TILES or not (-85.0 < top <= 85.0 and -85.0 < bottom < 85.0):
        return None
    return Plan("resample", x0, y0, cols, rows)


def cut_status(source: Source) -> tuple[str, Optional[Plan]]:
    """Can this picture be cut? ``("done" | "possible" | "no", plan)`` without doing any work."""
    state = _cut_state(source)
    if state is not None:
        return ("done", Plan(state["mode"], state["x0"], state["y0"], state["cols"], state["rows"])) if state.get("ok") else ("no", None)
    if source.png is None or source.world is None:
        return "no", None
    size = _png_size(source.png)
    if size is None or size[0] * size[1] > _MAX_CUT_PIXELS:
        return "no", None
    plan = plan_of(source, size)
    return ("possible", plan) if plan else ("no", None)


def _tile_is_empty(tile: Image.Image) -> bool:
    if tile.mode == "RGBA":
        alpha = tile.getchannel("A")
        if alpha.getbbox() is None:
            return True
    return tile.convert("RGB").getbbox() is None             # every pixel black: an empty grid cell (older mosaics drew those opaque black)


def _resampled_tile(image: Image.Image, world: tuple[float, ...], z: int, x: int, y: int) -> Image.Image:
    """The 256 px tile (z, x, y) sampled from a picture with a world file: continuous coordinates, bilinear, colour premultiplied by alpha so the picture's edge is
    not darkened by the transparent surround."""
    a, _d, _b, e, c, f = world[:6]
    left, top = c - a / 2.0, f - e / 2.0
    lon0, lon1 = tile_lon(x, z), tile_lon(x + 1, z)
    lat_top, lat_bottom = tile_lat(y, z), tile_lat(y + 1, z)
    sx, sy = (lon1 - lon0) / TILE / a, (lat_top - lat_bottom) / TILE / -e        # picture pixels per tile pixel
    ox, oy = (lon0 - left) / a, (top - lat_top) / -e                             # where the tile's corner falls in the picture, in pixels
    sampled = image.convert("RGBa").transform((TILE, TILE), Image.AFFINE, (sx, 0.0, ox, 0.0, sy, oy), resample=Image.BILINEAR)
    return sampled.convert("RGBA")


def ensure_cut(source: Source) -> bool:
    """Cut the picture into tiles at its zoom and save them (once). Returns whether tiles are available from the cut."""
    state = _cut_state(source)
    if state is not None:
        return bool(state.get("ok"))
    with _cut_lock:                                                  # one cut at a time: it decodes the whole picture
        state = _cut_state(source)
        if state is not None:
            return bool(state.get("ok"))
        status, plan = cut_status(source)
        if status != "possible" or plan is None or source.png is None or source.world is None:
            _write_atomic(_cut_marker(source), json.dumps({"ok": False}).encode())
            return False
        started = time.monotonic()
        try:
            with _build_slots:
                Image.MAX_IMAGE_PIXELS = _MAX_CUT_PIXELS * 2                     # the size was checked above; this only lifts PIL's smaller default guard
                with Image.open(source.png) as opened:
                    image = opened.convert("RGBA") if "A" in opened.getbands() or opened.mode in ("P", "LA") else opened.convert("RGB")
                written = 0
                for ty in range(plan.rows):
                    for tx in range(plan.cols):
                        if plan.mode == "crop":
                            tile = image.crop((tx * TILE, ty * TILE, tx * TILE + TILE, ty * TILE + TILE))
                            if tile.size != (TILE, TILE):                # a partial tile at the right / bottom edge: pad with transparency
                                padded = Image.new("RGBA", (TILE, TILE), (0, 0, 0, 0))
                                padded.paste(tile.convert("RGBA"), (0, 0))
                                tile = padded
                        else:
                            tile = _resampled_tile(image, source.world, source.zoom, plan.x0 + tx, plan.y0 + ty)
                        if _tile_is_empty(tile):
                            continue
                        buffer = io.BytesIO()
                        tile.save(buffer, "PNG", compress_level=3)
                        _write_atomic(source.root / str(source.zoom) / str(plan.x0 + tx) / f"{plan.y0 + ty}.png", buffer.getvalue())
                        written += 1
            _write_atomic(_cut_marker(source), json.dumps({"ok": True, "mode": plan.mode, "x0": plan.x0, "y0": plan.y0, "cols": plan.cols, "rows": plan.rows,
                                                           "tiles": written, "picture": source.picture}).encode())
            logger.info("%s %s cut into %d tiles (%s) in %.2fs (%s)", "picture" if source.picture else "mosaic", source.mosaic_id, written, plan.mode, time.monotonic() - started, source.png)
            if source.picture:
                _prune_pictures()
            return True
        except Exception:  # noqa: BLE001 - cutting is an optimisation: the whole picture is still served the old way
            logger.exception("could not cut mosaic %s into tiles", source.mosaic_id)
            _cut_cache[source.key] = {"ok": False}                   # not saved on disk (the cause may pass), but not retried on every tile either
            return False


_last_prune = 0.0
_PICTURE_KEEP_SECONDS = float(os.environ.get("GEOINT_PICTURE_TILE_KEEP_DAYS", "8")) * 86400


def _prune_pictures() -> None:
    """Tiles of uploaded / comparison pictures belong to temporary pictures (kept ~7 days): remove the ones whose cut is older than that, at most once an hour.
    Mosaic tiles are never pruned here (they follow the catalogue)."""
    global _last_prune
    now = time.time()
    if now - _last_prune < 3600:
        return
    _last_prune = now
    root = Path(get_settings().mosaic_cache) / "tiles"
    try:
        for marker in root.glob("*/*/cut.json"):
            try:
                if now - marker.stat().st_mtime > _PICTURE_KEEP_SECONDS and json.loads(marker.read_text(encoding="utf-8")).get("picture"):
                    import shutil

                    shutil.rmtree(marker.parent, ignore_errors=True)
            except (OSError, ValueError):
                continue
    except OSError:
        pass


# --------------------------------------------------------------------------------------------- one tile
def _base_tile(source: Source, x: int, y: int) -> Optional[Path]:
    """The zoom-15 tile file for (x, y): the original tile when the date folder has exactly one for that cell; the cut tile when there is no folder (or several
    passes on that day, which the stitched mosaic settled); ``None`` when nothing is there. An empty cell of a folder that has tiles never triggers a cut."""
    cells = _tile_index(source.tile_dir, source.zoom) if source.tile_dir is not None else {}
    if cells:
        files = cells.get((x, y))
        if not files:
            return None
        if len(files) == 1:
            return files[0]
        if cut_status(source)[0] in ("done", "possible") and ensure_cut(source):      # several passes: show the one the mosaic shows
            path = source.root / str(source.zoom) / str(x) / f"{y}.png"
            return path if path.is_file() else None
        return sorted(files)[-1]                                                       # no mosaic to settle it: the newest pass
    if ensure_cut(source):
        path = source.root / str(source.zoom) / str(x) / f"{y}.png"
        return path if path.is_file() else None
    return None


def _stripe(*parts: object) -> threading.Lock:
    return _stripes[hash(parts) % len(_stripes)]


def _overview(source: Source, z: int, x: int, y: int) -> bytes:
    """A tile below the source zoom, joined from the source tiles under it and cached."""
    path = source.root / str(z) / str(x) / f"{y}.png"
    if path.is_file():
        return path.read_bytes()
    with _stripe(source.key, z, x, y):
        if path.is_file():
            return path.read_bytes()
        factor = 2 ** (source.zoom - z)
        canvas: Optional[Image.Image] = None
        with _build_slots:
            for dy in range(factor):
                for dx in range(factor):
                    base = _base_tile(source, x * factor + dx, y * factor + dy)
                    if base is None:
                        continue
                    try:
                        with Image.open(base) as tile:
                            tile = tile.convert("RGBA")
                            if canvas is None:
                                canvas = Image.new("RGBA", (TILE * factor, TILE * factor), (0, 0, 0, 0))
                            canvas.paste(tile, (dx * TILE, dy * TILE))
                    except Exception:  # noqa: BLE001 - one unreadable tile leaves a hole, not an error
                        logger.warning("unreadable tile %s", base)
            if canvas is None:
                data = TRANSPARENT
            else:
                buffer = io.BytesIO()
                canvas.convert("RGBa").reduce(factor).convert("RGBA").save(buffer, "PNG", compress_level=3)     # box average of premultiplied colour: exact, no shift, no dark fringe
                data = buffer.getvalue()
        _write_atomic(path, data)
        return data


def tile_for(source: Source, z: int, x: int, y: int) -> tuple[Optional[Path], Optional[bytes], str]:
    """``(file, bytes, key)`` for one tile of any source: a file to send, or the bytes of a tile that had to be made. An empty cell is a transparent tile."""
    n = 2 ** z
    if not (0 <= x < n and 0 <= y < n) or z > source.zoom or z < source.zoom - OVERVIEW_LEVELS:
        return None, TRANSPARENT, source.key
    if z == source.zoom:
        base = _base_tile(source, x, y)
        return (base, None, source.key) if base is not None else (None, TRANSPARENT, source.key)
    return None, _overview(source, z, x, y), source.key


def get_tile(mosaic_id: int, z: int, x: int, y: int) -> tuple[Optional[Path], Optional[bytes], str]:
    """``(file, bytes, key)`` of a catalogued mosaic's tile (see ``tile_for``)."""
    source = locate(mosaic_id)
    if source is None:
        return None, TRANSPARENT, "none"
    return tile_for(source, z, x, y)


# --------------------------------------------------------------------------------------------- pictures that are not in the catalogue
_picture_cache: dict[str, Optional[Source]] = {}


def picture_source(png: Path, world_file: Optional[Path]) -> Optional[Source]:
    """A source for a georeferenced picture that is not a catalogued mosaic (an upload, or a comparison's before / after picture). Its zoom is the one whose
    tile pixels are closest to the picture's own pixels. ``None`` when the picture or its world file cannot be read."""
    try:
        stat = png.stat()
    except OSError:
        return None
    world = _read_world(world_file) if world_file is not None else None
    if world is None or world[0] <= 0:
        return None
    key = hashlib.sha1(f"picture|{png}|{stat.st_size}|{stat.st_mtime_ns}|{world}".encode()).hexdigest()[:24]
    if key in _picture_cache:
        return _picture_cache[key]
    zoom = max(8, min(20, round(math.log2(360.0 / (TILE * world[0])))))
    source = Source(0, key, zoom, png, None, world, picture=True)
    if len(_picture_cache) > 2048:
        _picture_cache.clear()
    _picture_cache[key] = source
    return source


# --------------------------------------------------------------------------------------------- what the browser needs to know
def info_for(source: Source) -> dict:
    """``{source, key, minzoom, maxzoom, bounds}``: ``source`` is ``tiles`` (original tiles), ``cut`` (tiles made from the picture) or ``none``."""
    cached = _info_cache.get(source.key)
    if cached is not None:
        _warm(source)
        return cached
    result: dict = {"source": "none", "key": source.key, "minzoom": max(0, source.zoom - OVERVIEW_LEVELS), "maxzoom": source.zoom}
    cells = _tile_index(source.tile_dir, source.zoom) if source.tile_dir is not None else {}
    status, plan = cut_status(source)
    if cells:
        xs, ys = [c[0] for c in cells], [c[1] for c in cells]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        result.update(source="tiles", bounds=[tile_lon(x0, source.zoom), tile_lat(y1 + 1, source.zoom), tile_lon(x1 + 1, source.zoom), tile_lat(y0, source.zoom)],
                      tile_count=len(cells))
    elif plan is not None and status in ("done", "possible"):
        x1, y1 = plan.x0 + plan.cols, plan.y0 + plan.rows
        result.update(source="cut", bounds=[tile_lon(plan.x0, source.zoom), tile_lat(y1, source.zoom), tile_lon(x1, source.zoom), tile_lat(plan.y0, source.zoom)])
    if result["source"] != "none":
        _info_cache[source.key] = result
        if len(_info_cache) > 4096:
            _info_cache.clear()
        _warm(source)
    return result


def info(mosaic_id: int) -> dict:
    """``info_for`` a catalogued mosaic (``{"source": "none"}`` when it is unknown)."""
    source = locate(mosaic_id)
    return {"source": "none"} if source is None else info_for(source)


def _cells(source: Source) -> list[tuple[int, int]]:
    """Every zoom-15 cell the mosaic covers: the date folder's tiles, else (cutting the mosaic first if needed) its grid."""
    indexed = _tile_index(source.tile_dir, source.zoom) if source.tile_dir is not None else {}
    if indexed:
        return list(indexed)
    if not ensure_cut(source):
        return []
    state = _cut_state(source) or {}
    return [(state["x0"] + i, state["y0"] + j) for i in range(state["cols"]) for j in range(state["rows"])]


def _warm(source: Source) -> None:
    """Right after a first look, cut (if needed) and prepare the overview levels in the background, one mosaic at a time, so the map does not wait."""
    with _warming_lock:
        if source.key in _warming:
            return
        _warming.add(source.key)

    def run() -> None:
        try:
            cells = _cells(source)
            for z in range(source.zoom - 1, source.zoom - 3, -1):         # zoom 14 and 13: what a review opens on; the finer / coarser ones come on request
                factor = 2 ** (source.zoom - z)
                for tx, ty in sorted({(cx // factor, cy // factor) for cx, cy in cells}):
                    started = time.monotonic()
                    _overview(source, z, tx, ty)
                    time.sleep(max(0.005, time.monotonic() - started))    # rest as long as the work took: at most half a core, so scans, the model and live requests keep their room
        except Exception:  # noqa: BLE001
            logger.exception("could not prepare overview tiles for mosaic %s", source.mosaic_id)
        finally:
            with _warming_lock:
                _warming.discard(source.key)

    try:
        _warm_pool.submit(run)
    except RuntimeError:                                                 # interpreter shutting down
        with _warming_lock:
            _warming.discard(source.key)
