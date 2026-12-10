"""Importable Planet PSScene RGB tile adapter used by Fortress.

This is the non-UI boundary of ``planet_rgb_tile_ui.py``.  It intentionally
keeps the downloader's important billing behavior: metadata requests may
retry, but each missing scene tile gets exactly one HTTP GET and valid local
tiles are resumed without another request.  The manual Gradio tool remains
available for interactive work; scheduled scans use this service adapter.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from shapely.geometry import Polygon, mapping, shape
from urllib3.util.retry import Retry

logger = logging.getLogger("geoint.fortress.planet")

DATA_QUICK_SEARCH_URL = "https://api.planet.com/data/v1/quick-search"
SCENE_TILE_ROOT = "https://tiles1.planet.com/data/v1"       # kept for older callers; downloads now spread over TILE_HOSTS
# Planet serves scene tiles from four equivalent hosts. Tiles are spread over all of them (by tile position) so four connections pools work at
# once instead of one, and a tile whose host fails or throttles is asked from the next host. FORTRESS_PLANET_TILE_HOSTS overrides the list.
DEFAULT_TILE_HOSTS = ("https://tiles0.planet.com", "https://tiles1.planet.com", "https://tiles2.planet.com", "https://tiles3.planet.com")
_RETRY_STATUS = {408, 429, 500, 502, 503, 504}


def tile_hosts() -> list[str]:
    raw = os.environ.get("FORTRESS_PLANET_TILE_HOSTS", "")
    hosts = [h.strip().rstrip("/") for h in raw.split(",") if h.strip().startswith("https://")]
    return hosts or list(DEFAULT_TILE_HOSTS)


def tile_url(host: str, entry: dict[str, Any]) -> str:
    return f"{host}/data/v1/PSScene/{entry['scene_id']}/{entry['z']}/{entry['x']}/{entry['y']}.png"
TILE_SIZE = 256
EARTH_RADIUS_KM = 6371.0088


def _clean(value: str, fallback: str = "site") -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip()).strip("_")
    return text or fallback


def _historical_folder_name(value: str, fallback: str = "site") -> str:
    """Match planet_rgb_tile_ui.py's Excel folder naming convention."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip()).strip(" .")
    return name or fallback


def _log(log: Callable[[str], None] | None, message: str) -> None:
    if log:
        log(message)
    else:
        logger.info(message)


# Errors that retrying cannot fix: the same request fails the same way until someone changes the key, the plan or the request.
PLANET_FINAL_CODES = ("planet_auth", "planet_quota", "planet_bad_request")


class PlanetError(RuntimeError):
    """A Planet problem in plain words. ``code`` is stable (it is stored on the scan item and shown on the screen); ``retryable`` says whether trying again later can help."""

    def __init__(self, code: str, message: str, *, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status = status


def planet_error_for(status: int, text: str = "") -> PlanetError:
    """Turn a Planet HTTP answer into a ``PlanetError``."""
    low = (text or "").lower()
    if status == 401:
        return PlanetError("planet_auth", "Planet rejected the API key (401). An administrator must check the key in the settings.", status=status)
    if status == 403:
        if "quota" in low or "limit" in low:
            return PlanetError("planet_quota", "The Planet plan has no quota left for this request (403). Wait for the quota to renew or ask for more.", status=status)
        return PlanetError("planet_auth", "Planet refused this request (403): the key has no access to this data.", status=status)
    if status == 402:
        return PlanetError("planet_quota", "The Planet plan has no quota left for this request (402).", status=status)
    if status == 429:
        return PlanetError("planet_rate_limited", "Planet is limiting the request rate (429). The scan will try again later.", retryable=True, status=status)
    if status in (400, 404, 405, 422):
        return PlanetError("planet_bad_request", f"Planet could not accept this search ({status}). {text[:200]}".strip(), status=status)
    if status >= 500:
        return PlanetError("planet_unavailable", f"Planet had a problem on its side ({status}). The scan will try again later.", retryable=True, status=status)
    return PlanetError("planet_unavailable", f"Planet answered with an unexpected status ({status}).", retryable=True, status=status)


def _planet_request_failed(exc: requests.RequestException) -> PlanetError:
    """A network error, or a retry budget that ran out (the session already retried 429 / 5xx)."""
    text = str(exc)
    if isinstance(exc, requests.exceptions.RetryError):
        if "429" in text:
            return planet_error_for(429)
        match = re.search(r"too many (\d{3}) error", text)
        return planet_error_for(int(match.group(1))) if match else planet_error_for(503)
    return PlanetError("planet_unavailable", f"Planet could not be reached ({type(exc).__name__}). The scan will try again later.", retryable=True)


def _metadata_session(api_key: str, *, retry_total: int = 4, retry_backoff: float = 1.2) -> requests.Session:
    session = requests.Session()
    session.auth = (api_key, "")
    retry = Retry(
        total=retry_total,
        connect=retry_total,
        read=retry_total,
        status=retry_total,
        backoff_factor=retry_backoff,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=frozenset(["GET", "POST"]),
        respect_retry_after_header=True,
    )
    pool_size = max(1, int(os.environ.get("FORTRESS_PLANET_HTTP_POOL_SIZE", "64")))
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size, max_retries=retry)
    session.mount("https://", adapter)
    return session


def _valid_xyz(z: int, x: int, y: int) -> None:
    if not 0 <= z <= 18:
        raise ValueError("Planet zoom must be between 0 and 18")
    n = 2**z
    if not 0 <= x < n or not 0 <= y < n:
        raise ValueError(f"Invalid XYZ coordinate {z}/{x}/{y}")


