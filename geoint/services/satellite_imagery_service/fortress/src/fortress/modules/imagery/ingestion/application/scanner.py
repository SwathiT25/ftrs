"""NAS -> DuckDB ingestion for GeoInt's satellite database.

The active datasets are:

  mosaics       <nas_root>/Tiles/All locations images/zoom_15/<Location>/
                    mosaics/mosaic_<date>_zoom<Z>.png (+.pgw)
                -> geoint_master.duckdb: locations, mosaics

  annotations   <nas_root>/annotations_unzipped/<Location>/<pair_dir>/{past,present,json}/
                -> geoint_master.duckdb: change_detection, feature_shapes
                   (requires mosaics already ingested for date -> mosaic_no lookup)

Every ingest function is a safe re-run: already-present rows are detected and
skipped rather than re-inserted.

CLI usage (also importable -- see `modules/ingestion/service.py` for the
FastAPI job wrapper used by the Add Data dialog):

    python ingest.py mosaics --nas-root <mosaic-mount> --db geoint_master.duckdb
    python ingest.py annotations --nas-root <nas>/.../annotations_unzipped --db geoint_master.duckdb
    python ingest.py validate --db geoint_master.duckdb
    python ingest.py backfill-mosaic-stats --mount-root <mosaic-mount> --db geoint_master.duckdb
"""


from __future__ import annotations

import argparse
import contextlib
import math
import os
import re
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date as date_type
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

try:
    import duckdb
except ImportError as exc:  # pragma: no cover - environment guard
    raise SystemExit("duckdb is required: pip install duckdb") from exc

try:
    from PIL import Image
except ImportError as exc:  # pragma: no cover - environment guard
    raise SystemExit("Pillow is required: pip install Pillow") from exc

try:
    from shapely.geometry import Polygon
except ImportError as exc:  # pragma: no cover - environment guard
    raise SystemExit("shapely is required: pip install shapely") from exc

ProgressFn = Callable[[str], None]


def _noop(_message: str) -> None:
    return None


# --------------------------------------------------------------------------
# Shared constants (mirrors pipeline.py's, so the paths this writes remain
# byte-identical in shape to what's already in the DB -- see each function's
# docstring for the specific quirk it's replicating).
# --------------------------------------------------------------------------

# Declared in .env, not hardcoded -- this deployment's real NAS server/share/
# path-prefix identity (see GEOINT_MOSAIC_SMB_SERVER/GEOINT_MOSAIC_SMB_SHARE/
# GEOINT_MOSAIC_UNC_PREFIX in docker-compose.yml/.env). No real-looking
# fallback values here on purpose: an unset env var means an empty/incomplete
# UNC string gets stamped into the DB (obviously wrong, easy to notice) rather
# than silently defaulting to some other deployment's server/share. This only
# affects the *stored* mosaics.mosaic_path string -- actual file reads always
# go through the already-mounted filesystem path (nas_root), never these.
NAS_SERVER = os.environ.get("GEOINT_MOSAIC_SMB_SERVER", "")
NAS_SHARE = os.environ.get("GEOINT_MOSAIC_SMB_SHARE", "")
# "/"-separated path segments prepended before "<All location(s) images
# folder>/zoom_15/<Location>/mosaics/<filename>" in the stored UNC path (see
# ingest_mosaics()'s own unc_prefix param) -- e.g. "Medium_Satellite_Image/
# Common_Team/Tiles" for the original "Nets" share, or empty for a share that
# has "All location(s) images" directly at its root.
NAS_UNC_PREFIX: tuple[str, ...] = tuple(
    p for p in os.environ.get("GEOINT_MOSAIC_UNC_PREFIX", "").split("/") if p
)

# The colour->feature-class map annotation JSONs use (pipeline.py's COLOR_MAP).
# Only polygons whose colour is one of these are real annotations; anything
# else is drawing noise from the annotation tool and is dropped, same as the
# source pipeline.
COLOR_MAP = {
    "#ca8a04": "Road",
    "#b91c1c": "Infrastructure",
    "#15803d": "Military Deployment",
    "#1d4ed8": "Others",
}
_COLOR_MAP_LOWER = {k.lower(): v for k, v in COLOR_MAP.items()}

_MOSAIC_RE = re.compile(r"mosaic_(\d{4}-\d{2}-\d{2})_zoom_?(\d+)\.png$", re.I)
# `(?:_mosaic)?` and the trailing `(?: \(\d+\))?` are real variants observed on
# the live NAS (confirmed against existing DB rows, not hypothetical): e.g.
# "Rudok Bank_mosaic_2022-04-02_zoom15 (2).png" -> location "Rudok Bank", and
# "Finger VIII_1_2026-04-07_zoom15 (1).png" -> a second, distinct capture for
# the same location+date. Both already exist as real rows this exact way.
_STANDARD_RE = re.compile(r"^(.+?)(?:_mosaic)?_(\d{4}-\d{2}-\d{2})_zoom_?(\d+)(?: \(\d+\))?\.png$", re.I)
_CLOUD_RE = re.compile(r"^mosaic_(.+)_(\d{4}-\d{2}-\d{2})(?: \(\d+\))?\.png$", re.I)
_SKIP_SUFFIXES = (".pgw", ".aux.xml", ".db", ".lnk", ".html")
EARTH_RADIUS_M = 6378137.0


def _is_image(name: str) -> bool:
    lower = name.lower()
    return lower.endswith(".png") and not any(lower.endswith(s) for s in _SKIP_SUFFIXES if s != ".png")


def unc_path(*parts: str, server: str = "", share: str = "") -> str:
    """Path relative to the NAS IP (or full UNC if server is provided).
    Default is an IP-relative path: rf"\{share}\{rel}".
    This ensures no server IP is hardcoded into the database.
    """
    share = share or NAS_SHARE or "Data_Annotations"
    rel = "\\".join(p.strip("\\/") for p in parts)
    if server:
        return rf"\\{server}\{share}\{rel}"
    return rf"\{share}\{rel}"


