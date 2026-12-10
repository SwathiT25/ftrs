"""Slippy-map tile coverage of the India land borders (zoom 15 by default).

A *corridor* around a border is made of three disjoint parts, all counted in tiles:

* ``border``  - the tiles the border line itself crosses;
* ``india``   - tiles inside India within ``india_n`` tiles of a border tile;
* ``foreign`` - tiles outside India within ``foreign_n`` tiles of a border tile.

"Within n tiles" is straight-line (round) distance between tile centres, so the strip is n tiles wide on each side whichever way the
border runs and ends in a rounded cap. (The first version used square distance, which made a diagonal border up to 1.4 times wider
than asked and gave stair-stepped corners; ``metric="square"`` still reproduces it for the original-pipeline parity test.)

Tile sets are kept as *runs* (``{row: [[first_x, last_x], ...]}``) so a 100-tile buffer around thousands of kilometres of
border stays small. Everything is pure and deterministic, so the counts are reproducible and unit-testable.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

import numpy as np

ZOOM = 15
EARTH_RADIUS_KM = 6371.0088
MAX_LAT = 85.05112878

Runs = dict[int, list[list[int]]]          # row y -> merged, ascending [first_x, last_x] intervals (inclusive)


# ------------------------------------------------------------------------------------------------ tile math
def lonlat_to_tile(lon: float, lat: float, zoom: int = ZOOM) -> tuple[float, float]:
    scale = 2 ** zoom
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    rad = math.radians(lat)
    return (lon + 180.0) / 360.0 * scale, (1 - math.log(math.tan(rad) + 1 / math.cos(rad)) / math.pi) / 2 * scale


def tile_bounds(x: int, y: int, zoom: int = ZOOM) -> tuple[float, float, float, float]:
    """``(west, south, east, north)`` of a tile."""
    scale = 2 ** zoom
    west, east = x / scale * 360 - 180, (x + 1) / scale * 360 - 180
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / scale))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / scale))))
    return west, south, east, north


def _crossed(tiles: set[tuple[int, int]], start: tuple[float, float], end: tuple[float, float], order: list[tuple[int, int]] | None = None, connect: bool = True) -> None:
    """Every tile the segment ``start -> end`` passes through (grid traversal, tile units).

    With ``order`` the tiles that are new to ``tiles`` are also appended to it, in the order the segment meets them.

    A segment that runs exactly through a tile corner (common on borders traced along a pixel grid) would join two tiles only at that corner
    point. With ``connect`` one of the two tiles that share the corner is added too, so the border is a chain of tiles that touch edge to
    edge (no diagonal-only joins, no hairline gaps in the drawing). The choice alternates with the position, so neither side of the border
    gets more of them."""
    def add(tile: tuple[int, int]) -> None:
        if tile not in tiles:
            tiles.add(tile)
            if order is not None:
                order.append(tile)

    x, y = math.floor(start[0]), math.floor(start[1])
    end_x, end_y = math.floor(end[0]), math.floor(end[1])
    dx, dy = end[0] - start[0], end[1] - start[1]
    step_x = (dx > 0) - (dx < 0)
    step_y = (dy > 0) - (dy < 0)
    delta_x = abs(1 / dx) if dx else math.inf
    delta_y = abs(1 / dy) if dy else math.inf
    max_x = abs(((x + 1 if step_x > 0 else x) - start[0]) / dx) if dx else math.inf
    max_y = abs(((y + 1 if step_y > 0 else y) - start[1]) / dy) if dy else math.inf
    add((x, y))
    guard = 0
    while (x != end_x or y != end_y) and guard < 100_000:
        guard += 1
        if max_x < max_y:
            x += step_x
            max_x += delta_x
        elif max_y < max_x:
            y += step_y
            max_y += delta_y
        else:
            if connect:
                add((x + step_x, y) if (x + y) % 2 == 0 else (x, y + step_y))
            x += step_x
            y += step_y
            max_x += delta_x
            max_y += delta_y
        add((x, y))


def _lines(geometry: dict[str, Any]) -> Iterator[list[list[float]]]:
    kind, coords = geometry.get("type"), geometry.get("coordinates") or []
    if kind == "LineString":
        yield coords
    elif kind == "MultiLineString":
        yield from coords


def border_tile_walk(geometry: dict[str, Any], zoom: int = ZOOM, connect: bool = True) -> list[tuple[int, int]]:
    """The tiles a (Multi)LineString crosses, each once, in the order a person walking along the line meets them."""
    seen: set[tuple[int, int]] = set()
    walk: list[tuple[int, int]] = []
    for line in _lines(geometry):
        previous = None
        for lon, lat, *_ in line:
            current = lonlat_to_tile(lon, lat, zoom)
            if previous is not None:
                _crossed(seen, previous, current, walk, connect)
            previous = current
    return walk


def border_tiles(geometry: dict[str, Any], zoom: int = ZOOM, connect: bool = True) -> set[tuple[int, int]]:
    """The tiles a (Multi)LineString crosses (``connect=False``: exactly the tiles it passes through, without the corner joins)."""
    return set(border_tile_walk(geometry, zoom, connect))


# ------------------------------------------------------------------------------------------------ interval runs
def merge_intervals(intervals: Iterable[Iterable[int]]) -> list[list[int]]:
    items = sorted([int(a), int(b)] for a, b in intervals)
    if not items:
        return []
    merged = [items[0]]
    for a, b in items[1:]:
        if a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def tiles_to_runs(tiles: Iterable[tuple[int, int]]) -> Runs:
    rows: dict[int, list[int]] = defaultdict(list)
    for x, y in tiles:
        rows[y].append(x)
    return {y: merge_intervals([x, x] for x in xs) for y, xs in rows.items()}


def _intersect(a: list[list[int]], b: list[list[int]]) -> list[list[int]]:
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if lo <= hi:
            out.append([lo, hi])
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def _subtract(a: list[list[int]], b: list[list[int]]) -> list[list[int]]:
    """``a`` minus ``b`` (both merged, ascending)."""
    out: list[list[int]] = []
    j = 0
    for lo, hi in a:
        cursor = lo
        while j < len(b) and b[j][1] < cursor:
            j += 1
        k = j
        while k < len(b) and b[k][0] <= hi:
            if b[k][0] > cursor:
                out.append([cursor, b[k][0] - 1])
            cursor = max(cursor, b[k][1] + 1)
            if cursor > hi:
                break
            k += 1
        if cursor <= hi:
            out.append([cursor, hi])
    return out


def runs_subtract(a: Runs, b: Runs) -> Runs:
    out: Runs = {}
    for y, intervals in a.items():
        left = _subtract(intervals, b.get(y, [])) if y in b else [list(i) for i in intervals]
        if left:
            out[y] = left
    return out


def runs_union(parts: Iterable[Runs]) -> Runs:
    rows: dict[int, list[list[int]]] = defaultdict(list)
    for runs in parts:
        for y, intervals in runs.items():
            rows[y].extend(intervals)
    return {y: merge_intervals(v) for y, v in rows.items()}


def runs_intersect(a: Runs, b: Runs) -> Runs:
    out: Runs = {}
    for y, intervals in a.items():
        if y in b:
            both = _intersect(intervals, b[y])
            if both:
                out[y] = both
    return out


def runs_dilate(runs: Runs, n: int) -> Runs:
    """Every tile within ``n`` tiles (square distance) of a tile in ``runs``."""
    if n <= 0 or not runs:
        return {y: [list(i) for i in v] for y, v in runs.items()}
    rows = list(runs)
    cols = [x for intervals in runs.values() for ab in intervals for x in ab]
    y0, x0 = min(rows) - n, min(cols) - n
    height, width = max(rows) + n - y0 + 1, max(cols) + n - x0 + 1
    return _grid_runs(_dilate(_grid(runs, y0, x0, height, width), n), y0, x0)


def runs_count(runs: Runs) -> int:
    return sum(b - a + 1 for intervals in runs.values() for a, b in intervals)


def runs_area_km2(runs: Runs, zoom: int = ZOOM) -> float:
    """Spherical ground area of a tile set."""
    scale = 2 ** zoom
    width = 2 * math.pi / scale
    area = 0.0
    for y, intervals in runs.items():
        count = sum(b - a + 1 for a, b in intervals)
        north = math.atan(math.sinh(math.pi * (1 - 2 * y / scale)))
        south = math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / scale)))
        area += count * EARTH_RADIUS_KM ** 2 * width * (math.sin(north) - math.sin(south))
    return area


# ------------------------------------------------------------------------------------------------ India mask
def india_scanlines(mask_geometry: dict[str, Any], zoom: int = ZOOM) -> Runs:
    """Per tile row, the x-intervals whose tile CENTRE lies inside India (even-odd rule over every ring)."""
    crossings: dict[int, list[float]] = defaultdict(list)
    polygons = mask_geometry["coordinates"] if mask_geometry["type"] == "MultiPolygon" else [mask_geometry["coordinates"]]
    for polygon in polygons:
        for ring in polygon:
            previous = None
            for lon, lat, *_ in ring:
                current = lonlat_to_tile(lon, lat, zoom)
                if previous is not None and previous[1] != current[1]:
                    (ax, ay), (bx, by) = previous, current
                    first = math.ceil(min(ay, by) - 0.5)
                    last = math.ceil(max(ay, by) - 0.5) - 1
                    for y in range(first, last + 1):
                        scan_y = y + 0.5
                        crossings[y].append(ax + (scan_y - ay) * (bx - ax) / (by - ay))
                previous = current
    scan: Runs = {}
    for y, xs in crossings.items():
        xs.sort()
        intervals = []
        for i in range(0, len(xs) - 1, 2):
            start, end = math.ceil(xs[i] - 0.5), math.floor(xs[i + 1] - 0.5)
            if start <= end:
                intervals.append([start, end])
        if intervals:
            scan[y] = merge_intervals(intervals)
    return scan


# ------------------------------------------------------------------------------------------------ corridors
def _grid(runs: Runs, y0: int, x0: int, height: int, width: int) -> np.ndarray:
    grid = np.zeros((height, width), dtype=bool)
    for y, intervals in runs.items():
        row = y - y0
        if 0 <= row < height:
            for a, b in intervals:
                lo, hi = max(a - x0, 0), min(b - x0, width - 1)
                if lo <= hi:
                    grid[row, lo:hi + 1] = True
    return grid


def _window_any(grid: np.ndarray, n: int, axis: int) -> np.ndarray:
    """True where any cell within ``n`` along ``axis`` is set (prefix sums: cost does not grow with ``n``)."""
    size = grid.shape[axis]
    prefix = np.cumsum(grid, axis=axis, dtype=np.int32)
    zero_shape = list(grid.shape)
    zero_shape[axis] = 1
    prefix = np.concatenate([np.zeros(zero_shape, dtype=np.int32), prefix], axis=axis)
    idx = np.arange(size)
    hi, lo = np.minimum(idx + n, size - 1) + 1, np.maximum(idx - n, 0)
    return (np.take(prefix, hi, axis=axis) - np.take(prefix, lo, axis=axis)) > 0


def _dilate(grid: np.ndarray, n: int) -> np.ndarray:
    """Square (Chebyshev) dilation: every cell within ``n`` tiles of a set cell."""
    return _window_any(_window_any(grid, n, 1), n, 0) if n > 0 else grid.copy()


def _disk_dilate_numpy(grid: np.ndarray, n: int) -> np.ndarray:
    """Round dilation without scipy: for each row offset the disk is ``isqrt(n^2 - dy^2)`` wide, so offsets with the same width share one pass."""
    height = grid.shape[0]
    out = np.zeros_like(grid)
    by_half: dict[int, list[int]] = {}
    for dy in range(-n, n + 1):
        by_half.setdefault(math.isqrt(n * n - dy * dy), []).append(dy)
    for half, offsets in by_half.items():
        wide = _window_any(grid, half, 1) if half > 0 else grid
        for dy in offsets:
            if dy >= 0:
                out[dy:] |= wide[:height - dy]
            else:
                out[:height + dy] |= wide[-dy:]
    return out


def _distance(grid: np.ndarray) -> np.ndarray | None:
    """Straight-line distance (in tiles) from every cell to the nearest set cell, or ``None`` when scipy is not installed."""
    try:
        from scipy import ndimage
    except ImportError:         # pragma: no cover - the backend image ships scipy
        return None
    return ndimage.distance_transform_edt(~grid)


def _grid_runs(grid: np.ndarray, y0: int, x0: int) -> Runs:
    height = grid.shape[0]
    padded = np.concatenate([np.zeros((height, 1), dtype=np.int8), grid.astype(np.int8), np.zeros((height, 1), dtype=np.int8)], axis=1)
    edges = np.diff(padded, axis=1)
    start_rows, start_cols = np.nonzero(edges == 1)
    _, end_cols = np.nonzero(edges == -1)               # same row-major order, so starts and ends pair up
    out: Runs = {}
    for row, a, b in zip(start_rows.tolist(), start_cols.tolist(), (end_cols - 1).tolist()):
        out.setdefault(row + y0, []).append([a + x0, b + x0])
    return out


@dataclass
class Corridor:
    code: str
    border: Runs
    india: Runs = field(default_factory=dict)
    foreign: Runs = field(default_factory=dict)

    def parts(self) -> dict[str, Runs]:
        return {"border": self.border, "india": self.india, "foreign": self.foreign}

    def all(self) -> Runs:
        return runs_union(self.parts().values())

    def stats(self) -> dict[str, Any]:
        everything = self.all()
        return {
            "code": self.code,
            "border_tiles": runs_count(self.border),
            "india_tiles": runs_count(self.india),
            "foreign_tiles": runs_count(self.foreign),
            "total_tiles": runs_count(everything),
            "area_km2": round(runs_area_km2(everything), 1),
        }


def corridors(centers: dict[str, Runs], scan: Runs, india_n: int, foreign_n: int, metric: str = "round") -> dict[str, Corridor]:
    """Build every code's corridor. A tile that is a border tile of ANY code never counts as a side tile of another.

    ``metric="round"`` (default): a side tile is within n tiles of a border tile in a straight line. ``"square"``: within n tiles along
    both axes (the original pipeline; wider on diagonals)."""
    reach = max(india_n, foreign_n, 0)
    rows = [y for runs in centers.values() for y in runs]
    cols = [x for runs in centers.values() for intervals in runs.values() for ab in intervals for x in ab]
    if not rows:
        return {code: Corridor(code=code, border=runs) for code, runs in centers.items()}
    y0, y1, x0, x1 = min(rows) - reach, max(rows) + reach, min(cols) - reach, max(cols) + reach
    height, width = y1 - y0 + 1, x1 - x0 + 1
    india = _grid(scan, y0, x0, height, width)
    grids = {code: _grid(runs, y0, x0, height, width) for code, runs in centers.items()}
    everywhere = np.zeros((height, width), dtype=bool)
    for grid in grids.values():
        everywhere |= grid
    result: dict[str, Corridor] = {}
    for code, runs in centers.items():
        corridor = Corridor(code=code, border=runs)
        # work only inside this border's own window (a short border should not pay for the long ones)
        code_rows = [y for y in runs]
        code_cols = [x for intervals in runs.values() for ab in intervals for x in ab]
        wy0, wy1 = max(min(code_rows) - reach, y0), min(max(code_rows) + reach, y1)
        wx0, wx1 = max(min(code_cols) - reach, x0), min(max(code_cols) + reach, x1)
        window = (slice(wy0 - y0, wy1 - y0 + 1), slice(wx0 - x0, wx1 - x0 + 1))
        own = grids[code][window]
        inside, taken = india[window], everywhere[window]
        if metric == "square":
            near_india = _dilate(own, india_n) if india_n > 0 else None
            near_foreign = _dilate(own, foreign_n) if foreign_n > 0 else None
        else:
            dist = _distance(own) if max(india_n, foreign_n) > 0 else None
            near_india = (dist <= india_n) if dist is not None and india_n > 0 else (_disk_dilate_numpy(own, india_n) if india_n > 0 else None)
            near_foreign = (dist <= foreign_n) if dist is not None and foreign_n > 0 else (_disk_dilate_numpy(own, foreign_n) if foreign_n > 0 else None)
        if near_india is not None:
            corridor.india = _grid_runs(near_india & inside & ~taken, wy0, wx0)
        if near_foreign is not None:
            corridor.foreign = _grid_runs(near_foreign & ~inside & ~taken, wy0, wx0)
        result[code] = corridor
    return result


def summarise(chosen: dict[str, Corridor]) -> dict[str, Any]:
    """Per-border stats plus the de-duplicated total over the chosen borders."""
    union = runs_union(c.all() for c in chosen.values())
    return {
        "borders": [c.stats() for c in chosen.values()],
        "total": {
            "border_tiles": runs_count(runs_union(c.border for c in chosen.values())),
            "india_tiles": runs_count(runs_union(c.india for c in chosen.values())),
            "foreign_tiles": runs_count(runs_union(c.foreign for c in chosen.values())),
            "total_tiles": runs_count(union),
            "area_km2": round(runs_area_km2(union), 1),
        },
    }
