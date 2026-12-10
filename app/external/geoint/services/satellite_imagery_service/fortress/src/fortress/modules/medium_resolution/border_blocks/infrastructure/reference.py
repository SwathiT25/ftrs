"""The two reference GeoJSON layers and who may change them.

``india_boundary``  the India state/UT outline drawn on every map (full resolution, never simplified);
``border_atlas``    the land borders (one LineString/MultiLineString per neighbour) plus the India mask the corridors are cut with.

Each ships with the module (``fortress/reference/``, read-only) and an administrator may replace it. A replacement is
validated, kept in the operations database (never as a file in a data folder) and can be reverted to the packaged original.
The previous replacement is kept so a mistake can be undone.
"""
from __future__ import annotations

import hashlib
import logging
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import resources
from typing import Any, Optional

from geoint.sdk import host
from fortress import services

from fortress.modules.medium_resolution.border_blocks.application import areas
from fortress.modules.medium_resolution.border_blocks.domain import tiles

LAYERS: dict[str, dict[str, str]] = {
    "india_boundary": {"file": "india_boundary.geojson", "title": "India boundary (map outline)"},
    "border_atlas": {"file": "border_atlas.geojson", "title": "Land borders and India mask (scan corridors)"},
}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024

DDL = """
CREATE TABLE IF NOT EXISTS fortress_reference_layers (
    layer_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    filename VARCHAR,
    sha256 VARCHAR NOT NULL,
    size_bytes BIGINT NOT NULL,
    feature_count INTEGER,
    uploaded_by VARCHAR,
    uploaded_at TIMESTAMP NOT NULL,
    active BOOLEAN NOT NULL DEFAULT FALSE,
    payload VARCHAR NOT NULL,
    PRIMARY KEY (layer_id, version)
)
"""

_ready = False
_lock = threading.Lock()
_cache: dict[str, tuple[str, bytes]] = {}        # layer_id -> (sha256, bytes) of the layer currently served
_models: dict[str, "AtlasModel"] = {}            # sha256 of the atlas -> its tile model
_build_lock = threading.Lock()                   # one build at a time: two requests must not each spend seconds building the same model
_states: dict[str, Any] = {}                     # "atlas sha:boundary sha" -> its state model


def ensure_schema() -> None:
    global _ready
    if _ready:
        return
    host.ops_write(lambda conn: conn.execute(DDL))
    _ready = True


@dataclass(frozen=True)
class LayerInfo:
    layer_id: str
    title: str
    source: str                 # 'packaged' | 'uploaded'
    version: int
    sha256: str
    size_bytes: int
    feature_count: Optional[int]
    filename: Optional[str]
    uploaded_by: Optional[str]
    uploaded_at: Optional[str]

    def public(self) -> dict[str, Any]:
        return {**self.__dict__}


def _check(layer_id: str) -> None:
    if layer_id not in LAYERS:
        raise KeyError(layer_id)


def _packaged_bytes(layer_id: str) -> bytes:
    return resources.files("fortress").joinpath("reference", LAYERS[layer_id]["file"]).read_bytes()


def _feature_count(raw: bytes) -> Optional[int]:
    try:
        return len(json.loads(raw).get("features", []))
    except Exception:  # noqa: BLE001
        return None


_packaged_info: dict[str, LayerInfo] = {}


def _packaged(layer_id: str) -> LayerInfo:
    if layer_id not in _packaged_info:
        raw = _packaged_bytes(layer_id)
        _cache.setdefault(layer_id, (hashlib.sha256(raw).hexdigest(), raw))
        _packaged_info[layer_id] = LayerInfo(layer_id, LAYERS[layer_id]["title"], "packaged", 0, hashlib.sha256(raw).hexdigest(),
                                             len(raw), _feature_count(raw), LAYERS[layer_id]["file"], None, None)
    return _packaged_info[layer_id]


def active_info(layer_id: str) -> LayerInfo:
    _check(layer_id)
    ensure_schema()
    row = host.ops_read(lambda conn: conn.execute(
        "SELECT version, sha256, size_bytes, feature_count, filename, uploaded_by, uploaded_at FROM fortress_reference_layers WHERE layer_id = ? AND active = true",
        [layer_id]).fetchone())
    if not row:
        return _packaged(layer_id)
    return LayerInfo(layer_id, LAYERS[layer_id]["title"], "uploaded", int(row[0]), row[1], int(row[2]), row[3], row[4], row[5],
                     row[6].isoformat(timespec="seconds") if row[6] else None)