def normalize_name(name: str) -> str:
    """Same normalization used by mosaics.py and the frontend
    independently reimplement for this exact cross-table matching problem:
    lowercase, keep only alphanumerics. NOT pipeline.py's own narrower
    `norm()` (which only strips whitespace/underscore/hyphen/dot, not e.g. a
    comma) -- this module's SQL-side lookups use DuckDB's
    `regexp_replace(location_name, '[^A-Za-z0-9]', '', 'g')` (matching
    mosaics.py's own SQL), so the Python side has to strip exactly the
    same character class or the two sides silently disagree on names with any
    other punctuation (a real bug this file hit on "Jungle Area, Mendi": the
    comma made the SQL and Python normalizations diverge, so the existing row
    wasn't recognized as existing and the insert collided with it instead).
    """
    return "".join(ch for ch in name.lower() if ch.isalnum())


def parse_date_flexible(value: str) -> Optional[date_type]:
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    return None


def read_pgw(path: Path) -> Optional[list[float]]:
    """Parse a 6-line ESRI world file: [pixel_size_x, rotation_y, rotation_x,
    -pixel_size_y, top_left_x, top_left_y]. Returns None if unreadable/short."""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        values = [float(line.strip()) for line in lines if line.strip()]
        if len(values) < 6:
            return None
        return values[:6]
    except (OSError, ValueError):
        return None


def tile_to_bbox_and_area(x: int, y: int, z: int) -> dict[str, float]:
    """Web Mercator XYZ tile -> lon/lat bbox + area, used as a pgw-less
    fallback for annotation area calc (mirrors pipeline.py's own helper)."""
    n = 2**z
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    area_m2 = (
        EARTH_RADIUS_M**2
        * math.radians(max_lon - min_lon)
        * (math.sin(math.radians(max_lat)) - math.sin(math.radians(min_lat)))
    )
    return {"area_m2": area_m2}


# Meters per degree at the equator for a spherical Earth -- EARTH_RADIUS_M *
# pi/180. Used by mosaic_ground_area_sq_m() below; kept as its own constant
# (not folded inline) so the same conversion factor isn't silently rederived
# slightly differently in two places.
_DEG_TO_M = EARTH_RADIUS_M * math.pi / 180.0


def mosaic_ground_area_sq_m(pgw: list[float], width: int, height: int) -> float:
    """A mosaic's real-world ground area in square meters, from its world
    file + actual pixel dimensions -- backs `mosaics.total_area_sq_m` (see
    ensure_schema.py's mosaics table comment), which trend_analysis.py/
    alerts.py divide changed area by to get "% of area changed".

    pixel_size_x/y here are in decimal degrees (confirmed against live data:
    ~4.29e-5/-3.81e-5 for zoom-15 mosaics), so a flat degrees->meters
    conversion needs a latitude-dependent longitude scale (cos(latitude)) --
    otherwise every mosaic's area would be overstated by 1/cos(lat), which is
    a genuinely large error at these latitudes (~27-29 deg N: ~11-14%). Uses
    the mosaic's own center latitude (top_left_y is the pgw's NW-corner
    origin, so the center is height/2 pixels south of it), not the location's
    fixed center_lat, since that's occasionally a different point (see
    ingest_mosaics's own center_lat, computed from a hardcoded 256px tile
    that doesn't match every mosaic's real image size).

    A spherical (not ellipsoidal/UTM) approximation, matching this module's
    existing tile_to_bbox_and_area() above -- within ~0.3-0.5% of a proper
    UTM reprojection at these latitudes (verified against a real backfilled
    sample), an acceptable margin for a percentage-of-area-changed figure
    where the change side of the ratio is itself only pixel-accurate, and it
    keeps this standalone ingest script dependency-free (no pyproj/geopandas,
    unlike backend/change-detection's postprocess.py, which already needs
    geopandas for its own, separate UTM-based area calc).
    """
    px_x, px_y = abs(pgw[0]), abs(pgw[3])
    top_left_y = pgw[5]
    lat_center = top_left_y - (height / 2.0) * px_y
    dx_m = px_x * _DEG_TO_M * math.cos(math.radians(lat_center))
    dy_m = px_y * _DEG_TO_M
    return dx_m * dy_m * width * height


def _connect(db_path: str) -> "duckdb.DuckDBPyConnection":
    # Ingestion runs inside the API process. Reuse its one master connection so
    # a background ingest cannot open a competing DuckDB writer and lock out
    # mosaics, alerts, or chatbot reads. Callers close this cursor only; the
    # shared master connection remains alive for the process.
    from geoint.sdk.host import get_shared_duckdb, ops_lock, shared_duckdb_lock

    # Same order as every other writer: the operations file lock first, then the connection lock. The scan reports progress through the
    # operations writer, which takes the file lock again; that is allowed because this thread already holds it.
    file_lock = ops_lock(db_path)
    file_lock.__enter__()
    try:
        master = get_shared_duckdb(db_path, load_spatial=True, read_only=False)
        lock = shared_duckdb_lock(db_path)
        lock.acquire()
        cursor = master.cursor()
    except BaseException:
        file_lock.__exit__(None, None, None)
        raise

    class _IngestCursor:
        def __init__(self, wrapped: Any, held_lock: Any) -> None:
            self._wrapped = wrapped
            self._held_lock = held_lock
            self._closed = False

        def close(self) -> None:
            if self._closed:
                return
            self._closed = True
            try:
                self._wrapped.close()
            finally:
                try:
                    self._held_lock.release()
                finally:
                    file_lock.__exit__(None, None, None)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._wrapped, name)

    return _IngestCursor(cursor, lock)  # type: ignore[return-value]


@dataclass
class IngestResult:
    dataset: str
    dry_run: bool = False
    scanned: int = 0
    inserted: int = 0
    would_insert: int = 0
    skipped_existing: int = 0
    errors: list[str] = field(default_factory=list)
    touched: set[str] = field(default_factory=set)       # folder names of the places that gained a picture

    def add_inserted(self, count: int = 1) -> None:
        """Count a real write or a dry-run candidate without conflating them."""
        if self.dry_run:
            self.would_insert += count
        else:
            self.inserted += count

    def summary(self) -> str:
        action = f"would insert {self.would_insert}" if self.dry_run else f"inserted {self.inserted}"
        return (
            f"{self.dataset}: scanned {self.scanned}, {action}, "
            f"skipped (already present) {self.skipped_existing}, errors {len(self.errors)}"
        )


