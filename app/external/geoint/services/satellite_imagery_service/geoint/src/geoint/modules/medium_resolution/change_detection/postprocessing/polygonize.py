"""
Post-processing: overlay, heatmap, shapefile, geojson, area.
Supports both local and SMB (UNC) paths for PGW / mosaic images.
"""

import io
import json
import logging
import math
import os
import sys
import uuid
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image

# This module is imported and called in-process by app.py's request handlers
# (not run as a subprocess), so its output goes through the same logger
# hierarchy app.py configures (see app.py's basicConfig) rather than bare
# print(). Per-step file-written confirmations stay at DEBUG -- one INFO
# summary per completed request is logged by app.py's predict_paths() itself.
logger = logging.getLogger(__name__)

WGS84_PRJ = 'GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]'
EARTH_RADIUS = 6378137.0


# ---------------------------------------------------------------------------
# SMB helper (same pattern as app.py)
# ---------------------------------------------------------------------------
class _SMBReader:
    def __init__(self, config: dict):
        self.cfg = config
        self.conn = self.session = self.tree = None

    def connect(self):
        if self.tree:
            return True
        from smbprotocol.connection import Connection
        from smbprotocol.session import Session
        from smbprotocol.tree import TreeConnect
        try:
            server = self.cfg.get('server') or os.environ.get('GEOINT_CD_SMB_SERVER') or os.environ.get('GEOINT_MOSAIC_SMB_SERVER', '')
            share = self.cfg.get('share') or os.environ.get('GEOINT_CD_SMB_SHARE') or os.environ.get('GEOINT_MOSAIC_SMB_SHARE', 'Data_Annotations')
            user = self.cfg.get('user') or os.environ.get('GEOINT_CD_SMB_USER') or os.environ.get('GEOINT_MOSAIC_SMB_USER', '')
            password = self.cfg.get('password') or os.environ.get('GEOINT_CD_SMB_PASSWORD') or os.environ.get('GEOINT_MOSAIC_SMB_PASSWORD', '')
            self.conn = Connection(uuid.uuid4(), server, 445)
            self.conn.connect()
            self.session = Session(self.conn, user, password)
            self.session.connect()
            self.tree = TreeConnect(self.session, f"\\\\{server}\\{share}")
            self.tree.connect()
            return True
        except Exception as e:
            logger.warning("SMB connect failed: %s", e)
            return False

    def read_binary(self, rel_path: str) -> Optional[bytes]:
        from smbprotocol.open import (Open, CreateDisposition, FilePipePrinterAccessMask,
                                      ImpersonationLevel, FileAttributes, ShareAccess, CreateOptions)
        for attempt in range(2):
            if not self.connect():
                if attempt:
                    return None
                continue
            f = Open(self.tree, rel_path)
            try:
                f.create(
                    impersonation_level=ImpersonationLevel.Impersonation,
                    desired_access=FilePipePrinterAccessMask.GENERIC_READ,
                    file_attributes=FileAttributes.FILE_ATTRIBUTE_NORMAL,
                    share_access=ShareAccess.FILE_SHARE_READ,
                    create_disposition=CreateDisposition.FILE_OPEN,
                    create_options=CreateOptions.FILE_NON_DIRECTORY_FILE,
                )
                data = b''
                offset = 0
                chunk_size = 65536
                while True:
                    try:
                        chunk = f.read(offset, chunk_size)
                    except Exception:
                        chunk = f.read(offset, 8192)
                    if not chunk:
                        break
                    data += chunk
                    offset += len(chunk)
                    if len(chunk) < chunk_size:
                        break
                return data
            except Exception as e:
                if attempt:
                    logger.warning("SMB read failed for %r after retry: %s", rel_path, e)
                    return None
                logger.debug("SMB read failed for %r (attempt %d), retrying: %s", rel_path, attempt, e)
            finally:
                try:
                    f.close()
                except Exception:
                    pass
        return None

    def close(self):
        for x in ('tree', 'session', 'conn'):
            try:
                getattr(self, x).disconnect()
            except Exception:
                pass
        self.tree = self.session = self.conn = None


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------
def _is_smb(path: str) -> bool:
    return path.startswith('\\\\') or path.startswith('//') or path.startswith('\\')


def _smb_rel(path: str) -> str:
    norm = path.replace('/', '\\')
    is_full = norm.startswith(r"\\")
    parts = [p for p in norm.lstrip('\\').split('\\') if p]
    if not parts:
        raise ValueError(f'Cannot parse UNC path: {path}')
    if is_full:
        return '\\'.join(parts[2:]) if len(parts) > 2 else ''
    first_lower = parts[0].lower()
    if first_lower in ('data_annotations', 'nets', 'satellite_nets', 'geolibre-data-annotations'):
        return '\\'.join(parts[1:])
    return '\\'.join(parts)


def _read_bytes(path: str, smb: _SMBReader = None) -> bytes:
    if smb is not None:
        rel = _smb_rel(path) if _is_smb(path) else path
        data = smb.read_binary(rel)
        if data is None:
            raise FileNotFoundError(f'Cannot read SMB path: {path}')
        return data
    if _is_smb(path):
        raise ValueError('SMB reader required for UNC paths (pass smb=...)')
    with open(path, 'rb') as f:
        return f.read()


def _read_text(path: str, smb: _SMBReader = None) -> str:
    return _read_bytes(path, smb).decode('utf-8')


# ---------------------------------------------------------------------------
# PGW / projection helpers
# ---------------------------------------------------------------------------
def read_pgw(path: str, smb: _SMBReader = None):
    text = _read_text(path, smb)
    lines = [float(l.strip()) for l in text.splitlines() if l.strip()]
    if len(lines) >= 6:
        return lines[:6]
    raise ValueError(f'Invalid PGW file: {path}')


def write_pgw(path: str, params):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        for p in params:
            f.write(f'{p:.10f}\n')


def world_file_transform(pgw: list[float]):
    """Convert PGW centre-of-pixel values to a raster outer-corner affine."""
    from affine import Affine

    a, d, b, e, c, f = pgw[:6]
    return Affine(a, b, c - 0.5 * a - 0.5 * b, d, e, f - 0.5 * d - 0.5 * e)