def read_active(layer_id: str) -> tuple[LayerInfo, bytes]:
    """The active layer's exact bytes (nothing is simplified or recompressed)."""
    info = active_info(layer_id)
    with _lock:
        hit = _cache.get(layer_id)
        if hit and hit[0] == info.sha256:
            return info, hit[1]
    if info.source == "packaged":
        raw = _packaged_bytes(layer_id)
    else:
        raw = host.ops_read(lambda conn: conn.execute(
            "SELECT payload FROM fortress_reference_layers WHERE layer_id = ? AND version = ?", [layer_id, info.version]).fetchone())[0].encode("utf-8")
    with _lock:
        _cache[layer_id] = (info.sha256, raw)
    return info, raw


def history(layer_id: str) -> list[dict[str, Any]]:
    _check(layer_id)
    ensure_schema()
    rows = host.ops_read(lambda conn: conn.execute(
        "SELECT version, filename, sha256, size_bytes, feature_count, uploaded_by, uploaded_at, active FROM fortress_reference_layers WHERE layer_id = ? ORDER BY version DESC",
        [layer_id]).fetchall())
    return [{"version": r[0], "filename": r[1], "sha256": r[2], "size_bytes": int(r[3]), "feature_count": r[4], "uploaded_by": r[5],
             "uploaded_at": r[6].isoformat(timespec="seconds") if r[6] else None, "active": bool(r[7])} for r in rows]


# ------------------------------------------------------------------------------------------------ validation
def _numbers_ok(coords: Any, depth: int) -> bool:
    if depth == 0:
        return (isinstance(coords, (list, tuple)) and len(coords) >= 2 and all(isinstance(v, (int, float)) for v in coords[:2])
                and -180 <= coords[0] <= 180 and -90 <= coords[1] <= 90)
    return isinstance(coords, list) and bool(coords) and all(_numbers_ok(c, depth - 1) for c in coords)


_DEPTH = {"Point": 0, "MultiPoint": 1, "LineString": 1, "MultiLineString": 2, "Polygon": 2, "MultiPolygon": 3}


def _geometry_ok(geometry: Any, kinds: tuple[str, ...]) -> bool:
    return (isinstance(geometry, dict) and geometry.get("type") in kinds
            and _numbers_ok(geometry.get("coordinates"), _DEPTH[geometry["type"]]))