# --------------------------------------------------------------------------
# Mosaics -- geoint_master.duckdb's `locations` + `mosaics` tables.
# Exact target columns (verified live against the file):
#   locations(location_id, location_name, center_lat, center_lon, radius_m, geom)
#   mosaics(mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level,
#           mosaic_filename, mosaic_path, pixel_size_x, pixel_size_y,
#           rotation_x, rotation_y, top_left_x, top_left_y)
# Neither PK is a DuckDB sequence/identity (plain INTEGER PRIMARY KEY) --
# next ids are computed as MAX(existing)+1, matching what a fresh row would
# have gotten from Postgres's SERIAL in the original pipeline.
# --------------------------------------------------------------------------


def known_mosaics(db_path: str) -> dict[str, list[list[Any]]]:
    """{normalized place name: [[acquisition_date, zoom], ...]} for every picture the database already has: what a scanner anywhere
    needs to know to read only the NAS pictures that are new. One short read of the database."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT lower(regexp_replace(l.location_name, '[^A-Za-z0-9]', '', 'g')), CAST(m.acquisition_date AS VARCHAR), m.zoom_level "
            "FROM mosaics m JOIN locations l ON l.location_id = m.location_id"
        ).fetchall()
    finally:
        conn.close()
    out: dict[str, list[list[Any]]] = {}
    for norm, acq, zoom in rows:
        out.setdefault(norm, []).append([acq, int(zoom)])
    return out


def register_mosaics(db_path: str, loc_name: str, rows: "list[dict[str, Any]]", result: IngestResult, *,
                     progress: ProgressFn = _noop, dry_run: bool = False) -> None:
    """Write the new pictures of ONE place (rows sorted by (date, zoom)): find the place by its normalized name or create it from the
    first picture's world file, number the pictures after the place's existing ones, insert. Used by the scan above and by the ingestion
    service's `imagery_catalog` feed, so both paths insert exactly the same rows. Pictures the database already has are skipped."""
    conn = _connect(db_path)
    try:
        next_location_id = (conn.execute("SELECT COALESCE(MAX(location_id), 0) FROM locations").fetchone() or [0])[0] + 1
        next_mosaic_id = (conn.execute("SELECT COALESCE(MAX(mosaic_id), 0) FROM mosaics").fetchone() or [0])[0] + 1
        existing = conn.execute(
            "SELECT location_id FROM locations "
            "WHERE lower(regexp_replace(location_name, '[^A-Za-z0-9]', '', 'g')) = ?",
            [normalize_name(loc_name)],
        ).fetchone()
        if existing:
            location_id = existing[0]
        else:
            pgw0 = rows[0]["pgw"]
            px_x, px_y = abs(pgw0[0]), abs(pgw0[3])
            center_lat = round(pgw0[5] - 128 * px_y, 6)
            center_lon = round(pgw0[4] + 128 * px_x, 6)
            location_id = next_location_id
            progress(f"[mosaics] new location: {loc_name} (id={location_id})")
            if not dry_run:
                conn.execute(
                    "INSERT INTO locations (location_id, location_name, center_lat, center_lon, "
                    "radius_m, geom) VALUES (?, ?, ?, ?, ?, ST_Point(?, ?))",
                    [location_id, loc_name, center_lat, center_lon, 3000.0, center_lon, center_lat],
                )
        existing_mosaic_nos = {row[0] for row in conn.execute("SELECT mosaic_no FROM mosaics WHERE location_id = ?", [location_id]).fetchall()}
        existing_dates = {(str(row[0]), row[1]) for row in conn.execute("SELECT acquisition_date, zoom_level FROM mosaics WHERE location_id = ?", [location_id]).fetchall()}
        next_mosaic_no = (max(existing_mosaic_nos) if existing_mosaic_nos else 0) + 1
        for r in rows:
            if (r["acq_date"], r["zoom"]) in existing_dates:
                result.skipped_existing += 1
                continue
            pgw = r["pgw"]
            if not dry_run:
                conn.execute(
                    "INSERT INTO mosaics (mosaic_id, location_id, mosaic_no, acquisition_date, "
                    "zoom_level, mosaic_filename, mosaic_path, pixel_size_x, pixel_size_y, "
                    "rotation_x, rotation_y, top_left_x, top_left_y, "
                    "image_width_px, image_height_px, total_area_sq_m) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        next_mosaic_id, location_id, next_mosaic_no, r["acq_date"], r["zoom"],
                        r["filename"].rsplit(".", 1)[0], r["mosaic_path"],
                        pgw[0], pgw[3], pgw[1], pgw[2], pgw[4], pgw[5],
                        r["width_px"], r["height_px"], r["total_area_sq_m"],
                    ],
                )
            result.add_inserted()
            result.touched.add(loc_name)
            next_mosaic_id += 1
            next_mosaic_no += 1
    finally:
        conn.close()


