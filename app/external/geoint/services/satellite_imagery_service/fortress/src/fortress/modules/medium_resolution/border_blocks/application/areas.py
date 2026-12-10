"""Narrow a border scan to part of a border: one or more Indian states, or the stretch between two clicked points.

State-wise
    The India boundary layer holds every state's outline. A state's part of a border is the border tiles that lie within
    ``STATE_REACH`` tiles of the state's own tiles (the outline and the border line never match to the last metre, so a border tile
    is allowed to sit one tile outside the outline). Where two states meet the border, the tile may belong to both. Only states
    that actually touch a border are listed (Arunachal Pradesh, Ladakh ... not Kerala).

Point-to-point
    Two clicked points are snapped to the nearest border line; the part of the line between them becomes the border to scan. Both
    points must lie on the same continuous piece of a border (a border is stored as several pieces where it is broken, e.g. by a river
    or a disputed gap) and within ``MAX_SNAP_KM`` of it, so a stray click is refused instead of silently scanning somewhere else.

Both give the same thing the whole-border planner works with: border tiles per code, plus the order in which a person walking along the
border meets them (used to queue neighbouring scan targets together).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from fortress.modules.medium_resolution.border_blocks.domain import tiles

STATE_REACH = 2                 # tiles: how far outside a state's outline a border tile may lie and still belong to the state
MAX_SNAP_KM = 50.0              # a clicked point further than this from every border is refused
EARTH_RADIUS_KM = tiles.EARTH_RADIUS_KM


class AreaError(ValueError):
    """A choice the administrator can fix; the message is shown as is."""


# ------------------------------------------------------------------------------------------------ states
def state_key(raw: str) -> str:
    """The upper-case, plain-letter key of a state name. The packaged outline writes accented letters as ``>`` / ``|`` /
    a stray lower-case letter (``ARUN>CHAL`` = ARUNACHAL, ``CHAND|GARH`` = CHANDIGARH, ``CHHAtT|SGARH`` = CHHATTISGARH)."""
    text = str(raw or "").replace(">", "A").replace("|", "I").upper()
    return " ".join(text.replace("&", " AND ").split())


def state_title(key: str) -> str:
    return " ".join("and" if w == "AND" else w.capitalize() for w in key.split())


@dataclass
class StateModel:
    names: dict[str, str] = field(default_factory=dict)                       # key -> display name
    runs: dict[str, dict[str, tiles.Runs]] = field(default_factory=dict)      # key -> border code -> border tiles of that state

    def listing(self, country: dict[str, str]) -> list[dict[str, Any]]:
        out = []
        for key, per_code in self.runs.items():
            borders = [{"code": c, "country": country.get(c, c), "border_tiles": tiles.runs_count(r)} for c, r in per_code.items()]
            out.append({"key": key, "name": self.names[key], "border_tiles": sum(b["border_tiles"] for b in borders), "borders": borders})
        return sorted(out, key=lambda s: s["name"])


def _points(coords: Any) -> np.ndarray:
    """Every ``lon, lat`` vertex of a coordinate tree, as an ``n x 2`` array."""
    found: list[np.ndarray] = []

    def visit(node: Any) -> None:
        if node and isinstance(node[0], (int, float)):
            found.append(np.asarray([node[:2]], dtype=float))
        elif node and node[0] and isinstance(node[0][0], (int, float)):
            found.append(np.asarray([p[:2] for p in node], dtype=float))
        else:
            for child in node:
                visit(child)

    visit(coords)
    return np.concatenate(found) if found else np.zeros((0, 2))


def build_state_model(boundary: dict[str, Any], centers: dict[str, tiles.Runs]) -> StateModel:
    """Every state of the boundary layer that touches a border, with its border tiles per code."""
    code_tiles = {c: np.asarray([(x, y) for y, ivs in r.items() for a, b in ivs for x in range(a, b + 1)], dtype=np.int64).reshape(-1, 2) for c, r in centers.items()}
    model = StateModel()
    for feature in boundary.get("features", []):
        geometry = feature.get("geometry") or {}
        props = feature.get("properties") or {}
        key = state_key(props.get("STATE") or props.get("state") or props.get("NAME") or "")
        if not key or key.startswith("DISPUTED") or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        pts = _points(geometry["coordinates"])
        if not len(pts):
            continue
        x0, y0 = tiles.lonlat_to_tile(float(pts[:, 0].min()), float(pts[:, 1].max()))
        x1, y1 = tiles.lonlat_to_tile(float(pts[:, 0].max()), float(pts[:, 1].min()))
        near = [c for c, t in code_tiles.items() if len(t) and ((t[:, 0] >= x0 - 2) & (t[:, 0] <= x1 + 2) & (t[:, 1] >= y0 - 2) & (t[:, 1] <= y1 + 2)).any()]
        if not near:
            continue                                         # cheap test first: most states are nowhere near a border
        reach = tiles.runs_dilate(tiles.india_scanlines(geometry), STATE_REACH)
        for code in near:
            part = tiles.runs_intersect(centers[code], reach)
            if part:
                model.runs.setdefault(key, {})[code] = tiles.runs_union([model.runs.get(key, {}).get(code, {}), part])
                model.names.setdefault(key, state_title(key))
    return model


def parse_state_choice(entry: str) -> tuple[str, Optional[str]]:
    """``"ARUNACHAL PRADESH"`` (every border of the state) or ``"ARUNACHAL PRADESH:CHN"`` (only its border with China) -> ``(key, code or None)``."""
    key, _, code = str(entry or "").partition(":")
    return state_key(key), (code.strip().upper() or None)


def clip_line(geometry: dict[str, Any], runs: tiles.Runs, zoom: int = tiles.ZOOM, min_step_deg: float = 0.0003) -> dict[str, Any]:
    """The part of a border line that lies on the given border tiles, for drawing (vertices closer than ~30 m are dropped)."""
    def inside(lon: float, lat: float) -> bool:
        x, y = tiles.lonlat_to_tile(lon, lat, zoom)
        for a, b in runs.get(int(y), ()):
            if a <= int(x) <= b:
                return True
        return False

    out: list[list[list[float]]] = []

    def close(run: list[list[float]], tail: Optional[list[float]]) -> None:
        if tail is not None and run and run[-1] != tail:
            run.append(tail)                                  # a run always ends on its true last vertex
        if len(run) >= 2:
            out.append(run)

    for piece in _pieces(geometry):
        run: list[list[float]] = []
        tail: Optional[list[float]] = None
        for lon, lat in piece.tolist():
            if inside(lon, lat):
                point = [round(lon, 6), round(lat, 6)]
                if not run or abs(point[0] - run[-1][0]) + abs(point[1] - run[-1][1]) >= min_step_deg:
                    run.append(point)
                    tail = None
                else:
                    tail = point
            else:
                close(run, tail)
                run, tail = [], None
        close(run, tail)
    return {"type": "MultiLineString", "coordinates": out}


# ------------------------------------------------------------------------------------------------ point to point
def _pieces(geometry: dict[str, Any]) -> list[np.ndarray]:
    kind, coords = geometry.get("type"), geometry.get("coordinates") or []
    lines = [coords] if kind == "LineString" else list(coords) if kind == "MultiLineString" else []
    return [np.asarray([p[:2] for p in line], dtype=float) for line in lines if len(line) >= 2]


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class Snap:
    piece: int
    seg: int            # index of the line segment the point falls on
    t: float            # 0..1 along that segment
    lon: float
    lat: float
    km: float           # distance from the clicked point


def _snap(pieces: list[np.ndarray], lon: float, lat: float) -> Optional[Snap]:
    scale = math.cos(math.radians(lat))
    best: Optional[Snap] = None
    best_d = math.inf
    for index, pts in enumerate(pieces):
        a, b = pts[:-1], pts[1:]
        d = b - a
        dx, dy = d[:, 0] * scale, d[:, 1]
        px, py = (lon - a[:, 0]) * scale, lat - a[:, 1]
        denom = dx * dx + dy * dy
        t = np.clip(np.where(denom > 0, (px * dx + py * dy) / np.where(denom > 0, denom, 1), 0.0), 0.0, 1.0)
        dist = np.hypot(px - t * dx, py - t * dy)
        i = int(dist.argmin())
        if dist[i] < best_d:
            best_d = float(dist[i])
            best = Snap(index, i, float(t[i]), float(a[i, 0] + t[i] * d[i, 0]), float(a[i, 1] + t[i] * d[i, 1]), 0.0)
    if best is None:
        return None
    return Snap(best.piece, best.seg, best.t, best.lon, best.lat, haversine_km(lon, lat, best.lon, best.lat))


@dataclass(frozen=True)
class Stretch:
    code: str
    line: list[tuple[float, float]]          # lon, lat from the first point to the second
    a: Snap
    b: Snap

    @property
    def length_km(self) -> float:
        return sum(haversine_km(p[0], p[1], q[0], q[1]) for p, q in zip(self.line, self.line[1:]))

    def geometry(self) -> dict[str, Any]:
        return {"type": "LineString", "coordinates": [list(p) for p in self.line]}

    def public(self) -> dict[str, Any]:
        return {"code": self.code, "length_km": round(self.length_km, 1),
                "a": {"lat": round(self.a.lat, 6), "lon": round(self.a.lon, 6), "off_km": round(self.a.km, 1)},
                "b": {"lat": round(self.b.lat, 6), "lon": round(self.b.lon, 6), "off_km": round(self.b.km, 1)}}


def stretch_between(lines: dict[str, dict[str, Any]], a: tuple[float, float], b: tuple[float, float], code: Optional[str] = None) -> Stretch:
    """The part of a border between two ``(lat, lon)`` points. ``code`` fixes the border; without it the one both points are nearest to is used."""
    candidates = [code] if code else list(lines)
    if code and code not in lines:
        raise AreaError(f"Unknown border code: {code}")
    far: Optional[float] = None
    split = False
    best: Optional[tuple[float, Stretch]] = None
    for c in candidates:
        pieces = _pieces(lines[c])
        sa, sb = _snap(pieces, a[1], a[0]), _snap(pieces, b[1], b[0])
        if sa is None or sb is None:
            continue
        if max(sa.km, sb.km) > MAX_SNAP_KM:
            far = min(far, max(sa.km, sb.km)) if far is not None else max(sa.km, sb.km)
            continue
        if sa.piece != sb.piece:
            split = True
            continue
        first, second = sorted((sa, sb), key=lambda s: (s.seg, s.t))
        pts = pieces[sa.piece]
        line = [(first.lon, first.lat)] + [(float(x), float(y)) for x, y in pts[first.seg + 1:second.seg + 1]] + [(second.lon, second.lat)]
        if sa is not first:
            line.reverse()                      # keep the order the administrator clicked: first point -> second point
        stretch = Stretch(c, line, sa, sb)
        if stretch.length_km < 0.05:
            raise AreaError("Those two points are the same place on the border. Click two points further apart.")
        score = sa.km + sb.km
        if best is None or score < best[0]:
            best = (score, stretch)
    if best:
        return best[1]
    if split:
        raise AreaError("These two points lie on separate pieces of the border (the border line is broken between them). Pick two points on the same continuous stretch, or make one operation per piece.")
    if far is not None:
        raise AreaError(f"A point is {far:.0f} km from the border. Click closer to the border line (within {MAX_SNAP_KM:.0f} km).")
    raise AreaError("There is no border line to pick points on.")
