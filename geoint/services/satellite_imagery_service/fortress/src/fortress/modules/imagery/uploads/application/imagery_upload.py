"""Pictures a person uploads.

The rule is simple:

* A picture that carries its position (a GeoTIFF, or a PNG / JPG with a world file) is used as it is: it is converted once to the format the Planet
  mosaics have (north-up PNG + world file in WGS84, ``mosaic_<date>_zoom<z>.png/.pgw`` in the place's ``mosaics`` folder), registered as the imagery of one
  place and date, and from then on every scan finds it by date before it ever asks Planet. The original file is kept next to it.
* A picture without a position is not stored; ``inspect`` says so, and the screen offers the Georeferencer or "run without position".

Nothing here talks to Planet or runs change detection; it only reads, converts, stores and registers.
"""
from __future__ import annotations

import logging
import math
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image

from geoint.sdk.core import roots

logger = logging.getLogger("geoint.fortress.imagery_upload")

IMAGE_SUFFIXES = {".tif", ".tiff", ".png", ".jpg", ".jpeg"}
WORLD_SUFFIXES = {".pgw", ".pngw", ".jgw", ".jpgw", ".jpegw", ".tfw", ".tifw", ".tiffw", ".wld"}
PRJ_SUFFIX = ".prj"
EARTH_M_PER_DEG = 111_320.0
TILE_M_PER_PX_Z0 = 156_543.03392           # metres per pixel of a 256 px web-map tile at zoom 0 on the equator