def ingest_mosaics(
    nas_root: str,
    db_path: str,
    progress: ProgressFn = _noop,
    dry_run: bool = False,
    *,
    nas_server: str = "",
    nas_share: str = NAS_SHARE,
    unc_prefix: tuple[str, ...] = NAS_UNC_PREFIX,
    only_names: "set[str] | None" = None,
) -> IngestResult:
    """`only_names` (place names) limits the scan to those folders: looking for one day's missing pictures reads a handful of folders
    in seconds instead of the whole NAS.

    `nas_root` is the "All locations images/zoom_15" directory itself (or
    any ancestor of it -- this descends to find it), one subdirectory per
    location. Only NEW (location_id, acquisition_date, zoom_level) combos are
    inserted; a location's existing mosaic_no numbering is never touched --
    new dates just extend it (MAX(mosaic_no) for that location, + 1 per new
    date, in date order), so re-running this after the NAS gains new
    acquisitions only appends, never renumbers.

    `nas_server`/`nas_share`/`unc_prefix` control only the *stored* UNC path
    string (mosaics.mosaic_path) -- actual file reads always happen through
    `nas_root`'s already-mounted filesystem path, regardless of these. They
    default to the original "Nets" share's shape, but a second, separate NAS
    share with the identical folder layout underneath (confirmed: same
    <Location>/mosaics/mosaic_<date>_zoom<Z>.png pattern, just missing the
    Medium_Satellite_Image/Common_Team/Tiles prefix and a differently-spelled
    parent folder -- "All location images" vs "All locations images") can
    override these so the stored path reflects where the file actually lives
    instead of silently stamping every row with the wrong server/share/prefix.
    """
    root = _resolve_root(nas_root, "zoom_15")
    result = IngestResult(dataset="mosaics", dry_run=dry_run)
    if root is None:
        result.errors.append(f"Could not find an 'All locations images/zoom_15' folder under {nas_root!r}")
        return result

    # The database is held only for the few statements that need it, never while the NAS is being read: listing a folder, reading its
    # .pgw files and opening a new picture can take minutes over the network, and holding the database that long stops every other page.
    wanted = {normalize_name(n) for n in only_names} if only_names else None
    location_dirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".") and (wanted is None or normalize_name(d.name) in wanted))
    for location_index, loc_dir in enumerate(location_dirs, start=1):
        result.scanned += 1
        loc_name = loc_dir.name
        progress(f"[mosaics {location_index}/{len(location_dirs)}] {loc_name}")

        mosaics_dir = loc_dir / "mosaics"
        if not mosaics_dir.is_dir():
            continue

        # 1. The folder listing only (names, dates, zoom): cheap, no database, no picture read.
        listed: dict[tuple[str, int], str] = {}
        for f in mosaics_dir.iterdir():
            m = _MOSAIC_RE.match(f.name)
            if m and f.is_file():
                listed[(m.group(1), int(m.group(2)))] = f.name
        if not listed:
            continue

        # 2. What the database already has for this place (a short read).
        # -- locations: matched by *normalized* name (new id only if this is a genuinely new location), not an exact string match. The NAS
        # has been observed to have two folders for the same physical site differing only in a space vs. underscore ("Khurnak 1" and
        # "Khurnak_1", byte-identical contents) -- an exact match would treat them as two places and double every mosaic and annotation.
        conn = _connect(db_path)
        try:
            existing = conn.execute(
                "SELECT location_id FROM locations "
                "WHERE lower(regexp_replace(location_name, '[^A-Za-z0-9]', '', 'g')) = ?",
                [normalize_name(loc_name)],
            ).fetchone()
            known_dates: set[tuple[str, int]] = set()
            if existing:
                known_dates = {
                    (str(row[0]), row[1])
                    for row in conn.execute("SELECT acquisition_date, zoom_level FROM mosaics WHERE location_id = ?", [existing[0]]).fetchall()
                }
        finally:
            conn.close()

        # 3. Only the pictures the database does not have yet are read from the NAS (their .pgw), outside any database hold.
        found: dict[tuple[str, int], tuple[str, list[float]]] = {}
        for key, fname in listed.items():
            if key in known_dates:
                result.skipped_existing += 1
                continue
            pgw = read_pgw((mosaics_dir / fname).with_suffix(".pgw"))
            if pgw is None:
                result.errors.append(f"{loc_name}: no/unreadable .pgw for {fname}")
                continue
            found[key] = (fname, pgw)
        if not found:
            continue

        # 4. The new pictures' real size (a read of each image) and the area it covers, again outside the database.
        prepared: list[dict[str, Any]] = []
        for (acq_date, zoom), (filename, pgw) in sorted(found.items()):
            # Real pixel dimensions (not assumed from zoom level -- mosaics at this zoom have been observed with genuinely different sizes,
            # e.g. 768x768 vs 1024x1024) back both the stored width/height and the ground-area calc. A read failure still ingests the row
            # (the path and world-file fields are what the rest of the app depends on); the size and area just stay NULL.
            width_px = height_px = None
            total_area_sq_m = None
            try:
                with Image.open(mosaics_dir / filename) as img:
                    width_px, height_px = img.size
                total_area_sq_m = mosaic_ground_area_sq_m(pgw, width_px, height_px)
            except OSError as exc:
                result.errors.append(f"{loc_name}/{filename}: unreadable image for area calc ({exc})")
            # `root.parent.name` is whatever the real "All location(s) images" folder is actually named on disk -- read from the
            # filesystem rather than hardcoded, since the two known NAS shares spell it differently.
            mosaic_path = unc_path(*unc_prefix, root.parent.name, "zoom_15", loc_name, "mosaics", filename, server=nas_server, share=nas_share)
            prepared.append({"acq_date": acq_date, "zoom": zoom, "filename": filename, "mosaic_path": mosaic_path, "pgw": pgw,
                             "width_px": width_px, "height_px": height_px, "total_area_sq_m": total_area_sq_m})

        # 5. Write them: one short hold of the database for this place.
        register_mosaics(db_path, loc_name, prepared, result, progress=progress, dry_run=dry_run)
    return result


def _unc_to_mount_path(unc: str, mount_root: Path) -> Optional[Path]:
    """Translate \\\\host\\share\\rest\\file.png or \\share\\rest\\file.png or rest/file.png
    -> mount_root/rest/file.png."""
    normalized = (unc or "").strip().replace("\\", "/")
    if not normalized:
        return None
    p = Path(unc)
    if p.is_file():
        return p

    parts = [part for part in normalized.split("/") if part]
    if not parts:
        return None

    if normalized.startswith("//"):
        if len(parts) >= 3:
            rel = "/".join(parts[2:])
        elif len(parts) == 2:
            rel = parts[1]
        else:
            rel = parts[0]
    elif len(parts) >= 2 and parts[0].lower() in ("data_annotations", "nets", "satellite_nets", "geolibre-data-annotations"):
        rel = "/".join(parts[1:])
    else:
        rel = "/".join(parts)

    target = mount_root / rel
    if target.exists():
        return target
    prefixes = (
        "Medium_Satellite_Image/Common_Team/Tiles/",
        "Medium_Satellite_Image/Common_Team/",
        "Tiles/",
        "Data_Annotations/",
    )
    for prefix in prefixes:
        if rel.startswith(prefix):
            c = mount_root / rel[len(prefix):]
            if c.exists():
                return c
    return target


