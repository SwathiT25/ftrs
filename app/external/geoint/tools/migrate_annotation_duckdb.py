#!/usr/bin/env python3
"""Safely migrate a GeoInt annotation export into the master DuckDB.

The export made by ``build_annotation_duckdb.py`` contains pixels and tile
coordinates, while GeoInt stores the corresponding polygons in
``feature_shapes``. This migration uses the same GeoInt colour map and the
same pgw-less XYZ tile transform as the live annotation scanner.

Works with exports from the current exporter (format v2: marks one primary version per pair,
flags reversed dates) and from the original v1 exporter (duplicate versions are collapsed here by
keeping the one with the most polygons). Several exports can be COMBINED in one run: repeat
``--source``; when two exports hold the same place/date pair the one with more polygons wins.

Safety rules:

* dry-run is the default; ``--apply`` is required to write anything (stop the GeoInt backend first:
  DuckDB allows only one process on the database file);
* pairs with the before date after the after date are skipped for a human to fix;
* the source export is read-only;
* existing places and mosaics are never created or changed;
* only annotation-derived ``feature_shapes`` rows for matched pairs are
  replaced; unrelated tables and rows are preserved;
* a supplied backup must be byte-for-byte identical to the target before an
  apply run;
* the transaction is rolled back if row counts, foreign keys, or source
  polygon counts do not verify.

The current export has no world-file contents, so the transform intentionally
matches the scanner's XYZ-tile fallback. The validation dataset confirmed this
produces the same geometries as the already-imported rows.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import duckdb
from shapely.geometry import Polygon

try:
    from tqdm import tqdm
except ImportError:  # Keep the migration usable; tqdm adds the progress display.
    def tqdm(iterable: Any, **_kwargs: Any) -> Any:
        return iterable


COLOR_TO_CLASS = {
    "#ca8a04": "Road",
    "#b91c1c": "Infrastructure",
    "#15803d": "Military Deployment",
    "#1d4ed8": "Others",
}
EARTH_RADIUS_M = 6378137.0
MODIFIED_TABLES = {"feature_shapes", "change_detection"}


def normalize_name(value: str) -> str:
    return "".join(char for char in value.lower() if char.isalnum())


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def tile_bbox(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 2**z
    left = x / n * 360.0 - 180.0
    right = (x + 1) / n * 360.0 - 180.0
    top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    bottom = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return left, top, right, bottom


def tile_area_sq_m(z: int, x: int, y: int) -> float:
    left, top, right, bottom = tile_bbox(z, x, y)
    return (
        EARTH_RADIUS_M**2
        * math.radians(right - left)
        * (math.sin(math.radians(top)) - math.sin(math.radians(bottom)))
    )


def point_rings(value: Any) -> list[list[tuple[float, float]]]:
    if not isinstance(value, list) or not value:
        return []
    candidate_rings = value if isinstance(value[0], list) else [value]
    rings: list[list[tuple[float, float]]] = []
    for ring in candidate_rings:
        if not isinstance(ring, list):
            continue
        points: list[tuple[float, float]] = []
        for point in ring:
            if not isinstance(point, dict):
                continue
            try:
                points.append((float(point["x"]), float(point["y"])))
            except (KeyError, TypeError, ValueError):
                continue
        if len(points) >= 3:
            rings.append(points)
    return rings


def polygon_from_pixels(points: list[tuple[float, float]], z: int, x: int, y: int) -> tuple[Polygon, float]:
    left, top, right, bottom = tile_bbox(z, x, y)
    geo_points = [
        (left + px / 256.0 * (right - left), top - py / 256.0 * (top - bottom))
        for px, py in points
    ]
    polygon = Polygon(shell=geo_points)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    if polygon.is_empty or polygon.area < 1e-10:
        raise ValueError("empty or zero-area polygon")

    pixel_area = abs(sum(
        points[i][0] * points[(i + 1) % len(points)][1]
        - points[(i + 1) % len(points)][0] * points[i][1]
        for i in range(len(points))
    )) / 2.0
    area_sq_m = round(pixel_area / (256.0 * 256.0) * tile_area_sq_m(z, x, y), 2)
    return polygon, area_sq_m


@dataclass(frozen=True)
class PairPlan:
    pair_id: int
    location_name: str
    location_id: int
    before_date: date
    after_date: date
    before_mosaic_no: int
    after_mosaic_no: int
    change_id: int | None
    shape_rows: tuple[tuple[str, float, str], ...]
    source: str = ""


def columns(conn: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'main' AND table_name = ?", [table]
    ).fetchall()}


def table_counts(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    names = [r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()]
    return {name: conn.execute(f' SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}


def require_schema(source: duckdb.DuckDBPyConnection, target: duckdb.DuckDBPyConnection) -> None:
    source_tables = {r[0] for r in source.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()}
    target_tables = {r[0] for r in target.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()}
    required_source = {"annotation_pairs", "annotation_shapes"}
    required_target = {"locations", "mosaics", "change_detection", "feature_shapes"}
    if missing := required_source - source_tables:
        raise RuntimeError(f"Source export is missing tables: {sorted(missing)}")
    if missing := required_target - target_tables:
        raise RuntimeError(f"Master database is missing tables: {sorted(missing)}")
    target.execute("LOAD spatial")


def make_plan(source: duckdb.DuckDBPyConnection, target: duckdb.DuckDBPyConnection, label: str = "", aliases: dict[str, str] | None = None) -> tuple[list[PairPlan], Counter[str], list[str]]:
    locations = target.execute("SELECT location_id, location_name FROM locations").fetchall()
    location_map: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for location_id, name in locations:
        location_map[normalize_name(name)].append((location_id, name))

    mosaics: dict[tuple[int, date], list[int]] = defaultdict(list)
    for location_id, acquisition_date, mosaic_no in target.execute(
        "SELECT location_id, acquisition_date, mosaic_no FROM mosaics WHERE acquisition_date IS NOT NULL"
    ).fetchall():
        mosaics[(location_id, acquisition_date)].append(mosaic_no)

    changes: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for change_id, location_id, before_no, after_no in target.execute(
        "SELECT change_id, location_id, before_mosaic_no, after_mosaic_no FROM change_detection"
    ).fetchall():
        changes[(location_id, before_no, after_no)].append(change_id)

    shapes_by_pair: dict[int, list[tuple[str, float, str]]] = defaultdict(list)
    rejected_colors = Counter()
    invalid_shapes: list[str] = []
    for row in source.execute("""
        SELECT pair_id, color, feature_class, points_json, tile_z, tile_x, tile_y, accepted_by_geoint
        FROM annotation_shapes
        ORDER BY shape_id
    """).fetchall():
        pair_id, color, feature_class, points_json, z, x, y, accepted = row
        if not accepted:
            rejected_colors[str(color)] += 1
            continue
        if color not in COLOR_TO_CLASS or feature_class != COLOR_TO_CLASS[color]:
            raise RuntimeError(f"Source color/class mismatch for pair {pair_id}: {color!r} -> {feature_class!r}")
        if z is None or x is None or y is None:
            invalid_shapes.append(f"pair {pair_id}: missing tile coordinates")
            continue
        try:
            payload = json.loads(points_json)
            rings = point_rings(payload)
            if not rings:
                raise ValueError("no valid rings")
            for ring in rings:
                polygon, area_sq_m = polygon_from_pixels(ring, int(z), int(x), int(y))
                shapes_by_pair[pair_id].append((feature_class, area_sq_m, polygon.wkt))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            invalid_shapes.append(f"pair {pair_id}: {exc}")

    plans: list[PairPlan] = []
    skipped = Counter()
    skip_examples: list[str] = []
    pair_columns = columns(source, "annotation_pairs")
    select_extra = ", is_primary" if "is_primary" in pair_columns else ", TRUE AS is_primary"
    select_extra += ", date_order_ok" if "date_order_ok" in pair_columns else ", TRUE AS date_order_ok"
    pair_rows = source.execute(
        f"SELECT pair_id, location_name, before_date, after_date{select_extra} FROM annotation_pairs ORDER BY pair_id"
    ).fetchall()
    reported_locations: set[str] = set()
    collapsed = 0
    if "is_primary" in pair_columns:
        kept = [row for row in pair_rows if row[4]]
        collapsed = len(pair_rows) - len(kept)
        pair_rows = kept
    else:
        # v1 export: several folders/zips can describe the same place/date pair; keep the one with the most polygons.
        best: dict[tuple[str, date, date], tuple[int, int]] = {}
        for pair_id, location_name, before_date, after_date, _primary, _order in pair_rows:
            key = (normalize_name(location_name), before_date, after_date)
            score = (len(shapes_by_pair.get(pair_id, [])), -pair_id)
            if key not in best or score > best[key][0:2]:
                best[key] = (score[0], score[1], pair_id)       # type: ignore[assignment]
        winners = {value[2] for value in best.values()}          # type: ignore[index]
        collapsed = len(pair_rows) - len(winners)
        pair_rows = [row for row in pair_rows if row[0] in winners]
    for pair_id, location_name, before_date, after_date, _primary, date_order_ok in pair_rows:
        if not date_order_ok or before_date > after_date:
            skipped["reversed_dates"] += 1
            skip_examples.append(f"reversed_dates: {location_name} / {before_date} -> {after_date} (fix the folder name, then re-export)")
            continue
        candidates = location_map.get(normalize_name((aliases or {}).get(location_name, location_name)), [])
        if len(candidates) != 1:
            reason = "missing_location" if not candidates else "ambiguous_location"
            skipped[reason] += 1
            if location_name not in reported_locations:
                reported_locations.add(location_name)
                hint = ""
                if not candidates:
                    close = difflib.get_close_matches(normalize_name(location_name), list(location_map), n=1, cutoff=0.8)
                    if close:
                        hint = f"  (did you mean '{location_map[close[0]][0][1]}'? add --alias \"{location_name}={location_map[close[0]][0][1]}\")"
                skip_examples.append(f"{reason}: place '{location_name}' (first pair {before_date} -> {after_date}){hint}")
            continue
        location_id = candidates[0][0]
        before_options = mosaics.get((location_id, before_date), [])
        after_options = mosaics.get((location_id, after_date), [])
        if len(before_options) != 1:
            reason = "missing_before_mosaic" if not before_options else "ambiguous_before_mosaic"
            skipped[reason] += 1
            if len(skip_examples) < 12:
                skip_examples.append(f"{reason}: {location_name} / {before_date}")
            continue
        if len(after_options) != 1:
            reason = "missing_after_mosaic" if not after_options else "ambiguous_after_mosaic"
            skipped[reason] += 1
            if len(skip_examples) < 12:
                skip_examples.append(f"{reason}: {location_name} / {after_date}")
            continue
        before_no, after_no = before_options[0], after_options[0]
        change_options = changes.get((location_id, before_no, after_no), [])
        if len(change_options) > 1:
            skipped["ambiguous_change"] += 1
            if len(skip_examples) < 12:
                skip_examples.append(f"ambiguous_change: {location_name} / {before_date} -> {after_date}")
            continue
        plans.append(PairPlan(
            pair_id=pair_id,
            location_name=location_name,
            location_id=location_id,
            before_date=before_date,
            after_date=after_date,
            before_mosaic_no=before_no,
            after_mosaic_no=after_no,
            change_id=change_options[0] if change_options else None,
            shape_rows=tuple(shapes_by_pair.get(pair_id, [])),
            source=label,
        ))
    notes = [f"rejected colors: {dict(rejected_colors)}"]
    if collapsed:
        notes.append(f"duplicate versions of the same pair collapsed (kept the one with the most polygons): {collapsed}")
    if invalid_shapes:
        notes.append(f"skipped invalid/zero-area polygons: {len(invalid_shapes)}; first: {invalid_shapes[0]}")
    return plans, skipped, [*notes, *skip_examples]


def verify_plan(target: duckdb.DuckDBPyConnection, plans: list[PairPlan]) -> None:
    for plan in plans:
        change = target.execute(
            "SELECT change_id FROM change_detection WHERE location_id = ? AND before_mosaic_no = ? AND after_mosaic_no = ?",
            [plan.location_id, plan.before_mosaic_no, plan.after_mosaic_no],
        ).fetchall()
        if len(change) != 1:
            raise RuntimeError(f"Expected one change row after migration for pair {plan.pair_id}; found {len(change)}")
        change_id = change[0][0]
        count = target.execute(
            "SELECT COUNT(*) FROM feature_shapes WHERE change_id = ? AND source_type = 'change'",
            [change_id],
        ).fetchone()[0]
        if count != len(plan.shape_rows):
            raise RuntimeError(f"Shape count mismatch for pair {plan.pair_id}: expected {len(plan.shape_rows)}, got {count}")

    orphan_locations = target.execute(
        "SELECT COUNT(*) FROM feature_shapes f LEFT JOIN locations l USING (location_id) WHERE l.location_id IS NULL"
    ).fetchone()[0]
    orphan_changes = target.execute(
        "SELECT COUNT(*) FROM feature_shapes f LEFT JOIN change_detection c USING (change_id) "
        "WHERE f.change_id IS NOT NULL AND c.change_id IS NULL"
    ).fetchone()[0]
    if orphan_locations or orphan_changes:
        raise RuntimeError(f"Foreign-key validation failed: location orphans={orphan_locations}, change orphans={orphan_changes}")


def apply_plan(target: duckdb.DuckDBPyConnection, plans: list[PairPlan]) -> None:
    next_change_id = target.execute("SELECT COALESCE(MAX(change_id), 0) + 1 FROM change_detection").fetchone()[0]
    next_shape_id = target.execute("SELECT COALESCE(MAX(shape_id), 0) + 1 FROM feature_shapes").fetchone()[0]
    migration_time = datetime.now()
    for plan in tqdm(plans, desc="Migrating annotation pairs", unit="pair"):
        change_id = plan.change_id
        if change_id is None:
            change_id = next_change_id
            next_change_id += 1
            predict_file = f"{plan.location_name}_{plan.before_date.isoformat()}_{plan.after_date.isoformat()}"
            target.execute(
                "INSERT INTO change_detection (change_id, location_id, before_mosaic_no, after_mosaic_no, predict_file, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [change_id, plan.location_id, plan.before_mosaic_no, plan.after_mosaic_no, predict_file, migration_time],
            )
        target.execute("DELETE FROM feature_shapes WHERE change_id = ? AND source_type = 'change'", [change_id])
        for feature_class, area_sq_m, geometry_wkt in plan.shape_rows:
            target.execute(
                "INSERT INTO feature_shapes (shape_id, source_type, change_id, location_id, mosaic_no, feature_class, "
                "area_sq_m, geometry_wkt, created_at, geom) VALUES (?, 'change', ?, ?, ?, ?, ?, ?, ?, ST_GeomFromText(?))",
                [next_shape_id, change_id, plan.location_id, plan.after_mosaic_no, feature_class, area_sq_m, geometry_wkt, migration_time, geometry_wkt],
            )
            next_shape_id += 1


def merge_plans(groups: Iterable[list[PairPlan]]) -> tuple[list[PairPlan], int]:
    """Combine plans from several exports: one plan per (place, before mosaic, after mosaic); most polygons wins."""
    merged: dict[tuple[int, int, int], PairPlan] = {}
    replaced = 0
    for plans in groups:
        for plan in plans:
            key = (plan.location_id, plan.before_mosaic_no, plan.after_mosaic_no)
            current = merged.get(key)
            if current is None:
                merged[key] = plan
            else:
                replaced += 1
                if len(plan.shape_rows) > len(current.shape_rows):
                    merged[key] = plan
    return list(merged.values()), replaced


def replacement_summary(target: duckdb.DuckDBPyConnection, plans: list[PairPlan]) -> tuple[int, int, int, int]:
    """(pairs that already have shapes, existing shapes, new shapes for those pairs, pairs whose shapes would shrink)."""
    existing_pairs = existing_shapes = new_shapes = shrinking = 0
    for plan in plans:
        if plan.change_id is None:
            continue
        count = target.execute("SELECT COUNT(*) FROM feature_shapes WHERE change_id = ? AND source_type = 'change'", [plan.change_id]).fetchone()[0]
        if count:
            existing_pairs += 1
            existing_shapes += count
            new_shapes += len(plan.shape_rows)
            shrinking += len(plan.shape_rows) < count
    return existing_pairs, existing_shapes, new_shapes, shrinking


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, action="append", help="Annotation export DuckDB (repeat to combine several exports)")
    parser.add_argument("--db", required=True, type=Path, help="GeoInt master DuckDB")
    parser.add_argument("--backup", type=Path, help="Byte-for-byte backup of --db; required with --apply")
    parser.add_argument("--apply", action="store_true", help="Commit the migration; default is a dry-run")
    parser.add_argument("--allow-skips", action="store_true", help="Allow source pairs without a matching existing place/mosaic")
    parser.add_argument("--alias", action="append", default=[], metavar="ANNOTATION_NAME=MASTER_NAME",
                        help='Treat an annotation place name as an existing GeoInt place, e.g. --alias "Qizil Jinga=Qizil Jilga" (repeatable)')
    parser.add_argument("--allow-shrink", action="store_true", help="Also replace pairs whose new polygon count is LOWER than what GeoInt already has (default: keep them)")
    parser.add_argument("--keep-existing", action="store_true", help="Do not touch pairs that already have shapes; only fill pairs that have none")
    args = parser.parse_args()

    aliases: dict[str, str] = {}
    for item in args.alias:
        name, sep, master = item.partition("=")
        if not sep or not name.strip() or not master.strip():
            raise SystemExit(f"--alias must look like ANNOTATION_NAME=MASTER_NAME (got {item!r})")
        aliases[name.strip()] = master.strip()
    source_paths = [path.expanduser().resolve() for path in args.source]
    db_path = args.db.expanduser().resolve()
    for source_path in source_paths:
        if not source_path.is_file():
            raise SystemExit(f"Source export does not exist: {source_path}")
    if not db_path.is_file():
        raise SystemExit(f"Master database does not exist: {db_path}")
    if args.apply:
        if not args.backup:
            raise SystemExit("--backup is required with --apply")
        backup_path = args.backup.expanduser().resolve()
        if not backup_path.is_file():
            raise SystemExit(f"Backup does not exist: {backup_path}")
        if backup_path.stat().st_size != db_path.stat().st_size or sha256(backup_path) != sha256(db_path):
            raise SystemExit("Backup is not byte-for-byte identical to the current master database; refusing to write.")

    try:
        # A dry-run must not even open the master in write mode: DuckDB may update
        # file metadata/checkpoints when a writable connection is opened.
        target = duckdb.connect(str(db_path), read_only=not args.apply)
    except duckdb.IOException as exc:
        raise SystemExit(
            f"Cannot open {db_path}: {exc}\nThe GeoInt backend holds the database open. Stop it first "
            "(docker compose stop backend), run the migration, then start it again."
        )
    sources: list[tuple[str, duckdb.DuckDBPyConnection]] = [(path.name, duckdb.connect(str(path), read_only=True)) for path in source_paths]
    try:
        for _label, source in sources:
            require_schema(source, target)
        before_counts = table_counts(target)
        groups: list[list[PairPlan]] = []
        skipped: Counter[str] = Counter()
        notes: list[str] = []
        source_pairs = 0
        for label, source in sources:
            plans, skipped_here, notes_here = make_plan(source, target, label, aliases)
            groups.append(plans)
            skipped.update(skipped_here)
            notes.extend(f"[{label}] {note}" for note in notes_here)
            source_pairs += source.execute("SELECT COUNT(*) FROM annotation_pairs").fetchone()[0]
        plans, overlapped = merge_plans(groups)
        if args.keep_existing:
            kept = [p for p in plans if p.change_id is None or not target.execute(
                "SELECT 1 FROM feature_shapes WHERE change_id = ? AND source_type = 'change' LIMIT 1", [p.change_id]).fetchone()]
            notes.append(f"--keep-existing: {len(plans) - len(kept)} pairs that already have shapes are left untouched")
            plans = kept
        if not args.allow_shrink:
            kept_plans: list[PairPlan] = []
            shrinking_pairs: list[str] = []
            for plan in plans:
                existing = 0 if plan.change_id is None else target.execute(
                    "SELECT COUNT(*) FROM feature_shapes WHERE change_id = ? AND source_type = 'change'", [plan.change_id]).fetchone()[0]
                if existing > len(plan.shape_rows):
                    shrinking_pairs.append(f"{plan.location_name} {plan.before_date} -> {plan.after_date}: GeoInt has {existing}, export has {len(plan.shape_rows)}")
                else:
                    kept_plans.append(plan)
            if shrinking_pairs:
                notes.append(f"left unchanged because GeoInt already holds MORE polygons than the export ({len(shrinking_pairs)}; use --allow-shrink to replace):")
                notes.extend(f"    {line}" for line in shrinking_pairs)
            plans = kept_plans
        if skipped and not args.allow_skips:
            raise SystemExit(f"Refusing to continue with skipped source pairs: {dict(skipped)}. Use --allow-skips after reviewing them.\n"
                             + "\n".join(f"  {note}" for note in notes))

        existing_pairs, existing_shapes, new_for_existing, shrinking = replacement_summary(target, plans)
        print(f"Sources: {len(sources)} | source pairs: {source_pairs}" + (f" | pairs present in several exports: {overlapped}" if overlapped else ""))
        print(f"Source polygons/rings to migrate: {sum(len(p.shape_rows) for p in plans)}")
        print(f"Matched pairs: {len(plans)}")
        print(f"Skipped pairs: {dict(skipped) or 'none'}")
        print(f"Pairs that already have shapes (will be replaced): {existing_pairs} ({existing_shapes} -> {new_for_existing} shapes); {shrinking} would end with FEWER shapes")
        for note in notes:
            print(f"  {note}")
        if not args.apply:
            print("Dry-run only: master database was not changed.")
            return

        target.execute("BEGIN TRANSACTION")
        try:
            apply_plan(target, plans)
            verify_plan(target, plans)
            after_counts = table_counts(target)
            for table, count in before_counts.items():
                if table not in MODIFIED_TABLES and after_counts.get(table) != count:
                    raise RuntimeError(f"Unrelated table changed: {table}: {count} -> {after_counts.get(table)}")
            target.execute("COMMIT")
        except BaseException:
            target.execute("ROLLBACK")
            raise

        print("Migration committed and verified.")
        print(f"feature_shapes: {before_counts.get('feature_shapes', 0)} -> {after_counts.get('feature_shapes', 0)}")
        print(f"change_detection: {before_counts.get('change_detection', 0)} -> {after_counts.get('change_detection', 0)}")
        print("Next: start the backend with FORTRESS_FORCE_CATALOG_SYNC_ON_STARTUP=true once (then remove it) so catalog_changes mirrors the new pairs.")
    finally:
        for _label, source in sources:
            source.close()
        target.close()


if __name__ == "__main__":
    main()
