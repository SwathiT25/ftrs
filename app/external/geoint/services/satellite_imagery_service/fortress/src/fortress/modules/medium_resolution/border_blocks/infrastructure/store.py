"""Scan operations: a named set of scan targets an administrator can run (in batches) whenever they choose.

kind ``border``       corridor blocks along chosen borders (one block = one scan target, source ``border``);
kind ``region``       blocks covering an area the administrator defines (rectangle, circle or polygon);
kind ``predefined``   chosen locations from the monitored list;
kind ``coordinates``  new points typed or pasted by the administrator (each becomes a monitored location).

Border and region targets are only *planned* when the operation is made (a few rows, instant); their scan locations are created the
first time a batch is queued, so even thousands of targets never make the administrator wait.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from geoint.sdk import host
from fortress import services

from fortress.modules.medium_resolution.border_blocks.application import areas, planner
from fortress.modules.medium_resolution.border_blocks.infrastructure import reference
from fortress.modules.medium_resolution.border_blocks.domain import tiles

KINDS = ("border", "region", "predefined", "coordinates")
BLOCK_KINDS = ("border", "region")
MAX_TARGETS = 10_000                # one operation; more means a narrower corridor/region or larger targets
MAX_BATCH = 500
MAX_SIDE_TILES = 500                # tiles on each side of a border (a 500-tile corridor is roughly 500 km wide)
BORDER_ID_BASE = 1_000_000_000      # block-target location ids live far above the monitored list's ids
_CHUNK = 1000

DDL = (
    """CREATE TABLE IF NOT EXISTS fortress_operations (
        operation_id VARCHAR PRIMARY KEY,
        name VARCHAR NOT NULL,
        kind VARCHAR NOT NULL,
        params_json VARCHAR NOT NULL,
        status VARCHAR NOT NULL DEFAULT 'active',
        created_by VARCHAR,
        created_at TIMESTAMP NOT NULL,
        updated_at TIMESTAMP NOT NULL,
        last_run_at TIMESTAMP,
        last_run_id VARCHAR
    )""",
    "ALTER TABLE fortress_operations ADD COLUMN IF NOT EXISTS auto_enabled BOOLEAN DEFAULT false",
    "ALTER TABLE fortress_operations ADD COLUMN IF NOT EXISTS auto_batch INTEGER DEFAULT 100",
    "ALTER TABLE fortress_operations ADD COLUMN IF NOT EXISTS auto_frequency VARCHAR DEFAULT 'daily'",
    "ALTER TABLE fortress_operations ADD COLUMN IF NOT EXISTS auto_weekdays VARCHAR DEFAULT '0,1,2,3,4,5,6'",
    "ALTER TABLE fortress_operations ADD COLUMN IF NOT EXISTS auto_monthday INTEGER DEFAULT 1",
    """CREATE TABLE IF NOT EXISTS fortress_operation_targets (
        operation_id VARCHAR NOT NULL,
        location_id INTEGER NOT NULL,
        seq INTEGER NOT NULL,
        label VARCHAR,
        border_code VARCHAR,
        tile_count INTEGER,
        last_queued_at TIMESTAMP,
        PRIMARY KEY (operation_id, location_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fortress_border_blocks (
        block_key VARCHAR PRIMARY KEY,
        location_id INTEGER NOT NULL UNIQUE
    )""",
    "ALTER TABLE fortress_border_blocks ADD COLUMN IF NOT EXISTS blk_t INTEGER",
    "ALTER TABLE fortress_border_blocks ADD COLUMN IF NOT EXISTS blk_x INTEGER",
    "ALTER TABLE fortress_border_blocks ADD COLUMN IF NOT EXISTS blk_y INTEGER",
    # The exact corridor tiles of each block of an operation (runs of one row): a scan downloads these tiles and no others.
    """CREATE TABLE IF NOT EXISTS fortress_operation_tile_runs (
        operation_id VARCHAR NOT NULL,
        location_id INTEGER NOT NULL,
        y INTEGER NOT NULL,
        x_first INTEGER NOT NULL,
        x_last INTEGER NOT NULL
    )""",
)
logger = logging.getLogger(__name__)
_ready = False


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ensure_schema() -> None:
    global _ready
    if _ready:
        return

    def write(conn: Any) -> None:
        for statement in DDL:
            conn.execute(statement)
        # blocks made before block coordinates were stored: read them back from the key ("B6:3816:2182")
        for key, location_id in conn.execute("SELECT block_key, location_id FROM fortress_border_blocks WHERE blk_t IS NULL").fetchall():
            try:
                bt, bx, by = (int(p.lstrip("B")) for p in str(key).split(":"))
                conn.execute("UPDATE fortress_border_blocks SET blk_t = ?, blk_x = ?, blk_y = ? WHERE location_id = ?", [bt, bx, by, location_id])
            except ValueError:
                continue

    host.ops_write(write)
    _purge_catalog()
    reference.ensure_schema()
    _ready = True


_backfill_started = False


def _start_cloud_backfill() -> None:
    """Store the cloud outlines of older border results in the background: hundreds of results are read from disk, which must not hold up the start of the app."""
    global _backfill_started
    if _backfill_started:
        return
    _backfill_started = True

    def run() -> None:
        try:
            host.backfill_border_clouds()
        except Exception:  # noqa: BLE001
            logger.exception("Border cloud outlines were not backfilled")

    threading.Thread(target=run, name="border-cloud-backfill", daemon=True).start()


def _purge_catalog() -> None:
    """Older versions registered border blocks as places in the shared catalog (map pins, Mosaic Timeline): take them out; they are scan targets only."""
    try:
        from fortress.modules.imagery.mosaics import catalog

        removed = catalog.purge_border_blocks()
        if any(removed.values()):
            logger.info("Removed border blocks from the shared catalog: %s", removed)
    except Exception:  # noqa: BLE001 - the catalog may not exist yet (first start); the next start tries again
        logger.debug("Border blocks were not purged from the catalog", exc_info=True)
    try:
        host.ops_write(lambda conn: conn.execute("UPDATE monitoring_imagery_runs SET mosaic_id = NULL WHERE location_id >= ? AND mosaic_id IS NOT NULL", [BORDER_ID_BASE]))
    except Exception:  # noqa: BLE001
        logger.debug("Border imagery rows were not cleared", exc_info=True)
    try:
        done = host.ops_write(lambda conn: services.migrate_picture_layout(conn))
        if done and done.get("folders"):
            logger.info("Picture folders moved into the places/ and borders/ layout: %s", done)
    except Exception:  # noqa: BLE001 - the pictures stay where they are; the next start tries again
        logger.exception("Picture folders were not restructured")
    try:
        host.ops_write(host.ensure_canonical_locations)
    except Exception:  # noqa: BLE001 - the chatbot sees them after the next start
        logger.exception("Screen-added places were not copied to the canonical locations table")
    try:
        host.ops_write(lambda conn: services.restore_ui_places(conn))
    except Exception:  # noqa: BLE001
        logger.debug("Screen-added places were not checked", exc_info=True)
    _start_cloud_backfill()


class OperationError(ValueError):
    """A request the administrator can fix; the message is shown as is."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------------------------------------ planning
def _clean_segment(segment: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The two clicked points of a segment as plain numbers (lat/lon, inside the map), or ``None``."""
    if not segment:
        return None
    try:
        out = {"a": {"lat": float(segment["a"]["lat"]), "lon": float(segment["a"]["lon"])}, "b": {"lat": float(segment["b"]["lat"]), "lon": float(segment["b"]["lon"])}}
    except (KeyError, TypeError, ValueError) as exc:
        raise OperationError("Pick two points on the map") from exc
    if not all(-90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180 for p in out.values()):
        raise OperationError("The points must be inside the map")
    if segment.get("code"):
        out["code"] = str(segment["code"]).strip().upper()
    return out


def resolve_scope(codes: Optional[list[str]], states: Optional[list[str]] = None, segment: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Which border tiles a scan covers: whole borders (``codes``), those borders inside chosen states, or the stretch between two points.

    Returns ``codes`` (borders that really have tiles), ``centers`` (border tiles per code), ``order`` (position along the border per
    tile), ``names``, and for the two narrower scopes the ``states`` / ``segment`` that were applied (echoed back to the screen)."""
    model = reference.atlas_model()
    segment, wanted_states = _clean_segment(segment), [areas.state_key(s) for s in (states or []) if str(s).strip()]
    if segment and wanted_states:
        raise OperationError("Choose states or two points, not both")
    try:
        if segment:
            stretch = areas.stretch_between(model.lines, (segment["a"]["lat"], segment["a"]["lon"]), (segment["b"]["lat"], segment["b"]["lon"]), segment.get("code"))
            walk = tiles.border_tile_walk(stretch.geometry())
            return {"codes": [stretch.code], "centers": {stretch.code: tiles.tiles_to_runs(walk)}, "order": {stretch.code: {t: i for i, t in enumerate(walk)}},
                    "names": model.names, "states": [], "segment": {**stretch.public(), "country": model.names.get(stretch.code, stretch.code)}, "state_names": {}, "stretch": stretch.geometry()}
        chosen_codes = planner.parse_codes(codes, model.centers)
        if not wanted_states:
            return {"codes": chosen_codes, "centers": {c: model.centers[c] for c in chosen_codes}, "order": model.order, "names": model.names, "states": [], "segment": None, "state_names": {}}
        found = reference.state_model()
        choices = [areas.parse_state_choice(e) for e in states or [] if str(e).strip()]
        unknown = sorted({k for k, _ in choices if k not in found.runs})
        if unknown:
            raise OperationError("No border to scan in: " + ", ".join(k.title() for k in unknown) + ". Only states that touch a land border can be chosen.")
        centers: dict[str, list[tiles.Runs]] = {}
        for key, code in choices:
            if code:                                               # a state + country pair, e.g. Arunachal Pradesh with China
                if code not in found.runs[key]:
                    raise OperationError(f"{found.names[key]} has no border with {model.names.get(code, code)}")
                centers.setdefault(code, []).append(found.runs[key][code])
            else:                                                  # every border of the state, narrowed by the chosen countries
                for c, part in found.runs[key].items():
                    if c in chosen_codes:
                        centers.setdefault(c, []).append(part)
        if not centers:
            raise OperationError(f"{', '.join(found.names[k] for k, _ in choices)} has no border with {', '.join(model.names[c] for c in chosen_codes)}")
        merged = {c: tiles.runs_union(parts) for c, parts in centers.items()}
        merged = {c: merged[c] for c in model.centers if c in merged}                   # atlas order
        order = {c: {t: model.order[c][t] for t in _run_tiles(r) if t in model.order[c]} for c, r in merged.items()}
        wanted = sorted({k if not c else f"{k}:{c}" for k, c in choices})
        return {"codes": list(merged), "centers": merged, "order": order, "names": model.names, "states": wanted, "segment": None,
                "state_names": {k: found.names[k] for k, _ in choices}}
    except (ValueError, areas.AreaError) as exc:
        if isinstance(exc, OperationError):
            raise
        raise OperationError(str(exc)) from exc


def _run_tiles(runs: tiles.Runs) -> Iterable[tuple[int, int]]:
    return ((x, y) for y, intervals in runs.items() for a, b in intervals for x in range(a, b + 1))


def border_states() -> dict[str, Any]:
    """The Indian states that touch a land border, with their border tiles per neighbour (for choosing a state-wise scan)."""
    model = reference.atlas_model()
    return {"states": reference.state_model().listing(model.names)}


def plan_border(codes: Optional[list[str]], india_n: int, foreign_n: int, block_tiles: int, states: Optional[list[str]] = None, segment: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Counts for a border corridor without creating anything (the dry run an administrator checks first)."""
    if not (0 <= india_n <= MAX_SIDE_TILES and 0 <= foreign_n <= MAX_SIDE_TILES):
        raise OperationError(f"Tiles on each side must be between 0 and {MAX_SIDE_TILES}")
    scope = resolve_scope(codes, states, segment)
    try:
        chosen = tiles.corridors(scope["centers"], reference.atlas_model().scan, india_n, foreign_n)
        blocks = planner.plan_blocks(chosen, block_tiles, scope["order"])
    except ValueError as exc:
        raise OperationError(str(exc)) from exc
    summary = tiles.summarise(chosen)
    for entry in summary["borders"]:
        entry["country"] = scope["names"].get(entry["code"], entry["code"])
    scanned = len(blocks) * block_tiles * block_tiles
    return {"codes": scope["codes"], "states": scope["states"], "state_names": scope["state_names"], "segment": scope["segment"], "india_n": india_n, "foreign_n": foreign_n, "block_tiles": block_tiles,
            **summary, "targets": len(blocks), "scanned_tiles": scanned, "target_area_km2": _blocks_area_km2(blocks, block_tiles), "too_many": len(blocks) > MAX_TARGETS, "max_targets": MAX_TARGETS,
            "_blocks": blocks, "_chosen": chosen}


def _blocks_area_km2(blocks: list[planner.Block], block_tiles: int) -> float:
    """Ground area the scan targets really cover (a target is a full square, so it is larger than the corridor strip itself)."""
    rows: tiles.Runs = {}
    for b in blocks:
        for r in range(block_tiles):
            rows.setdefault(b.by * block_tiles + r, []).append([b.bx * block_tiles, (b.bx + 1) * block_tiles - 1])
    return round(tiles.runs_area_km2(tiles.runs_union([rows])), 1)


def plan_region(shape: dict[str, Any], block_tiles: int) -> dict[str, Any]:
    """Counts for a region without creating anything."""
    try:
        blocks = planner.plan_region(shape, block_tiles)
    except (ValueError, KeyError, TypeError) as exc:
        raise OperationError(str(exc) if isinstance(exc, ValueError) else "Fill in every value of the region") from exc
    rows: tiles.Runs = {}
    for b in blocks:
        for r in range(block_tiles):
            rows.setdefault(b.by * block_tiles + r, []).append([b.bx * block_tiles, (b.bx + 1) * block_tiles - 1])
    area = round(tiles.runs_area_km2(rows), 1)
    return {"shape": shape, "block_tiles": block_tiles, "targets": len(blocks), "tiles": len(blocks) * block_tiles * block_tiles, "area_km2": area,
            "too_many": len(blocks) > MAX_TARGETS, "max_targets": MAX_TARGETS, "_blocks": blocks}


def public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def border_names() -> dict[str, str]:
    """Country name of every border code."""
    return dict(reference.atlas_model().names)


def border_overview() -> dict[str, Any]:
    model = reference.atlas_model()
    return {"borders": [{"code": c, "country": model.names[c], "border_tiles": tiles.runs_count(model.centers[c])} for c in model.centers],
            "zoom": tiles.ZOOM, "block_tiles": planner.DEFAULT_BLOCK_TILES,
            "limits": {"side_tiles": MAX_SIDE_TILES, "block_tiles": [planner.MIN_BLOCK_TILES, planner.MAX_BLOCK_TILES], "max_targets": MAX_TARGETS}}


# ------------------------------------------------------------------------------------------------ blocks
def _label(block: planner.Block, block_tiles: int) -> str:
    return f"{'Area' if block.codes[0] == 'REG' else 'Border ' + block.codes[0]} B{block_tiles} {block.bx:05d}-{block.by:05d}"


def _assign_blocks(conn: Any, blocks: list[planner.Block], block_tiles: int) -> list[tuple[int, planner.Block, str]]:
    """The location id of every block (new blocks get the next free id). Nothing is created beyond a row per block."""
    keys = [f"B{block_tiles}:{b.bx}:{b.by}" for b in blocks]
    have: dict[str, int] = {}
    for start in range(0, len(keys), _CHUNK):
        for key, location_id in conn.execute("SELECT block_key, location_id FROM fortress_border_blocks WHERE block_key IN (SELECT UNNEST(?::VARCHAR[]))", [keys[start:start + _CHUNK]]).fetchall():
            have[key] = int(location_id)
    next_id = int(conn.execute("SELECT COALESCE(MAX(location_id), ?) FROM fortress_border_blocks", [BORDER_ID_BASE]).fetchone()[0])
    fresh = []
    for key, block in zip(keys, blocks):
        if key not in have:
            next_id += 1
            have[key] = next_id
            fresh.append([key, next_id, block_tiles, block.bx, block.by])
    if fresh:
        conn.executemany("INSERT INTO fortress_border_blocks (block_key, location_id, blk_t, blk_x, blk_y) VALUES (?, ?, ?, ?, ?)", fresh)
    return [(have[key], block, _label(block, block_tiles)) for key, block in zip(keys, blocks)]


def _save_tile_runs(conn: Any, op_id: str, assigned: list[tuple[int, planner.Block, str]], chosen: dict[str, tiles.Corridor], block_tiles: int) -> int:
    """Store the exact corridor tiles of each block of the operation (replacing earlier ones); returns the number of tiles."""
    per_block = planner.block_tile_runs(chosen, block_tiles)
    conn.execute("DELETE FROM fortress_operation_tile_runs WHERE operation_id = ?", [op_id])
    rows = [[op_id, location_id, y, a, b] for location_id, block, _ in assigned for y, a, b in per_block.get((block.bx, block.by), [])]
    for start in range(0, len(rows), _CHUNK * 5):
        conn.executemany("INSERT INTO fortress_operation_tile_runs VALUES (?, ?, ?, ?, ?)", rows[start:start + _CHUNK * 5])
    return sum(r[4] - r[3] + 1 for r in rows)


def ensure_tile_runs(op: dict[str, Any]) -> None:
    """Make sure a border operation knows its exact tiles (older operations were made before they were stored): rebuilt from its corridor."""
    if op["kind"] != "border":
        return
    have = host.ops_read(lambda conn: conn.execute("SELECT COUNT(*) FROM fortress_operation_tile_runs WHERE operation_id = ?", [op["operation_id"]]).fetchone()[0])
    if have:
        return
    p = op["params"]
    plan = plan_border(p.get("codes"), int(p.get("india_n", 1)), int(p.get("foreign_n", 1)), int(p.get("block_tiles", planner.DEFAULT_BLOCK_TILES)), p.get("states"), p.get("segment"))

    def write(conn: Any) -> None:
        keys = {f"B{plan['block_tiles']}:{b.bx}:{b.by}": b for b in plan["_blocks"]}
        ids = {str(k): int(i) for k, i in conn.execute("SELECT block_key, location_id FROM fortress_border_blocks WHERE block_key IN (SELECT UNNEST(?::VARCHAR[]))", [list(keys)]).fetchall()}
        assigned = [(ids[k], b, "") for k, b in keys.items() if k in ids]
        _save_tile_runs(conn, op["operation_id"], assigned, plan["_chosen"], plan["block_tiles"])

    host.ops_write(write)


def _insert_targets(conn: Any, op_id: str, assigned: list[tuple[int, planner.Block, str]], keep: Optional[dict[int, Any]] = None) -> None:
    rows = [[op_id, location_id, seq, label, block.codes[0], block.tiles, (keep or {}).get(location_id)] for seq, (location_id, block, label) in enumerate(assigned)]
    for start in range(0, len(rows), _CHUNK):
        conn.executemany("INSERT INTO fortress_operation_targets VALUES (?, ?, ?, ?, ?, ?, ?)", rows[start:start + _CHUNK])


def _materialise(conn: Any, ids: list[int]) -> None:
    """Make sure the chosen block targets exist as scan locations (areas of interest) before they are queued."""
    rows = []
    for location_id, bt, bx, by in conn.execute("SELECT location_id, blk_t, blk_x, blk_y FROM fortress_border_blocks WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [ids]).fetchall():
        lat, lon, radius = planner.block_area(int(bx), int(by), int(bt))
        label = conn.execute("SELECT label FROM fortress_operation_targets WHERE location_id = ? LIMIT 1", [location_id]).fetchone()
        rows.append((int(location_id), str(label[0]) if label else f"Block {location_id}", lat, lon, float(radius)))
    services.ensure_scan_locations(conn, rows, "border")


# ------------------------------------------------------------------------------------------------ creating
def _row(r: Any) -> dict[str, Any]:
    keys = ("operation_id", "name", "kind", "params", "status", "created_by", "created_at", "updated_at", "last_run_at", "last_run_id", "auto_enabled", "auto_batch")
    d = dict(zip(keys, r))
    d["params"] = json.loads(d["params"])
    d["auto_enabled"] = bool(d["auto_enabled"])
    d["auto_batch"] = int(d["auto_batch"] or 100)
    for k in ("created_at", "updated_at", "last_run_at"):
        d[k] = d[k].isoformat(timespec="seconds") if d[k] else None
    return d


def _insert_operation(conn: Any, op_id: str, name: str, kind: str, params: dict[str, Any], actor: str) -> None:
    now = _now()
    conn.execute("INSERT INTO fortress_operations (operation_id, name, kind, params_json, status, created_by, created_at, updated_at, auto_enabled, auto_batch) VALUES (?, ?, ?, ?, 'active', ?, ?, ?, false, 100)",
                 [op_id, name, kind, json.dumps(params), actor, now, now])


def _check_name(conn: Any, name: str, own: Optional[str] = None) -> str:
    name = " ".join(str(name or "").split())
    if len(name) < 2 or len(name) > 120:
        raise OperationError("Give the operation a name (2-120 characters)")
    if conn.execute("SELECT 1 FROM fortress_operations WHERE lower(name) = lower(?) AND operation_id <> ?", [name, own or ""]).fetchone():
        raise OperationError("An operation with this name already exists", 409)
    return name


def _create_block_operation(name: str, kind: str, params: dict[str, Any], blocks: list[planner.Block], block_tiles: int, actor: str, chosen: Optional[dict[str, tiles.Corridor]] = None) -> dict[str, Any]:
    ensure_schema()
    if not blocks:
        raise OperationError("This area contains no tiles")
    if len(blocks) > MAX_TARGETS:
        raise OperationError(f"That needs {len(blocks):,} scan targets (the limit is {MAX_TARGETS:,}). Choose a smaller area or a larger target size.")
    clean = host.ops_read(lambda conn: _check_name(conn, name))
    op_id = str(uuid.uuid4())

    def write(conn: Any) -> None:
        _insert_operation(conn, op_id, clean, kind, params, actor)
        assigned = _assign_blocks(conn, blocks, block_tiles)
        _insert_targets(conn, op_id, assigned)
        if chosen:
            params["exact_tiles"] = _save_tile_runs(conn, op_id, assigned, chosen, block_tiles)
            conn.execute("UPDATE fortress_operations SET params_json = ? WHERE operation_id = ?", [json.dumps(params), op_id])
        services.audit(conn, "operation.create", "operation", op_id, {"name": clean, "kind": kind, **{k: v for k, v in params.items() if k != "shape"}, "targets": len(blocks)})

    host.ops_write(write)
    return get(op_id)


def _border_params(plan: dict[str, Any]) -> dict[str, Any]:
    """What an operation remembers of its corridor (``states`` / ``segment`` only when it is narrowed to them, so older operations read the same)."""
    params: dict[str, Any] = {"codes": plan["codes"], "india_n": plan["india_n"], "foreign_n": plan["foreign_n"], "block_tiles": plan["block_tiles"]}
    if plan["states"]:
        params["states"] = plan["states"]
    if plan["segment"]:
        seg = plan["segment"]
        params["segment"] = {"a": {"lat": seg["a"]["lat"], "lon": seg["a"]["lon"]}, "b": {"lat": seg["b"]["lat"], "lon": seg["b"]["lon"]}, "code": seg["code"]}
    return params


def create_border(name: str, codes: Optional[list[str]], india_n: int, foreign_n: int, block_tiles: int, actor: str, states: Optional[list[str]] = None, segment: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    plan = plan_border(codes, india_n, foreign_n, block_tiles, states, segment)
    params = _border_params(plan)
    return _create_block_operation(name, "border", params, plan["_blocks"], block_tiles, actor, plan["_chosen"])


def create_region(name: str, shape: dict[str, Any], block_tiles: int, actor: str) -> dict[str, Any]:
    plan = plan_region(shape, block_tiles)
    return _create_block_operation(name, "region", {"shape": shape, "block_tiles": block_tiles}, plan["_blocks"], block_tiles, actor)


def create_predefined(name: str, location_ids: Optional[list[int]], use_all: bool, actor: str) -> dict[str, Any]:
    ensure_schema()

    def read(conn: Any) -> tuple[str, list[tuple[int, str]]]:
        clean = _check_name(conn, name)
        rows = conn.execute("SELECT location_id, location_name FROM monitoring_locations WHERE active = true AND COALESCE(source, '') <> 'border' ORDER BY location_name").fetchall()
        known = {int(r[0]): str(r[1]) for r in rows}
        if use_all:
            chosen = list(known)
        else:
            chosen = list(dict.fromkeys(int(i) for i in (location_ids or [])))
            missing = [i for i in chosen if i not in known]
            if missing:
                raise OperationError(f"Not an active monitored location: {', '.join(str(m) for m in missing[:5])}")
        if not chosen:
            raise OperationError("Choose at least one location")
        return clean, [(i, known[i]) for i in chosen]

    clean, chosen = host.ops_read(read)
    op_id = str(uuid.uuid4())
    params = {"all": bool(use_all), "location_ids": [i for i, _ in chosen]}

    def write(conn: Any) -> None:
        _insert_operation(conn, op_id, clean, "predefined", params, actor)
        for seq, (location_id, label) in enumerate(chosen):
            conn.execute("INSERT INTO fortress_operation_targets VALUES (?, ?, ?, ?, NULL, NULL, NULL)", [op_id, location_id, seq, label])
        services.audit(conn, "operation.create", "operation", op_id, {"name": clean, "kind": "predefined", "targets": len(chosen)})

    host.ops_write(write)
    return get(op_id)


def create_coordinates(name: str, points: list[dict[str, Any]], actor: str) -> dict[str, Any]:
    ensure_schema()
    if not points:
        raise OperationError("Add at least one coordinate")
    if len(points) > 200:
        raise OperationError("At most 200 coordinates per operation")
    clean = host.ops_read(lambda conn: _check_name(conn, name))
    made: list[tuple[int, str]] = []
    try:
        for point in points:
            label = " ".join(str(point["name"]).split())
            made.append((services.create_monitored_location(label, float(point["lat"]), float(point["lon"]), float(point.get("radius_m") or 3000)), label))
    except Exception:
        for location_id, _ in made:             # nothing half-added
            try:
                services.delete_monitored_location(location_id)
            except Exception:  # noqa: BLE001
                pass
        raise
    op_id = str(uuid.uuid4())
    params = {"location_ids": [i for i, _ in made]}

    def write(conn: Any) -> None:
        _insert_operation(conn, op_id, clean, "coordinates", params, actor)
        for seq, (location_id, label) in enumerate(made):
            conn.execute("INSERT INTO fortress_operation_targets VALUES (?, ?, ?, ?, NULL, NULL, NULL)", [op_id, location_id, seq, label])
        services.audit(conn, "operation.create", "operation", op_id, {"name": clean, "kind": "coordinates", "targets": len(made)})

    host.ops_write(write)
    return get(op_id)


# ------------------------------------------------------------------------------------------------ reading
_LIST_SQL = """
SELECT o.operation_id, o.name, o.kind, o.params_json, o.status, o.created_by, o.created_at, o.updated_at, o.last_run_at, o.last_run_id,
       o.auto_enabled, o.auto_batch,
       (SELECT COUNT(*) FROM fortress_operation_targets t WHERE t.operation_id = o.operation_id),
       (SELECT COUNT(*) FROM fortress_operation_targets t WHERE t.operation_id = o.operation_id AND t.last_queued_at IS NOT NULL),
       (SELECT r.status FROM monitoring_scan_runs r WHERE r.run_id = o.last_run_id),
       o.auto_frequency, o.auto_weekdays, o.auto_monthday
  FROM fortress_operations o"""


def _with_counts(r: Any) -> dict[str, Any]:
    d = _row(r[:12])
    d.update({"targets_total": int(r[12]), "targets_scanned": int(r[13]), "last_run_status": r[14]})
    d["auto_frequency"] = r[15] if r[15] in ("daily", "weekly", "monthly") else "daily"
    d["auto_weekdays"] = [int(x) for x in str(r[16] or "0,1,2,3,4,5,6").split(",") if x.strip().isdigit() and 0 <= int(x) <= 6] or [0, 1, 2, 3, 4, 5, 6]
    d["auto_monthday"] = int(r[17]) if r[17] is not None and (int(r[17]) == -1 or 1 <= int(r[17]) <= 31) else 1
    d["schedule_text"] = services.schedule_describe(d["auto_frequency"], d["auto_weekdays"], d["auto_monthday"])
    return d


def list_operations() -> list[dict[str, Any]]:
    ensure_schema()
    rows = host.ops_read(lambda conn: conn.execute(_LIST_SQL + " ORDER BY o.created_at DESC").fetchall())
    return [_with_counts(r) for r in rows]


def get(op_id: str) -> dict[str, Any]:
    ensure_schema()
    row = host.ops_read(lambda conn: conn.execute(_LIST_SQL + " WHERE o.operation_id = ?", [op_id]).fetchone())
    if not row:
        raise KeyError(op_id)
    return _with_counts(row)


def targets(op_id: str, limit: int, offset: int) -> dict[str, Any]:
    get(op_id)

    def read(conn: Any) -> dict[str, Any]:
        total = conn.execute("SELECT COUNT(*) FROM fortress_operation_targets WHERE operation_id = ?", [op_id]).fetchone()[0]
        rows = conn.execute(
            """SELECT t.location_id, t.label, t.border_code, t.tile_count, t.last_queued_at, a.center_lat, a.center_lon, a.radius_m, b.blk_t, b.blk_x, b.blk_y,
                      (SELECT MAX(i.acquisition_date) FROM monitoring_imagery_runs i WHERE i.location_id = t.location_id AND i.status = 'completed')
                 FROM fortress_operation_targets t
                 LEFT JOIN monitoring_location_aois a ON a.location_id = t.location_id AND a.active = true
                 LEFT JOIN fortress_border_blocks b ON b.location_id = t.location_id
                WHERE t.operation_id = ? ORDER BY t.seq LIMIT ? OFFSET ?""", [op_id, limit, offset]).fetchall()
        items = []
        for r in rows:
            lat, lon, radius = r[5], r[6], r[7]
            if lat is None and r[8] is not None:                    # a block that has not been queued yet: worked out from its tiles
                lat, lon, radius = planner.block_area(int(r[9]), int(r[10]), int(r[8]))
            items.append({"location_id": r[0], "label": r[1], "border_code": r[2], "tile_count": r[3], "last_queued_at": r[4].isoformat(timespec="seconds") if r[4] else None,
                          "center_lat": lat, "center_lon": lon, "radius_m": radius, "last_imagery_date": str(r[11]) if r[11] else None})
        return {"total": int(total), "items": items}

    return host.ops_read(read)


def results(op_id: str) -> dict[str, Any]:
    """What the operation's scans found: for every target, its latest change-detection result, with a link that opens the review."""
    op = get(op_id)

    def read(conn: Any) -> list[Any]:
        return conn.execute(
            """WITH latest AS (
                   SELECT cr.*, ROW_NUMBER() OVER (PARTITION BY cr.location_id ORDER BY cr.finished_at_utc DESC NULLS LAST) AS rn
                     FROM monitoring_change_runs cr
                    WHERE cr.location_id IN (SELECT location_id FROM fortress_operation_targets WHERE operation_id = ?))
               SELECT t.location_id, t.label, t.seq, l.change_run_id, l.before_date, l.after_date, l.status, l.model, l.total_area_sq_m, l.valid_area_sq_m,
                      l.changed_area_sq_m, l.changed_area_percent, l.changed_feature_count, l.cloud_before_percent, l.cloud_after_percent, l.finished_at_utc,
                      (SELECT a.severity FROM monitoring_alerts a WHERE a.change_run_id = l.change_run_id LIMIT 1),
                      (SELECT i.status FROM monitoring_scan_items i WHERE i.location_id = t.location_id ORDER BY COALESCE(i.finished_at_utc, i.started_at_utc) DESC NULLS LAST LIMIT 1),
                      (SELECT i.error_message FROM monitoring_scan_items i WHERE i.location_id = t.location_id ORDER BY COALESCE(i.finished_at_utc, i.started_at_utc) DESC NULLS LAST LIMIT 1)
                 FROM fortress_operation_targets t LEFT JOIN latest l ON l.location_id = t.location_id AND l.rn = 1
                WHERE t.operation_id = ? ORDER BY t.seq""", [op_id, op_id]).fetchall()

    from urllib.parse import urlencode

    items = []
    for r in host.ops_read(read):
        link = None
        if r[3]:
            link = "/?" + urlencode({"changeRun": r[3], "location": r[0], "locationName": r[1], "beforeDate": str(r[4] or ""), "afterDate": str(r[5] or "")})
        items.append({"location_id": int(r[0]), "label": r[1], "change_run_id": r[3], "before_date": str(r[4]) if r[4] else None, "after_date": str(r[5]) if r[5] else None,
                      "status": r[6], "model": r[7], "total_km2": round((r[8] or 0) / 1e6, 3), "valid_km2": round((r[9] or 0) / 1e6, 3), "changed_m2": round(r[10] or 0, 1),
                      "changed_percent": round(r[11] or 0, 3), "features": int(r[12] or 0), "cloud_before_percent": r[13], "cloud_after_percent": r[14],
                      "finished_at": r[15].isoformat(timespec="seconds") if r[15] else None, "alert": r[16], "scan_status": r[17], "scan_note": r[18], "review_link": link})
    done = [i for i in items if i["change_run_id"]]
    return {"operation_id": op_id, "name": op["name"], "targets": len(items), "with_results": len(done), "alerts": sum(1 for i in done if i["alert"]),
            "changed_m2": round(sum(i["changed_m2"] for i in done), 1), "items": items}


def geometry(op_id: str) -> dict[str, Any]:
    """The operation's scan targets as squares, flagged scanned / not yet."""
    get(op_id)

    def read(conn: Any) -> list[Any]:
        return conn.execute(
            """SELECT t.location_id, t.label, t.border_code, t.last_queued_at, a.square_geojson, b.blk_t, b.blk_x, b.blk_y,
                      EXISTS (SELECT 1 FROM monitoring_imagery_runs i WHERE i.location_id = t.location_id AND i.status = 'completed')
                 FROM fortress_operation_targets t
                 LEFT JOIN monitoring_location_aois a ON a.location_id = t.location_id AND a.active = true
                 LEFT JOIN fortress_border_blocks b ON b.location_id = t.location_id
                WHERE t.operation_id = ? ORDER BY t.seq""", [op_id]).fetchall()

    features = []
    for location_id, label, code, queued, square, bt, bx, by, has_imagery in host.ops_read(read):
        if bt is not None:
            feature = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": planner.block_polygon(int(bx), int(by), int(bt))}}
        elif square:
            feature = json.loads(square)
        else:
            continue
        feature["properties"] = {"location_id": location_id, "label": label, "border_code": code, "queued": queued is not None, "imagery": bool(has_imagery)}
        features.append(feature)
    return {"type": "FeatureCollection", "features": features}


def coverage(codes: Optional[list[str]], india_n: int, foreign_n: int, states: Optional[list[str]] = None, segment: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The corridor as tile runs ``[row, first_x, last_x]`` per border and part, for the map, plus the same counts the plan gives."""
    if not (0 <= india_n <= MAX_SIDE_TILES and 0 <= foreign_n <= MAX_SIDE_TILES):
        raise OperationError(f"Tiles on each side must be between 0 and {MAX_SIDE_TILES}")
    scope = resolve_scope(codes, states, segment)
    chosen = tiles.corridors(scope["centers"], reference.atlas_model().scan, india_n, foreign_n)
    summary = tiles.summarise(chosen)
    for entry in summary["borders"]:
        entry["country"] = scope["names"].get(entry["code"], entry["code"])
    flat = lambda runs: [[y, a, b] for y in sorted(runs) for a, b in runs[y]]          # noqa: E731
    return {"zoom": tiles.ZOOM, "codes": scope["codes"], "states": scope["states"], "state_names": scope["state_names"], "segment": scope["segment"], "india_n": india_n, "foreign_n": foreign_n, **summary,
            "lines": _scope_lines(scope),
            "runs": {code: {"border": flat(c.border), "india": flat(c.india), "foreign": flat(c.foreign)} for code, c in chosen.items()}}


def _scope_lines(scope: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Only the border line of a state / two-point scope, for the map (``None`` for a whole border: the map already has every full line)."""
    if not scope["states"] and not scope["segment"]:
        return None
    model = reference.atlas_model()
    features = []
    for code in scope["codes"]:
        geometry = scope["stretch"] if scope["segment"] else areas.clip_line(model.lines[code], scope["centers"][code])
        if scope["segment"]:
            geometry = {"type": "MultiLineString", "coordinates": [geometry["coordinates"]]}
        if geometry["coordinates"]:
            features.append({"type": "Feature", "properties": {**model.props[code], "CODE": code}, "geometry": geometry})
    return {"type": "FeatureCollection", "features": features}


def scope_lines_by_code(codes: Optional[list[str]], states: Optional[list[str]] = None, segment: Optional[dict[str, Any]] = None) -> dict[str, dict[str, Any]]:
    """The border line of each chosen border, narrowed to the chosen states or the stretch between two points, as GeoJSON geometry (for a corridor measured in exact km, not in tiles)."""
    scope = resolve_scope(codes, states, segment)
    model = reference.atlas_model()
    out: dict[str, dict[str, Any]] = {}
    for code in scope["codes"]:
        if scope["segment"]:
            geometry = {"type": "MultiLineString", "coordinates": [scope["stretch"]["coordinates"]]}
        elif scope["states"]:
            geometry = areas.clip_line(model.lines[code], scope["centers"][code])
        else:
            geometry = model.lines[code]
        if geometry["coordinates"]:
            out[code] = geometry
    return out


def border_lines(codes: Optional[list[str]] = None) -> dict[str, Any]:
    """The border lines of the active atlas as a FeatureCollection (full resolution) with each border's name and code."""
    model = reference.atlas_model()
    wanted = planner.parse_codes(codes, model.centers) if codes else list(model.centers)
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {**model.props[c], "CODE": c}, "geometry": model.lines[c]} for c in wanted]}


# ------------------------------------------------------------------------------------------------ running
def _next_batch(conn: Any, op_id: str, size: int) -> list[tuple[int, str]]:
    return [(int(r[0]), str(r[1])) for r in conn.execute(
        "SELECT t.location_id, t.label FROM fortress_operation_targets t WHERE t.operation_id = ? ORDER BY t.last_queued_at NULLS FIRST, t.seq LIMIT ?", [op_id, size]).fetchall()]


def run(op_id: str, *, max_targets: int, plan_only: bool, logical_date: Any, actor: str, before_date: Any = None, after_date: Any = None, email_alerts: bool = True) -> dict[str, Any]:
    """Queue the next batch of this operation's targets (the ones scanned least recently first).

    ``logical_date``: compare that day's pictures with the day before. ``before_date`` + ``after_date``: compare those two days. Every run
    has its own scan run row, so it never replaces the daily scan (or an earlier batch) of the same date."""
    if (before_date is None) != (after_date is None):
        raise OperationError("Give both the before date and the after date, or neither")
    if before_date is not None and before_date >= after_date:
        raise OperationError("The before date must be earlier than the after date")
    op = get(op_id)
    if not 1 <= max_targets <= MAX_BATCH:
        raise OperationError(f"A batch holds between 1 and {MAX_BATCH} targets")
    chosen = host.ops_read(lambda conn: _next_batch(conn, op_id, max_targets))
    if op["kind"] not in BLOCK_KINDS:      # existing locations: only the active ones can be scanned
        active = {int(r[0]) for r in host.ops_read(lambda conn: conn.execute("SELECT location_id FROM monitoring_locations WHERE active = true").fetchall())}
        chosen = [c for c in chosen if c[0] in active]
    ids = [i for i, _ in chosen]
    result: dict[str, Any] = {"operation_id": op_id, "name": op["name"], "batch": len(ids), "targets_total": op["targets_total"],
                              "plan_only": plan_only, "preview": [label for _, label in chosen[:10]],
                              "email_alerts": email_alerts, "before_date": before_date.isoformat() if before_date else None, "after_date": (after_date or logical_date).isoformat() if (after_date or logical_date) else None}
    if not ids:
        raise OperationError("This operation has no active targets")
    if plan_only:
        return result
    busy = host.scan_busy()
    if busy:
        raise OperationError("A scan is already queued or running. Wait for it to finish, then run this operation.", 409)
    if op["kind"] in BLOCK_KINDS:
        host.ops_write(lambda conn: _materialise(conn, ids))
    ensure_tile_runs(op)
    run_id = services.queue_scan(ids, logical_date, before_date, after_date, config_id=f"operation:{op_id}:{uuid.uuid4().hex[:12]}", email_alerts=email_alerts)
    now = _now()

    def write(conn: Any) -> None:
        conn.execute("UPDATE fortress_operation_targets SET last_queued_at = ? WHERE operation_id = ? AND location_id IN (SELECT UNNEST(?::INTEGER[]))", [now, op_id, ids])
        conn.execute("UPDATE fortress_operations SET last_run_at = ?, last_run_id = ?, updated_at = ? WHERE operation_id = ?", [now, run_id, now, op_id])
        services.audit(conn, "operation.run", "operation", op_id, {"name": op["name"], "kind": op["kind"], "run_id": run_id, "targets": len(ids), "by": actor})

    host.ops_write(write)
    return {**result, "run_id": run_id, "status": "queued"}


# ------------------------------------------------------------------------------------------------ automatic
def set_auto(op_id: str, enabled: Optional[bool], batch: Optional[int], actor: str, frequency: Optional[str] = None, weekdays: Optional[list[int]] = None, monthday: Optional[int] = None) -> dict[str, Any]:
    """Switch an operation to / from the automatic scan (the caller has already checked the administrator's password when it is switched ON),
    and/or set how often it runs: every day, or on chosen weekdays. ``enabled=None`` leaves the switch as it is."""
    current = get(op_id)
    if batch is not None and not 1 <= batch <= MAX_BATCH:
        raise OperationError(f"A daily batch holds between 1 and {MAX_BATCH} targets")
    freq, days, mday = current["auto_frequency"], current["auto_weekdays"], current["auto_monthday"]
    if frequency is not None or weekdays is not None or monthday is not None:
        try:
            freq, days, mday = services.schedule_validate(frequency or freq, weekdays if weekdays is not None else days, monthday if monthday is not None else mday)
        except ValueError as exc:
            raise OperationError(str(exc)) from exc
    on = current["auto_enabled"] if enabled is None else enabled

    def write(conn: Any) -> None:
        conn.execute("UPDATE fortress_operations SET auto_enabled = ?, auto_batch = COALESCE(?, auto_batch), auto_frequency = ?, auto_weekdays = ?, auto_monthday = ?, updated_at = ? WHERE operation_id = ?",
                     [on, batch, freq, ",".join(str(d) for d in days), mday, _now(), op_id])
        action = "operation.auto_schedule" if enabled is None else "operation.auto_enable" if enabled else "operation.auto_disable"
        services.audit(conn, action, "operation", op_id, {"batch": batch, "frequency": freq, "weekdays": days, "monthday": mday, "by": actor})

    host.ops_write(write)
    return get(op_id)


def _due_today(freq: Any, weekdays: Any, logical_date: Any, monthday: Any = 1) -> bool:
    if logical_date is None:
        return True                            # no day given: every automatic operation counts (older callers)
    return services.schedule_due(freq, weekdays, logical_date, monthday)


def auto_due(conn: Any, logical_date: Any = None) -> bool:
    """Is any operation switched to automatic due on this day?"""
    return any(_due_today(f, w, logical_date, m) for f, w, m in conn.execute("SELECT auto_frequency, auto_weekdays, auto_monthday FROM fortress_operations WHERE auto_enabled = true").fetchall())


def auto_targets(conn: Any, logical_date: Any = None) -> list[int]:
    """The targets the AUTOMATIC scan adds: for every operation switched to automatic AND due that day, its next batch (least recently scanned first).
    Runs inside the scheduler's run-creation transaction; scan locations of block targets are created here."""
    out: list[int] = []
    for op_id, kind, batch, freq, days, mday in conn.execute("SELECT operation_id, kind, COALESCE(auto_batch, 100), auto_frequency, auto_weekdays, auto_monthday FROM fortress_operations WHERE auto_enabled = true").fetchall():
        if not _due_today(freq, days, logical_date, mday):
            continue
        ids = [i for i, _ in _next_batch(conn, op_id, int(batch))]
        if not ids:
            continue
        if kind in BLOCK_KINDS:
            _materialise(conn, ids)
        now = _now()
        conn.execute("UPDATE fortress_operation_targets SET last_queued_at = ? WHERE operation_id = ? AND location_id IN (SELECT UNNEST(?::INTEGER[]))", [now, op_id, ids])
        conn.execute("UPDATE fortress_operations SET last_run_at = ?, updated_at = ? WHERE operation_id = ?", [now, now, op_id])
        out.extend(ids)
    return out


def register_auto() -> None:
    ensure_schema()
    services.register_auto_targets(auto_targets, auto_due)


# ------------------------------------------------------------------------------------------------ deleting / editing
def _drop_orphans(conn: Any, ids: Iterable[int]) -> None:
    """Block targets no operation uses any more: removed when never scanned, otherwise kept (inactive) with their history."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return
    used = {int(r[0]) for r in conn.execute("SELECT DISTINCT location_id FROM fortress_operation_targets WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [ids]).fetchall()}
    orphans = [i for i in ids if i not in used]
    if not orphans:
        return
    blocks = {int(r[0]) for r in conn.execute("SELECT location_id FROM fortress_border_blocks WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [orphans]).fetchall()}
    orphans = [i for i in orphans if i in blocks]
    scanned = {int(r[0]) for r in conn.execute(
        """SELECT location_id FROM monitoring_scan_items WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))
           UNION SELECT location_id FROM monitoring_imagery_runs WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))""", [orphans, orphans]).fetchall()}
    keep = [i for i in orphans if i in scanned]
    drop = [i for i in orphans if i not in scanned]
    if keep:
        conn.execute("UPDATE monitoring_locations SET active = false WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [keep])
    if drop:
        conn.execute("DELETE FROM monitoring_location_aois WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [drop])
        conn.execute("DELETE FROM monitoring_locations WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [drop])
        conn.execute("DELETE FROM fortress_border_blocks WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [drop])


def purge_results(op_id: str, actor: str) -> dict[str, Any]:
    """Delete what the scans of an operation produced (also when the operation itself was deleted earlier); the operation and its targets stay."""
    ensure_schema()
    busy = host.scan_busy()
    if busy:
        raise OperationError("A scan is queued or running. Wait for it to finish.", 409)
    try:
        result = services.purge_operation_runs(op_id)
    except ValueError as exc:
        raise OperationError(str(exc), 409) from exc
    host.ops_write(lambda conn: services.audit(conn, "operation.purge_results", "operation", op_id, {**result, "by": actor}))
    return result


def purge_scan_run(run_id: str, actor: str) -> dict[str, Any]:
    """Delete one scan run (a daily scan, for example) and everything it produced: records, alerts, catalog copies and picture files."""
    ensure_schema()
    busy = host.scan_busy()
    if busy:
        raise OperationError("A scan is queued or running. Wait for it to finish.", 409)
    try:
        result = services.purge_scan_run(run_id)
    except ValueError as exc:
        raise OperationError(str(exc), 409) from exc
    if not result["runs"]:
        raise OperationError("No such scan run", 404)
    host.ops_write(lambda conn: services.audit(conn, "scan.purge_results", "scan_run", run_id, {**result, "by": actor}))
    return result


def delete(op_id: str, actor: str, quiet: bool = False) -> None:
    """Remove an operation. Block targets nothing else uses and that were never scanned are removed with it."""
    def write(conn: Any) -> None:
        row = conn.execute("SELECT name, kind FROM fortress_operations WHERE operation_id = ?", [op_id]).fetchone()
        ids = [int(r[0]) for r in conn.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ?", [op_id]).fetchall()]
        conn.execute("DELETE FROM fortress_operation_targets WHERE operation_id = ?", [op_id])
        conn.execute("DELETE FROM fortress_operation_tile_runs WHERE operation_id = ?", [op_id])
        conn.execute("DELETE FROM fortress_operations WHERE operation_id = ?", [op_id])
        _drop_orphans(conn, ids)
        if not quiet:
            services.audit(conn, "operation.delete", "operation", op_id, {"name": row[0] if row else None, "kind": row[1] if row else None, "targets": len(ids)})

    host.ops_write(write)


def update(op_id: str, *, name: Optional[str], location_ids: Optional[list[int]], add_points: Optional[list[dict[str, Any]]],
           remove_location_ids: Optional[list[int]], border: Optional[dict[str, Any]], region: Optional[dict[str, Any]] = None, actor: str) -> dict[str, Any]:
    """Rename an operation and/or change what it scans; targets that stay keep their "last scanned" history."""
    op = get(op_id)
    kind = op["kind"]
    if border is not None and kind != "border":
        raise OperationError("Only a border operation has a corridor")
    if region is not None and kind != "region":
        raise OperationError("Only a region operation has a region")
    if (location_ids is not None or add_points or remove_location_ids) and kind in BLOCK_KINDS:
        raise OperationError("The targets of a border or region operation come from its shape: change the shape instead")
    if add_points and kind != "coordinates":
        raise OperationError("New coordinates can only be added to a coordinates operation")

    clean = host.ops_read(lambda conn: _check_name(conn, name, op_id)) if name is not None else None
    details: dict[str, Any] = {}

    if kind in BLOCK_KINDS and (border is not None or region is not None):
        if kind == "border":
            plan = plan_border(border.get("codes"), int(border.get("india_n", planner.DEFAULT_SIDE_TILES)), int(border.get("foreign_n", planner.DEFAULT_SIDE_TILES)), int(border.get("block_tiles", planner.DEFAULT_BLOCK_TILES)),
                               border.get("states"), border.get("segment"))
            params = _border_params(plan)
        else:
            bt = int(region.get("block_tiles", planner.DEFAULT_BLOCK_TILES))
            plan = plan_region(region["shape"], bt)
            params = {"shape": region["shape"], "block_tiles": bt}
        blocks: list[planner.Block] = plan["_blocks"]
        if not blocks:
            raise OperationError("This area contains no tiles")
        if len(blocks) > MAX_TARGETS:
            raise OperationError(f"That needs {len(blocks):,} scan targets (the limit is {MAX_TARGETS:,}).")

        def rewrite(conn: Any) -> None:
            assigned = _assign_blocks(conn, blocks, params["block_tiles"])
            old = {int(r[0]): r[1] for r in conn.execute("SELECT location_id, last_queued_at FROM fortress_operation_targets WHERE operation_id = ?", [op_id]).fetchall()}
            conn.execute("DELETE FROM fortress_operation_targets WHERE operation_id = ?", [op_id])
            _insert_targets(conn, op_id, assigned, old)
            if kind == "border":
                params["exact_tiles"] = _save_tile_runs(conn, op_id, assigned, plan["_chosen"], params["block_tiles"])
            conn.execute("UPDATE fortress_operations SET params_json = ? WHERE operation_id = ?", [json.dumps(params), op_id])
            _drop_orphans(conn, [i for i in old if i not in {a[0] for a in assigned}])

        host.ops_write(rewrite)
        details.update({k: v for k, v in params.items() if k not in ("shape", "segment")}, targets=len(blocks))

    if kind in ("predefined", "coordinates") and (location_ids is not None or remove_location_ids or add_points):
        created: list[tuple[int, str]] = []
        try:
            for point in add_points or []:
                label = " ".join(str(point["name"]).split())
                created.append((services.create_monitored_location(label, float(point["lat"]), float(point["lon"]), float(point.get("radius_m") or 3000)), label))
        except Exception:
            for location_id, _ in created:
                try:
                    services.delete_monitored_location(location_id)
                except Exception:  # noqa: BLE001
                    pass
            raise

        def retarget(conn: Any) -> None:
            current = [int(r[0]) for r in conn.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq", [op_id]).fetchall()]
            if location_ids is not None:
                known = {int(r[0]): str(r[1]) for r in conn.execute("SELECT location_id, location_name FROM monitoring_locations WHERE active = true AND COALESCE(source, '') <> 'border'").fetchall()}
                final = list(dict.fromkeys(int(i) for i in location_ids))
                missing = [i for i in final if i not in known]
                if missing:
                    raise OperationError(f"Not an active monitored location: {', '.join(str(m) for m in missing[:5])}")
            else:
                gone = {int(i) for i in remove_location_ids or []}
                final = [i for i in current if i not in gone]
            final += [i for i, _ in created if i not in final]
            if not final:
                raise OperationError("An operation needs at least one place")
            labels = {int(r[0]): str(r[1]) for r in conn.execute("SELECT location_id, location_name FROM monitoring_locations").fetchall()}
            old = {int(r[0]): r[1] for r in conn.execute("SELECT location_id, last_queued_at FROM fortress_operation_targets WHERE operation_id = ?", [op_id]).fetchall()}
            conn.execute("DELETE FROM fortress_operation_targets WHERE operation_id = ?", [op_id])
            for seq, location_id in enumerate(final):
                conn.execute("INSERT INTO fortress_operation_targets VALUES (?, ?, ?, ?, NULL, NULL, ?)", [op_id, location_id, seq, labels.get(location_id, str(location_id)), old.get(location_id)])
            params = dict(op["params"])
            params["location_ids"] = final
            if kind == "predefined":
                params["all"] = False
            conn.execute("UPDATE fortress_operations SET params_json = ? WHERE operation_id = ?", [json.dumps(params), op_id])
            details["targets"] = len(final)

        try:
            host.ops_write(retarget)
        except Exception:
            for location_id, _ in created:
                try:
                    services.delete_monitored_location(location_id)
                except Exception:  # noqa: BLE001
                    pass
            raise

    def finish(conn: Any) -> None:
        if clean is not None:
            conn.execute("UPDATE fortress_operations SET name = ? WHERE operation_id = ?", [clean, op_id])
            details["name"] = clean
        conn.execute("UPDATE fortress_operations SET updated_at = ? WHERE operation_id = ?", [_now(), op_id])
        services.audit(conn, "operation.update", "operation", op_id, {**details, "by": actor})

    host.ops_write(finish)
    return get(op_id)


# ------------------------------------------------------------------------------------------------ the Data section: border / region analysis
def _day_text(d: Any) -> Optional[str]:
    return d.isoformat() if d else None


def border_analysis() -> dict[str, Any]:
    """Border-by-border picture coverage of the scan targets, plus every operation's own coverage."""
    from datetime import date as _date

    model = reference.atlas_model()
    today = _date.today()

    def read(conn: Any) -> tuple:
        pics = services.place_pictures(conn)
        targets = conn.execute(
            """SELECT t.operation_id, t.location_id, COALESCE(t.border_code, ''), t.last_queued_at, o.name, o.kind
                 FROM fortress_operation_targets t JOIN fortress_operations o ON o.operation_id = t.operation_id""").fetchall()
        return pics, targets

    pics, targets = host.ops_read(read)
    by_border: dict[str, dict[str, Any]] = {}
    by_op: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, int]] = set()
    for op_id, location_id, code, queued, name, kind in targets:
        newest, count = pics.get(int(location_id), (None, 0))
        op = by_op.setdefault(op_id, {"operation_id": op_id, "name": name, "kind": kind, "targets": 0, "scanned": 0, "with_pictures": 0, "newest_picture": None})
        op["targets"] += 1
        op["scanned"] += 1 if queued else 0
        op["with_pictures"] += 1 if count else 0
        if newest and (op["newest_picture"] is None or newest > op["newest_picture"]):
            op["newest_picture"] = newest
        if code and code != "REG" and (code, int(location_id)) not in seen:     # a block counts once per border however many operations use it
            seen.add((code, int(location_id)))
            b = by_border.setdefault(code, {"planned_targets": 0, "scanned_targets": 0, "with_pictures": 0, "fresh_7d": 0, "newest_picture": None})
            b["planned_targets"] += 1
            b["scanned_targets"] += 1 if queued else 0
            b["with_pictures"] += 1 if count else 0
            b["fresh_7d"] += 1 if newest and (today - newest).days <= 7 else 0
            if newest and (b["newest_picture"] is None or newest > b["newest_picture"]):
                b["newest_picture"] = newest
    borders = []
    for code in model.centers:
        b = by_border.get(code, {})
        borders.append({"code": code, "country": model.names[code], "border_tiles": tiles.runs_count(model.centers[code]),
                        "planned_targets": b.get("planned_targets", 0), "scanned_targets": b.get("scanned_targets", 0), "with_pictures": b.get("with_pictures", 0),
                        "fresh_7d": b.get("fresh_7d", 0), "newest_picture": _day_text(b.get("newest_picture"))})
    operations = [{**o, "newest_picture": _day_text(o["newest_picture"])} for o in by_op.values()]
    operations.sort(key=lambda o: o["name"].lower())
    return {"borders": borders, "operations": operations}