def backfill_mosaic_stats(
    db_path: str,
    mount_root: str,
    progress: ProgressFn = _noop,
    dry_run: bool = False,
) -> IngestResult:
    """Fill in image_width_px/image_height_px/total_area_sq_m (see
    ensure_schema.py's mosaics table comment) for rows ingested before those
    columns existed -- every mosaic row `ingest_mosaics()` inserted going
    forward already gets these at insert time; this is the one-time catch-up
    for rows that predate that.

    `mount_root` is the same locally-mounted NAS root `ingest_mosaics()`
    reads from (GEOINT_MOSAIC_MOUNT_HOST_PATH), not a UNC path -- each row's
    stored `mosaic_path` (a UNC string) is translated onto it the same way
    the sidecar's own mosaic-serving endpoint does. A row whose file can't be
    resolved under the mount (moved/deleted since ingestion, or the mount
    isn't attached right now) is left NULL and reported as an error, same as
    any other unreadable-image case in this module -- re-running this later
    once the mount is available picks it up, since only NULL rows are ever
    selected."""
    result = IngestResult(dataset="backfill_mosaic_stats", dry_run=dry_run)
    root = Path(mount_root)
    if not root.is_dir():
        result.errors.append(f"Mount root not found or not a directory: {mount_root!r}")
        return result

    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT mosaic_id, mosaic_path, pixel_size_x, pixel_size_y, top_left_y "
            "FROM mosaics WHERE total_area_sq_m IS NULL OR image_width_px IS NULL "
            "OR image_height_px IS NULL"
        ).fetchall()
        for mosaic_index, (mosaic_id, mosaic_path, px_x, px_y, top_left_y) in enumerate(rows, start=1):
            result.scanned += 1
            local_path = _unc_to_mount_path(mosaic_path, root)
            if local_path is None or not local_path.is_file():
                result.errors.append(f"mosaic_id={mosaic_id}: file not found under mount ({mosaic_path!r})")
                continue
            try:
                with Image.open(local_path) as img:
                    width_px, height_px = img.size
            except OSError as exc:
                result.errors.append(f"mosaic_id={mosaic_id}: unreadable image ({exc})")
                continue
            # pgw ordering is [pixel_size_x, rotation_y, rotation_x,
            # pixel_size_y, top_left_x, top_left_y] -- only px_x/px_y/
            # top_left_y feed mosaic_ground_area_sq_m, so the other three
            # (rotation_y, rotation_x, top_left_x) are left as 0.0 filler.
            pgw = [px_x, 0.0, 0.0, px_y, 0.0, top_left_y]
            total_area_sq_m = mosaic_ground_area_sq_m(pgw, width_px, height_px)
            progress(f"[backfill_mosaic_stats {mosaic_index}/{len(rows)}] mosaic_id={mosaic_id}: {width_px}x{height_px}, {total_area_sq_m:.1f} sq m")
            if not dry_run:
                conn.execute(
                    "UPDATE mosaics SET image_width_px = ?, image_height_px = ?, total_area_sq_m = ? "
                    "WHERE mosaic_id = ?",
                    [width_px, height_px, total_area_sq_m, mosaic_id],
                )
            result.add_inserted()
    finally:
        conn.close()
    return result


def _resolve_root(nas_root: str, marker: str) -> Optional[Path]:
    """`nas_root` may already BE the target folder, or an ancestor of it a few
    levels up (e.g. the NAS mount root, or `Tiles/`) -- descend through the
    well-known subpath to find it, so the "select root directory" UI doesn't
    require picking the exact deepest folder."""
    root = Path(nas_root)
    if not root.is_dir():
        return None
    if root.name.lower() == marker.lower() or (marker == "zoom_15" and root.name == "zoom_15"):
        return root
    candidates = [
        root,
        root / "Tiles" / "All locations images" / "zoom_15",
        root / "Medium_Satellite_Image" / "Common_Team" / "Tiles" / "All locations images" / "zoom_15",
    ]
    for c in candidates:
        if c.is_dir() and c.name == marker:
            return c
    # Last resort: search one/two levels down for a directory literally named `marker`.
    for depth_glob in (f"*/{marker}", f"*/*/{marker}", f"*/*/*/{marker}", f"*/*/*/*/{marker}"):
        for c in root.glob(depth_glob):
            if c.is_dir():
                return c
    return None


# --------------------------------------------------------------------------
# Annotations -- geoint_master.duckdb's `change_detection` +
# `feature_shapes` tables. Requires `mosaics` already populated (looks up
# before/after mosaic_no by acquisition_date). Ports pipeline.py's
# `load_to_db` pixel->geo conversion and colour-based feature classification
# exactly, but adds real dedup: a pair directory whose change_detection row
# already exists (and whose feature_shapes rows already exist for that
# change_id) is skipped entirely rather than re-read and re-inserted --
# pipeline.py itself has no such check, so re-running it duplicates every
# polygon on every run.
# --------------------------------------------------------------------------