def write_prj(path: str, crs: str = 'EPSG:4326'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        try:
            from pyproj import CRS
            f.write(CRS.from_user_input(crs or 'EPSG:4326').to_wkt())
        except Exception as exc:
            logger.warning("Could not serialize CRS %r; using WGS84: %s", crs, exc)
            f.write(WGS84_PRJ)


def get_utm_epsg(lon, lat):
    # Clamp longitude and latitude to valid UTM bounds (zones 1-60)
    lon_clamped = ((lon + 180.0) % 360.0) - 180.0
    lat_clamped = max(-80.0, min(84.0, lat))
    zone = int((lon_clamped + 180.0) / 6.0) + 1
    zone = max(1, min(60, zone))
    return 32600 + zone if lat_clamped >= 0 else 32700 + zone


def tile_to_bbox_and_area(x: int, y: int, z: int) -> dict:
    n = 2 ** z
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    area_m2 = (EARTH_RADIUS ** 2 * math.radians(max_lon - min_lon)
               * (math.sin(math.radians(max_lat)) - math.sin(math.radians(min_lat))))
    return {
        'min_lon': min_lon, 'min_lat': min_lat,
        'max_lon': max_lon, 'max_lat': max_lat,
        'area_m2': area_m2, 'area_km2': area_m2 / 1_000_000,
    }


# ---------------------------------------------------------------------------
# Visual outputs
# ---------------------------------------------------------------------------
def image_to_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def image_with_valid_alpha(image: Image.Image, valid_mask: Optional[np.ndarray]) -> Image.Image:
    """Make pixels outside the aligned overlap transparent in display PNGs.

    Alignment deliberately fills the model's invalid border with black RGB
    values so inference receives a regular tensor.  Those values must not be
    presented as real black satellite imagery in the review layer, however.
    Keep the model input unchanged and carry the already-computed valid mask
    into the PNG alpha channel instead.
    """
    if valid_mask is None:
        return image
    rgb = np.asarray(image.convert('RGB'))
    mask = np.asarray(valid_mask, dtype=bool)
    if mask.shape != rgb.shape[:2]:
        logger.warning(
            "Display alpha mask shape %s does not match image shape %s; keeping the image opaque.",
            mask.shape,
            rgb.shape[:2],
        )
        return image
    alpha = np.where(mask, 255, 0).astype(np.uint8)
    return Image.fromarray(np.dstack((rgb, alpha)), mode='RGBA')


def overlay_to_bytes(mask: np.ndarray, present_img: Image.Image) -> bytes:
    present = np.array(present_img.convert('RGB'))
    overlay = present.copy()
    overlay[mask > 0] = [255, 0, 0]
    alpha = 0.4
    blended = (present * (1 - alpha) + overlay * alpha).astype(np.uint8)
    return image_to_bytes(Image.fromarray(blended))


def heatmap_to_bytes(prob: np.ndarray) -> bytes:
    hm = (prob * 255).astype(np.uint8)
    return image_to_bytes(Image.fromarray(hm, mode='L'))


def save_overlay(mask: np.ndarray, present_img: Image.Image, path: str):
    data = overlay_to_bytes(mask, present_img)
    with open(path, 'wb') as f:
        f.write(data)


def save_heatmap(prob: np.ndarray, path: str):
    data = heatmap_to_bytes(prob)
    with open(path, 'wb') as f:
        f.write(data)


def write_geotiff(path: str, data: np.ndarray, pgw: list, crs: str) -> None:
    """Write a self-contained GeoTIFF alongside PNG/world-file products."""
    import rasterio
    array = np.asarray(data)
    if array.ndim == 2:
        bands = array[np.newaxis, ...]
    elif array.ndim == 3 and array.shape[2] in (3, 4):
        bands = np.moveaxis(array, 2, 0)
    elif array.ndim == 3:
        bands = array
    else:
        raise ValueError(f'GeoTIFF data must be 2D or 3D, got shape {array.shape}')
    bands = np.ascontiguousarray(bands)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with rasterio.open(
        path,
        'w',
        driver='GTiff',
        width=int(bands.shape[2]),
        height=int(bands.shape[1]),
        count=int(bands.shape[0]),
        dtype=bands.dtype,
        crs=crs or 'EPSG:4326',
        transform=world_file_transform(pgw),
        compress='deflate',
    ) as dataset:
        dataset.write(bands)


# ---------------------------------------------------------------------------
# Polygonization + shapefile / geojson
# ---------------------------------------------------------------------------
def px_to_geo(pts, pgw):
    A, D, B, E, C, F = pgw[:6]
    return [(C + x * A + y * B, F + x * D + y * E) for x, y in pts]


def polygonize_mask(mask: np.ndarray, pgw, class_id=1, class_name='change'):
    from rasterio.features import shapes as raster_shapes
    from shapely.geometry import shape
    mask_bin = (mask > 0).astype(np.uint8) * 255
    if np.count_nonzero(mask_bin) == 0:
        return []
    transform = world_file_transform(pgw)
    a, d, b, e, _c, _f = pgw[:6]
    pixel_area_geo = abs(a * e - b * d)
    records = []
    for geometry, value in raster_shapes(
        (mask > 0).astype(np.uint8), mask=(mask > 0), transform=transform, connectivity=8
    ):
        if value != 1:
            continue
        poly = shape(geometry)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if not poly.is_empty:
            records.append({
                'class_id': class_id,
                'feature': class_name,
                'geometry': poly,
                'changed_pixels': max(0, round(poly.area / pixel_area_geo)) if pixel_area_geo else 0,
            })
    return records


def remove_cloud_overlap(records: list, cloud_union_mask, pgw) -> tuple[list, dict]:
    """Guarantee that no change polygon covers any cloud-union area.

    The change mask is already zeroed under the cloud union, so polygons made from it normally only touch the cloud edge. This is the
    second, geometric safeguard: every polygon is cut by the cloud-union polygons, pieces smaller than one pixel are dropped, and the
    figures say how much (if anything) had to be removed - zero means the mask and the vectors agreed exactly.
    """
    stats = {'checked_polygons': len(records), 'clipped_polygons': 0, 'dropped_polygons': 0, 'removed_pixels': 0, 'cloud_union_polygons': 0}
    if cloud_union_mask is None or not records:
        return records, stats
    union = np.asarray(cloud_union_mask) > 0
    if not union.any():
        return records, stats
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.ops import unary_union
    from shapely.strtree import STRtree

    a, d, b, e = pgw[0], pgw[1], pgw[2], pgw[3]
    pixel_area_geo = abs(a * e - b * d)
    cloud_polys = [r['geometry'] for r in polygonize_mask(union.astype(np.uint8), pgw, class_name='cloud_union')]
    stats['cloud_union_polygons'] = len(cloud_polys)
    if not cloud_polys or not pixel_area_geo:
        return records, stats
    tree = STRtree(cloud_polys)
    epsilon = pixel_area_geo * 1e-3                    # touching edges give ~0 area; real overlap is at least a fraction of a pixel
    kept: list = []
    for record in records:
        geometry = record['geometry']
        near = [cloud_polys[i] for i in tree.query(geometry)]
        covered = unary_union(near).intersection(geometry).area if near else 0.0
        if covered <= epsilon:
            kept.append(record)
            continue
        stats['clipped_polygons'] += 1
        stats['removed_pixels'] += int(round(covered / pixel_area_geo))
        remainder = geometry.difference(unary_union(near))
        pieces = list(remainder.geoms) if isinstance(remainder, MultiPolygon) else [remainder] if isinstance(remainder, Polygon) else []
        pieces = [p for p in pieces if not p.is_empty and p.area >= pixel_area_geo * 0.5]
        if not pieces:
            stats['dropped_polygons'] += 1
            continue
        for piece in pieces:
            kept.append({**record, 'geometry': piece, 'changed_pixels': max(0, round(piece.area / pixel_area_geo))})
    if stats['clipped_polygons']:
        logger.warning("remove_cloud_overlap: %d of %d change polygons overlapped the cloud union (%d px removed, %d dropped)",
                       stats['clipped_polygons'], len(records), stats['removed_pixels'], stats['dropped_polygons'])
    return kept, stats


def edge_px_to_geo(points, pgw):
    """Convert raster boundary coordinates using the PGW half-pixel rule."""
    return px_to_geo([(x - 0.5, y - 0.5) for x, y in points], pgw)


def _image_metadata(pgw, w: int, h: int, utm_crs: str, total_area_sqm: float, source_crs: str) -> dict:
    """Per-pixel geometry for the GeoJSON's metadata.image block: width/height
    in pixels and the ground size of one pixel in meters, measured at the
    image center (locally accurate -- pixel size varies slightly across a
    large image in a geographic CRS, so this is a representative figure, not
    an exact per-pixel value) by reprojecting two one-pixel steps into the
    same UTM CRS the area figures already use."""
    import geopandas as gpd
    from shapely.geometry import LineString

    pixel_width_m = 1.0
    pixel_height_m = 1.0
    try:
        cx, cy = w / 2.0, h / 2.0
        center = px_to_geo([(cx, cy)], pgw)[0]
        step_x = px_to_geo([(cx + 1, cy)], pgw)[0]
        step_y = px_to_geo([(cx, cy + 1)], pgw)[0]
        steps_utm = gpd.GeoDataFrame(
            [{'geometry': LineString([center, step_x])}, {'geometry': LineString([center, step_y])}],
            crs=source_crs,
        ).to_crs(utm_crs)
        pixel_width_m = float(steps_utm.geometry.iloc[0].length)
        pixel_height_m = float(steps_utm.geometry.iloc[1].length)
    except Exception as e:
        logger.warning("_image_metadata: failed to compute metric pixel size via %s: %s; falling back to nominal", utm_crs, e)
        A, _, _, E = pgw[0], pgw[1], pgw[2], pgw[3]
        pixel_width_m = abs(float(A)) if A else 1.0
        pixel_height_m = abs(float(E)) if E else 1.0

    return {
        'width_px': w,
        'height_px': h,
        'total_pixels': w * h,
        'pixel_width_m': round(pixel_width_m, 4),
        'pixel_height_m': round(pixel_height_m, 4),
        'pixel_area_sqm': round(pixel_width_m * pixel_height_m, 4),
        'total_area_sqm': round(total_area_sqm, 2),
        'crs': source_crs,
    }


def _mask_stats_block(stats: Optional[dict], pixel_area_sqm: float, kind: str = 'cloud') -> dict:
    """The ``<kind>_pixels`` / ``<kind>_area_sqm`` / ``<kind>_percentage`` figures of one picture's cloud or snow mask."""
    if not stats:
        return {f'{kind}_pixels': 0, f'{kind}_area_sqm': 0.0, f'{kind}_percentage': 0.0}
    pixels = int(stats.get(f'{kind}_pixels') or 0)
    return {f'{kind}_pixels': pixels, f'{kind}_area_sqm': round(pixels * pixel_area_sqm, 2), f'{kind}_percentage': stats.get(f'{kind}_pct') or 0.0}


def _cloud_stats_block(stats: Optional[dict], pixel_area_sqm: float) -> dict:
    """Converts one image's raw cloud-detector output (pixel counts from
    inference/cloud_detector.predict_cloud_mask) into the pixel+area figures
    the GeoJSON reports, the same pixel -> sqm conversion polygon features
    already use (pixel_area_sqm from _image_metadata, not a UTM reprojection
    per-cloud-region -- consistent and much cheaper than reprojecting the
    cloud mask's own contours)."""
    if not stats:
        return {'cloud_pixels': 0, 'cloud_area_sqm': 0.0, 'cloud_percentage': 0.0}
    pixels = int(stats.get('cloud_pixels') or 0)
    return {
        'cloud_pixels': pixels,
        'cloud_area_sqm': round(pixels * pixel_area_sqm, 2),
        'cloud_percentage': stats.get('cloud_pct') or 0.0,
    }


def _structured_metadata(metadata: Optional[dict], image_meta: dict) -> dict:
    """Nests the flat metadata dict app.py builds (file_name/place/
    before_date/after_date/model_name/cloud_*) into the location/dates/model/
    image/cloud groups the frontend's Change Area layer expects."""
    meta = metadata or {}
    pixel_area = image_meta.get('pixel_area_sqm') or 0.0
    return {
        'location': {'place': meta.get('place') or ''},
        'dates': {'before': meta.get('before_date') or '', 'after': meta.get('after_date') or ''},
        'model': {
            'name': meta.get('model_name') or '',
            'threshold': meta.get('threshold'),
            'threshold_percent': meta.get('threshold_percent'),
            'change_class': meta.get('change_class') or 'major',
        },
        'image': image_meta,
        'georeferencing': {
            'crs': meta.get('source_crs') or 'EPSG:4326',
            'world_file_order': '[A, D, B, E, C, F]',
            'common_pgw': (meta.get('alignment') or {}).get('common_pgw') or [],
            'pixel_reference': 'C/F are the centre of the upper-left pixel',
        },
        'alignment': meta.get('alignment') or {},
        'cloud': {
            'before': _cloud_stats_block(meta.get('cloud_before'), pixel_area),
            'after': _cloud_stats_block(meta.get('cloud_after'), pixel_area),
            # 'clear' | 'one_cloudy' | 'both_cloudy' (see
            # inference/cloud_detector.classify_cloud_scenario) -- 'unavailable'
            # when the cloud model never loaded (GEOINT_CD_CLOUD_ENABLED=false
            # or no checkpoint present), so a missing block is distinguishable
            # from a genuinely clear pair.
            'scenario': meta.get('cloud_scenario') or 'unavailable',
            # 'good' | 'partial' | 'poor' (see classify_data_quality), or
            # 'unknown' when cloud detection didn't run at all.
            'data_quality': meta.get('data_quality') or 'unknown',
        },
        # Snow, the second preprocess model: same shape as the cloud block, empty figures when snow detection did not run.
        'snow': {
            'before': _mask_stats_block(meta.get('snow_before'), pixel_area, 'snow'),
            'after': _mask_stats_block(meta.get('snow_after'), pixel_area, 'snow'),
            'available': meta.get('snow_before') is not None or meta.get('snow_after') is not None,
        },
    }


def export_shapefile(
    records: list,
    pgw,
    out_dir: str,
    file_id: str,
    w: int,
    h: int,
    metadata: dict = None,
    source_crs: str = 'EPSG:4326',
    valid_mask: np.ndarray = None,
):
    import geopandas as gpd
    from shapely.geometry import Polygon as ShapelyPolygon

    A, D, B, E, C, F = pgw[:6]
    corners_geo = edge_px_to_geo([(0, 0), (w, 0), (w, h), (0, h)], pgw)
    total_poly = ShapelyPolygon(corners_geo)
    source_crs = source_crs or 'EPSG:4326'
    total_gdf = gpd.GeoDataFrame([{'geometry': total_poly}], crs=source_crs)
    center_x = C + (w / 2.0) * A
    center_y = F + (h / 2.0) * E
    try:
        from pyproj import Transformer
        lon_center, lat_center = Transformer.from_crs(source_crs, 'EPSG:4326', always_xy=True).transform(center_x, center_y)
    except Exception:
        lon_center, lat_center = center_x, center_y
    epsg_code = get_utm_epsg(lon_center, lat_center)
    utm_crs = f'EPSG:{epsg_code}'
    try:
        total_gdf_utm = total_gdf.to_crs(utm_crs)
        total_area = float(total_gdf_utm.geometry.area.iloc[0])
    except Exception as e:
        logger.warning("export_shapefile: failed to reproject total_gdf to %s: %s; falling back to planar calculation", utm_crs, e)
        total_area = float(abs(w * A * h * E)) if (A and E) else float(w * h)

    image_meta = _image_metadata(pgw, w, h, utm_crs, total_area, source_crs)
    total_pixels = image_meta['total_pixels']
    pixel_area_sqm = image_meta.get('pixel_area_sqm') or 0.0

    # Pixels app.py already zeroed out of the change mask because the cloud
    # detector flagged them in either image (see app.py's _detect_clouds) --
    # excluded from change_percentage's denominator so a cloudy run reports
    # "X% of the AREA WE COULD ACTUALLY SEE changed", not X% of the whole
    # frame diluted by pixels that were never eligible to be marked changed.
    cloud_excluded_pixels = int((metadata or {}).get('cloud_excluded_pixels') or 0)     # cloud AND snow of both dates
    snow_excluded_pixels = int((metadata or {}).get('snow_excluded_pixels') or 0)       # the snow part of that (informational)
    cloud_excluded_area_sqm = round(cloud_excluded_pixels * pixel_area_sqm, 2)
    valid_pixels_before_cloud = int(np.count_nonzero(valid_mask)) if valid_mask is not None else total_pixels
    valid_pixels = max(0, valid_pixels_before_cloud - cloud_excluded_pixels)
    # Valid area follows the exact eligible pixel count, including gaps in a
    # square tile grid and any cloud union exclusions.  Subtracting only the
    # cloud area from the full rectangle overstates the denominator whenever
    # either source has transparent/uncovered cells.
    valid_area_sqm = round(valid_pixels * pixel_area_sqm, 2)

    if not records:
        logger.info("export_shapefile(file_id=%r): no changed-area features to export.", file_id)
        # Keep the no-change result as a real, georeferenced artifact too.
        # The review/link/export paths use this file as the canonical change
        # layer; returning an in-memory FeatureCollection alone made a valid
        # zero-change run look like a missing artifact to those consumers.
        geojson_dir = os.path.join(out_dir, 'geojson')
        os.makedirs(geojson_dir, exist_ok=True)
        empty_gj = {
            'type': 'FeatureCollection',
            'name': (metadata or {}).get('file_name') or file_id,
            'metadata': _structured_metadata(metadata, image_meta),
            'statistics': {
                'feature_count': 0,
                'changed_pixels': 0,
                'changed_area_sqm': 0.0,
                'change_percentage': 0.0,
                'valid_pixels': valid_pixels,
                'valid_area_sqm': valid_area_sqm,
                'cloud_excluded_pixels': cloud_excluded_pixels,
                'cloud_excluded_area_sqm': cloud_excluded_area_sqm,
                'snow_excluded_pixels': snow_excluded_pixels,
            },
            'features': [],
        }
        empty_path = os.path.join(geojson_dir, f'{file_id}.geojson')
        with open(empty_path, 'w', encoding='utf-8') as handle:
            json.dump(empty_gj, handle, separators=(',', ':'))
        return 0.0, 0, empty_gj, total_area

    gdf = gpd.GeoDataFrame(records, crs=source_crs)
    try:
        gdf_utm = gdf.to_crs(utm_crs)
        gdf['changed_area_sqm'] = gdf_utm.geometry.area
    except Exception as e:
        logger.warning("export_shapefile: failed to reproject records to %s: %s; falling back to pixel area", utm_crs, e)
        gdf['changed_area_sqm'] = gdf.geometry.area * (pixel_area_sqm if pixel_area_sqm > 0 else 1.0)

    # Only the two properties the frontend's Change Area layer actually
    # reads survive onto each feature -- class_id/feature (the polygonizer's
    # own bookkeeping fields) don't need to round-trip into the file.
    gdf = gdf[['geometry', 'changed_pixels', 'changed_area_sqm']]
    changed_area = gdf['changed_area_sqm'].sum()
    changed_pixels = int(gdf['changed_pixels'].sum())
    poly_count = len(gdf)

    shp_dir = os.path.join(out_dir, 'shapefile')
    geojson_dir = os.path.join(out_dir, 'geojson')
    os.makedirs(shp_dir, exist_ok=True)
    os.makedirs(geojson_dir, exist_ok=True)

    shp_path = os.path.join(shp_dir, f'{file_id}.shp')
    geojson_path = os.path.join(geojson_dir, f'{file_id}.geojson')

    # Keep the ESRI Shapefile in the source CRS and always publish GeoJSON in
    # WGS84, which is the coordinate system MapLibre/GeoJSON consumers expect.
    gdf.to_file(shp_path, driver='ESRI Shapefile')
    write_prj(shp_path.replace('.shp', '.prj'), source_crs)
    gdf.to_crs('EPSG:4326').to_file(geojson_path, driver='GeoJSON')

    import json as _json
    with open(geojson_path) as _f:
        raw_geojson = _json.load(_f)

    # Denominator is the AREA THE CLOUD DETECTOR LEFT ELIGIBLE, not the whole
    # frame -- see cloud_excluded_pixels above. Falls back to total_pixels
    # when cloud detection didn't run (cloud_excluded_pixels == 0), so this
    # is a strict improvement over the old total_pixels-only figure, not a
    # behavior change for a deployment without the cloud model loaded.
    change_pct = round(100.0 * changed_pixels / valid_pixels, 2) if valid_pixels else 0.0
    geojson_data = {
        'type': 'FeatureCollection',
        'name': (metadata or {}).get('file_name') or file_id,
        'metadata': _structured_metadata(metadata, image_meta),
        'statistics': {
            'feature_count': poly_count,
            'changed_pixels': changed_pixels,
            'changed_area_sqm': round(changed_area, 2),
            'change_percentage': change_pct,
            'valid_pixels': valid_pixels,
            'valid_area_sqm': valid_area_sqm,
            'cloud_excluded_pixels': cloud_excluded_pixels,
            'cloud_excluded_area_sqm': cloud_excluded_area_sqm,
            'snow_excluded_pixels': snow_excluded_pixels,
        },
        'features': [
            {
                'type': 'Feature',
                'id': f'change_{i + 1:03d}',
                'properties': {
                    'changed_pixels': feature['properties'].get('changed_pixels'),
                    'changed_area_sqm': round(feature['properties'].get('changed_area_sqm') or 0.0, 2),
                },
                'geometry': feature['geometry'],
            }
            for i, feature in enumerate(raw_geojson.get('features', []))
        ],
    }
    with open(geojson_path, 'w') as _f:
        _json.dump(geojson_data, _f, indent=2)

    logger.info(
        "export_shapefile(file_id=%r): shapefile=%s geojson=%s UTM=%s total_area=%.2fm^2 "
        "changed_area=%.2fm^2 (%d polygons)",
        file_id, shp_path, geojson_path, utm_crs, total_area, changed_area, poly_count,
    )

    return changed_area, poly_count, geojson_data, total_area


def export_cloud_geojson(
    cloud_before_mask: Optional[np.ndarray],
    cloud_after_mask: Optional[np.ndarray],
    pgw: list,
    out_dir: str,
    file_id: str,
    w: int,
    h: int,
    metadata: Optional[dict] = None,
    source_crs: str = 'EPSG:4326',
    valid_mask: Optional[np.ndarray] = None,
    kind: str = 'cloud',
) -> tuple[str, dict]:
    """Write the cloud detector result (or, with ``kind='snow'``, the snow detector result: the masks are then the snow ones and the
    properties/file are ``snow_*`` / ``<id>_snow.geojson``) as WGS84 GeoJSON on the common grid.

    Cloud masks are deliberately exported as vector data rather than asking
    the browser to recolor a PNG with a separately fetched PGW. Both cloud
    polygons and change polygons therefore use the same affine transform and
    cannot drift when the review link or chatbot loads them.
    """
    import json as _json
    import geopandas as gpd
    from shapely.geometry import mapping

    source_crs = source_crs or 'EPSG:4326'
    masks = (
        ('before', cloud_before_mask),
        ('after', cloud_after_mask),
    )
    records: list[dict] = []
    counts: dict[str, int] = {}
    for side, cloud_mask in masks:
        if cloud_mask is None:
            counts[side] = 0
            continue
        mask = np.asarray(cloud_mask) > 0
        if valid_mask is not None and valid_mask.shape == mask.shape:
            mask &= np.asarray(valid_mask, dtype=bool)
        counts[side] = int(np.count_nonzero(mask))
        for record in polygonize_mask(mask.astype(np.uint8), pgw, class_name=f'{kind}_{side}'):
            record[f'{kind}_side'] = side
            records.append(record)

    # Determine a local metric CRS for feature area properties. The geometry
    # itself remains WGS84, as required by MapLibre GeoJSON sources.
    center_x = pgw[4] + (w / 2.0) * pgw[0]
    center_y = pgw[5] + (h / 2.0) * pgw[3]
    try:
        from pyproj import Transformer
        lon_center, lat_center = Transformer.from_crs(source_crs, 'EPSG:4326', always_xy=True).transform(center_x, center_y)
    except Exception:
        lon_center, lat_center = center_x, center_y
    utm_crs = f'EPSG:{get_utm_epsg(lon_center, lat_center)}'

    features: list[dict] = []
    if records:
        gdf = gpd.GeoDataFrame(records, crs=source_crs)
        try:
            metric = gdf.to_crs(utm_crs)
            areas = metric.geometry.area.tolist()
        except Exception as exc:
            logger.warning('export_cloud_geojson(%s): metric reprojection failed: %s', kind, exc)
            areas = [float(getattr(geometry, 'area', 0.0)) for geometry in gdf.geometry]
        wgs84 = gdf.to_crs('EPSG:4326')
        for index, (_, row) in enumerate(wgs84.iterrows()):
            features.append({
                'type': 'Feature',
                'id': f'{kind}_{index + 1:03d}',
                'properties': {
                    'feature': row.get(f'{kind}_side') and f"{kind}_{row.get(f'{kind}_side')}",
                    f'{kind}_side': row.get(f'{kind}_side') or 'unknown',
                    f'{kind}_pixels': int((records[index].get('changed_pixels') or 0)),
                    f'{kind}_area_sqm': round(float(areas[index]), 2),
                },
                'geometry': mapping(row.geometry),
            })

    geojson = {
        'type': 'FeatureCollection',
        'name': f'{file_id}_{kind}',
        'metadata': {
            'location': {'place': (metadata or {}).get('place') or ''},
            'dates': {
                'before': (metadata or {}).get('before_date') or '',
                'after': (metadata or {}).get('after_date') or '',
            },
            'source': f'{kind}_detection_native_resolution',
            'crs': 'EPSG:4326',
            'common_pgw': pgw[:6],
            kind: {
                'before_pixels': counts.get('before', 0),
                'after_pixels': counts.get('after', 0),
                'before_percentage': ((metadata or {}).get(f'{kind}_before') or {}).get(f'{kind}_pct', 0.0),
                'after_percentage': ((metadata or {}).get(f'{kind}_after') or {}).get(f'{kind}_pct', 0.0),
            },
        },
        'statistics': {'feature_count': len(features), f'{kind}_pixels': sum(counts.values())},
        'features': features,
    }
    # Cloud outlines sit beside the change GeoJSON (geojson/<id>_cloud.geojson); other kinds (snow) keep to their own folder (snow/<id>_snow.geojson),
    # so everything that lists geojson/ for "the change file" is unaffected.
    geojson_dir = os.path.join(out_dir, 'geojson' if kind == 'cloud' else kind)
    os.makedirs(geojson_dir, exist_ok=True)
    path = os.path.join(geojson_dir, f'{file_id}_{kind}.geojson')
    with open(path, 'w', encoding='utf-8') as handle:
        _json.dump(geojson, handle, indent=2)
    return path, geojson


# ---------------------------------------------------------------------------
# Full post-processing pipeline
# ---------------------------------------------------------------------------
def run_postprocess(
    mask: np.ndarray,
    prob: np.ndarray,
    pre_img: Image.Image,
    present_img: Image.Image,
    pgw: list,
    out_dir: str,
    file_id: str,
    metadata: dict = None,
    source_crs: str = 'EPSG:4326',
    cloud_before_mask: Optional[np.ndarray] = None,
    cloud_after_mask: Optional[np.ndarray] = None,
    cloud_union_mask: Optional[np.ndarray] = None,
    valid_mask: Optional[np.ndarray] = None,
    pre_valid_mask: Optional[np.ndarray] = None,
    post_valid_mask: Optional[np.ndarray] = None,
    snow_before_mask: Optional[np.ndarray] = None,
    snow_after_mask: Optional[np.ndarray] = None,
    snow_union_mask: Optional[np.ndarray] = None,
):
    """Writes every output for one change-detection run into a single,
    self-contained directory, one subfolder per kind, everything sharing the
    same georeferencing (`pgw`) since past/present/mask/cloud all cover the
    exact same pixel grid:

        <out_dir>/
          images/    <file_id>_past.png   + .pgw   (the original pre-change tile)
                     <file_id>_present.png + .pgw   (the original post-change tile)
          cloud/     <file_id>_cloud_before.png + .pgw
                     <file_id>_cloud_after.png  + .pgw
                     <file_id>_cloud_union.png  + .pgw  (OR of before+after --
                     the pixels actually excluded from the change mask; see
                     app.py's _detect_clouds)
          change/    <file_id>_mask.png + .pgw + .prj   (post-cloud-exclusion
                     change mask)
                     <file_id>_overlay.png
                     <file_id>_heatmap.png
          shapefile/ <file_id>.shp/.shx/.dbf/.prj/.cpg
          geojson/   <file_id>.geojson

    cloud_before_mask/cloud_after_mask/cloud_union_mask (0/255 uint8, from
    inference/cloud_detector.predict_cloud_mask + app.py's _detect_clouds)
    are optional: when the cloud model isn't loaded, app.py never computes
    them, and the `cloud/` subfolder is simply omitted."""
    mask = np.asarray(mask, dtype=np.uint8).copy()
    prob = np.asarray(prob, dtype=np.float32).copy()
    if prob.shape != mask.shape:
        raise ValueError(f"Change probability shape {prob.shape} does not match mask shape {mask.shape}")
    if valid_mask is not None:
        valid_mask = np.asarray(valid_mask, dtype=bool)
        if valid_mask.shape != mask.shape:
            raise ValueError(f"Valid-pixel mask shape {valid_mask.shape} does not match change mask shape {mask.shape}")
    # What the change model may not judge: the union of the cloud AND snow of both dates. A pixel in it can never survive as a change in any
    # raster, vector, or heatmap output. Enforced here as well as in the API handlers so every caller of post-processing gets the same result.
    exclusion = None
    for label, part in (('Cloud-union', cloud_union_mask), ('Snow-union', snow_union_mask)):
        if part is None:
            continue
        part = np.asarray(part)
        if part.shape != mask.shape:
            raise ValueError(f"{label} mask shape {part.shape} does not match change mask shape {mask.shape}")
        exclusion = (part > 0) if exclusion is None else (exclusion | (part > 0))
    if exclusion is not None:
        mask[exclusion] = 0
        prob[exclusion] = 0.0
        metadata = dict(metadata or {})
        eligible = exclusion if valid_mask is None else exclusion & valid_mask
        metadata['cloud_excluded_pixels'] = int(np.count_nonzero(eligible))
        if snow_union_mask is not None:
            snow_eligible = (np.asarray(snow_union_mask) > 0) if valid_mask is None else ((np.asarray(snow_union_mask) > 0) & valid_mask)
            metadata['snow_excluded_pixels'] = int(np.count_nonzero(snow_eligible))
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    images_dir = os.path.join(out_dir, 'images')
    change_dir = os.path.join(out_dir, 'change')
    Path(images_dir).mkdir(parents=True, exist_ok=True)
    Path(change_dir).mkdir(parents=True, exist_ok=True)

    # ── Original pre/post tiles, each with their own (identical) world file
    # -- the two dates cover the same pixel grid, so past.pgw and
    # present.pgw are the same 6 numbers as the change mask's, but each
    # image ships its own copy rather than an implicit "assume it matches
    # the mask" so images/ is a complete, self-contained pair on its own. ──
    past_path = os.path.join(images_dir, f'{file_id}_past.png')
    present_path = os.path.join(images_dir, f'{file_id}_present.png')
    # The model still receives RGB images, but the review/export copies keep
    # uncovered grid cells transparent instead of rendering them as black.
    display_pre = image_with_valid_alpha(pre_img, pre_valid_mask if pre_valid_mask is not None else valid_mask)
    display_present = image_with_valid_alpha(present_img, post_valid_mask if post_valid_mask is not None else valid_mask)
    display_pre.save(past_path)
    display_present.save(present_path)
    past_pgw = os.path.join(images_dir, f'{file_id}_past.pgw')
    present_pgw = os.path.join(images_dir, f'{file_id}_present.pgw')
    write_pgw(past_pgw, pgw)
    write_pgw(present_pgw, pgw)
    write_prj(os.path.join(images_dir, f'{file_id}_past.prj'), source_crs)
    write_prj(os.path.join(images_dir, f'{file_id}_present.prj'), source_crs)

    overlay_image = Image.open(io.BytesIO(overlay_to_bytes(mask, present_img)))
    overlay_data = image_to_bytes(image_with_valid_alpha(overlay_image, valid_mask))
    heatmap_data = heatmap_to_bytes(prob)

    overlay_path = os.path.join(change_dir, f'{file_id}_overlay.png')
    heatmap_path = os.path.join(change_dir, f'{file_id}_heatmap.png')
    mask_pil = image_with_valid_alpha(Image.fromarray(mask * 255), valid_mask)
    mask_path = os.path.join(change_dir, f'{file_id}_mask.png')
    mask_pil.save(mask_path)
    with open(overlay_path, 'wb') as _f:
        _f.write(overlay_data)
    with open(heatmap_path, 'wb') as _f:
        _f.write(heatmap_data)
    mask_tif_path = os.path.join(change_dir, f'{file_id}_mask.tif')
    overlay_tif_path = os.path.join(change_dir, f'{file_id}_overlay.tif')
    heatmap_tif_path = os.path.join(change_dir, f'{file_id}_heatmap.tif')
    write_geotiff(mask_tif_path, mask.astype(np.uint8) * 255, pgw, source_crs)
    write_geotiff(overlay_tif_path, np.asarray(Image.open(io.BytesIO(overlay_data)).convert('RGB')), pgw, source_crs)
    write_geotiff(heatmap_tif_path, np.asarray((np.clip(prob, 0, 1) * 255).astype(np.uint8)), pgw, source_crs)
    # Every raster product is independently georeferenced.  Consumers may
    # download overlay/heatmap directly instead of relying on the mask's
    # sidecar files in another folder.
    for raster_path in (overlay_path, heatmap_path):
        write_pgw(os.path.splitext(raster_path)[0] + '.pgw', pgw)
        write_prj(os.path.splitext(raster_path)[0] + '.prj', source_crs)
    logger.debug("Mask -> %s, Overlay -> %s, Heatmap -> %s", mask_path, overlay_path, heatmap_path)

    mask_pgw = os.path.join(change_dir, f'{file_id}_mask.pgw')
    write_pgw(mask_pgw, pgw)
    mask_prj = os.path.join(change_dir, f'{file_id}_mask.prj')
    write_prj(mask_prj, source_crs)

    h, w = mask.shape
    records = polygonize_mask(mask, pgw)
    records, cloud_guard = remove_cloud_overlap(records, exclusion, pgw)     # never a change polygon over the union of the two clouds
    changed_area, poly_count, geojson_data, total_area = export_shapefile(
        records, pgw, out_dir, file_id, w, h, metadata, source_crs, valid_mask=valid_mask
    )

    files = {
        'past': past_path,
        'present': present_path,
        'past_pgw': past_pgw,
        'present_pgw': present_pgw,
        'past_prj': os.path.join(images_dir, f'{file_id}_past.prj'),
        'present_prj': os.path.join(images_dir, f'{file_id}_present.prj'),
        'mask': mask_path,
        'mask_tif': mask_tif_path,
        'overlay': overlay_path,
        'overlay_tif': overlay_tif_path,
        'heatmap': heatmap_path,
        'heatmap_tif': heatmap_tif_path,
        'overlay_pgw': os.path.splitext(overlay_path)[0] + '.pgw',
        'overlay_prj': os.path.splitext(overlay_path)[0] + '.prj',
        'heatmap_pgw': os.path.splitext(heatmap_path)[0] + '.pgw',
        'heatmap_prj': os.path.splitext(heatmap_path)[0] + '.prj',
        'pgw': mask_pgw,
        'prj': mask_prj,
    }

    if cloud_before_mask is not None or cloud_after_mask is not None or cloud_union_mask is not None:
        cloud_dir = os.path.join(out_dir, 'cloud')
        os.makedirs(cloud_dir, exist_ok=True)
        if cloud_before_mask is not None:
            p = os.path.join(cloud_dir, f'{file_id}_cloud_before.png')
            image_with_valid_alpha(Image.fromarray(cloud_before_mask), valid_mask).save(p)
            write_pgw(os.path.join(cloud_dir, f'{file_id}_cloud_before.pgw'), pgw)
            files['cloud_mask_before'] = p
        if cloud_after_mask is not None:
            p = os.path.join(cloud_dir, f'{file_id}_cloud_after.png')
            image_with_valid_alpha(Image.fromarray(cloud_after_mask), valid_mask).save(p)
            write_pgw(os.path.join(cloud_dir, f'{file_id}_cloud_after.pgw'), pgw)
            files['cloud_mask_after'] = p
        if cloud_union_mask is not None:
            # The actual mask excluded from the change result -- equals
            # cloud_before/cloud_after when only one image is cloudy, and
            # their pixel-wise OR when both are (the scenario the request
            # asked this file to specifically cover).
            p = os.path.join(cloud_dir, f'{file_id}_cloud_union.png')
            image_with_valid_alpha(Image.fromarray(cloud_union_mask), valid_mask).save(p)
            write_pgw(os.path.join(cloud_dir, f'{file_id}_cloud_union.pgw'), pgw)
            files['cloud_mask_union'] = p
        # The vector artifact is the authoritative browser/export layer. It
        # uses the same common PGW as the change GeoJSON and remains usable
        # even when a client cannot render a PNG world-file overlay.
        cloud_geojson_path, cloud_geojson = export_cloud_geojson(
            cloud_before_mask,
            cloud_after_mask,
            pgw,
            out_dir,
            file_id,
            w,
            h,
            metadata,
            source_crs,
            valid_mask=valid_mask,
        )
        files['cloud_geojson'] = cloud_geojson_path
        logger.debug("Cloud masks -> %s", cloud_dir)
    else:
        cloud_geojson = None

    # Snow (second preprocess model): same products as the cloud ones, in their own snow/ folder and <id>_snow.geojson
    snow_geojson = None
    if snow_before_mask is not None or snow_after_mask is not None or snow_union_mask is not None:
        snow_dir = os.path.join(out_dir, 'snow')
        os.makedirs(snow_dir, exist_ok=True)
        for side, snow_mask in (('before', snow_before_mask), ('after', snow_after_mask), ('union', snow_union_mask)):
            if snow_mask is None:
                continue
            p = os.path.join(snow_dir, f'{file_id}_snow_{side}.png')
            image_with_valid_alpha(Image.fromarray(snow_mask), valid_mask).save(p)
            write_pgw(os.path.join(snow_dir, f'{file_id}_snow_{side}.pgw'), pgw)
            files[f'snow_mask_{side}'] = p
        snow_geojson_path, snow_geojson = export_cloud_geojson(
            snow_before_mask, snow_after_mask, pgw, out_dir, file_id, w, h, metadata, source_crs, valid_mask=valid_mask, kind='snow',
        )
        files['snow_geojson'] = snow_geojson_path
        logger.debug("Snow masks -> %s", snow_dir)

    return {
        'snow_geojson': snow_geojson,
        'cloud_guard': cloud_guard,
        'total_area': total_area,
        'changed_area': changed_area,
        'poly_count': poly_count,
        'geojson': geojson_data,
        'cloud_geojson': cloud_geojson,
        'files': files,
        'overlay_bytes': overlay_data,
        'heatmap_bytes': heatmap_data,
    }


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------
def main():
    import argparse
    parser = argparse.ArgumentParser(description='Post-process change-detection mask → shapefile + geojson + overlay + heatmap')
    parser.add_argument('--mask', required=True, help='Path to mask PNG (local or SMB UNC)')
    parser.add_argument('--prob', required=True, help='Path to probability heatmap PNG (local or SMB UNC)')
    parser.add_argument('--pre', default=None, help='Path to pre (past) image (local or SMB UNC); defaults to --present if omitted')
    parser.add_argument('--present', required=True, help='Path to present (post) image (local or SMB UNC)')
    parser.add_argument('--pgw', required=True, help='Path to PGW world file (local or SMB UNC)')
    parser.add_argument('--out-dir', default='./output', help='Output directory')
    parser.add_argument('--file-id', default='change', help='Base name for output files')
    parser.add_argument('--smb-server', default=None, help='SMB server IP')
    parser.add_argument('--smb-share', default=None, help='SMB share name')
    parser.add_argument('--smb-user', default=None, help='SMB username')
    parser.add_argument('--smb-pass', default=None, help='SMB password')
    args = parser.parse_args()

    smb = None
    smb_cfg = None
    if any([args.smb_server, args.smb_share, args.smb_user, args.smb_pass]) or _is_smb(args.mask):
        # None of these have a hardcoded default -- server/share used to
        # default to one deployment's own NAS host/share, which silently
        # pointed any other deployment at infrastructure it doesn't have.
        # All four must come from the CLI flag or the environment, same as
        # app.py's own GEOINT_CD_SMB_* handling.
        smb_cfg = {
            'server': args.smb_server or os.environ.get('GEOINT_CD_SMB_SERVER', ''),
            'share': args.smb_share or os.environ.get('GEOINT_CD_SMB_SHARE', ''),
            'user': args.smb_user or os.environ.get('GEOINT_CD_SMB_USER', ''),
            'password': args.smb_pass or os.environ.get('GEOINT_CD_SMB_PASSWORD', ''),
        }
        if not all([smb_cfg['server'], smb_cfg['share'], smb_cfg['user'], smb_cfg['password']]):
            parser.error(
                'SMB server, share, and credentials all required: pass '
                '--smb-server/--smb-share/--smb-user/--smb-pass or set '
                'GEOINT_CD_SMB_SERVER/GEOINT_CD_SMB_SHARE/GEOINT_CD_SMB_USER/'
                'GEOINT_CD_SMB_PASSWORD.'
            )
        smb = _SMBReader(smb_cfg)
        smb.connect()

    mask = cv2.imread(_read_bytes(args.mask, smb).decode('utf-8') if _is_smb(args.mask) else args.mask, cv2.IMREAD_GRAYSCALE)
    # Actually let me handle this properly
    if _is_smb(args.mask):
        mask_bytes = _read_bytes(args.mask, smb)
        arr = np.frombuffer(mask_bytes, np.uint8)
        mask = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    else:
        mask = cv2.imread(args.mask, cv2.IMREAD_GRAYSCALE)

    if _is_smb(args.prob):
        prob_bytes = _read_bytes(args.prob, smb)
        arr = np.frombuffer(prob_bytes, np.uint8)
        prob = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255.0
    else:
        prob = cv2.imread(args.prob, cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255.0

    if _is_smb(args.present):
        present_bytes = _read_bytes(args.present, smb)
        present_img = Image.open(io.BytesIO(present_bytes)).convert('RGB')
    else:
        present_img = Image.open(args.present).convert('RGB')

    pre_arg = args.pre or args.present
    if _is_smb(pre_arg):
        pre_bytes = _read_bytes(pre_arg, smb)
        pre_img = Image.open(io.BytesIO(pre_bytes)).convert('RGB')
    else:
        pre_img = Image.open(pre_arg).convert('RGB')

    pgw = read_pgw(args.pgw, smb)

    run_postprocess(mask, prob, pre_img, present_img, pgw, args.out_dir, args.file_id)

    if smb:
        smb.close()


if __name__ == '__main__':
    main()