def places_in_region(shape: dict[str, Any]) -> dict[str, Any]:
    """The monitored places whose centre lies inside a region, with their picture status."""
    from shapely.geometry import Point
    from shapely.prepared import prep

    try:
        geom = planner.region_geometry(shape)
    except (ValueError, KeyError, TypeError) as exc:
        raise OperationError(str(exc) if isinstance(exc, ValueError) else "Fill in every value of the region") from exc
    inside = prep(geom)
    items = [p for p in services.monitored_place_pictures() if p["center_lat"] is not None and inside.contains(Point(p["center_lon"], p["center_lat"]))]
    fresh = lambda p, days: p["days_old"] is not None and p["days_old"] <= days        # noqa: E731
    counts = {"total": len(items), "up_to_date": sum(1 for p in items if fresh(p, 1)), "this_week": sum(1 for p in items if fresh(p, 7) and not fresh(p, 1)),
              "older": sum(1 for p in items if p["days_old"] is not None and p["days_old"] > 7), "never": sum(1 for p in items if p["days_old"] is None)}
    return {"places": items, "counts": counts}


def places_along_borders(codes: list[str] | None, india_n: int, foreign_n: int, block_tiles: int, operation_id: str | None = None,
                         states: list[str] | None = None, segment: dict[str, Any] | None = None) -> dict[str, Any]:
    """The monitored places that lie in the border area of tiles that gets scanned.

    That area is the border corridor (the border tiles plus ``india_n`` tiles on the India side and ``foreign_n`` on the other side), cut into
    scan targets of ``block_tiles`` x ``block_tiles`` tiles - exactly what a border scan operation would scan. With ``operation_id`` it is that
    operation's own targets instead. A place belongs to it when its centre tile lies in one of those scan targets."""
    if operation_id:
        op = get(operation_id)
        if op["kind"] not in ("border", "region"):
            raise OperationError("Only border and region operations cover an area of tiles")
        rows = host.ops_read(lambda conn: conn.execute(
            "SELECT b.blk_t, b.blk_x, b.blk_y FROM fortress_operation_targets t JOIN fortress_border_blocks b ON b.location_id = t.location_id WHERE t.operation_id = ?", [operation_id]).fetchall())
        by_size: dict[int, set[tuple[int, int]]] = {}
        for bt, bx, by in rows:
            by_size.setdefault(int(bt), set()).add((int(bx), int(by)))
        label = op["name"]
        codes_used = list(op.get("params", {}).get("codes", []) or [])
    else:
        plan = plan_border(codes, india_n, foreign_n, block_tiles, states, segment)
        by_size = {block_tiles: {(b.bx, b.by) for b in plan["_blocks"]}}
        label = ", ".join(plan["codes"])
        codes_used = plan["codes"]
    items = []
    for place in services.monitored_place_pictures():
        if place["center_lat"] is None:
            continue
        x, y = tiles.lonlat_to_tile(float(place["center_lon"]), float(place["center_lat"]))
        if any((int(x) // size, int(y) // size) in blocks for size, blocks in by_size.items()):
            items.append(place)
    return {"places": items, "borders": codes_used, "label": label, "targets": sum(len(v) for v in by_size.values()),
            "india_n": india_n, "foreign_n": foreign_n, "block_tiles": block_tiles}


def ingest_region(shape: dict[str, Any], day: Any, actor: str) -> str:
    found = places_in_region(shape)["places"]
    if not found:
        raise OperationError("No monitored place lies inside that region.")
    check_id = services.ingest_locations([p["location_id"] for p in found], day, actor, f"Region ({len(found)} place{'s' if len(found) != 1 else ''})")
    if not check_id:
        raise OperationError("A picture check is already running.", 409)
    return check_id


def ingest_operation(op_id: str, day: Any, max_targets: int, actor: str) -> dict[str, Any]:
    """Check and download the missing pictures of an operation's next batch of targets."""
    op = get(op_id)
    if not 1 <= max_targets <= MAX_BATCH:
        raise OperationError(f"A batch holds between 1 and {MAX_BATCH} targets")
    def pick(conn: Any) -> list[int]:
        pics = services.place_pictures(conn)
        rows = [int(r[0]) for r in conn.execute("SELECT location_id FROM fortress_operation_targets WHERE operation_id = ? ORDER BY seq", [op_id]).fetchall()]
        # targets with no picture first, then the ones whose newest picture is oldest
        rows.sort(key=lambda i: (pics.get(i, (None, 0))[0] is not None, pics.get(i, (None, 0))[0] or _now().date()))
        return rows[:max_targets]

    ids = host.ops_read(pick)
    if not ids:
        raise OperationError("This operation has no targets")
    if op["kind"] in BLOCK_KINDS:
        host.ops_write(lambda conn: _materialise(conn, ids))
    check_id = services.ingest_locations(ids, day, actor, f"Operation “{op['name']}” ({len(ids)} target{'s' if len(ids) != 1 else ''})")
    if not check_id:
        raise OperationError("A picture check is already running.", 409)
    return {"check_id": check_id, "targets": len(ids)}