def ingest_annotations(
    nas_root: str,
    db_path: str,
    progress: ProgressFn = _noop,
    dry_run: bool = False,
) -> IngestResult:
    """`nas_root` is the annotations directory itself (or an ancestor of it),
    one subdirectory per location, each containing one before/after date pair
    per annotation -- either a `.zip` (the real NAS layout: `Medium_Satellite_
    Image/Common_Team/annotations/<Location>/<Location>_<before>_<after>.zip`,
    each holding `past/`, `present/`, `json/` subfolders -- read directly out
    of the zip, no pre-extraction needed) or an already-unzipped directory
    with that same `past/present/json` shape (e.g. a manually-extracted
    `annotations_unzipped/<Location>/<pair>/` tree). Both are accepted in the
    same folder without distinction -- whichever a given pair happens to be.
    """
    root = _resolve_root(nas_root, "annotations") or _resolve_root(nas_root, "annotations_unzipped")
    result = IngestResult(dataset="annotations", dry_run=dry_run)
    if root is None:
        result.errors.append(f"Could not find an 'annotations' or 'annotations_unzipped' folder under {nas_root!r}")
        return result

    conn = _connect(db_path)
    try:
        locations = conn.execute("SELECT location_id, location_name FROM locations").fetchall()
        if not locations:
            result.errors.append("No rows in `locations` -- run mosaics ingestion first.")
            return result

        nas_dirs = {d.name: d for d in root.iterdir() if d.is_dir()}
        nas_dirs_norm = {normalize_name(name): d for name, d in nas_dirs.items()}

        next_change_id = (conn.execute("SELECT COALESCE(MAX(change_id), 0) FROM change_detection").fetchone() or [0])[0] + 1
        next_shape_id = (conn.execute("SELECT COALESCE(MAX(shape_id), 0) FROM feature_shapes").fetchone() or [0])[0] + 1

        for location_index, (location_id, location_name) in enumerate(locations, start=1):
            pair_root = nas_dirs.get(location_name) or nas_dirs_norm.get(normalize_name(location_name))
            if pair_root is None:
                continue
            result.scanned += 1
            progress(f"[annotations {location_index}/{len(locations)}] {location_name}")

            # Each pair is either a zip (the real NAS layout) or an already-
            # unzipped directory -- both sorted together by name so a mixed
            # folder (some manually extracted, most not) ingests in one pass.
            pair_items = sorted(
                d for d in pair_root.iterdir()
                if d.is_dir() or (d.is_file() and d.suffix.lower() == ".zip")
            )
            for pair_item in pair_items:
                pair_name = pair_item.stem if pair_item.suffix.lower() == ".zip" else pair_item.name
                parts = pair_name.rsplit("_", 2)
                before = parse_date_flexible(parts[-2]) if len(parts) >= 3 else None
                after = parse_date_flexible(parts[-1]) if len(parts) >= 3 else None
                if not (before and after):
                    continue

                before_row = conn.execute(
                    "SELECT mosaic_no FROM mosaics WHERE location_id = ? AND acquisition_date = ?",
                    [location_id, before.isoformat()],
                ).fetchone()
                after_row = conn.execute(
                    "SELECT mosaic_no FROM mosaics WHERE location_id = ? AND acquisition_date = ?",
                    [location_id, after.isoformat()],
                ).fetchone()
                if not (before_row and after_row):
                    # No matching mosaic pair -- pipeline.py calls this
                    # "preprocess" type and still ingests shapes without a
                    # change_id; skipped here since without a mosaic_no there
                    # is nothing meaningful to key the shapes to for this
                    # repo's own change-detection panel (which only ever
                    # looks features up by change_id).
                    continue
                before_no, after_no = before_row[0], after_row[0]

                existing_change = conn.execute(
                    "SELECT change_id FROM change_detection WHERE location_id = ? "
                    "AND before_mosaic_no = ? AND after_mosaic_no = ?",
                    [location_id, before_no, after_no],
                ).fetchone()
                if existing_change:
                    already_has_shapes = conn.execute(
                        "SELECT 1 FROM feature_shapes WHERE change_id = ? LIMIT 1", [existing_change[0]]
                    ).fetchone()
                    if already_has_shapes:
                        result.skipped_existing += 1
                        continue
                    change_id = existing_change[0]
                else:
                    change_id = next_change_id
                    next_change_id += 1
                    predict_file = f"{location_name}_{before.isoformat()}_{after.isoformat()}"
                    if not dry_run:
                        conn.execute(
                            "INSERT INTO change_detection (change_id, location_id, before_mosaic_no, "
                            "after_mosaic_no, predict_file, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                            [change_id, location_id, before_no, after_no, predict_file, datetime.now()],
                        )

                try:
                    with _pair_source_dir(pair_item) as pair_dir:
                        inserted_for_pair = _ingest_pair_shapes(
                            pair_dir, conn, location_id, before_no, change_id, next_shape_id, dry_run
                        )
                except zipfile.BadZipFile as exc:
                    result.errors.append(f"{location_name}/{pair_item.name}: corrupt zip ({exc})")
                    continue
                next_shape_id += inserted_for_pair
                result.add_inserted(inserted_for_pair)
    finally:
        conn.close()
    return result


@contextlib.contextmanager
def _pair_source_dir(pair_item: Path) -> Iterator[Path]:
    """Yields a real directory for one annotation pair, extracting `pair_item`
    to a temp dir first if it's a zip (the real NAS layout -- see
    ingest_annotations's docstring) and cleaning that temp dir up on exit;
    yields `pair_item` itself unchanged if it's already a directory. Lets
    `_ingest_pair_shapes` stay a plain filesystem walk either way -- it never
    needs to know which kind of source it got.

    Raises `zipfile.BadZipFile` for a corrupt/non-zip file so the caller can
    report and skip just that one pair rather than aborting the whole run --
    a real, observed failure mode on this NAS (a handful of zips have been
    seen truncated/zero-filled, apparently from an interrupted copy)."""
    if pair_item.is_dir():
        yield pair_item
        return
    with tempfile.TemporaryDirectory(prefix="geoint-annotation-") as tmp:
        with zipfile.ZipFile(pair_item) as zf:
            zf.extractall(tmp)
        yield Path(tmp)


_COORD_RE = re.compile(r"_(\d+)_(\d{5})_(\d{5})(?:_|\.|$)")


def _extract_coords(filename: str) -> Optional[str]:
    m = _COORD_RE.search(filename)
    return f"{m.group(1)}_{m.group(2)}_{m.group(3)}" if m else None