class UploadError(ValueError):
    """A problem the person can fix; ``code`` is stable for the screen, the message is plain words."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def max_file_bytes() -> int:
    return _env_int("FORTRESS_UPLOAD_MAX_MB", 300) * 1024 * 1024


def max_pixels() -> int:
    return _env_int("FORTRESS_UPLOAD_MAX_MEGAPIXELS", 100) * 1_000_000


def quota_bytes() -> int:
    return _env_int("FORTRESS_UPLOAD_QUOTA_MB", 5000) * 1024 * 1024


def min_cover() -> float:
    try:
        return min(1.0, max(0.05, float(os.environ.get("FORTRESS_UPLOAD_MIN_COVER", "0.5"))))
    except ValueError:
        return 0.5


@dataclass
class Georef:
    """What is known about the position of one picture. ``bounds`` is (west, south, east, north) in WGS84 degrees."""

    name: str
    located: bool = False
    source: str = "none"                 # geotiff | worldfile | none
    crs: str | None = None
    needs_crs: bool = False              # a world file in metres with no .prj: the person must say which coordinate system
    width: int = 0
    height: int = 0
    bounds: tuple[float, float, float, float] | None = None
    gsd_m: float | None = None
    date_guess: str | None = None
    message: str = ""
    warnings: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data["bounds"] = list(self.bounds) if self.bounds else None
        return data


# ----------------------------------------------------------------------------------------------------------------------------------
# reading the position
# ----------------------------------------------------------------------------------------------------------------------------------
def read_world_file(path: Path) -> tuple[float, float, float, float, float, float]:
    """The six numbers of a world file: A, D, B, E, C, F (pixel width, rotation, rotation, pixel height, x and y of the first pixel's centre)."""
    values: list[float] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            try:
                values.append(float(line.strip().replace(",", ".")))
            except ValueError as exc:
                raise UploadError("bad_world_file", "The world file is not valid: it must hold six numbers, one per line.") from exc
    if len(values) < 6:
        raise UploadError("bad_world_file", "The world file is not valid: it must hold six numbers, one per line.")
    return tuple(values[:6])  # type: ignore[return-value]


def _gsd_m(bounds: tuple[float, float, float, float], width: int, height: int) -> float:
    west, south, east, north = bounds
    mid_lat = (south + north) / 2.0
    x_m = abs(east - west) * EARTH_M_PER_DEG * max(0.05, math.cos(math.radians(mid_lat))) / max(1, width)
    y_m = abs(north - south) * EARTH_M_PER_DEG / max(1, height)
    return round((x_m + y_m) / 2.0, 4)


def guess_date(path: Path, name: str) -> str | None:
    """A date from the file's own tags (GeoTIFF acquisition tags, photo EXIF) or, failing that, from the file name; ``None`` when there is none."""
    candidates: list[str] = []
    try:
        if path.suffix.lower() in {".tif", ".tiff"}:
            import rasterio

            with rasterio.open(path) as src:
                tags = {k.upper(): str(v) for k, v in src.tags().items()}
            for key in ("ACQUISITIONDATETIME", "ACQUISITION_DATE", "TIFFTAG_DATETIME", "DATE", "DATETIME"):
                if key in tags:
                    candidates.append(tags[key])
        else:
            with Image.open(path) as img:
                exif = img.getexif()
                for tag in (36867, 36868, 306):
                    if exif.get(tag):
                        candidates.append(str(exif.get(tag)))
                    sub = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
                    if sub.get(tag):
                        candidates.append(str(sub.get(tag)))
    except Exception:  # noqa: BLE001 - a tag that cannot be read is simply no date
        pass
    candidates.append(name)
    for text in candidates:
        match = re.search(r"(20\d\d|19\d\d)[-_:./]?(0[1-9]|1[0-2])[-_:./]?(0[1-9]|[12]\d|3[01])", text)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
            except ValueError:
                continue
    return None


def _bounds_wgs84(left: float, bottom: float, right: float, top: float, crs: Any) -> tuple[float, float, float, float]:
    from rasterio.warp import transform_bounds

    west, south, east, north = transform_bounds(crs, "EPSG:4326", left, bottom, right, top, densify_pts=21)
    return float(west), float(south), float(east), float(north)


def _check_bounds(bounds: tuple[float, float, float, float]) -> None:
    west, south, east, north = bounds
    if not (-180.0 <= west < east <= 180.0 and -85.0 <= south < north <= 85.0) or not all(math.isfinite(v) for v in bounds):
        raise UploadError("bad_position", "The position in this picture is outside the world map, so it cannot be used. Check the coordinate system.")


def inspect_image(path: Path, name: str, world: Path | None = None, prj: Path | None = None, crs_hint: str | None = None) -> Georef:
    """Say whether a picture carries a usable position, and what it covers. Never raises for a picture that merely has no position."""
    info = Georef(name=name)
    suffix = path.suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise UploadError("bad_type", f"{name}: only GeoTIFF, PNG and JPG pictures can be uploaded.")
    size = path.stat().st_size
    if size > max_file_bytes():
        raise UploadError("too_large", f"{name} is {size // (1024 * 1024)} MB; the limit is {max_file_bytes() // (1024 * 1024)} MB.")
    info.date_guess = guess_date(path, name)
    Image.MAX_IMAGE_PIXELS = max_pixels()
    try:
        if suffix in {".tif", ".tiff"}:
            return _inspect_tiff(path, info, world, prj, crs_hint)
        return _inspect_plain(path, info, world, prj, crs_hint)
    except Image.DecompressionBombError as exc:
        raise UploadError("too_many_pixels", f"{name} has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.") from exc


def _inspect_tiff(path: Path, info: Georef, world: Path | None, prj: Path | None, crs_hint: str | None) -> Georef:
    import rasterio
    from affine import Affine

    try:
        with rasterio.open(path) as src:
            info.width, info.height = int(src.width), int(src.height)
            if info.width * info.height > max_pixels():
                raise UploadError("too_many_pixels", f"{info.name} has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
            if src.crs is not None and src.transform != Affine.identity():
                info.located, info.source, info.crs = True, "geotiff", src.crs.to_string()
                info.bounds = _bounds_wgs84(*src.bounds, src.crs)
                _check_bounds(info.bounds)
                info.gsd_m = _gsd_m(info.bounds, info.width, info.height)
                if abs(src.transform.b) > 1e-12 or abs(src.transform.d) > 1e-12:
                    info.warnings.append("The picture is rotated; it will be straightened (north up) when it is saved.")
                return info
    except rasterio.errors.RasterioIOError as exc:
        raise UploadError("unreadable", f"{info.name} could not be read as a picture.") from exc
    if world is not None:                                    # a TIFF with a .tfw next to it
        return _located_by_world_file(info, world, prj, crs_hint, info.width, info.height)
    info.message = "This picture has no position."
    return info


def _inspect_plain(path: Path, info: Georef, world: Path | None, prj: Path | None, crs_hint: str | None) -> Georef:
    try:
        with Image.open(path) as img:                       # reads the header only: the size is known before any pixel is loaded
            info.width, info.height = img.size
    except Exception as exc:  # noqa: BLE001
        raise UploadError("unreadable", f"{info.name} could not be read as a picture.") from exc
    if info.width * info.height > max_pixels():
        raise UploadError("too_many_pixels", f"{info.name} has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
    if world is None:
        info.message = "This picture has no position (no world file next to it)."
        return info
    return _located_by_world_file(info, world, prj, crs_hint, info.width, info.height)


def _crs_of(prj: Path | None, crs_hint: str | None, a: float, c: float, f: float) -> tuple[Any | None, str]:
    """(crs, how). ``None`` when it cannot be told and the person must say."""
    from pyproj import CRS
    from pyproj.exceptions import CRSError

    if crs_hint:
        try:
            return CRS.from_user_input(crs_hint), "chosen"
        except CRSError as exc:
            raise UploadError("bad_crs", f"'{crs_hint}' is not a coordinate system I know (try EPSG:4326 or EPSG:32643).") from exc
    if prj is not None:
        try:
            return CRS.from_wkt(prj.read_text(encoding="utf-8", errors="replace")), ".prj file"
        except CRSError:
            pass
    if abs(a) < 0.5 and abs(c) <= 180.5 and abs(f) <= 90.5:
        return CRS.from_epsg(4326), "assumed WGS84 (degrees)"
    return None, ""


def _located_by_world_file(info: Georef, world: Path, prj: Path | None, crs_hint: str | None, width: int, height: int) -> Georef:
    a, d, b, e, c, f = read_world_file(world)
    if abs(d) > 1e-12 or abs(b) > 1e-12:
        raise UploadError("rotated_world_file", "This world file describes a rotated picture; save the picture north-up first (or open it in the Georeferencer).")
    if a == 0 or e == 0:
        raise UploadError("bad_world_file", "The world file has a zero pixel size.")
    crs, how = _crs_of(prj, crs_hint, a, c, f)
    if crs is None:
        info.needs_crs = True
        info.source = "worldfile"
        info.message = "The world file is in metres, but no .prj file says which coordinate system. Tell me the EPSG code (for example EPSG:32643)."
        return info
    left, top = c - a / 2.0, f - e / 2.0                     # the world file gives the CENTRE of the first pixel
    right, bottom = left + a * width, top + e * height
    info.bounds = _bounds_wgs84(min(left, right), min(top, bottom), max(left, right), max(top, bottom), crs)
    _check_bounds(info.bounds)
    info.located, info.source, info.crs = True, "worldfile", crs.to_string()
    info.gsd_m = _gsd_m(info.bounds, width, height)
    if how.startswith("assumed"):
        info.warnings.append("No .prj file: the world file is read as WGS84 degrees.")
    return info


def pair_files(files: Sequence[tuple[str, Path]]) -> list[dict[str, Any]]:
    """Group uploaded files into pictures: each picture with the world file and .prj that share its name. Extra files are reported, not ignored."""
    by_stem: dict[str, dict[str, Any]] = {}
    pictures: list[dict[str, Any]] = []
    loose_world: list[tuple[str, Path]] = []
    prjs: dict[str, Path] = {}
    for name, path in files:
        suffix = Path(name).suffix.lower()
        stem = Path(name).stem.lower()
        if suffix in IMAGE_SUFFIXES:
            entry = {"name": name, "path": path, "world": None, "prj": None, "stem": stem}
            pictures.append(entry)
            by_stem[stem] = entry
        elif suffix in WORLD_SUFFIXES:
            loose_world.append((name, path))
        elif suffix == PRJ_SUFFIX:
            prjs[stem] = path
        else:
            raise UploadError("bad_type", f"{name}: only GeoTIFF, PNG and JPG pictures (with an optional world file and .prj) can be uploaded.")
    for name, path in loose_world:
        stem = Path(name).stem.lower()
        owner = by_stem.get(stem) or (pictures[0] if len(pictures) == 1 else None)
        if owner is not None and owner["world"] is None:
            owner["world"] = path
    for entry in pictures:
        entry["prj"] = prjs.get(entry["stem"]) or (next(iter(prjs.values())) if len(prjs) == 1 and len(pictures) == 1 else None)
    return pictures


# ----------------------------------------------------------------------------------------------------------------------------------
# giving a picture a position from points the person matched (the Georeferencer)
# ----------------------------------------------------------------------------------------------------------------------------------
def max_rmse_px() -> float:
    try:
        return max(0.5, float(os.environ.get("FORTRESS_GEOREF_MAX_RMSE_PX", "6")))
    except ValueError:
        return 6.0


def parse_gcps(value: Any, width: int, height: int) -> list[tuple[float, float, float, float]]:
    """Matched points from the screen: ``[{"px", "py", "lon", "lat"}, ...]`` (or the JSON text of that). At least three, not on one line, inside the picture and the world."""
    import json as _json

    try:
        raw = _json.loads(value) if isinstance(value, (str, bytes)) else value
        points = [(float(p["px"]), float(p["py"]), float(p["lon"]), float(p["lat"])) for p in raw]
    except (ValueError, TypeError, KeyError) as exc:
        raise UploadError("bad_points", "The matched points are not valid. Each point needs its place on the picture and on the map.") from exc
    if len(points) < 3:
        raise UploadError("too_few_points", "Match at least 3 points between the picture and the map (4 or more is better).")
    if len(points) > 60:
        raise UploadError("too_many_points", "At most 60 matched points can be used.")
    for px, py, lon, lat in points:
        if not (0 <= px <= width and 0 <= py <= height):
            raise UploadError("point_outside", "A matched point lies outside the picture.")
        if not (-180 <= lon <= 180 and -85 <= lat <= 85) or not all(math.isfinite(v) for v in (px, py, lon, lat)):
            raise UploadError("point_outside", "A matched map position is outside the world map.")
    xs = np.array([[p[0], p[1], 1.0] for p in points])
    if np.linalg.matrix_rank(xs, tol=1e-6 * max(width, height)) < 3:
        raise UploadError("collinear_points", "The matched points lie on one line (or on top of each other). Spread them over the picture, ideally near its corners.")
    return points


def georeference_with_points(path: Path, points: Any, out_tif: Path) -> dict[str, Any]:
    """Fit a position to the picture from matched points, write it as a GeoTIFF (WGS84) and report how well the points agree.

    The fit is a straight least-squares map from picture pixels to longitude / latitude (shift, scale, turn and shear): right for pictures that are flat (satellite or
    ortho photos). It refuses a fit whose points disagree by more than ``FORTRESS_GEOREF_MAX_RMSE_PX`` picture pixels, because that means a point was matched wrongly.
    """
    import rasterio
    from rasterio.control import GroundControlPoint
    from rasterio.transform import from_gcps

    Image.MAX_IMAGE_PIXELS = max_pixels()
    with Image.open(path) as img:
        if img.width * img.height > max_pixels():
            raise UploadError("too_many_pixels", f"The picture has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
        rgba = np.asarray(img.convert("RGBA"))
    height, width = rgba.shape[:2]
    pts = parse_gcps(points, width, height)
    transform = from_gcps([GroundControlPoint(row=py, col=px, x=lon, y=lat) for px, py, lon, lat in pts])
    mid_lat = sum(p[3] for p in pts) / len(pts)
    m_per_deg_x, m_per_deg_y = EARTH_M_PER_DEG * max(0.05, math.cos(math.radians(mid_lat))), EARTH_M_PER_DEG
    gsd = (math.hypot(transform.a * m_per_deg_x, transform.d * m_per_deg_y) + math.hypot(transform.b * m_per_deg_x, transform.e * m_per_deg_y)) / 2.0
    if gsd <= 0:
        raise UploadError("bad_fit", "The matched points do not describe a usable position. Match them again.")
    per_point = []
    for i, (px, py, lon, lat) in enumerate(pts, start=1):
        x, y = transform * (px, py)
        err_m = math.hypot((x - lon) * m_per_deg_x, (y - lat) * m_per_deg_y)
        per_point.append({"n": i, "error_m": round(err_m, 2), "error_px": round(err_m / gsd, 2)})
    rmse_m = math.sqrt(sum(p["error_m"] ** 2 for p in per_point) / len(per_point))
    rmse_px = rmse_m / gsd
    warnings: list[str] = []
    if len(pts) == 3:
        warnings.append("With only 3 points the fit has no check on it; add a fourth point to see how well they agree.")
    elif rmse_px > 1.5:
        warnings.append(f"The points disagree by about {rmse_px:.1f} picture pixels on average; look at the worst point and match it again.")
    if transform.determinant > 0:
        warnings.append("The picture looks mirrored (its left and right, or top and bottom, are swapped relative to the map). Check the matches.")
    if len(pts) > 3 and rmse_px > max_rmse_px():
        worst = max(per_point, key=lambda p: p["error_px"])
        raise UploadError("points_disagree", f"The matched points disagree by {rmse_px:.1f} picture pixels on average (the limit is {max_rmse_px():.0f}); point {worst['n']} is the worst. Match it again.")
    corners = [transform * c for c in ((0, 0), (width, 0), (width, height), (0, height))]
    bounds = (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners))
    _check_bounds(bounds)
    out_tif.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out_tif, "w", driver="GTiff", width=width, height=height, count=4, dtype="uint8", crs="EPSG:4326", transform=transform,
                       compress="deflate") as dst:
        dst.write(np.moveaxis(rgba, -1, 0))
    return {"points": len(pts), "rmse_m": round(rmse_m, 2), "rmse_px": round(rmse_px, 2), "per_point": per_point, "gsd_m": round(gsd, 3),
            "rotation_deg": round(math.degrees(math.atan2(transform.d, transform.a)), 2), "bounds": [round(v, 7) for v in bounds], "warnings": warnings,
            "width": width, "height": height}


# ----------------------------------------------------------------------------------------------------------------------------------
# conversion to the Planet mosaic format
# ----------------------------------------------------------------------------------------------------------------------------------
def zoom_for(lat: float, gsd_m: float) -> int:
    """The web-map zoom whose tile pixels are about as big as this picture's pixels."""
    zoom = round(math.log2(TILE_M_PER_PX_Z0 * max(0.05, math.cos(math.radians(lat))) / max(0.01, gsd_m)))
    return int(min(20, max(8, zoom)))


def _to_uint8(band: np.ndarray, valid: np.ndarray) -> np.ndarray:
    if band.dtype == np.uint8:
        return band
    data = band.astype("float64")
    pool = data[valid] if valid.any() else data.ravel()
    low, high = np.percentile(pool, [2, 98]) if pool.size else (0.0, 1.0)
    if high <= low:
        high = low + 1.0
    return np.clip((data - low) * (255.0 / (high - low)), 0, 255).astype("uint8")


def _load_rgba(path: Path, world: Path | None, prj: Path | None, crs_hint: str | None, georef: Georef):
    """(array (4, H, W) uint8, affine transform, crs) of the picture as it was uploaded."""
    from affine import Affine
    from pyproj import CRS

    if path.suffix.lower() in {".tif", ".tiff"}:
        import rasterio

        with rasterio.open(path) as src:
            if src.crs is not None and src.transform != Affine.identity():
                count = src.count
                mask = src.dataset_mask() > 0
                bands = [src.read(i + 1) for i in range(min(count, 3 if count != 2 else 1))]
                if len(bands) == 1:
                    bands = bands * 3
                rgb = [_to_uint8(b, mask) for b in bands[:3]]
                alpha = (mask * 255).astype("uint8")
                return np.stack(rgb + [alpha]), src.transform, src.crs
    a, _d, _b, e, c, f = read_world_file(world) if world is not None else (0, 0, 0, 0, 0, 0)
    crs, _how = _crs_of(prj, crs_hint, a, c, f)
    if crs is None:
        crs = CRS.from_epsg(4326)
    with Image.open(path) as img:
        if img.width * img.height > max_pixels():
            raise UploadError("too_many_pixels", f"The picture has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
        arr = np.asarray(img.convert("RGBA"))
    return np.moveaxis(arr, -1, 0).copy(), Affine(a, 0.0, c - a / 2.0, 0.0, e, f - e / 2.0), crs


def convert_to_mosaic(path: Path, world: Path | None, prj: Path | None, crs_hint: str | None, georef: Georef, out_png: Path, out_pgw: Path) -> dict[str, Any]:
    """Write the picture as a north-up WGS84 PNG with a world file (the Planet mosaic format). Returns what was written."""
    from affine import Affine
    from rasterio.crs import CRS as RioCRS
    from rasterio.transform import array_bounds
    from rasterio.warp import Resampling, calculate_default_transform, reproject

    array, transform, crs = _load_rgba(path, world, prj, crs_hint, georef)
    _, height, width = array.shape
    if width * height > max_pixels():
        raise UploadError("too_many_pixels", f"The picture has too many pixels; the limit is {max_pixels() // 1_000_000} megapixels.")
    target = RioCRS.from_epsg(4326)
    north_up = abs(transform.b) < 1e-12 and abs(transform.d) < 1e-12 and transform.e < 0
    if RioCRS.from_user_input(crs) == target and north_up:
        out, out_transform = array, transform
    else:
        out_transform, out_w, out_h = calculate_default_transform(crs, target, width, height, *array_bounds(height, width, transform))
        if out_w * out_h > max_pixels() * 2:
            raise UploadError("too_many_pixels", "After straightening, the picture would be far too large; reduce its size first.")
        out = np.zeros((4, out_h, out_w), dtype="uint8")
        for i in range(4):
            reproject(source=array[i], destination=out[i], src_transform=transform, src_crs=crs, dst_transform=out_transform, dst_crs=target,
                      resampling=Resampling.bilinear if i < 3 else Resampling.nearest)
    _, out_h, out_w = out.shape
    rgba = np.moveaxis(out, 0, -1)
    transparent = bool((rgba[..., 3] < 255).any())
    image = Image.fromarray(rgba if transparent else rgba[..., :3], "RGBA" if transparent else "RGB")
    out_png.parent.mkdir(parents=True, exist_ok=True)
    tmp_png, tmp_pgw = out_png.with_name(f".{out_png.name}.part"), out_pgw.with_name(f".{out_pgw.name}.part")
    try:
        image.save(tmp_png, format="PNG", optimize=True)
        px_w, px_h = float(out_transform.a), float(out_transform.e)          # px_h is negative: north up
        x_centre, y_centre = out_transform.c + px_w / 2.0, out_transform.f + px_h / 2.0
        tmp_pgw.write_text("\n".join(repr(float(v)) for v in (px_w, 0.0, 0.0, px_h, x_centre, y_centre)) + "\n", encoding="utf-8")
        os.replace(tmp_png, out_png)
        os.replace(tmp_pgw, out_pgw)
    finally:
        tmp_png.unlink(missing_ok=True)
        tmp_pgw.unlink(missing_ok=True)
    west, north = out_transform.c, out_transform.f
    east, south = west + px_w * out_w, north + px_h * out_h
    return {"width": out_w, "height": out_h, "bounds": (west, south, east, north), "transparent": transparent}


# ----------------------------------------------------------------------------------------------------------------------------------
# storing and registering
# ----------------------------------------------------------------------------------------------------------------------------------
def aoi_cover(bounds: tuple[float, float, float, float], lat: float, lon: float, radius_m: float, polygon: Any = None) -> float:
    """The share (0..1) of the place's area (its polygon, or its circle) that the picture covers."""
    from shapely.geometry import box

    from geoint.sdk.core.planet_adapter import radius_polygon

    area = polygon if polygon is not None else radius_polygon(lat, lon, radius_m)
    west, south, east, north = bounds
    return float(box(west, south, east, north).intersection(area).area / area.area) if area.area else 0.0


def validate_date(value: str) -> date:
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise UploadError("bad_date", "Give the date the picture was taken, as YYYY-MM-DD.") from exc
    today = datetime.now(timezone.utc).date()
    if day > today:
        raise UploadError("future_date", "The picture date is in the future.")
    if day < date(2000, 1, 1):
        raise UploadError("old_date", "The picture date is before 2000.")
    return day


def used_bytes(conn: Any, owner: str | None) -> int:
    row = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM monitoring_uploads WHERE owner IS NOT DISTINCT FROM ?", [owner]).fetchone()
    return int(row[0] or 0)


def place_folder(name: str) -> str:
    from geoint.sdk.core.planet_adapter import _historical_folder_name

    return _historical_folder_name(name)


def store_upload(*, location: dict[str, Any], acquisition: date, picture: dict[str, Any], georef: Georef, owner: str | None,
                 crs_hint: str | None = None) -> dict[str, Any]:
    """Convert and store one located picture as the imagery of ``location`` on ``acquisition`` and register it (files first, records last).

    Returns the upload record. Raises ``UploadError`` for anything the person can fix.
    """
    from geoint.sdk.core.mosaic_catalog import register_live_mosaic
    from geoint.sdk.core.ops_schema import new_id, with_ops_read, with_ops_write

    if not georef.located or georef.bounds is None:
        raise UploadError("not_located", "This picture has no position, so it cannot be stored as imagery of a place. Georeference it first.")
    size = picture["path"].stat().st_size
    if with_ops_read(lambda conn: used_bytes(conn, owner)) + size > quota_bytes():
        raise UploadError("quota", f"This would pass your storage limit of {quota_bytes() // (1024 * 1024)} MB. Delete an older upload first.")
    lat, lon, radius = float(location["center_lat"]), float(location["center_lon"]), float(location["radius_m"])
    # convert into a scratch folder first: nothing is placed on the NAS until the picture is known to be good
    with tempfile.TemporaryDirectory(prefix="upload-") as scratch:
        scratch_png, scratch_pgw = Path(scratch) / "m.png", Path(scratch) / "m.pgw"
        done = convert_to_mosaic(picture["path"], picture["world"], picture["prj"], crs_hint, georef, scratch_png, scratch_pgw)
        bounds = done["bounds"]
        from fortress.modules.medium_resolution.daily_scan.application.pipeline import aoi_polygon

        cover = aoi_cover(bounds, lat, lon, radius, aoi_polygon(location))
        if cover < min_cover():
            raise UploadError("not_over_place", f"This picture covers only {cover * 100:.0f}% of {location['location_name']} (at least {min_cover() * 100:.0f}% is needed). "
                                                "Check the place or the picture's position.")
        gsd = _gsd_m(bounds, done["width"], done["height"])
        zoom = zoom_for(lat, gsd)
        base = roots.download_root(int(location["location_id"]))                 # checks the NAS marker and that the folder is writable
        folder = base / f"zoom_{zoom}" / place_folder(str(location["location_name"]))
        mosaics = folder / "mosaics"
        # Not "mosaic_<date>_zoom<z>.png": the NAS sync adopts and re-pads every file with that name (it assumes Planet's tile grid), which must never
        # happen to a picture somebody uploaded. The catalogue row below points at this exact file, so everything else finds it.
        png = mosaics / f"upload_{acquisition.isoformat()}_zoom{zoom}.png"
        pgw = png.with_suffix(".pgw")
        if png.exists() or with_ops_read(lambda conn: conn.execute(
                "SELECT 1 FROM monitoring_imagery_runs WHERE location_id = ? AND status = 'completed' AND acquisition_date = ? LIMIT 1",
                [int(location["location_id"]), acquisition]).fetchone()):
            raise UploadError("date_taken", f"{location['location_name']} already has a picture for {acquisition.isoformat()} (from Planet or an earlier upload). "
                                            "Delete it first, or choose another date.")
        mosaics.mkdir(parents=True, exist_ok=True)
        original = folder / "uploads" / acquisition.isoformat() / Path(picture["name"]).name
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(picture["path"], original)
        os.replace(scratch_pgw, pgw)
        os.replace(scratch_png, png)
    imagery_id = new_id()
    upload_id = new_id()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        mosaic_id = register_live_mosaic(
            location=location,
            result={"acquisition_date": acquisition.isoformat(), "zoom": zoom, "preview_path": str(png), "mosaic_path": str(png), "pgw_path": str(pgw)},
            imagery_run_id=imagery_id, provider="upload")

        def write(conn: Any) -> None:
            conn.execute(
                """INSERT INTO monitoring_imagery_runs (imagery_run_id, location_id, aoi_id, provider, requested_date, acquisition_date, status, zoom_level,
                                                       tile_count, completed_tile_count, failed_tile_count, coverage_percent, mosaic_id, artifact_root,
                                                       manifest_path, created_at, completed_at)
                   VALUES (?, ?, ?, 'upload', ?, ?, 'completed', ?, 0, 0, 0, 100, ?, ?, '', ?, ?)""",
                [imagery_id, int(location["location_id"]), location["aoi_id"], acquisition, acquisition, zoom, mosaic_id, str(png), now, now])
            conn.execute(
                """INSERT INTO monitoring_uploads (upload_id, owner, location_id, imagery_run_id, mosaic_id, acquisition_date, filename, size_bytes, georef_source, crs,
                                                  gsd_m, zoom_level, west, south, east, north, mosaic_path, original_path, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [upload_id, owner, int(location["location_id"]), imagery_id, mosaic_id, acquisition, Path(picture["name"]).name, size, georef.source, georef.crs, gsd, zoom,
                 bounds[0], bounds[1], bounds[2], bounds[3], str(png), str(original), now])

        with_ops_write(write)
    except Exception:
        for leftover in (png, pgw, original):                       # records failed: do not leave files that nothing points at
            leftover.unlink(missing_ok=True)
        raise
    return {"upload_id": upload_id, "imagery_run_id": imagery_id, "mosaic_id": int(mosaic_id), "location_id": int(location["location_id"]),
            "acquisition_date": acquisition.isoformat(), "zoom": zoom, "gsd_m": gsd, "cover_percent": round(cover * 100, 1), "bounds": list(bounds),
            "mosaic_path": str(png)}


def delete_upload(upload_id: str, owner_check: Any | None = None) -> dict[str, Any]:
    """Remove an upload: its files, its catalogue and imagery records. Refused while a change result still uses the picture."""
    from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write

    row = with_ops_read(lambda conn: conn.execute(
        "SELECT owner, location_id, imagery_run_id, mosaic_id, mosaic_path, original_path FROM monitoring_uploads WHERE upload_id = ?", [upload_id]).fetchone())
    if not row:
        raise UploadError("not_found", "Upload not found.")
    owner, location_id, imagery_id, mosaic_id, mosaic_path, original_path = row
    if owner_check is not None:
        owner_check(owner, int(location_id))
    used = with_ops_read(lambda conn: conn.execute(
        "SELECT COUNT(*) FROM monitoring_change_runs WHERE before_imagery_run_id = ? OR after_imagery_run_id = ?", [imagery_id, imagery_id]).fetchone()[0])
    if int(used):
        raise UploadError("in_use", f"{used} change result(s) use this picture. Delete those results first.")

    def drop(conn: Any) -> None:
        conn.execute("DELETE FROM monitoring_imagery_tiles WHERE imagery_run_id = ?", [imagery_id])
        conn.execute("DELETE FROM monitoring_imagery_runs WHERE imagery_run_id = ?", [imagery_id])
        conn.execute("DELETE FROM monitoring_uploads WHERE upload_id = ?", [upload_id])
        if conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'catalog_mosaics'").fetchone()[0]:
            conn.execute("DELETE FROM catalog_mosaics WHERE mosaic_id = ? AND source = 'live'", [mosaic_id])

    with_ops_write(drop)
    removed = 0
    for file in (Path(str(mosaic_path)), Path(str(mosaic_path)).with_suffix(".pgw"), Path(str(original_path or ""))):
        if file.name and file.is_file() and roots.within_allowed(file):
            file.unlink()
            removed += 1
    return {"upload_id": upload_id, "files_removed": removed}
