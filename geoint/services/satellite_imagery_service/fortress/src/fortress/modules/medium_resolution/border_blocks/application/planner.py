"""Turn a border corridor into scan targets: square blocks of ``block_tiles`` x ``block_tiles`` tiles.

Each block that holds at least one corridor tile becomes one scan target (a location with a square area of interest), so the
existing scan engine can acquire and compare it exactly like a monitored location.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

from fortress.modules.medium_resolution.border_blocks.domain import tiles

DEFAULT_BLOCK_TILES = 6
DEFAULT_SIDE_TILES = 1          # tiles on each side of the border: one on the India side and one on the neighbour's side, everywhere
MIN_BLOCK_TILES, MAX_BLOCK_TILES = 2, 24


@dataclass(frozen=True)
class Block:
    bx: int
    by: int
    codes: tuple[str, ...]            # borders whose corridor touches this block (first one names it)
    border_tiles: int
    side_tiles: int                   # india + foreign tiles inside the block

    @property
    def tiles(self) -> int:
        return self.border_tiles + self.side_tiles


def _walk_ranks(codes: dict[tuple[int, int], set[str]], chosen: dict[str, tiles.Corridor], order: dict[str, dict[tuple[int, int], int]], block_tiles: int) -> dict[tuple[int, int], tuple[int, int]]:
    """For each block, ``(border position, walk position)`` of the first border tile met in it when walking along the border.

    A block that holds only side tiles (the corridor just clips it) takes the rank of the nearest ranked block, so it is queued next to its
    neighbours instead of at the very end."""
    rank: dict[tuple[int, int], tuple[int, int]] = {}
    for ci, code in enumerate(chosen):
        for (x, y), at in order.get(code, {}).items():
            block = (x // block_tiles, y // block_tiles)
            if block in codes and (block not in rank or (ci, at) < rank[block]):
                rank[block] = (ci, at)
    last = (len(chosen), 0)
    for block in codes:
        if block in rank:
            continue
        near = [rank[(block[0] + dx, block[1] + dy)] for r in (1, 2, 3) for dx in range(-r, r + 1) for dy in range(-r, r + 1)
                if max(abs(dx), abs(dy)) == r and (block[0] + dx, block[1] + dy) in rank]
        rank[block] = min(near) if near else last
    return rank


def plan_blocks(chosen: dict[str, tiles.Corridor], block_tiles: int = DEFAULT_BLOCK_TILES, order: dict[str, dict[tuple[int, int], int]] | None = None) -> list[Block]:
    """Blocks covering the chosen corridors.

    Without ``order``: north to south then west to east (a stable order). With ``order`` (border tile -> position along the border, per code):
    in the order they lie along the border, border by border, so a batch of the first N targets is one continuous stretch of border instead of
    scattered pieces of a latitude band."""
    if not MIN_BLOCK_TILES <= block_tiles <= MAX_BLOCK_TILES:
        raise ValueError(f"block_tiles must be between {MIN_BLOCK_TILES} and {MAX_BLOCK_TILES}")
    border: dict[tuple[int, int], int] = defaultdict(int)
    side: dict[tuple[int, int], int] = defaultdict(int)
    codes: dict[tuple[int, int], set[str]] = defaultdict(set)

    def add(runs: tiles.Runs, into: dict[tuple[int, int], int], code: str) -> None:
        for y, intervals in runs.items():
            by = y // block_tiles
            for a, b in intervals:
                for bx in range(a // block_tiles, b // block_tiles + 1):
                    lo, hi = max(a, bx * block_tiles), min(b, (bx + 1) * block_tiles - 1)
                    into[(bx, by)] += hi - lo + 1
                    codes[(bx, by)].add(code)

    for code, corridor in chosen.items():
        add(corridor.border, border, code)
        add(corridor.india, side, code)
        add(corridor.foreign, side, code)
    if order:
        rank = _walk_ranks(codes, chosen, order, block_tiles)
        keys = sorted(codes, key=lambda k: (rank[k], k[1], k[0]))
    else:
        keys = sorted(codes, key=lambda k: (k[1], k[0]))
    order = {c: i for i, c in enumerate(chosen)}
    return [Block(bx, by, tuple(sorted(codes[(bx, by)], key=order.get)), border.get((bx, by), 0), side.get((bx, by), 0)) for bx, by in keys]


def block_tile_runs(chosen: dict[str, tiles.Corridor], block_tiles: int) -> dict[tuple[int, int], list[tuple[int, int, int]]]:
    """The exact corridor tiles of every block, as ``(row y, first x, last x)`` runs: border, India-side and neighbour-side tiles of every
    chosen border together, and nothing else. A scan downloads, stitches and compares exactly these tiles of a block, not its whole square."""
    union = tiles.runs_union([c.all() for c in chosen.values()])
    out: dict[tuple[int, int], list[tuple[int, int, int]]] = defaultdict(list)
    for y, intervals in union.items():
        by = y // block_tiles
        for a, b in intervals:
            for bx in range(a // block_tiles, b // block_tiles + 1):
                out[(bx, by)].append((y, max(a, bx * block_tiles), min(b, (bx + 1) * block_tiles - 1)))
    return dict(out)


def block_area(bx: int, by: int, block_tiles: int) -> tuple[float, float, float]:
    """``(centre_lat, centre_lon, radius_m)`` of the square that covers the block (the scan engine uses a square of side 2 x radius)."""
    west, _, _, north = tiles.tile_bounds(bx * block_tiles, by * block_tiles)
    _, south, east, _ = tiles.tile_bounds((bx + 1) * block_tiles - 1, (by + 1) * block_tiles - 1)
    lat, lon = (north + south) / 2, (east + west) / 2
    width_m = (east - west) * 111_320.0 * math.cos(math.radians(lat))
    height_m = (north - south) * 110_574.0
    return round(lat, 6), round(lon, 6), math.ceil(max(width_m, height_m) / 2)


def parse_codes(requested: Iterable[str] | None, available: Iterable[str]) -> list[str]:
    """``None``/empty/``['ALL']`` means every border; otherwise only known codes, in the atlas order."""
    known = list(available)
    wanted = [c.strip().upper() for c in (requested or []) if str(c).strip()]
    if not wanted or "ALL" in wanted:
        return known
    unknown = [c for c in wanted if c not in known]
    if unknown:
        raise ValueError(f"Unknown border code(s): {', '.join(unknown)}")
    return [c for c in known if c in wanted]


def block_polygon(bx: int, by: int, block_tiles: int) -> list[list[list[float]]]:
    """The block's rectangle as a GeoJSON polygon ring set (exactly the tiles it covers)."""
    west, _, _, north = tiles.tile_bounds(bx * block_tiles, by * block_tiles)
    _, south, east, _ = tiles.tile_bounds((bx + 1) * block_tiles - 1, (by + 1) * block_tiles - 1)
    return [[[west, north], [east, north], [east, south], [west, south], [west, north]]]