def _ingest_pair_shapes(
    pair_dir: Path,
    conn: "duckdb.DuckDBPyConnection",
    location_id: int,
    mosaic_no: int,
    change_id: int,
    start_shape_id: int,
    dry_run: bool,
) -> int:
    import json

    past_dir, present_dir, json_dir = pair_dir / "past", pair_dir / "present", pair_dir / "json"
    if not json_dir.is_dir():
        return 0

    def _index_by_coords(d: Path, suffix: str) -> dict[str, Path]:
        if not d.is_dir():
            return {}
        out = {}
        for f in d.iterdir():
            if f.suffix.lower() != suffix:
                continue
            c = _extract_coords(f.name)
            if c:
                out[c] = f
        return out

    past_pngs = _index_by_coords(past_dir, ".png")
    past_pgws = _index_by_coords(past_dir, ".pgw")
    present_pngs = _index_by_coords(present_dir, ".png")
    present_pgws = _index_by_coords(present_dir, ".pgw")

    shape_id = start_shape_id
    for json_file in sorted(json_dir.glob("*.json")):
        coords = _extract_coords(json_file.name)
        if not coords or coords not in past_pngs or coords not in present_pngs:
            continue
        try:
            data = json.loads(json_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue

        annotations = [
            ann
            for key in ("annotations_b", "annotations_a")
            for ann in data.get(key, [])
            if ann.get("color", "").lower() in _COLOR_MAP_LOWER
        ]
        if not annotations:
            continue

        pgw = None
        if coords in present_pgws:
            pgw = read_pgw(present_pgws[coords])
        if pgw is None and coords in past_pgws:
            pgw = read_pgw(past_pgws[coords])

        parts = coords.split("_")
        zoom, tile_x, tile_y = int(parts[0]), int(parts[1]), int(parts[2])
        if pgw is None:
            n = 2.0**zoom
            left = tile_x / n * 360 - 180
            top = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * tile_y / n))))
            right = (tile_x + 1) / n * 360 - 180
            bottom = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (tile_y + 1) / n))))
            pgw = [(right - left) / 256, 0, 0, -(top - bottom) / 256, left, top]

        px_x, rot_y, rot_x, px_y, origin_x, origin_y = pgw
        tile_area_m2 = tile_to_bbox_and_area(tile_x, tile_y, zoom)["area_m2"]

        for ann in annotations:
            label = _COLOR_MAP_LOWER.get(ann["color"].lower()) or (ann.get("label", "").strip() or "Unclassified")
            for ring in ann.get("points", []):
                if len(ring) < 3:
                    continue
                px_points = [(p["x"], p["y"]) for p in ring]
                geo_points = [
                    (origin_x + x * px_x + y * rot_x, origin_y + x * rot_y + y * px_y) for x, y in px_points
                ]
                polygon = Polygon(shell=geo_points)
                if not polygon.is_valid:
                    polygon = polygon.buffer(0)
                if polygon.is_empty or polygon.area < 1e-10:
                    continue
                # Shoelace area in pixel space, scaled by the tile's real-world
                # area per pixel -- identical to pipeline.py's area calc.
                pixel_area = 0.0
                for i in range(len(px_points)):
                    j = (i + 1) % len(px_points)
                    pixel_area += px_points[i][0] * px_points[j][1] - px_points[j][0] * px_points[i][1]
                pixel_area = abs(pixel_area) / 2
                area_sq_m = round(pixel_area / (256 * 256) * tile_area_m2, 2) if tile_area_m2 > 0 else round(pixel_area * 4.7 * 4.4, 2)

                if not dry_run:
                    conn.execute(
                        "INSERT INTO feature_shapes (shape_id, source_type, change_id, location_id, "
                        "mosaic_no, feature_class, area_sq_m, geometry_wkt, created_at, geom) "
                        "VALUES (?, 'change', ?, ?, ?, ?, ?, ?, ?, ST_GeomFromText(?))",
                        [shape_id, change_id, location_id, mosaic_no, label, area_sq_m, polygon.wkt, datetime.now(), polygon.wkt],
                    )
                shape_id += 1
    return shape_id - start_shape_id


def known_annotations(db_path: str) -> dict[str, list[list[str]]]:
    """{normalized place name: [[before_date, after_date], ...]} of the change pairs that ALREADY have shapes (those are skipped by every scan),
    so a scanner anywhere need not open a pair's zip just to find that out."""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT lower(regexp_replace(l.location_name, '[^A-Za-z0-9]', '', 'g')), CAST(b.acquisition_date AS VARCHAR), CAST(a.acquisition_date AS VARCHAR) "
            "FROM change_detection c JOIN locations l ON l.location_id = c.location_id "
            "JOIN mosaics b ON b.location_id = c.location_id AND b.mosaic_no = c.before_mosaic_no "
            "JOIN mosaics a ON a.location_id = c.location_id AND a.mosaic_no = c.after_mosaic_no "
            "WHERE EXISTS (SELECT 1 FROM feature_shapes f WHERE f.change_id = c.change_id)"
        ).fetchall()
    finally:
        conn.close()
    out: dict[str, list[list[str]]] = {}
    for norm, before, after in rows:
        pair = [before, after]
        if pair not in out.setdefault(norm, []):
            out[norm].append(pair)
    return out