def validate(layer_id: str, raw: bytes) -> dict[str, Any]:
    """Parse and check an uploaded layer; returns a summary or raises ``ValueError`` with a message an administrator can act on."""
    _check(layer_id)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError(f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("This is not a valid GeoJSON (JSON) file") from exc
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection" or not isinstance(doc.get("features"), list) or not doc["features"]:
        raise ValueError("Expected a GeoJSON FeatureCollection with at least one feature")
    features = doc["features"]
    if layer_id == "india_boundary":
        bad = next((i for i, f in enumerate(features) if not isinstance(f, dict) or not _geometry_ok(f.get("geometry"), ("Polygon", "MultiPolygon", "LineString", "MultiLineString"))), None)
        if bad is not None:
            raise ValueError(f"Feature {bad + 1} has no valid polygon or line geometry in longitude/latitude (WGS84)")
        return {"features": len(features)}
    borders, masks = [], []
    for i, f in enumerate(features):
        props = (f.get("properties") or {}) if isinstance(f, dict) else {}
        role = props.get("DATA_ROLE")
        if role == "country_border":
            code = str(props.get("CODE") or "").strip()
            if not code or len(code) > 8 or not code.replace("_", "").isalnum():
                raise ValueError(f"Border feature {i + 1} needs a short CODE such as PAK")
            if not props.get("COUNTRY"):
                raise ValueError(f"Border {code} needs a COUNTRY name")
            if not _geometry_ok(f.get("geometry"), ("LineString", "MultiLineString")):
                raise ValueError(f"Border {code} must be a LineString or MultiLineString in longitude/latitude (WGS84)")
            borders.append(code)
        elif role == "india_mask":
            if not _geometry_ok(f.get("geometry"), ("Polygon", "MultiPolygon")):
                raise ValueError("The india_mask feature must be a Polygon or MultiPolygon in longitude/latitude (WGS84)")
            masks.append(i)
    if not borders:
        raise ValueError('No border features: each border needs properties DATA_ROLE = "country_border", CODE and COUNTRY')
    if len(set(borders)) != len(borders):
        raise ValueError("Two borders share the same CODE")
    if len(masks) != 1:
        raise ValueError('Exactly one feature with DATA_ROLE = "india_mask" (the India outline) is required')
    return {"features": len(features), "borders": borders}


def save_upload(layer_id: str, raw: bytes, filename: str, actor: str) -> LayerInfo:
    summary = validate(layer_id, raw)
    sha = hashlib.sha256(raw).hexdigest()
    ensure_schema()
    text = raw.decode("utf-8")
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> None:
        version = int(conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM fortress_reference_layers WHERE layer_id = ?", [layer_id]).fetchone()[0])
        conn.execute("UPDATE fortress_reference_layers SET active = false WHERE layer_id = ?", [layer_id])
        conn.execute("INSERT INTO fortress_reference_layers VALUES (?, ?, ?, ?, ?, ?, ?, ?, true, ?)",
                     [layer_id, version, filename[:200], sha, len(raw), summary["features"], actor, now, text])
        # keep only the active version and the one before it
        conn.execute("DELETE FROM fortress_reference_layers WHERE layer_id = ? AND version < ?", [layer_id, version - 1])
        services.audit(conn, "reference.replace", "reference_layer", layer_id, {"version": version, "filename": filename[:200], "sha256": sha, "bytes": len(raw)})

    host.ops_write(write)
    with _lock:
        _cache.pop(layer_id, None)
    return active_info(layer_id)


def restore(layer_id: str, version: Optional[int], actor: str) -> LayerInfo:
    """Make ``version`` active again, or the packaged original when ``version`` is ``None``."""
    _check(layer_id)
    ensure_schema()

    def write(conn: Any) -> None:
        if version is not None:
            if not conn.execute("SELECT 1 FROM fortress_reference_layers WHERE layer_id = ? AND version = ?", [layer_id, version]).fetchone():
                raise KeyError(version)
        conn.execute("UPDATE fortress_reference_layers SET active = false WHERE layer_id = ?", [layer_id])
        if version is not None:
            conn.execute("UPDATE fortress_reference_layers SET active = true WHERE layer_id = ? AND version = ?", [layer_id, version])
        services.audit(conn, "reference.restore", "reference_layer", layer_id, {"version": version if version is not None else "packaged"})

    host.ops_write(write)
    with _lock:
        _cache.pop(layer_id, None)
    return active_info(layer_id)


# ------------------------------------------------------------------------------------------------ the tile model
@dataclass
class AtlasModel:
    sha256: str
    names: dict[str, str]                      # CODE -> country name
    centers: dict[str, tiles.Runs]             # CODE -> border tiles
    scan: tiles.Runs                           # India mask scanlines
    lines: dict[str, dict[str, Any]]           # CODE -> geometry (for drawing)
    props: dict[str, dict[str, Any]]           # CODE -> the feature's properties (BORDER, COUNTRY ...)
    order: dict[str, dict[tuple[int, int], int]] = field(default_factory=dict)      # CODE -> border tile -> position when walking along the line


def atlas_model() -> AtlasModel:
    """The tile model of the active border atlas (built once per atlas version; a few seconds)."""
    info, raw = read_active("border_atlas")
    with _lock:
        model = _models.get(info.sha256)
    if model:
        return model
    with _build_lock:
        with _lock:
            model = _models.get(info.sha256)
        if model:
            return model
        return _build_atlas(info, raw)


def _build_atlas(info: LayerInfo, raw: bytes) -> AtlasModel:
    doc = json.loads(raw)
    names, centers, lines, props, order, mask = {}, {}, {}, {}, {}, None
    for f in doc["features"]:
        role = (f.get("properties") or {}).get("DATA_ROLE")
        if role == "country_border":
            code = str(f["properties"]["CODE"]).strip()
            names[code] = str(f["properties"].get("COUNTRY") or code)
            walk = tiles.border_tile_walk(f["geometry"])
            order[code] = {tile: i for i, tile in enumerate(walk)}
            centers[code] = tiles.tiles_to_runs(walk)
            lines[code] = f["geometry"]
            props[code] = dict(f["properties"])
        elif role == "india_mask":
            mask = f["geometry"]
    model = AtlasModel(info.sha256, names, centers, tiles.india_scanlines(mask), lines, props, order)
    with _lock:
        _models.clear()          # only the active atlas is worth keeping in memory
        _models[info.sha256] = model
    return model


def state_model() -> areas.StateModel:
    """Which border tiles belong to which Indian state (built once per atlas + boundary pair; the first call takes a few seconds)."""
    atlas = atlas_model()
    info, raw = read_active("india_boundary")
    key = f"{atlas.sha256}:{info.sha256}"
    with _lock:
        hit = _states.get(key)
    if hit:
        return hit
    with _build_lock:
        with _lock:
            hit = _states.get(key)
        if hit:
            return hit
        model = areas.build_state_model(json.loads(raw), atlas.centers)
        with _lock:
            _states.clear()
            _states[key] = model
        return model


def warm_in_background() -> None:
    """Build the border and state models once at start-up (a few seconds) so the first administrator to open the border map does not wait."""
    def work() -> None:
        try:
            atlas_model()
            state_model()
        except Exception:  # noqa: BLE001 - only a head start: the first request builds them if this could not
            logging.getLogger(__name__).warning("Could not warm the border models at start-up", exc_info=True)

    threading.Thread(target=work, name="border-model-warmup", daemon=True).start()