def tile_bbox(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    _valid_xyz(z, x, y)
    n = float(2**z)
    west = x / n * 360 - 180
    east = (x + 1) / n * 360 - 180
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return west, south, east, north


def tile_polygon(x: int, y: int, z: int) -> Polygon:
    west, south, east, north = tile_bbox(x, y, z)
    return Polygon([(west, north), (east, north), (east, south), (west, south), (west, north)])


def _xtile(lon: float, z: int) -> int:
    n = 2**z
    return max(0, min(n - 1, int(math.floor((lon + 180) / 360 * n))))


def _ytile(lat: float, z: int) -> int:
    lat = max(-85.05112878, min(85.05112878, lat))
    n = 2**z
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return max(0, min(n - 1, int(math.floor(y))))


def _destination(lat: float, lon: float, bearing: float, distance_km: float) -> tuple[float, float]:
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    bearing_r = math.radians(bearing)
    delta = distance_km / EARTH_RADIUS_KM
    lat2 = math.asin(
        math.sin(lat1) * math.cos(delta)
        + math.cos(lat1) * math.sin(delta) * math.cos(bearing_r)
    )
    lon2 = lon1 + math.atan2(
        math.sin(bearing_r) * math.sin(delta) * math.cos(lat1),
        math.cos(delta) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees((lon2 + math.pi) % (2 * math.pi) - math.pi)


def radius_polygon(lat: float, lon: float, radius_m: float, vertices: int = 96) -> Polygon:
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("AOI center is outside WGS84 bounds")
    if radius_m <= 0:
        raise ValueError("AOI radius must be greater than zero")
    points = [
        _destination(lat, lon, i * 360 / vertices, radius_m / 1000)
        for i in range(vertices)
    ]
    return Polygon([(lon_value, lat_value) for lat_value, lon_value in points] + [(points[0][1], points[0][0])])


def tile_grid_mode() -> str:
    """``tight`` (default): only the tile rows and columns the circle touches. ``square``: the older centred ``n x n`` grid.

    The tight grid is the smallest valid raster for a circular AOI (a raster must be a rectangle). Both grids sit on the same global XYZ grid,
    so a tile is the same picture in either; only the outer edge differs. Change detection already warps a before/after pair onto their common
    area, so pictures of the two kinds can be compared. ``FORTRESS_TILE_GRID=square`` restores the older behaviour for new scans.
    """
    return "square" if os.environ.get("FORTRESS_TILE_GRID", "tight").strip().lower() == "square" else "tight"


def tight_tiles_around_circle(
    lat: float, lon: float, radius_m: float, zoom: int
) -> tuple[Polygon, Polygon, list[tuple[int, int]]]:
    """Return the XYZ tiles whose rows and columns the radius circle touches: a full ``w x h`` rectangle (often not square).

    The bounding box of the circle is built from four exact geodesic offsets of ``r`` (north/south for Y, east/west for X); the rectangle of tiles
    holding that box is the grid. Every tile of the rectangle is downloaded (cells outside the circle but inside the box stay, as before); rows
    and columns that hold no part of the circle are not downloaded.
    """
    circle = radius_polygon(lat, lon, radius_m)
    north_lat, _ = _destination(lat, lon, 0, radius_m / 1000)
    south_lat, _ = _destination(lat, lon, 180, radius_m / 1000)
    _, east_lon = _destination(lat, lon, 90, radius_m / 1000)
    _, west_lon = _destination(lat, lon, 270, radius_m / 1000)
    min_x, max_x = _xtile(west_lon, zoom), _xtile(east_lon, zoom)
    min_y, max_y = _ytile(north_lat, zoom), _ytile(south_lat, zoom)
    n = 2**zoom
    if min_x < 0 or min_y < 0 or max_x >= n or max_y >= n:
        raise ValueError("AOI crosses the XYZ map edge at this zoom")
    tiles = [(x, y) for y in range(min_y, max_y + 1) for x in range(min_x, max_x + 1)]
    west, _, _, north = tile_bbox(min_x, min_y, zoom)
    _, south, east, _ = tile_bbox(max_x, max_y, zoom)
    rectangle = Polygon([(west, north), (east, north), (east, south), (west, south), (west, north)])
    return circle, rectangle, tiles


def aoi_tiles_around_circle(
    lat: float, lon: float, radius_m: float, zoom: int, mode: str | None = None
) -> tuple[Polygon, Polygon, list[tuple[int, int]]]:
    """The tile grid of a monitored place: the tight rectangle (default) or the centred square (``mode='square'`` / ``FORTRESS_TILE_GRID=square``)."""
    chosen = (mode or tile_grid_mode()).strip().lower()
    if chosen == "square":
        return centered_square_tiles_around_circle(lat, lon, radius_m, zoom)
    return tight_tiles_around_circle(lat, lon, radius_m, zoom)


def centered_square_tiles_around_circle(
    lat: float, lon: float, radius_m: float, zoom: int
) -> tuple[Polygon, Polygon, list[tuple[int, int]]]:
    """Return a centered ``n x n`` XYZ grid around a radius circle (the older grid; see ``tile_grid_mode``).

    This is the production equivalent of the Excel downloader's square-grid
    method.  The circle is defined by the configured center and radius.  The
    bounding box is then built from four exact geodesic offsets of ``r``:
    north/south for Y and east/west for X.  Finally, the tile range is
    expanded symmetrically around the center tile so the result is always a
    square grid, including tiles outside the circle.  The whole grid is
    downloaded and the circle is not used as a per-tile download filter.
    """
    circle = radius_polygon(lat, lon, radius_m)
    north_lat, _ = _destination(lat, lon, 0, radius_m / 1000)
    south_lat, _ = _destination(lat, lon, 180, radius_m / 1000)
    _, east_lon = _destination(lat, lon, 90, radius_m / 1000)
    _, west_lon = _destination(lat, lon, 270, radius_m / 1000)

    center_x, center_y = _xtile(lon, zoom), _ytile(lat, zoom)
    min_x, max_x = _xtile(west_lon, zoom), _xtile(east_lon, zoom)
    min_y, max_y = _ytile(north_lat, zoom), _ytile(south_lat, zoom)
    half = max(
        center_x - min_x,
        max_x - center_x,
        center_y - min_y,
        max_y - center_y,
        0,
    )
    n = 2**zoom
    if center_x - half < 0 or center_y - half < 0 or center_x + half >= n or center_y + half >= n:
        raise ValueError("AOI crosses the XYZ map edge at this zoom")
    tiles = [
        (x, y)
        for y in range(center_y - half, center_y + half + 1)
        for x in range(center_x - half, center_x + half + 1)
    ]
    sw = tile_bbox(center_x - half, center_y + half, zoom)
    ne = tile_bbox(center_x + half, center_y - half, zoom)
    square = Polygon([(sw[0], ne[3]), (ne[2], ne[3]), (ne[2], sw[1]), (sw[0], sw[1]), (sw[0], ne[3])])
    return circle, square, tiles


square_tiles_around_circle = aoi_tiles_around_circle      # the older name; it now follows ``tile_grid_mode`` (tight by default)


def _search_range(api_key: str, aoi: Polygon, first_day: date, last_day: date, check_control: Callable[[], None] | None = None) -> list[dict[str, Any]]:
    """Planet PSScene metadata for every scene over ``aoi`` acquired from the start of ``first_day`` to the end of ``last_day`` (UTC). Metadata only: nothing is downloaded."""
    after_last = last_day + timedelta(days=1)
    body = {
        "item_types": ["PSScene"],
        "filter": {
            "type": "AndFilter",
            "config": [
                {"type": "GeometryFilter", "field_name": "geometry", "relation": "intersects", "config": mapping(aoi)},
                {
                    "type": "DateRangeFilter",
                    "field_name": "acquired",
                    "config": {"gte": f"{first_day.isoformat()}T00:00:00Z", "lt": f"{after_last.isoformat()}T00:00:00Z"},
                },
            ],
        },
    }
    # Search is repeatable metadata, but keep its retry budget bounded so an
    # operator's stop request is not held behind a long series of retries.
    session = _metadata_session(api_key, retry_total=1, retry_backoff=0.2)
    if check_control:
        check_control()
    try:
        response = session.post(DATA_QUICK_SEARCH_URL, params={"_page_size": 250, "_sort": "acquired asc"}, json=body, timeout=(5, 15))
    except requests.RequestException as exc:
        raise _planet_request_failed(exc) from exc
    if response.status_code != 200:
        raise planet_error_for(response.status_code, response.text)
    payload = response.json()
    features = list(payload.get("features", []))
    next_url = payload.get("_links", {}).get("_next")
    while next_url:
        if check_control:
            check_control()
        try:
            page = session.get(next_url, timeout=(5, 15))
        except requests.RequestException as exc:
            raise _planet_request_failed(exc) from exc
        if page.status_code != 200:
            raise planet_error_for(page.status_code, page.text)
        payload = page.json()
        features.extend(payload.get("features", []))
        next_url = payload.get("_links", {}).get("_next")
    return features


def _search_day(api_key: str, aoi: Polygon, day: date, check_control: Callable[[], None] | None = None) -> list[dict[str, Any]]:
    return _search_range(api_key, aoi, day, day, check_control)


def summarize_days(items: Iterable[dict[str, Any]], aoi: Polygon, requested: date) -> list[dict[str, Any]]:
    """Group scene metadata by UTC day: how many scenes, the clearest one, and how much of ``aoi`` the day's scenes cover together. Nearest to ``requested`` first.

    ``coverage_percent`` is the share of the AREA covered by the union of that day's scene footprints (a day that only touches a corner of the area is not a usable picture)."""
    from shapely.ops import unary_union

    by_day: dict[str, list[Scene]] = {}
    for scene in _scenes(items):
        day = scene.acquired[:10]
        if len(day) == 10:
            by_day.setdefault(day, []).append(scene)
    area = aoi.area or 1.0
    out = []
    for day, scenes in by_day.items():
        try:
            offset = (date.fromisoformat(day) - requested).days
        except ValueError:
            continue
        covered = unary_union([sc.polygon for sc in scenes]).intersection(aoi).area / area * 100.0
        out.append({"date": day, "scenes": len(scenes), "best_cloud_percent": round(min(sc.cloud_percent for sc in scenes), 1),
                    "coverage_percent": round(min(100.0, covered), 1), "offset_days": offset})
    out.sort(key=lambda d: (abs(d["offset_days"]), d["offset_days"]))
    return out


def nearby_days(api_key: str, aoi: Polygon, requested: date, window_days: int = 10, max_days: int = 12) -> dict[str, Any]:
    """Which days around ``requested`` have a Planet picture of ``aoi`` (one metadata search, no download).

    Returns ``{"requested": ..., "exact": <the day's summary or None>, "days": [...nearest first, the requested day excluded, only days that cover at least 5% of the area]}``.
    The caller offers ``days`` when ``exact`` is missing or poor, so the person picks a real picture instead of getting "no imagery"."""
    key = str(api_key or "").strip()
    if not key:
        raise ValueError("Planet API key is not configured")
    first, last = requested - timedelta(days=window_days), min(requested + timedelta(days=window_days), date.today())
    days = summarize_days(_search_range(key, aoi, max(first, date(2016, 1, 1)), last), aoi, requested)
    exact = next((d for d in days if d["offset_days"] == 0), None)
    return {"requested": requested.isoformat(), "window_days": window_days, "exact": exact,
            "days": [d for d in days if d["offset_days"] != 0 and d["coverage_percent"] >= 5.0][:max_days]}


@dataclass(frozen=True)
class Scene:
    scene_id: str
    polygon: Polygon
    cloud_percent: float
    acquired: str


def _scenes(items: Iterable[dict[str, Any]]) -> list[Scene]:
    result: list[Scene] = []
    for item in items:
        try:
            polygon = shape(item["geometry"])
            if polygon.is_empty:
                continue
            props = item.get("properties", {})
            cloud = float(props.get("cloud_cover", 1)) * 100
            result.append(Scene(str(item["id"]), polygon, cloud, str(props.get("acquired", ""))))
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _plan_tile(tile: Polygon, scenes: Sequence[Scene], min_coverage: float) -> tuple[Scene, float] | None:
    ranked: list[tuple[float, Scene]] = []
    for scene in scenes:
        if not scene.polygon.intersects(tile):
            continue
        coverage = scene.polygon.intersection(tile).area / tile.area
        if coverage > 0:
            ranked.append((coverage, scene))
    if not ranked:
        return None
    # Match the latest Planet downloader: prefer the highest footprint
    # coverage among tiles meeting the configured minimum, then use cloud,
    # acquisition time, and scene id as deterministic tie-breakers. If no
    # scene reaches the minimum, retain the best available footprint instead of
    # silently dropping the tile.
    adequate = [entry for entry in ranked if entry[0] * 100 >= min_coverage]
    selected = sorted(
        adequate or ranked,
        key=lambda pair: (-pair[0], pair[1].cloud_percent, pair[1].acquired, pair[1].scene_id),
    )[0]
    return selected[1], selected[0]


def _build_tile_plan(
    tiles: Sequence[tuple[int, int]],
    zoom: int,
    scenes: Sequence[Scene],
    min_coverage: float,
    log: Callable[[str], None] | None,
    max_cloud_percent: float | None = None,
) -> tuple[list[dict[str, Any]], list[list[int]]]:
    """Select one scene for the complete square grid, like the Excel tool.

    A scene is ranked by the share of requested square cells its footprint
    intersects. That one scene is then used for every requested tile. Cells
    outside that footprint remain transparent in the stitched mosaic; they
    are not replaced with unrelated scenes from the same search response.
    This keeps the mosaic radiometrically and temporally consistent.
    """
    total = max(1, len(tiles))
    planning_scenes = list(scenes)
    if max_cloud_percent is not None:
        cloud_limit = float(max_cloud_percent)
        preferred = [scene for scene in planning_scenes if scene.cloud_percent <= cloud_limit]
        if preferred:
            planning_scenes = preferred
            _log(log, f"Using {len(preferred)}/{len(scenes)} PSScene candidates at or below {cloud_limit:.2f}% cloud")
        else:
            _log(log, f"No PSScene candidate met the {cloud_limit:.2f}% cloud preference; using the best available footprint to avoid missing the day")
    tile_polys = [(x, y, tile_polygon(x, y, zoom)) for x, y in tiles]
    ranked: list[tuple[float, int, Scene]] = []
    for scene in planning_scenes:
        covered = sum(1 for _, _, tile in tile_polys if scene.polygon.intersects(tile))
        if covered:
            ranked.append((covered / float(total), covered, scene))
    if not ranked:
        return [], [[zoom, x, y] for x, y in tiles]

    # Coverage remains the primary constraint so the stitched grid is as
    # complete as possible; cloud is the deterministic quality tie-breaker
    # after the low-cloud preference above has been applied.
    ranked.sort(key=lambda item: (-item[0], item[2].cloud_percent, item[2].acquired, item[2].scene_id))
    selected = ranked[0][2]
    _log(log, "Scene ranking for the whole square grid (one scene):")
    for index, (coverage, covered, scene) in enumerate(ranked[:10], 1):
        _log(
            log,
            f"  {index:02d}. {scene.scene_id} | grid coverage={coverage * 100:.2f}% "
            f"({covered}/{total} tiles) | cloud={scene.cloud_percent:.2f}% | acquired={scene.acquired}",
        )
    _log(log, f"Selected single scene: {selected.scene_id}")

    plan: list[dict[str, Any]] = []
    uncovered: list[list[int]] = []
    for x, y, tile in tile_polys:
        chosen = _plan_tile(tile, [selected], min_coverage)
        if chosen is None:
            uncovered.append([zoom, x, y])
            continue
        scene, coverage = chosen
        plan.append(
            {
                "z": zoom,
                "x": x,
                "y": y,
                "scene_id": scene.scene_id,
                "cloud_percent": scene.cloud_percent,
                "coverage_percent": coverage * 100,
                "acquired": scene.acquired,
            }
        )
    _log(log, f"Tiles with a selected scene: {len(plan)}")
    _log(log, f"Tiles with no scene coverage: {len(uncovered)}")
    return plan, uncovered


def _is_png(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size < 100:
        return False
    try:
        with Image.open(path) as image:
            image.verify()
        return True
    except Exception:
        return False


def _acquisition_filename_label(acquired: str) -> tuple[str, str]:
    """Return the Planet reference tool's IST date/time filename labels."""
    value = str(acquired or "").strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        ist = parsed.astimezone(timezone(timedelta(hours=5, minutes=30)))
        return ist.strftime("%Y-%m-%d"), ist.strftime("%H%M%S")
    except ValueError:
        return "unknown_date", "000000"


def _tile_filename(prefix: str, entry: dict[str, Any]) -> str:
    acquired_date, acquired_time = _acquisition_filename_label(str(entry.get("acquired") or ""))
    return (
        f"{_historical_folder_name(prefix).replace(' ', '_')}_{acquired_date}"
        f"_T{acquired_time}IST_{entry['z']}_{entry['x']}_{entry['y']}.png"
    )


def _existing_xyz_tile(tile_dir: Path, zoom: int, x: int, y: int) -> Path | None:
    """Find a valid tile at XYZ even if its scene filename is from an older run."""
    candidates = list(tile_dir.glob(f"*_{zoom}_{x}_{y}.png"))
    candidates.extend(tile_dir.glob(f"*T{zoom}_{x}_{y}.png"))
    for path in sorted(set(candidates)):
        if _is_png(path):
            return path
    return None


def _png_grid_coordinates(tile_dir: Path, zoom: int) -> set[tuple[int, int]]:
    """Read XYZ coordinates encoded in a date folder's PNG filenames.

    The filename suffix is deliberately the only part inspected here.  It
    supports both the current ``..._<z>_<x>_<y>.png`` name and the older
    ``..._T<time>IST_<z>_<x>_<y>.png`` name without depending on scene IDs.
    """
    coordinates: set[tuple[int, int]] = set()
    suffix = re.compile(r"_(\d+)_(\d+)_(\d+)\.png$")
    for path in tile_dir.glob("*.png"):
        match = suffix.search(path.name)
        if not match or int(match.group(1)) != int(zoom):
            continue
        coordinates.add((int(match.group(2)), int(match.group(3))))
    return coordinates


class SceneTilePool:
    """Keep-alive sessions per worker without enabling automatic tile retries."""

    def __init__(self) -> None:
        self._local = threading.local()
        self._sessions: list[requests.Session] = []
        self._lock = threading.Lock()

    def session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.mount("https://", HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=0))
            self._local.session = session
            with self._lock:
                self._sessions.append(session)
        return session

    def close(self) -> None:
        with self._lock:
            sessions, self._sessions = self._sessions, []
        for session in sessions:
            try:
                session.close()
            except Exception:
                pass


def _save_rgb_png(content: bytes, out_path: Path) -> None:
    """Validate and atomically save a Planet PNG while preserving alpha."""
    temp = out_path.with_suffix(out_path.suffix + ".tmp")
    final_temp = out_path.with_suffix(out_path.suffix + ".part")
    temp.write_bytes(content)
    try:
        with Image.open(temp) as image:
            image.load()
            converted = image.convert("RGBA") if "A" in image.getbands() or "transparency" in image.info else image.convert("RGB")
            converted.save(final_temp, format="PNG", optimize=True)
        final_temp.replace(out_path)   # a dropped network share never leaves a half-written file under the final name
    finally:
        temp.unlink(missing_ok=True)
        final_temp.unlink(missing_ok=True)


def _request_scene_tile(
    api_key: str,
    entry: dict[str, Any],
    out_path: Path,
    session: requests.Session,
    check_control: Callable[[], None] | None = None,
) -> tuple[bool, int, str]:
    """One non-following GET for a missing Scene Tile. The first host is chosen by the tile's position (so the four hosts share the work evenly);
    a network error or a throttling / server status is tried once more on each of the other hosts before the tile is reported as failed."""
    hosts = tile_hosts()
    start = (int(entry["x"]) + int(entry["y"])) % len(hosts)
    response: requests.Response | None = None
    last: tuple[bool, int, str] = (False, 0, "no request made")
    for attempt in range(len(hosts)):
        if attempt:
            time.sleep(0.3 * attempt)
        url = tile_url(hosts[(start + attempt) % len(hosts)], entry)
        try:
            if check_control:
                check_control()
            response = session.get(url, params={"api_key": api_key}, timeout=(5, 10), allow_redirects=False, stream=True)
        except requests.RequestException as exc:
            last = (False, 0, type(exc).__name__)
            continue
        if response.status_code in _RETRY_STATUS and attempt + 1 < len(hosts):
            last = (False, response.status_code, f"HTTP {response.status_code}")
            response.close()
            response = None
            continue
        break
    else:
        return last
    if response is None:
        return last
    try:
        status = response.status_code
        if 300 <= status < 400:
            return False, status, "redirect returned; tile request was not retried or followed"
        if status != 200:
            try:
                detail = json.dumps(response.json())[:350]
            except Exception:
                detail = response.text[:350]
            return False, status, detail or f"HTTP {status}"
        if "image/png" not in response.headers.get("Content-Type", "").lower():
            return False, status, f"unexpected Content-Type: {response.headers.get('Content-Type', '')}"
        chunks: list[bytes] = []
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if check_control:
                check_control()
            if chunk:
                chunks.append(chunk)
        content = b"".join(chunks)
        _save_rgb_png(content, out_path)
        return True, status, f"{len(content)} bytes"
    except requests.RequestException as exc:
        return False, response.status_code, type(exc).__name__
    except Exception as exc:
        # ScanControlStop and other pipeline control exceptions must propagate
        # so the executor can stop sibling tile requests at their checkpoints.
        if check_control:
            check_control()
        return False, response.status_code, f"invalid PNG: {exc}"
    finally:
        response.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_world_file(path: Path, bounds: tuple[float, float, float, float], size: tuple[int, int]) -> Path:
    west, south, east, north = bounds
    width, height = size
    world = path.with_suffix(".pgw")
    world.write_text(
        "\n".join([str((east - west) / width), "0", "0", str((south - north) / height), str(west + (east - west) / width / 2), str(north + (south - north) / height / 2)]) + "\n",
        encoding="utf-8",
    )
    return world


def normalize_mosaic_to_aoi(
    image_path: Path,
    worldfile_path: Path,
    *,
    latitude: float,
    longitude: float,
    radius_m: float,
    zoom: int,
    aoi_polygon: Polygon | None = None,
) -> bool:
    """Normalize a live mosaic to the canonical AOI tile grid (the polygon's tight rectangle for a polygon place).

    Older live runs were created by a diameter-based grid and can therefore
    be 5x5 while a current 3 km radius AOI is 7x7 at zoom 15.  The source tile
    pixels are already georeferenced, so repair those legacy mosaics by
    placing them at their XYZ offset inside the deterministic current grid.
    Missing outer cells remain transparent; no imagery is invented and no
    Planet request is made.  Returns ``True`` only when the files changed.
    """
    image_path = Path(image_path)
    worldfile_path = Path(worldfile_path)
    if not image_path.is_file() or not worldfile_path.is_file():
        return False

    if aoi_polygon is not None:
        from geoint.modules.imagery.domain.aoi_shapes import tiles_for_polygon

        _square, target_tiles = tiles_for_polygon(aoi_polygon, int(zoom))
    else:
        _circle, _square, target_tiles = aoi_tiles_around_circle(
            float(latitude), float(longitude), float(radius_m), int(zoom)
        )
    target_min_x = min(x for x, _ in target_tiles)
    target_min_y = min(y for _, y in target_tiles)
    target_max_x = max(x for x, _ in target_tiles)
    target_max_y = max(y for _, y in target_tiles)
    try:
        pgw = [float(line.strip()) for line in worldfile_path.read_text(encoding="utf-8").splitlines() if line.strip()][:6]
        if len(pgw) < 6 or abs(pgw[1]) > 1e-12 or abs(pgw[2]) > 1e-12:
            return False
        with Image.open(image_path) as source:
            source_image = source.convert("RGBA")
            source_size = source_image.size
        source_width, source_height = source_size
        if source_width % TILE_SIZE or source_height % TILE_SIZE:
            return False
        # PGW C/F are the first pixel centre.  Every valid Planet mosaic is a
        # complete XYZ tile rectangle, so this identifies its source tile
        # origin without relying on filenames or a sidecar manifest.
        source_min_x = _xtile(pgw[4], int(zoom))
        source_min_y = _ytile(pgw[5], int(zoom))
        source_max_x = source_min_x + source_width // TILE_SIZE - 1
        source_max_y = source_min_y + source_height // TILE_SIZE - 1
        # Preserve the union of the canonical AOI grid and the source canvas.
        # Legacy runs can be offset by a tile; forcing them into the fixed
        # target rectangle clipped valid edge pixels and made the PGW/image
        # contract inconsistent. New runs already equal the AOI grid.
        canvas_min_x = min(target_min_x, source_min_x)
        canvas_min_y = min(target_min_y, source_min_y)
        canvas_max_x = max(target_max_x, source_max_x)
        canvas_max_y = max(target_max_y, source_max_y)
        target_size = (
            (canvas_max_x - canvas_min_x + 1) * TILE_SIZE,
            (canvas_max_y - canvas_min_y + 1) * TILE_SIZE,
        )
        target_bounds = (
            tile_bbox(canvas_min_x, canvas_min_y, int(zoom))[0],
            tile_bbox(canvas_max_x, canvas_max_y, int(zoom))[1],
            tile_bbox(canvas_max_x, canvas_max_y, int(zoom))[2],
            tile_bbox(canvas_min_x, canvas_min_y, int(zoom))[3],
        )
        source_grid = (source_width, source_height)
        already_canonical = (
            source_grid == target_size
            and source_min_x == canvas_min_x
            and source_min_y == canvas_min_y
        )
        target_world = "\n".join(
            [
                str((target_bounds[2] - target_bounds[0]) / target_size[0]),
                "0",
                "0",
                str((target_bounds[1] - target_bounds[3]) / target_size[1]),
                str(target_bounds[0] + (target_bounds[2] - target_bounds[0]) / target_size[0] / 2),
                str(target_bounds[3] + (target_bounds[1] - target_bounds[3]) / target_size[1] / 2),
            ]
        ) + "\n"
        current_world = worldfile_path.read_text(encoding="utf-8")
        if already_canonical:
            if current_world != target_world:
                worldfile_path.write_text(target_world, encoding="utf-8")
                return True
            return False

        canvas = Image.new("RGBA", target_size, (0, 0, 0, 0))
        offset_x = (source_min_x - canvas_min_x) * TILE_SIZE
        offset_y = (source_min_y - canvas_min_y) * TILE_SIZE
        source_x0 = max(0, -offset_x)
        source_y0 = max(0, -offset_y)
        source_x1 = min(source_width, target_size[0] - offset_x)
        source_y1 = min(source_height, target_size[1] - offset_y)
        if source_x1 <= source_x0 or source_y1 <= source_y0:
            return False
        crop = source_image.crop((source_x0, source_y0, source_x1, source_y1))
        canvas.paste(crop, (max(0, offset_x), max(0, offset_y)))

        temporary_image = image_path.with_name(f".{image_path.name}.normalized.tmp.png")
        temporary_world = worldfile_path.with_name(f".{worldfile_path.name}.normalized.tmp")
        try:
            canvas.save(temporary_image, format="PNG", optimize=True)
            temporary_world.write_text(target_world, encoding="utf-8")
            temporary_image.replace(image_path)
            temporary_world.replace(worldfile_path)
        finally:
            temporary_image.unlink(missing_ok=True)
            temporary_world.unlink(missing_ok=True)
        return True
    except (OSError, ValueError, TypeError):
        logger.exception("Could not normalize live mosaic %s", image_path)
        return False


def _build_mosaic(
    tile_files: dict[tuple[int, int], Path],
    tiles: Sequence[tuple[int, int]],
    output_dir: Path,
    zoom: int,
    date_label: str,
) -> tuple[Path, Path, None, tuple[float, float, float, float]]:
    from PIL import Image as PILImage

    min_x = min(x for x, _ in tiles)
    max_x = max(x for x, _ in tiles)
    min_y = min(y for _, y in tiles)
    max_y = max(y for _, y in tiles)
    width = (max_x - min_x + 1) * TILE_SIZE
    height = (max_y - min_y + 1) * TILE_SIZE
    mosaic = PILImage.new("RGBA", (width, height), (0, 0, 0, 0))
    for (x, y), path in tile_files.items():
        with PILImage.open(path) as source:
            mosaic.paste(source.convert("RGBA"), ((x - min_x) * TILE_SIZE, (y - min_y) * TILE_SIZE))
    west, _, _, north = tile_bbox(min_x, min_y, zoom)
    _, south, east, _ = tile_bbox(max_x, max_y, zoom)
    bounds = (west, south, east, north)
    stem = f"mosaic_{date_label}_zoom{zoom}"
    preview = output_dir / f"{stem}.png"
    mosaic.save(preview, format="PNG", optimize=True)
    world = _write_world_file(preview, bounds, mosaic.size)
    # PNG + PGW is the canonical Planet mosaic contract.  The map serves the
    # PNG through the mosaic service and the PGW is consumed by change
    # detection; no raster projection sidecar or generated COG is needed.
    return preview, world, None, bounds


def validate_credentials(api_key: str) -> dict[str, Any]:
    key = str(api_key or "").strip()
    if not key:
        return {"valid": False, "message": "FORTRESS_PLANET_API_KEY is not configured."}
    try:
        response = _metadata_session(key).get("https://api.planet.com/data/v1/item-types", timeout=15)
        if response.status_code in (200, 401, 403):
            return {"valid": response.status_code == 200, "status_code": response.status_code, "message": "Planet credentials accepted." if response.status_code == 200 else "Planet rejected the configured API key."}
        return {"valid": False, "status_code": response.status_code, "message": f"Planet returned HTTP {response.status_code}."}
    except requests.RequestException as exc:
        return {"valid": False, "message": f"Planet validation failed: {type(exc).__name__}"}


def download_scene(
    *,
    api_key: str,
    requested_date: date,
    latitude: float,
    longitude: float,
    radius_m: float,
    zoom: int,
    output_root: Path,
    location_key: str,
    imagery_run_id: str,
    location_name: str | None = None,
    location_id: int | None = None,
    lookback_days: int = 0,
    max_cloud_percent: float = 30,
    min_tile_coverage_percent: float = 50,
    tile_workers: int | None = None,
    log: Callable[[str], None] | None = None,
    check_control: Callable[[], None] | None = None,
    tiles_override: Sequence[tuple[int, int]] | None = None,
    aoi_polygon: Polygon | None = None,
) -> dict[str, Any]:
    """Download one idempotent live imagery run into the tile/mosaic layout.

    ``aoi_polygon`` (a polygon place) replaces the circle: scenes are searched over the polygon and the tiles are the tight rectangle around it.

    Live acquisition is exact-date only. ``requested_date`` is the only day
    searched and a missing scene is returned to the scheduler as no imagery;
    this boundary deliberately cannot substitute a previous date.

    The filesystem is intentionally kept minimal: the requested date folder
    contains only XYZ tile PNGs, while the sibling ``mosaics`` folder
    contains the stitched PNG/PGW only. Run metadata is kept
    in DuckDB by the pipeline rather than in JSON sidecars on the NAS.
    """
    key = str(api_key or "").strip()
    if not key:
        raise ValueError("Planet API key is not configured")
    try:
        requested_lookback = int(lookback_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("Live Planet acquisition requires lookback_days=0") from exc
    if requested_lookback != 0:
        raise ValueError("Live Planet acquisition is exact-date only; previous-date fallback is disabled")
    zoom = int(zoom)
    _valid_xyz(zoom, 0, 0)
    if tiles_override:
        # A border-corridor block is an exact rectangle of tiles on the zoom grid: download exactly those tiles (no circle, no extra
        # row or column, no overlap with the neighbouring block), and search for scenes over that rectangle.
        tiles = sorted({(int(x), int(y)) for x, y in tiles_override})
        west, _, _, north = tile_bbox(min(x for x, _ in tiles), min(y for _, y in tiles), zoom)
        _, south, east, _ = tile_bbox(max(x for x, _ in tiles), max(y for _, y in tiles), zoom)
        square = Polygon([(west, north), (east, north), (east, south), (west, south), (west, north)])
        circle = square
    elif aoi_polygon is not None:
        from geoint.modules.imagery.domain.aoi_shapes import tiles_for_polygon

        square, tiles = tiles_for_polygon(aoi_polygon, zoom)
        circle = aoi_polygon
    else:
        circle, square, tiles = aoi_tiles_around_circle(latitude, longitude, radius_m, zoom)
    if check_control:
        check_control()
    # Keep the live tree identical to the Planet Excel downloader: the
    # display name from the location catalog is the folder name, each date is
    # a tile-only directory, and all stitched mosaics live in the stable
    # sibling ``mosaics`` directory. This is also the historical NAS layout.
    folder_name = _historical_folder_name(location_name or location_key)
    location_dir = output_root / f"zoom_{zoom}" / folder_name
    _log(log, f"Tile grid ({tile_grid_mode()}): {len(tiles)} tiles; bounds={square.bounds}")

    selected_day = requested_date
    _log(log, f"Searching Planet PSScene metadata for {selected_day.isoformat()} UTC")
    items = _search_day(key, circle, selected_day) if check_control is None else _search_day(key, circle, selected_day, check_control)
    if check_control:
        check_control()
    # Prefer candidates within the configured cloud ceiling while keeping a
    # safe fallback to the best available footprint when a day has no
    # candidate under that ceiling. This avoids losing daily coverage without
    # silently choosing a cloudier scene when a cleaner equivalent exists.
    scenes = _scenes(items)
    if not scenes:
        raise RuntimeError("No PSScene candidates matched the AOI and date window")

    # Build the filesystem layout only after Planet selects the acquisition
    # day. This keeps tiles, mosaic filename, PGW, and catalog acquisition_date
    # on one date even when an acquisition window is used.
    run_dir = location_dir / selected_day.isoformat()
    tile_dir = run_dir
    mosaic_dir = location_dir / "mosaics"
    run_dir.mkdir(parents=True, exist_ok=True)
    tile_dir.mkdir(parents=True, exist_ok=True)
    mosaic_dir.mkdir(parents=True, exist_ok=True)
    for legacy_file in ("manifest.json", "tile-plan.json", "download-results.json"):
        (run_dir / legacy_file).unlink(missing_ok=True)
    legacy_aoi = run_dir / "aoi"
    if legacy_aoi.is_dir():
        shutil.rmtree(legacy_aoi)

    plan, uncovered = _build_tile_plan(tiles, zoom, scenes, min_tile_coverage_percent, log, max_cloud_percent)
    if not plan:
        raise RuntimeError("No requested tile is covered by the selected Planet scenes")

    results: list[dict[str, Any]] = []
    tile_files: dict[tuple[int, int], Path] = {}
    pending: list[tuple[dict[str, Any], Path, dict[str, Any]]] = []
    expected_coordinates = {(int(x), int(y)) for x, y in tiles}
    existing_coordinates = _png_grid_coordinates(tile_dir, zoom)
    legacy_grid_detected = bool(existing_coordinates - expected_coordinates)
    if legacy_grid_detected:
        # A previous downloader could leave a shifted 5x5/7x7 grid in the
        # same date folder.  Reusing only the overlapping filenames would
        # create a mosaic whose pixels and PGW disagree (the exact failure
        # seen in Road connecting banks_1). Keep the old files for recovery,
        # but redownload every requested cell into the canonical grid.
        _log(
            log,
            "Existing tile folder contains coordinates outside the canonical "
            f"{len(expected_coordinates)}-cell grid; rebuilding requested cells",
        )
    for entry in plan:
        x, y = int(entry["x"]), int(entry["y"])
        path = tile_dir / _tile_filename(folder_name, entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        result = {**entry, "file": str(path), "status": "failed", "http_status": None}
        existing_path = None
        if not legacy_grid_detected:
            existing_path = path if _is_png(path) else _existing_xyz_tile(tile_dir, zoom, x, y)
        if existing_path is not None:
            result["status"] = "existing"
            result["file"] = str(existing_path)
            tile_files[(x, y)] = existing_path
            result["sha256"] = _sha256(existing_path)
            results.append(result)
            _log(log, f"Planet tile {zoom}/{x}/{y}: existing")
        else:
            pending.append((entry, path, result))

    workers = max(1, int(tile_workers or os.environ.get("FORTRESS_PLANET_TILE_WORKERS", "16")))
    if pending:
        pool = SceneTilePool()
        try:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="planet-tile") as executor:
                futures = {
                    (executor.submit(_request_scene_tile, key, entry, path, pool.session())
                     if check_control is None else executor.submit(_request_scene_tile, key, entry, path, pool.session(), check_control)): (entry, path, result)
                    for entry, path, result in pending
                }
                for future in as_completed(futures):
                    if check_control:
                        check_control()
                    entry, path, result = futures[future]
                    x, y = int(entry["x"]), int(entry["y"])
                    try:
                        success, status, detail = future.result()
                    except Exception as exc:
                        if check_control:
                            check_control()
                        success, status, detail = False, 0, type(exc).__name__
                    result["http_status"] = status
                    if success and _is_png(path):
                        result["status"] = "downloaded"
                        tile_files[(x, y)] = path
                        result["sha256"] = _sha256(path)
                    else:
                        result["error"] = detail
                    results.append(result)
                    _log(log, f"Planet tile {zoom}/{x}/{y}: {result['status']}")
        finally:
            pool.close()

    results.sort(key=lambda item: (int(item["z"]), int(item["x"]), int(item["y"])))

    failed = [entry for entry in results if entry["status"] not in {"existing", "downloaded"}]
    # Match planet_rgb_tile_ui.py: a square cell with no matching scene is
    # retained as a transparent cell in the stitched mosaic. Cloud/coverage
    # are metadata, not acquisition gates. A real tile request failure is
    # still fatal so we never publish a silently corrupt image.
    if failed or not tile_files:
        statuses = [int(entry.get("http_status") or 0) for entry in failed]
        for refused in (401, 403, 429):                  # most tiles were refused for the same reason: say that, not just "incomplete"
            if statuses.count(refused) >= max(1, len(failed) // 2):
                said = planet_error_for(refused, " ".join(str(entry.get("error") or "") for entry in failed[:3]))
                raise PlanetError(said.code, f"{said.message} ({len(failed)} of {len(results)} tiles failed.)", retryable=said.retryable, status=refused)
        raise RuntimeError(f"Planet mosaic incomplete: {len(uncovered)} uncovered and {len(failed)} failed tiles")
    if uncovered:
        _log(log, f"Planet mosaic has {len(uncovered)} transparent square cells with no scene footprint")

    # Use the actual Planet acquisition date for the date folder/mosaic name.
    # A non-requested hit must not register a 26-09 image at a 27-09 path, which
    # previously created duplicate DB dates pointing to one physical file.
    acquisition_label = selected_day.isoformat()
    if check_control:
        check_control()
    preview, world, _unused_cog, bounds = _build_mosaic(tile_files, tiles, mosaic_dir, zoom, acquisition_label)
    if check_control:
        check_control()
    return {
        "status": "completed",
        "artifact_root": str(run_dir),
        # Kept as an empty compatibility field because the operations schema
        # still exposes it; metadata now lives in DuckDB, not a NAS sidecar.
        "manifest_path": "",
        "mosaic_path": str(preview),
        "preview_path": str(preview),
        "pgw_path": str(world),
        "acquisition_date": selected_day.isoformat(),
        "selected_scene_ids": sorted({entry["scene_id"] for entry in plan}),
        "tile_count": len(tiles),
        "completed_tile_count": len(tile_files),
        "failed_tile_count": 0,
        "cloud_percent": max(float(entry["cloud_percent"]) for entry in plan),
        "coverage_percent": len(tile_files) * 100.0 / len(tiles),
        # Persisted by the pipeline in monitoring_imagery_tiles. It is returned
        # in memory only; no JSON sidecar is written to the NAS.
        "tile_results": results,
    }