def register_annotation_pair(db_path: str, place: str, before: date_type, after: date_type, shapes: "list[dict[str, Any]]",
                             result: IngestResult, *, dry_run: bool = False) -> str:
    """Store ONE change pair's shapes (the database half of `ingest_annotations`, same rules): the place is found by normalized name, the two
    pictures by date; a pair whose pictures are not both in the database is not stored; a pair that already has shapes is skipped.
    Returns "stored", "skipped" (already had shapes), "no_place" or "no_pictures"."""
    conn = _connect(db_path)
    try:
        loc = conn.execute(
            "SELECT location_id, location_name FROM locations WHERE lower(regexp_replace(location_name, '[^A-Za-z0-9]', '', 'g')) = ?",
            [normalize_name(place)],
        ).fetchone()
        if not loc:
            return "no_place"
        location_id, location_name = loc
        before_row = conn.execute("SELECT mosaic_no FROM mosaics WHERE location_id = ? AND acquisition_date = ?", [location_id, before.isoformat()]).fetchone()
        after_row = conn.execute("SELECT mosaic_no FROM mosaics WHERE location_id = ? AND acquisition_date = ?", [location_id, after.isoformat()]).fetchone()
        if not (before_row and after_row):
            return "no_pictures"
        before_no, after_no = before_row[0], after_row[0]
        existing = conn.execute(
            "SELECT change_id FROM change_detection WHERE location_id = ? AND before_mosaic_no = ? AND after_mosaic_no = ?",
            [location_id, before_no, after_no],
        ).fetchone()
        if existing:
            if conn.execute("SELECT 1 FROM feature_shapes WHERE change_id = ? LIMIT 1", [existing[0]]).fetchone():
                result.skipped_existing += 1
                return "skipped"
            change_id = existing[0]
        else:
            change_id = (conn.execute("SELECT COALESCE(MAX(change_id), 0) FROM change_detection").fetchone() or [0])[0] + 1
            if not dry_run:
                conn.execute(
                    "INSERT INTO change_detection (change_id, location_id, before_mosaic_no, after_mosaic_no, predict_file, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    [change_id, location_id, before_no, after_no, f"{location_name}_{before.isoformat()}_{after.isoformat()}", datetime.now()],
                )
        shape_id = (conn.execute("SELECT COALESCE(MAX(shape_id), 0) FROM feature_shapes").fetchone() or [0])[0] + 1
        for sh in shapes:
            if not dry_run:
                conn.execute(
                    "INSERT INTO feature_shapes (shape_id, source_type, change_id, location_id, mosaic_no, feature_class, area_sq_m, geometry_wkt, created_at, geom) "
                    "VALUES (?, 'change', ?, ?, ?, ?, ?, ?, ?, ST_GeomFromText(?))",
                    [shape_id, change_id, location_id, before_no, sh["feature_class"], sh["area_sq_m"], sh["geometry_wkt"], datetime.now(), sh["geometry_wkt"]],
                )
            shape_id += 1
        result.add_inserted(len(shapes))
        return "stored"
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Post-ingestion validation -- the "no value mismatch, exact db" check.
# --------------------------------------------------------------------------


def validate_db(db_path: str) -> dict[str, Any]:
    """Structural integrity check after an ingestion run: every table's row
    count, and every foreign-key column actually resolves (no orphans) --
    the two failure modes that would indicate a mismatched/corrupted
    ingestion (a dangling location_id, a change_id pointing nowhere, etc.)."""
    conn = _connect(db_path)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
        ).fetchall()]
        report: dict[str, Any] = {"db_path": db_path, "tables": {}, "orphans": {}}
        for t in tables:
            report["tables"][t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]

        if "mosaics" in tables and "locations" in tables:
            n = conn.execute(
                "SELECT COUNT(*) FROM mosaics m LEFT JOIN locations l USING (location_id) WHERE l.location_id IS NULL"
            ).fetchone()[0]
            if n:
                report["orphans"]["mosaics_without_location"] = n
        if "change_detection" in tables and "locations" in tables:
            n = conn.execute(
                "SELECT COUNT(*) FROM change_detection c LEFT JOIN locations l USING (location_id) WHERE l.location_id IS NULL"
            ).fetchone()[0]
            if n:
                report["orphans"]["change_detection_without_location"] = n
        if "feature_shapes" in tables and "locations" in tables:
            n = conn.execute(
                "SELECT COUNT(*) FROM feature_shapes f LEFT JOIN locations l USING (location_id) WHERE l.location_id IS NULL"
            ).fetchone()[0]
            if n:
                report["orphans"]["feature_shapes_without_location"] = n
            n2 = conn.execute(
                "SELECT COUNT(*) FROM feature_shapes f LEFT JOIN change_detection c USING (change_id) "
                "WHERE f.change_id IS NOT NULL AND c.change_id IS NULL"
            ).fetchone()[0]
            if n2:
                report["orphans"]["feature_shapes_without_change_detection"] = n2
        return report
    finally:
        conn.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    for name, fn in (("mosaics", ingest_mosaics), ("annotations", ingest_annotations)):
        p = sub.add_parser(name, help=fn.__doc__.splitlines()[0] if fn.__doc__ else "")
        p.add_argument("--nas-root", required=True, help="Root directory to ingest from")
        p.add_argument("--db", required=True, help="Path to the target .duckdb file")
        p.add_argument("--dry-run", action="store_true", help="Scan and report without writing")

    v = sub.add_parser("validate", help="Post-ingestion integrity check")
    v.add_argument("--db", action="append", required=True, help="Path to a .duckdb file (repeatable)")

    b = sub.add_parser(
        "backfill-mosaic-stats",
        help=backfill_mosaic_stats.__doc__.splitlines()[0] if backfill_mosaic_stats.__doc__ else "",
    )
    b.add_argument("--mount-root", required=True, help="Locally-mounted NAS root (GEOINT_MOSAIC_MOUNT_HOST_PATH)")
    b.add_argument("--db", required=True, help="Path to the target .duckdb file")
    b.add_argument("--dry-run", action="store_true", help="Scan and report without writing")

    args = parser.parse_args()

    if args.command == "validate":
        for db_path in args.db:
            report = validate_db(db_path)
            print(f"\n=== {db_path} ===")
            for table, count in report["tables"].items():
                print(f"  {table}: {count} rows")
            if report["orphans"]:
                print("  ORPHANS FOUND:")
                for k, v in report["orphans"].items():
                    print(f"    {k}: {v}")
            else:
                print("  No orphaned foreign keys.")
        return

    if args.command == "backfill-mosaic-stats":
        result = backfill_mosaic_stats(
            args.db, args.mount_root, progress=lambda m: print(m, file=sys.stderr), dry_run=args.dry_run
        )
        print(result.summary())
        for err in result.errors:
            print(f"  ERROR: {err}", file=sys.stderr)
        if result.errors:
            sys.exit(1)
        return

    fn = {"mosaics": ingest_mosaics, "annotations": ingest_annotations}[args.command]
    result = fn(args.nas_root, args.db, progress=lambda m: print(m, file=sys.stderr), dry_run=args.dry_run)
    print(result.summary())
    for err in result.errors:
        print(f"  ERROR: {err}", file=sys.stderr)
    if result.errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
