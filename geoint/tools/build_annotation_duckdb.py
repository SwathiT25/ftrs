#!/usr/bin/env python3
"""Create a portable DuckDB catalog from a GeoInt annotation tree (zips and/or folders).

This script is independent from the running GeoInt database: it never connects to,
inspects, or modifies the production master DB. It writes a NEW DuckDB file with:

* ``annotation_pairs``  - one row per source (zip or folder) of a location/date pair;
* ``annotation_files``  - every file inside each pair, with its relative path;
* ``annotation_shapes`` - every annotation polygon (original pixel points + tile);
* ``annotation_issues`` - everything that was skipped, repaired, ambiguous or odd;
* ``export_manifest``   - format version, tool/DuckDB versions, counts, issue totals.

Images are NOT copied into DuckDB; source-relative paths are kept so the catalog can
be migrated later (see ``migrate_annotation_duckdb.py``).

Where the data comes from (per place/date pair):

* If the pair exists UNZIPPED (a folder), the folder is used and the zip is not read.
* If there is no folder, the pair is read from its ZIP.
* If the folder exists but is unusable (empty, or no annotation JSON), the zip is used instead.
* ``--root`` can be given more than once, so an unzipped tree and a zipped tree can be combined, e.g.
  ``--root E:\\Annotae_dataset\\annotations_unzipped --root E:\\Annotae_dataset\\annotations``.
  The same rule applies across roots, and inside a single root that holds both ``X`` and ``X.zip``.

What it handles (found in the real annotation tree):

* Pairs delivered as ``.zip`` files or as unzipped folders, in the same tree.
  Zips are read IN MEMORY - nothing is extracted, so a 24 GB tree needs no scratch space.
* Browser-download suffixes such as ``Place_01-02-2021_05-02-2021 (1).zip``. The suffix is
  stripped for date parsing (v1 silently dropped these pairs). When the same location/date pair
  exists more than once, EVERY version is stored and exactly one is marked ``is_primary``
  (most accepted polygons, then most JSON files, then newest); the rest are ``superseded_by`` it.
* JSON with a UTF-8 BOM, invalid JSON, empty annotations, unknown colours, missing tile
  coordinates - each is recorded in ``annotation_issues`` instead of vanishing.
* Pairs whose before date is later than the after date are kept but flagged
  (``date_order_ok = false``); the migration skips them for a human to fix.
* Atomic output: the file is built as ``<output>.partial``, verified, then renamed.

Example (unzipped first, zipped as the fallback)::

    py build_annotation_duckdb.py ^
      --root "E:\\Annotae_dataset\\annotations_unzipped" ^
      --root "E:\\Annotae_dataset\\annotations" ^
      --output "E:\\Annotae_dataset\\annotations_export.duckdb"

Example (Linux)::

    python3 tools/build_annotation_duckdb.py \\
        --root "$GEOINT_NAS_ROOT/annotations" \\
        --output annotations_export.duckdb

Example (Windows)::

    py -m pip install duckdb tqdm
    py build_annotation_duckdb.py --root "E:\\Annotae_dataset\\annotations" --output "E:\\Annotae_dataset\\annotations_export.duckdb"

Exit status: 0 on success; 1 when ``--strict`` is given and any ``error`` issue was found;
2 on a usage/verification failure (no output file is left behind in that case).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

import duckdb

try:
    from tqdm import tqdm
except ImportError:  # progress bar is optional
    def tqdm(iterable: Iterable[Any], **_kwargs: Any) -> Iterable[Any]:
        return iterable


TOOL_VERSION = "2.0"
EXPORT_FORMAT = "geoint.annotation-export.v2"

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
WORLDFILE_EXTENSIONS = {".pgw", ".jgw", ".tfw", ".wld"}
DATE_FORMATS = ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y%m%d")
CONTENT_DIRS = ("past", "present", "json", "annotation", "mask")
# "Name_01-02-2021_05-02-2021 (1)", "... - Copy", "... - Copy (2)": browser / OS duplicate suffixes.
VARIANT_RE = re.compile(r"(?:\s*\(\d+\)|\s*-\s*copy(?:\s*\(\d+\))?)+\s*$", re.IGNORECASE)
TILE_RE = re.compile(r"_(\d{1,2})_(\d{1,8})_(\d{1,8})(?=_|\.|$)")
# Mirrors the active GeoInt ingestion scanner: only these four colours become feature_shapes.
COLOR_TO_CLASS = {
    "#ca8a04": "Road",
    "#b91c1c": "Infrastructure",
    "#15803d": "Military Deployment",
    "#1d4ed8": "Others",
}

SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO = "error", "warning", "info"


# --------------------------------------------------------------------------- name / path parsing
def parse_date(value: str) -> date | None:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def split_variant(stem: str) -> tuple[str, str]:
    """``'A_01-02-2021_05-02-2021 (1)'`` -> (``'A_01-02-2021_05-02-2021'``, ``'(1)'``)."""
    match = VARIANT_RE.search(stem)
    if not match:
        return stem, ""
    return stem[: match.start()], match.group(0).strip()


def pair_dates(name: str) -> tuple[date, date] | None:
    parts = name.rsplit("_", 2)
    if len(parts) != 3:
        return None
    before, after = parse_date(parts[-2]), parse_date(parts[-1])
    return (before, after) if before and after else None


def tile_coordinates(filename: str) -> tuple[int, int, int] | None:
    """The XYZ tile in a file name. The LAST ``_z_x_y`` wins, and impossible tiles are rejected."""
    found: tuple[int, int, int] | None = None
    for match in TILE_RE.finditer(filename):
        z, x, y = (int(match.group(i)) for i in (1, 2, 3))
        if 0 <= z <= 24 and 0 <= x < 2**z and 0 <= y < 2**z:
            found = (z, x, y)
    return found


def side_for(relative: PurePosixPath) -> str:
    parts = [p.lower() for p in relative.parts]
    name = parts[-1]
    if "past" in parts[:-1] or name.startswith("past_mosaic"):
        return "past"
    if "present" in parts[:-1] or name.startswith("present_mosaic"):
        return "present"
    if "json" in parts[:-1]:
        return "annotation"
    if "mask" in parts[:-1]:
        return "mask"
    if "annotation" in parts[:-1]:
        return "annotation_overlay"
    return "other"


def file_kind(relative: PurePosixPath, side: str) -> str:
    ext = relative.suffix.lower()
    if ext == ".json":
        return "annotation_json"
    if side == "mask":
        return "mask"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in WORLDFILE_EXTENSIONS:
        return "worldfile"
    return "other"


def safe_member(name: str) -> PurePosixPath | None:
    """A normalised archive member path, or None when it is absolute / escapes the archive."""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or any(part == ".." for part in path.parts):
        return None
    return path


# --------------------------------------------------------------------------- sources (zip or folder)
@dataclass(frozen=True)
class Member:
    relative: PurePosixPath
    size: int
    modified: datetime | None


class Source:
    kind = ""

    def members(self) -> tuple[list[Member], list[str]]:  # (members, unsafe member names)
        raise NotImplementedError

    def read(self, member: Member) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass


class ZipSource(Source):
    kind = "zip"

    def __init__(self, path: Path) -> None:
        self.zf = zipfile.ZipFile(path)
        self._names: dict[PurePosixPath, str] = {}

    def members(self) -> tuple[list[Member], list[str]]:
        out: list[Member] = []
        unsafe: list[str] = []
        for info in self.zf.infolist():
            if info.is_dir():
                continue
            rel = safe_member(info.filename)
            if rel is None:
                unsafe.append(info.filename)
                continue
            try:
                modified = datetime(*info.date_time)
            except ValueError:
                modified = None
            self._names[rel] = info.filename
            out.append(Member(rel, info.file_size, modified))
        return out, unsafe

    def read(self, member: Member) -> bytes:
        return self.zf.read(self._names[member.relative])

    def close(self) -> None:
        self.zf.close()


class DirSource(Source):
    kind = "directory"

    def __init__(self, path: Path) -> None:
        self.root = path

    def members(self) -> tuple[list[Member], list[str]]:
        out: list[Member] = []
        for current, dirs, files in os.walk(self.root, followlinks=False):
            dirs.sort()
            for filename in sorted(files):
                full = Path(current) / filename
                try:
                    stat = full.stat()
                except OSError:
                    continue
                out.append(Member(PurePosixPath(full.relative_to(self.root).as_posix()), stat.st_size, datetime.fromtimestamp(stat.st_mtime)))
        return out, []

    def read(self, member: Member) -> bytes:
        return (self.root / member.relative.as_posix()).read_bytes()


def content_prefix(members: list[Member]) -> PurePosixPath:
    """Allow one wrapper folder around past/present/json (as the original zips sometimes have)."""
    def has_content(prefix: PurePosixPath) -> bool:
        depth = len(prefix.parts)
        return any(len(m.relative.parts) > depth and m.relative.parts[depth].lower() in CONTENT_DIRS and m.relative.parts[:depth] == prefix.parts for m in members)

    root = PurePosixPath(".")
    if has_content(root):
        return root
    for first in sorted({m.relative.parts[0] for m in members if len(m.relative.parts) > 1}):
        if has_content(PurePosixPath(first)):
            return PurePosixPath(first)
    return root


# --------------------------------------------------------------------------- parsed result of one pair
@dataclass
class Issue:
    severity: str
    code: str
    detail: str
    path: str = ""


@dataclass
class PairData:
    location: str
    pair_name: str          # as found on disk, without .zip
    base_name: str          # without the duplicate suffix
    variant: str
    before: date | None
    after: date | None
    source_kind: str
    source_relative: str
    modified: datetime | None
    source_root: str = ""
    files: list[dict[str, Any]] = field(default_factory=list)
    shapes: list[dict[str, Any]] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @property
    def accepted_shapes(self) -> int:
        return sum(1 for s in self.shapes if s["accepted"])


def iter_annotations(value: Any) -> Iterable[tuple[str, dict[str, Any]]]:
    if not isinstance(value, dict):
        return
    for group in ("annotations_b", "annotations_a"):
        items = value.get(group, [])
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                yield group, item


def read_pair(root: Path, location: str, item: Path, keep_json_text: bool) -> PairData:
    """Read one zip/folder completely in memory. Never raises: problems become issues."""
    is_zip = item.is_file()
    stem = item.stem if is_zip else item.name
    base, variant = split_variant(stem)
    dates = pair_dates(base)
    source_relative = item.relative_to(root).as_posix()
    data = PairData(location, stem, base, variant, dates[0] if dates else None, dates[1] if dates else None,
                    "zip" if is_zip else "directory", source_relative, None, str(root))
    if dates is None:
        data.issues.append(Issue(SEVERITY_ERROR, "unparsable_pair_name", f"cannot read two dates from '{stem}' (expected Name_DD-MM-YYYY_DD-MM-YYYY)", source_relative))
        return data
    if variant:
        data.issues.append(Issue(SEVERITY_INFO, "duplicate_suffix", f"suffix '{variant}' ignored when reading the pair name", source_relative))
    if dates[0] > dates[1]:
        data.issues.append(Issue(SEVERITY_WARNING, "reversed_dates", f"before date {dates[0]} is later than after date {dates[1]}", source_relative))

    source: Source | None = None
    try:
        source = ZipSource(item) if is_zip else DirSource(item)
        members, unsafe = source.members()
        for name in unsafe:
            data.issues.append(Issue(SEVERITY_WARNING, "unsafe_member", f"archive member '{name}' escapes the archive and was ignored", source_relative))
        if not members:
            data.issues.append(Issue(SEVERITY_ERROR, "empty_pair", "no files found", source_relative))
            return data
        prefix = content_prefix(members)
        data.modified = max((m.modified for m in members if m.modified), default=None)
        annotation_counter: Counter[str] = Counter()
        bad_colors: Counter[str] = Counter()
        no_tile = 0
        for member in sorted(members, key=lambda m: m.relative.as_posix()):
            try:
                inner = member.relative.relative_to(prefix)
            except ValueError:
                inner = member.relative
            side = side_for(inner)
            kind = file_kind(inner, side)
            tile = tile_coordinates(member.relative.name)
            relative_path = f"{source_relative}!/{inner.as_posix()}" if is_zip else f"{source_relative}/{inner.as_posix()}"
            text: str | None = None
            payload: Any = None
            if kind == "annotation_json":
                try:
                    raw = source.read(member)
                    text = raw.decode("utf-8-sig", errors="replace")
                    payload = json.loads(text)
                except (OSError, zipfile.BadZipFile, ValueError, RuntimeError) as exc:
                    data.issues.append(Issue(SEVERITY_ERROR, "invalid_json", f"{type(exc).__name__}: {exc}"[:300], relative_path))
            data.files.append({
                "side": side, "kind": kind, "filename": member.relative.name, "relative_path": relative_path,
                "extension": member.relative.suffix.lower(), "size": member.size, "modified": member.modified,
                "tile": tile, "json_text": text if keep_json_text else None,
            })
            if payload is None:
                continue
            for group, annotation in iter_annotations(payload):
                index = annotation_counter[group]
                annotation_counter[group] += 1
                points = annotation.get("points")
                if not isinstance(points, list) or not points:
                    data.issues.append(Issue(SEVERITY_WARNING, "empty_points", f"{group}[{index}] has no points", relative_path))
                    continue
                raw_color = str(annotation.get("color") or "") or None
                color = raw_color.lower() if raw_color else None
                label = str(annotation.get("label") or "").strip()
                accepted = color in COLOR_TO_CLASS
                if not accepted:
                    bad_colors[str(color)] += 1
                if accepted and tile is None:
                    no_tile += 1
                data.shapes.append({
                    "file_path": relative_path, "group": group, "index": index, "raw_color": raw_color, "color": color,
                    "feature_class": COLOR_TO_CLASS.get(color or "", label or "Unclassified"),
                    "points_json": json.dumps(points, separators=(",", ":")), "tile": tile, "accepted": accepted,
                })
        if bad_colors:
            data.issues.append(Issue(SEVERITY_INFO, "unmapped_colors", f"polygons with colours GeoInt does not import: {dict(bad_colors)}", source_relative))
        if no_tile:
            data.issues.append(Issue(SEVERITY_ERROR, "no_tile_coordinates", f"{no_tile} importable polygon(s) sit in files without z_x_y in the name; they cannot be georeferenced", source_relative))
        if not any(f["kind"] == "annotation_json" for f in data.files):
            data.issues.append(Issue(SEVERITY_WARNING, "no_json", "the pair contains no annotation JSON", source_relative))
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        data.issues.append(Issue(SEVERITY_ERROR, "unreadable_source", f"{type(exc).__name__}: {exc}"[:300], source_relative))
    finally:
        if source is not None:
            source.close()
    return data


# --------------------------------------------------------------------------- schema
SCHEMA = [
    "CREATE TABLE export_manifest (key VARCHAR PRIMARY KEY, value VARCHAR NOT NULL)",
    """CREATE TABLE annotation_pairs (
        pair_id BIGINT PRIMARY KEY, pair_key VARCHAR NOT NULL, location_name VARCHAR NOT NULL, pair_name VARCHAR NOT NULL,
        before_date DATE NOT NULL, after_date DATE NOT NULL, source_kind VARCHAR NOT NULL, source_relative_path VARCHAR NOT NULL,
        content_relative_path VARCHAR NOT NULL, has_past BOOLEAN NOT NULL, has_present BOOLEAN NOT NULL,
        json_file_count INTEGER NOT NULL, file_count INTEGER NOT NULL, exported_at TIMESTAMP NOT NULL,
        variant VARCHAR NOT NULL DEFAULT '', is_primary BOOLEAN NOT NULL DEFAULT TRUE, superseded_by BIGINT,
        date_order_ok BOOLEAN NOT NULL DEFAULT TRUE, shape_count INTEGER NOT NULL DEFAULT 0,
        accepted_shape_count INTEGER NOT NULL DEFAULT 0, source_modified_at TIMESTAMP, source_root VARCHAR NOT NULL DEFAULT '')""",
    """CREATE TABLE annotation_files (
        file_id BIGINT PRIMARY KEY, file_key VARCHAR NOT NULL UNIQUE, pair_id BIGINT NOT NULL, side VARCHAR NOT NULL,
        file_kind VARCHAR NOT NULL, filename VARCHAR NOT NULL, relative_path VARCHAR NOT NULL, extension VARCHAR NOT NULL,
        size_bytes BIGINT NOT NULL, modified_at TIMESTAMP, tile_z INTEGER, tile_x INTEGER, tile_y INTEGER, json_text VARCHAR)""",
    """CREATE TABLE annotation_shapes (
        shape_id BIGINT PRIMARY KEY, shape_key VARCHAR NOT NULL UNIQUE, pair_id BIGINT NOT NULL, file_id BIGINT NOT NULL,
        source_group VARCHAR NOT NULL, annotation_index INTEGER NOT NULL, raw_color VARCHAR, color VARCHAR,
        feature_class VARCHAR NOT NULL, points_json VARCHAR NOT NULL, tile_z INTEGER, tile_x INTEGER, tile_y INTEGER,
        accepted_by_geoint BOOLEAN NOT NULL)""",
    """CREATE TABLE annotation_issues (
        issue_id BIGINT PRIMARY KEY, pair_id BIGINT, severity VARCHAR NOT NULL, code VARCHAR NOT NULL,
        detail VARCHAR NOT NULL, relative_path VARCHAR)""",
    "CREATE INDEX annotation_pairs_location_date ON annotation_pairs(location_name, before_date, after_date)",
    "CREATE INDEX annotation_pairs_key ON annotation_pairs(pair_key)",
    "CREATE INDEX annotation_files_pair ON annotation_files(pair_id)",
    "CREATE INDEX annotation_shapes_pair ON annotation_shapes(pair_id)",
]


@dataclass
class Totals:
    candidates: int = 0
    pairs: int = 0
    files: int = 0
    shapes: int = 0
    accepted_shapes: int = 0
    issues: Counter = field(default_factory=Counter)
    pair_id: int = 0
    file_id: int = 0
    shape_id: int = 0
    issue_id: int = 0


def insert_rows(conn: duckdb.DuckDBPyConnection, table: str, columns: int, rows: list[list[Any]], chunk: int = 200) -> None:
    """Multi-row INSERTs: far faster than executemany(), which DuckDB runs one row at a time."""
    if not rows:
        return
    marks = "(" + ",".join("?" * columns) + ")"
    for start in range(0, len(rows), chunk):
        part = rows[start:start + chunk]
        conn.execute(f"INSERT INTO {table} VALUES " + ",".join([marks] * len(part)), [value for row in part for value in row])


def write_pair(conn: duckdb.DuckDBPyConnection, totals: Totals, data: PairData, keep_pair_row: bool) -> None:
    pair_id: int | None = None
    if keep_pair_row:
        totals.pair_id += 1
        pair_id = totals.pair_id
        pair_key = f"{data.location}|{data.before.isoformat()}|{data.after.isoformat()}"   # type: ignore[union-attr]
        files = data.files
        json_count = sum(f["kind"] == "annotation_json" for f in files)
        conn.execute(
            "INSERT INTO annotation_pairs (pair_id, pair_key, location_name, pair_name, before_date, after_date, source_kind, source_relative_path,"
            " content_relative_path, has_past, has_present, json_file_count, file_count, exported_at, variant, is_primary, superseded_by,"
            " date_order_ok, shape_count, accepted_shape_count, source_modified_at, source_root) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [pair_id, pair_key, data.location, data.pair_name, data.before, data.after, data.source_kind, data.source_relative, data.source_relative,
             any(f["side"] == "past" for f in files), any(f["side"] == "present" for f in files), json_count, len(files), datetime.now(),
             data.variant, True, None, data.before <= data.after, len(data.shapes), data.accepted_shapes, data.modified, data.source_root],   # type: ignore[operator]
        )
        file_ids: dict[str, int] = {}
        rows = []
        for f in files:
            totals.file_id += 1
            file_ids[f["relative_path"]] = totals.file_id
            z, x, y = f["tile"] or (None, None, None)
            rows.append([totals.file_id, f"{pair_key}|{f['relative_path']}", pair_id, f["side"], f["kind"], f["filename"], f["relative_path"],
                         f["extension"], f["size"], f["modified"], z, x, y, f["json_text"]])
        insert_rows(conn, "annotation_files", 14, rows)
        shape_rows = []
        for s in data.shapes:
            totals.shape_id += 1
            z, x, y = s["tile"] or (None, None, None)
            shape_rows.append([totals.shape_id, f"{pair_key}|{s['file_path']}|{s['group']}|{s['index']}", pair_id, file_ids[s["file_path"]], s["group"],
                               s["index"], s["raw_color"], s["color"], s["feature_class"], s["points_json"], z, x, y, s["accepted"]])
        insert_rows(conn, "annotation_shapes", 14, shape_rows)
        totals.pairs += 1
        totals.files += len(files)
        totals.shapes += len(data.shapes)
        totals.accepted_shapes += data.accepted_shapes
    for issue in data.issues:
        totals.issue_id += 1
        totals.issues[(issue.severity, issue.code)] += 1
        conn.execute("INSERT INTO annotation_issues VALUES (?,?,?,?,?,?)", [totals.issue_id, pair_id, issue.severity, issue.code, issue.detail, issue.path])


def mark_primaries(conn: duckdb.DuckDBPyConnection, totals: Totals) -> None:
    """One primary row per (location, before, after): most polygons, most JSON files, no duplicate suffix, newest."""
    groups = conn.execute("SELECT pair_key FROM annotation_pairs GROUP BY pair_key HAVING COUNT(*) > 1").fetchall()
    for (pair_key,) in groups:
        rows = conn.execute(
            "SELECT pair_id, variant, accepted_shape_count, json_file_count, source_modified_at, source_relative_path FROM annotation_pairs WHERE pair_key = ?",
            [pair_key],
        ).fetchall()
        rows.sort(key=lambda r: (-r[2], -r[3], r[1] != "", -(r[4].timestamp() if r[4] else 0.0), r[0]))
        winner = rows[0][0]
        conn.execute("UPDATE annotation_pairs SET is_primary = FALSE, superseded_by = ? WHERE pair_key = ? AND pair_id <> ?", [winner, pair_key, winner])
        totals.issue_id += 1
        totals.issues[(SEVERITY_WARNING, "duplicate_pair_versions")] += 1
        detail = "; ".join(f"{r[5]} ({r[2]} polygons, {r[3]} json)" for r in rows)
        conn.execute("INSERT INTO annotation_issues VALUES (?,?,?,?,?,?)",
                     [totals.issue_id, winner, SEVERITY_WARNING, "duplicate_pair_versions",
                      f"{len(rows)} versions of {pair_key}; kept the one with the most data. All versions: {detail}", rows[0][5]])


def verify(conn: duckdb.DuckDBPyConnection, totals: Totals) -> None:
    def scalar(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    checks = [
        (scalar("SELECT COUNT(*) FROM annotation_pairs") == totals.pairs, "pair count"),
        (scalar("SELECT COUNT(*) FROM annotation_files") == totals.files, "file count"),
        (scalar("SELECT COUNT(*) FROM annotation_shapes") == totals.shapes, "shape count"),
        (scalar("SELECT COUNT(*) FROM annotation_files f LEFT JOIN annotation_pairs p USING (pair_id) WHERE p.pair_id IS NULL") == 0, "files without a pair"),
        (scalar("SELECT COUNT(*) FROM annotation_shapes s LEFT JOIN annotation_files f USING (file_id) WHERE f.file_id IS NULL") == 0, "shapes without a file"),
        (scalar("SELECT COUNT(*) FROM (SELECT pair_key FROM annotation_pairs WHERE is_primary GROUP BY pair_key HAVING COUNT(*) > 1)") == 0, "pair keys with several primaries"),
        (scalar("SELECT COUNT(*) FROM (SELECT pair_key FROM annotation_pairs GROUP BY pair_key HAVING SUM(CASE WHEN is_primary THEN 1 ELSE 0 END) <> 1)") == 0, "pair keys without exactly one primary"),
        (scalar("SELECT COALESCE(SUM(shape_count), 0) FROM annotation_pairs") == totals.shapes, "per-pair shape totals"),
    ]
    failed = [name for ok, name in checks if not ok]
    if failed:
        raise RuntimeError(f"export verification failed: {', '.join(failed)}")


# --------------------------------------------------------------------------- driver
@dataclass(frozen=True)
class Candidate:
    root: Path
    location: str
    item: Path
    is_dir: bool


@dataclass
class Group:
    """Everything that describes one place/date pair across all roots."""
    primaries: list[Candidate]
    fallbacks: list[Candidate] = field(default_factory=list)   # zips, used only if the unzipped folder is unusable


def location_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def discover_root(root: Path, notes: list[Issue]) -> list[Candidate]:
    candidates: list[Candidate] = []
    for location_dir in sorted(p for p in root.iterdir() if not p.name.startswith(".")):
        if not location_dir.is_dir():
            notes.append(Issue(SEVERITY_INFO, "ignored_root_file", "file at the annotation root ignored", location_dir.relative_to(root).as_posix()))
            continue
        try:
            entries = sorted(location_dir.iterdir())
        except OSError as exc:
            notes.append(Issue(SEVERITY_ERROR, "unreadable_location", f"{type(exc).__name__}: {exc}", location_dir.name))
            continue
        found = 0
        for entry in entries:
            relative = entry.relative_to(root).as_posix()
            try:
                is_dir, is_file = entry.is_dir(), entry.is_file()
            except OSError as exc:
                notes.append(Issue(SEVERITY_ERROR, "unreadable_entry", f"{type(exc).__name__}: {exc}", relative))
                continue
            if is_dir or (is_file and entry.suffix.lower() == ".zip"):
                candidates.append(Candidate(root, location_dir.name, entry, is_dir))
                found += 1
            elif not entry.name.startswith("."):
                notes.append(Issue(SEVERITY_INFO, "ignored_file", f"'{entry.name}' is not a pair folder or zip", relative))
        if not found:
            notes.append(Issue(SEVERITY_INFO, "no_pairs_in_location", "no pair folders or zips", location_dir.name))
    return candidates


def group_candidates(candidates: list[Candidate]) -> list[Group]:
    """One group per place/date pair: unzipped folders are primary, zips are the fallback."""
    groups: list[Group] = []
    buckets: dict[tuple[str, date, date], list[Candidate]] = {}
    for candidate in candidates:
        stem = candidate.item.name if candidate.is_dir else candidate.item.stem
        dates = pair_dates(split_variant(stem)[0])
        if dates is None:
            groups.append(Group([candidate]))        # unparsable name: reported as an issue when it is read
            continue
        buckets.setdefault((location_key(candidate.location), dates[0], dates[1]), []).append(candidate)
    for members in buckets.values():
        folders = [c for c in members if c.is_dir]
        zips = [c for c in members if not c.is_dir]
        groups.append(Group(folders, zips) if folders else Group(zips))
    return groups


def usable(data: PairData) -> bool:
    return data.before is not None and any(f["kind"] == "annotation_json" for f in data.files)


def read_group(group: Group, keep_json_text: bool) -> list[PairData]:
    """Read the unzipped folder(s); read the zip(s) only when there is no folder or the folder is unusable."""
    results = [read_pair(c.root, c.location, c.item, keep_json_text) for c in group.primaries]
    if not group.fallbacks:
        return results
    if any(usable(d) for d in results):
        for zipped in group.fallbacks:
            results[0].issues.append(Issue(SEVERITY_INFO, "zip_ignored_unzipped_exists",
                                           "not read: the unzipped folder for this pair exists and was used",
                                           zipped.item.relative_to(zipped.root).as_posix()))
        return results
    for zipped in group.fallbacks:
        data = read_pair(zipped.root, zipped.location, zipped.item, keep_json_text)
        data.issues.append(Issue(SEVERITY_INFO, "fell_back_to_zip", "the unzipped folder is missing, empty or has no annotation JSON; the zip was used", data.source_relative))
        results.append(data)
    return results


def discover(roots: list[Path], totals: Totals) -> tuple[list[Group], list[Issue]]:
    notes: list[Issue] = []
    candidates: list[Candidate] = []
    for root in roots:
        candidates.extend(discover_root(root, notes))
    groups = group_candidates(candidates)
    totals.candidates = len(groups)
    return groups, notes


def build(root: Path | list[Path], output: Path, overwrite: bool, workers: int, keep_json_text: bool, limit: int | None,
          progress: Callable[[Iterable[Any]], Iterable[Any]] | None = None) -> Totals:
    requested = [root] if isinstance(root, Path) else list(root)
    roots: list[Path] = []
    for item in requested:
        resolved = item.expanduser().resolve()
        if not resolved.is_dir():
            raise SystemExit(f"Annotation root is not a directory: {resolved}")
        if resolved not in roots:
            roots.append(resolved)
    output = output.expanduser().resolve()
    if output.exists() and not overwrite:
        raise SystemExit(f"Output already exists: {output}\nUse --overwrite only to regenerate it deliberately.")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".partial")
    for leftover in (partial, partial.with_name(partial.name + ".wal")):
        if leftover.exists():
            leftover.unlink()

    totals = Totals()
    candidates, notes = discover(roots, totals)
    if limit:
        candidates = candidates[:limit]
        totals.candidates = len(candidates)

    conn = duckdb.connect(str(partial))
    try:
        for statement in SCHEMA:
            conn.execute(statement)
        conn.begin()
        for note in notes:
            totals.issue_id += 1
            totals.issues[(note.severity, note.code)] += 1
            conn.execute("INSERT INTO annotation_issues VALUES (?,?,?,?,?,?)", [totals.issue_id, None, note.severity, note.code, note.detail, note.path])

        def task(group: Group) -> list[PairData]:
            return read_group(group, keep_json_text)

        wrap = progress or (lambda it: tqdm(it, total=len(candidates), desc="Exporting annotation pairs", unit="pair"))
        batch = max(1, workers) * 8
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            def results() -> Iterable[list[PairData]]:
                for start in range(0, len(candidates), batch):
                    yield from pool.map(task, candidates[start:start + batch])    # ordered, bounded memory
            for datas in wrap(results()):
                for data in datas:
                    write_pair(conn, totals, data, keep_pair_row=data.before is not None and data.after is not None and bool(data.files))
        mark_primaries(conn, totals)
        errors = sum(n for (sev, _code), n in totals.issues.items() if sev == SEVERITY_ERROR)
        manifest = [
            ("export_format", EXPORT_FORMAT), ("tool_version", TOOL_VERSION), ("duckdb_version", duckdb.__version__),
            ("source_root", " | ".join(str(r) for r in roots)), ("created_at", datetime.now().isoformat(timespec="seconds")),
            ("date_format", "DD-MM-YYYY folder names (suffixes like ' (1)' ignored); stored as DuckDB DATE"),
            ("images_copied", "false; source-relative paths are preserved"),
            ("candidates", str(totals.candidates)), ("pairs", str(totals.pairs)), ("files", str(totals.files)),
            ("polygons", str(totals.shapes)), ("importable_polygons", str(totals.accepted_shapes)),
            ("error_issues", str(errors)), ("issue_totals", json.dumps({f"{sev}:{code}": n for (sev, code), n in sorted(totals.issues.items())})),
        ]
        conn.executemany("INSERT INTO export_manifest VALUES (?, ?)", manifest)
        conn.commit()
        verify(conn, totals)
        conn.execute("CHECKPOINT")
    except BaseException:
        conn.close()
        for leftover in (partial, partial.with_name(partial.name + ".wal")):
            if leftover.exists():
                leftover.unlink()
        raise
    conn.close()
    if output.exists():
        output.unlink()
    os.replace(partial, output)
    digest = hashlib.sha256()
    with output.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    output.with_name(output.name + ".sha256").write_text(f"{digest.hexdigest()}  {output.name}\n", encoding="utf-8")
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", required=True, action="append",
                        help="Annotation root: <root>/<location>/<pair folder or .zip>. Repeat to combine an unzipped tree and a zipped tree "
                             "(an unzipped pair folder is used when it exists, otherwise the zip)")
    parser.add_argument("--output", default="annotations_export.duckdb", help="New DuckDB file to create")
    parser.add_argument("--overwrite", action="store_true", help="Replace the requested output file")
    parser.add_argument("--workers", type=int, default=4, help="Parallel zip readers (default 4; network shares like 4-8)")
    parser.add_argument("--no-json-text", action="store_true", help="Do not store the raw JSON text (smaller file; polygons are still stored)")
    parser.add_argument("--limit", type=int, help="Only read the first N pairs (for a quick trial)")
    parser.add_argument("--report", type=Path, help="Also write all issues to this JSON file")
    parser.add_argument("--strict", action="store_true", help="Exit with status 1 when any error-level issue was found")
    args = parser.parse_args()
    try:
        totals = build([Path(r) for r in args.root], Path(args.output), args.overwrite, args.workers, not args.no_json_text, args.limit)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
    output = Path(args.output).expanduser().resolve()
    print(f"Created {output}")
    print(f"Checksum written to {output.name}.sha256 (verify after copying: sha256sum -c, or on Windows: certutil -hashfile {output.name} SHA256)")
    print(f"Pairs: {totals.pairs} of {totals.candidates} candidates | files: {totals.files} | polygons: {totals.shapes} (importable: {totals.accepted_shapes})")
    if totals.issues:
        print("Issues (see table annotation_issues):")
        for (severity, code), count in sorted(totals.issues.items(), key=lambda kv: (kv[0][0] != SEVERITY_ERROR, kv[0][0] != SEVERITY_WARNING, kv[0][1])):
            print(f"  [{severity:7}] {code}: {count}")
    if args.report:
        conn = duckdb.connect(str(output), read_only=True)
        rows = conn.execute("SELECT i.severity, i.code, i.detail, i.relative_path, p.pair_key FROM annotation_issues i LEFT JOIN annotation_pairs p USING (pair_id) ORDER BY 1, 2, 4").fetchall()
        conn.close()
        args.report.write_text(json.dumps([dict(zip(("severity", "code", "detail", "path", "pair_key"), r)) for r in rows], indent=1, default=str), encoding="utf-8")
        print(f"Issue report: {args.report}")
    print("No GeoInt master database was opened or changed.")
    errors = sum(n for (sev, _c), n in totals.issues.items() if sev == SEVERITY_ERROR)
    if args.strict and errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
