"""Tile & JSON retrieval across local rendered-tile cache, PostGIS, and upstream GeoCast."""
from __future__ import annotations

import base64
import json
import threading
from collections import OrderedDict
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config, db_tiles

# Minimal 1x1 fully-transparent PNG returned when a tile is outside forecast bounds or not yet ingested.
TRANSPARENT_PNG_1X1: bytes = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

class _LruBytes:
    """Bounded least-recently-used cache (the old one emptied itself completely when full, so a busy hour kept re-rendering the same tiles)."""

    def __init__(self, limit: int):
        self.limit = limit
        self._d: "OrderedDict[Any, bytes]" = OrderedDict()
        self._lock = threading.Lock()

    def __contains__(self, key: Any) -> bool:
        with self._lock:
            return key in self._d

    def __getitem__(self, key: Any) -> bytes:
        with self._lock:
            self._d.move_to_end(key)
            return self._d[key]

    def __setitem__(self, key: Any, value: bytes) -> None:
        with self._lock:
            self._d[key] = value
            self._d.move_to_end(key)
            while len(self._d) > self.limit:
                self._d.popitem(last=False)

    def get(self, key: Any) -> "bytes | None":
        with self._lock:
            v = self._d.get(key)
            if v is not None:
                self._d.move_to_end(key)
            return v

    def __len__(self) -> int:
        return len(self._d)

    def clear(self) -> None:
        with self._lock:
            self._d.clear()


_MEM_CACHE_MAX = 3000
_MEM_TILE_CACHE = _LruBytes(_MEM_CACHE_MAX)


def read_tile_png(
    *,
    layer: str,
    time_str: str,
    z: int,
    x: int,
    y: int,
    profile: str = "global",
    model: str = "gfs",
) -> tuple[bytes, str]:
    """Return (png_bytes, cache_status_header) without raising on missing/unconfigured storage."""
    clean_time = time_str[:13]
    cache_key = (model, profile, layer, clean_time, z, x, y)
    hit = _MEM_TILE_CACHE.get(cache_key)
    if hit is not None:
        return hit, "MEM-HIT"

    tiles_root = config.rendered_tiles_dir()
    if tiles_root is not None:
        disk_path = tiles_root / model / profile / layer / clean_time / f"{z}_{x}_{y}.png"
        if disk_path.is_file():
            try:
                data = disk_path.read_bytes()
                _MEM_TILE_CACHE[cache_key] = data
                return data, "DISK-HIT"
            except OSError:
                pass

    if db_tiles.configured():
        data = db_tiles.render_tile(layer=layer, z=z, x=x, y=y, time_str=clean_time, profile=profile, model=model)
        if data:
            _MEM_TILE_CACHE[cache_key] = data
            return data, "DB-HIT"

    upstream = config.upstream_url()
    if upstream:
        url = f"{upstream}/v1/tiles/{profile}/{layer}/{clean_time}/{z}/{x}/{y}.png?model={urllib.parse.quote(model)}"
        req = urllib.request.Request(url, headers={"Accept": "image/png"})
        try:
            with urllib.request.urlopen(req, timeout=25.0) as resp:  # noqa: S310
                if resp.status == 200:
                    data = resp.read()
                    _MEM_TILE_CACHE[cache_key] = data
                    return data, "UPSTREAM-HIT"
        except (urllib.error.URLError, TimeoutError, OSError):
            pass

    return TRANSPARENT_PNG_1X1, "EMPTY"


_WIND_UV_CACHE: dict[str, bytes] = {}


def read_wind_uv_png(time_str: str, model: str = "gfs") -> tuple[bytes, str]:
    """Fetch encoded R=u, G=v wind texture PNG from DB, upstream, or cache."""
    clean_time = time_str[:13]
    cache_key = f"{model}:{clean_time}"
    if cache_key in _WIND_UV_CACHE:
        return _WIND_UV_CACHE[cache_key], "MEM-HIT"
    if db_tiles.configured():
        data = db_tiles.wind_uv_png(time_str=clean_time, model=model, profile="global")
        if data:
            if len(_WIND_UV_CACHE) >= 24:
                _WIND_UV_CACHE.clear()
            _WIND_UV_CACHE[cache_key] = data
            return data, "DB-HIT"
    upstream = config.upstream_url()
    if upstream:
        url = f"{upstream}/v1/wind/global/{clean_time}/uv.png?model={urllib.parse.quote(model)}"
        req = urllib.request.Request(url, headers={"Accept": "image/png"})
        try:
            with urllib.request.urlopen(req, timeout=25.0) as resp:  # noqa: S310
                if resp.status == 200:
                    data = resp.read()
                    if len(_WIND_UV_CACHE) >= 24:
                        _WIND_UV_CACHE.clear()
                    _WIND_UV_CACHE[cache_key] = data
                    return data, "UPSTREAM-HIT"
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
    return TRANSPARENT_PNG_1X1, "EMPTY"


def fetch_upstream_json(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any] | None:
    """Fetch JSON from configured upstream GeoCast server, returning None when unavailable."""
    upstream = config.upstream_url()
    if not upstream:
        return None
    qs = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = f"{upstream}{path}?{qs}" if qs else f"{upstream}{path}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None
    return None