# ------------------------------------------------------------------------------------------------ regions
MAX_REGION_BLOCKS_SCANNED = 400_000     # candidate blocks examined for one region (a guard, not a target limit)


def _circle(lat: float, lon: float, radius_km: float, vertices: int = 96) -> list[tuple[float, float]]:
    """Points of a circle on the sphere (``lon, lat``)."""
    radius = radius_km / 6371.0088
    phi1, lam1 = math.radians(lat), math.radians(lon)
    out = []
    for i in range(vertices):
        bearing = 2 * math.pi * i / vertices
        phi2 = math.asin(math.sin(phi1) * math.cos(radius) + math.cos(phi1) * math.sin(radius) * math.cos(bearing))
        lam2 = lam1 + math.atan2(math.sin(bearing) * math.sin(radius) * math.cos(phi1), math.cos(radius) - math.sin(phi1) * math.sin(phi2))
        out.append((math.degrees(lam2), math.degrees(phi2)))
    return out


def region_geometry(shape: dict) -> Any:
    """A shapely geometry from a region shape: ``rectangle`` (west/south/east/north), ``circle`` (lat/lon/radius_km) or ``polygon`` (GeoJSON)."""
    from shapely.geometry import Polygon, box, shape as to_shape
    from shapely.validation import make_valid

    kind = shape.get("shape")
    if kind == "rectangle":
        w, s, e, n = (float(shape[k]) for k in ("west", "south", "east", "north"))
        if not (-180 <= w < e <= 180 and -85 <= s < n <= 85):
            raise ValueError("A rectangle needs west < east and south < north, inside longitude -180..180 and latitude -85..85")
        return box(w, s, e, n)
    if kind == "circle":
        lat, lon, km = float(shape["lat"]), float(shape["lon"]), float(shape["radius_km"])
        if not (-85 <= lat <= 85 and -180 <= lon <= 180) or not 0.5 <= km <= 1500:
            raise ValueError("A circle needs a centre inside the map and a radius between 0.5 and 1500 km")
        return Polygon(_circle(lat, lon, km))
    if kind == "polygon":
        doc = shape.get("geojson")
        if isinstance(doc, dict) and doc.get("type") == "FeatureCollection":
            doc = next((f.get("geometry") for f in doc.get("features", []) if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")), None)
        elif isinstance(doc, dict) and doc.get("type") == "Feature":
            doc = doc.get("geometry")
        if not isinstance(doc, dict) or doc.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError("Paste a GeoJSON Polygon (or a Feature / FeatureCollection containing one)")
        geom = make_valid(to_shape(doc))
        minx, miny, maxx, maxy = geom.bounds
        if geom.is_empty or not (-180 <= minx and maxx <= 180 and -85 <= miny and maxy <= 85):
            raise ValueError("The polygon must be in longitude/latitude (WGS84) inside the map")
        return geom
    raise ValueError("Choose a rectangle, a circle or paste a polygon")


def plan_region(shape: dict, block_tiles: int = DEFAULT_BLOCK_TILES) -> list[Block]:
    """Blocks that touch a region (code ``REG``), north to south then west to east."""
    from shapely.geometry import box
    from shapely.prepared import prep

    if not MIN_BLOCK_TILES <= block_tiles <= MAX_BLOCK_TILES:
        raise ValueError(f"block_tiles must be between {MIN_BLOCK_TILES} and {MAX_BLOCK_TILES}")
    geom = region_geometry(shape)
    minx, miny, maxx, maxy = geom.bounds
    nw, se = tiles.lonlat_to_tile(minx, maxy), tiles.lonlat_to_tile(maxx, miny)
    bx0, bx1 = int(nw[0]) // block_tiles, int(se[0]) // block_tiles
    by0, by1 = int(nw[1]) // block_tiles, int(se[1]) // block_tiles
    if (bx1 - bx0 + 1) * (by1 - by0 + 1) > MAX_REGION_BLOCKS_SCANNED:
        raise ValueError("That region is too large to cut into scan targets. Choose a smaller area or a larger target size.")
    prepared = prep(geom)
    out: list[Block] = []
    for by in range(by0, by1 + 1):
        for bx in range(bx0, bx1 + 1):
            ring = block_polygon(bx, by, block_tiles)[0]
            if prepared.intersects(box(ring[3][0], ring[3][1], ring[1][0], ring[1][1])):
                out.append(Block(bx, by, ("REG",), 0, block_tiles * block_tiles))
    return out
