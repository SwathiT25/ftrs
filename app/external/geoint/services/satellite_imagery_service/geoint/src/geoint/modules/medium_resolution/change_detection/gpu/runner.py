"""
FastAPI server for change-detection inference with SMB/network path support.

Usage:
    python3 app.py                         # uses CONFIG below
    # or override via env:
    WEIGHTS_DIR=/path DEVICE=cuda python3 app.py

Endpoints:
    GET  /health                   -> status
    GET  /models                   -> available models
    POST /predict/{model}          -> upload pre + post files
    POST /predict_paths/{model}    -> provide pre + post file paths (local or SMB UNC)
"""

import base64
import io
import json
import logging
import os
import re as _re
import shutil
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Optional

import numpy as np
import torch
import torchvision.transforms.functional as TF
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from PIL import Image

# No basicConfig call existed anywhere in this module -- every bare print()
# below went to stdout only, with no timestamp/level, and no persisted log
# file (just whatever Docker's json-file driver happened to capture). Under
# gunicorn (see ../gunicorn.conf.py) this is captured into logs/change-detection/
# error.log instead; a bare `python app.py` run still just prints to the terminal.
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "WARNING").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

from geoint.modules.medium_resolution.change_detection.postprocessing.polygonize import run_postprocess, polygonize_mask, write_pgw, write_prj, get_utm_epsg, save_overlay, save_heatmap, read_pgw
from geoint.modules.medium_resolution.change_detection.engine.alignment import align_pair, tile_to_bbox
from geoint.infrastructure.ml.model_loader import (
    build_model, load_checkpoint, MODEL_NAMES, DEEP_SUPERVISION_MODELS,
)
from geoint.modules.medium_resolution.change_detection.preprocessing.cloud_mask import build_cloud_model, load_cloud_checkpoint, predict_cloud_mask, classify_cloud_scenario, classify_data_quality
from geoint.modules.medium_resolution.change_detection.preprocessing.snow_mask import build_snow_model, load_snow_checkpoint, predict_snow_mask


# ---------------------------------------------------------------------------
# Declarative CONFIG  —  edit these values directly
# ---------------------------------------------------------------------------
CONFIG = {
    'weights_dir': os.environ.get('WEIGHTS_DIR', '/app/weights'),
    # Every model this service loads -- the change-detection zoo AND the
    # cloud detector (see _load_cloud_model) -- reads its device from this
    # one value, so there's a single place enforcing "GPU only": see the
    # fail-fast check right below CONFIG, which refuses to start rather than
    # let DEVICE=cuda silently degrade to CPU for everything.
    'device': os.environ.get(
        'DEVICE',
        'cuda' if torch.cuda.is_available() else 'cpu',
    ),
    'img_size': int(os.environ.get('IMG_SIZE', '256')),
    # Which models to load  —  empty list = load all that have checkpoints.
    # Comma-separated via GEOINT_CD_MODELS to override without a rebuild
    # (matches how the rest of GeoInt's backend configures itself via env
    # vars, e.g. mosaics.py's GEOINT_MOSAIC_*).
    'models': (
        [m.strip() for m in os.environ["GEOINT_CD_MODELS"].split(",") if m.strip()]
        if os.environ.get("GEOINT_CD_MODELS")
        else ['mccanet']  # supplied MCCA-Net binary-CD model is the default
    ),
    # SMB / NAS credentials (used when a file path starts with \\). None of
    # these have a hardcoded default -- server/share used to default to one
    # deployment's own NAS host/share, which silently pointed any other
    # deployment at infrastructure it doesn't have. Left unset, the feature
    # simply has no SMB target configured, same as
    # GEOINT_MOSAIC_SMB_USER/PASSWORD and GEOINT_CHANGE_DETECTION_URL
    # elsewhere in this project.
    'smb': {
        'server': os.environ.get('GEOINT_CD_SMB_SERVER', '') or os.environ.get('GEOINT_MOSAIC_SMB_SERVER', ''),
        'share': os.environ.get('GEOINT_CD_SMB_SHARE', '') or os.environ.get('GEOINT_MOSAIC_SMB_SHARE', ''),
        'user': os.environ.get('GEOINT_CD_SMB_USER', '') or os.environ.get('GEOINT_MOSAIC_SMB_USER', ''),
        'password': os.environ.get('GEOINT_CD_SMB_PASSWORD', '') or os.environ.get('GEOINT_MOSAIC_SMB_PASSWORD', ''),
    },
    # Cloud/haze detection, run on both pre/post images before change
    # detection (see _detect_clouds() below) so cloud-covered pixels can be
    # excluded from the change mask instead of read as either a false change
    # or a hidden real one. On by default whenever the checkpoint is present;
    # GEOINT_CD_CLOUD_ENABLED=false disables it without touching the weights
    # mount (e.g. to A/B compare against the un-filtered mask).
    'cloud_enabled': os.environ.get('GEOINT_CD_CLOUD_ENABLED', 'true').strip().lower() not in ('0', 'false', 'no'),
    'cloud_weights_path': os.environ.get(
        'GEOINT_CD_CLOUD_WEIGHTS',
        os.path.join(os.environ.get('WEIGHTS_DIR', '/app/weights'), 'cloud', 'best_model.pt'),
    ),
    # Mask binarization threshold for the cloud model's own sigmoid output --
    # separate from the change model's `threshold` form field.
    'cloud_threshold': float(os.environ.get('GEOINT_CD_CLOUD_THRESHOLD', '0.5')),
    # Cloud cover at or below this percentage of an image is treated as
    # sensor noise, not a real cloud -- see classify_cloud_scenario().
    'cloud_negligible_pct': float(os.environ.get('GEOINT_CD_CLOUD_NEGLIGIBLE_PCT', '0.5')),
    # Cloud cover at/above this percentage on the worse of the two images
    # flags the whole run's data_quality as 'poor' -- see classify_data_quality().
    'cloud_severe_pct': float(os.environ.get('GEOINT_CD_CLOUD_SEVERE_PCT', '40.0')),
    # Snow detection (the second preprocess model, next to the cloud one): run on both pre/post images, and the union of snow and cloud of
    # both dates is excluded from the change mask. On whenever the checkpoint is present; GEOINT_CD_SNOW_ENABLED=false switches it off.
    'snow_enabled': os.environ.get('GEOINT_CD_SNOW_ENABLED', 'true').strip().lower() not in ('0', 'false', 'no'),
    'snow_weights_path': os.environ.get(
        'GEOINT_CD_SNOW_WEIGHTS',
        os.path.join(os.environ.get('WEIGHTS_DIR', '/app/weights'), 'snow', 'best_model.pt'),
    ),
    'snow_threshold': float(os.environ.get('GEOINT_CD_SNOW_THRESHOLD', '0.5')),
    # Snow cover at or below this share of an image is noise, not a snow scene (same idea as cloud_negligible_pct).
    'snow_negligible_pct': float(os.environ.get('GEOINT_CD_SNOW_NEGLIGIBLE_PCT', '0.5')),
}

# Change-detection products are request artifacts, not application data. Keep
# them in the shared host temp directory and expire completed runs so repeated
# analyses cannot grow the repository's data volume indefinitely.
OUTPUT_ROOT = Path(os.environ.get("GEOINT_CD_OUTPUT_DIR", "/app/outputs")).resolve()
OUTPUT_TTL_SECONDS = max(int(os.environ.get("GEOINT_CD_OUTPUT_TTL_SECONDS", "86400")), 300)
OUTPUT_CLEANUP_INTERVAL_SECONDS = max(
    int(os.environ.get("GEOINT_CD_OUTPUT_CLEANUP_INTERVAL_SECONDS", "900")), 60
)
_cleanup_lock = threading.Lock()
_last_cleanup_at = 0.0


def cleanup_stale_outputs(force: bool = False) -> int:
    """Remove old per-request output directories from the temporary root."""
    global _last_cleanup_at
    now = time.time()
    with _cleanup_lock:
        if not force and now - _last_cleanup_at < OUTPUT_CLEANUP_INTERVAL_SECONDS:
            return 0
        _last_cleanup_at = now

        if not OUTPUT_ROOT.is_dir():
            return 0
        cutoff = now - OUTPUT_TTL_SECONDS
        removed = 0
        try:
            entries = tuple(OUTPUT_ROOT.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.is_dir():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry)
                    removed += 1
            except OSError as exc:
                logger.warning("Could not remove expired output directory %s: %s", entry, exc)
        if removed:
            logger.info("Removed %d expired change-detection output run(s)", removed)
        return removed

# Fail fast, at import time, rather than let every model in this service
# (change-detection zoo AND the cloud detector -- both build off
# CONFIG['device']) silently downgrade to CPU. Today's default already
# resolves to 'cuda' because docker-compose.yml always sets
# GEOINT_CD_DEVICE=cuda -> DEVICE=cuda regardless of GPU availability, and
# .to(device)/torch.load(map_location=...) would eventually raise on real
# use anyway -- this just turns "confusing runtime error mid-request" into
# "container never comes up, health check never goes green", which is a much
# clearer signal that the GPU reservation (docker-compose.yml's
# deploy.resources.reservations.devices) didn't actually attach.
# GEOINT_CD_DEVICE=cpu (or DEVICE=cpu) is still honored for local/no-GPU dev.
if CONFIG['device'] == 'cuda' and not torch.cuda.is_available():
    raise RuntimeError(
        "GEOINT_CD_DEVICE resolved to 'cuda' but no CUDA GPU is visible to this "
        "container -- refusing to start rather than silently fall back to CPU for "
        "every model. Check the NVIDIA driver/container toolkit on the host and "
        "docker-compose.yml's GPU reservation for the change-detection service. "
        "To intentionally run on CPU, set GEOINT_CD_DEVICE=cpu."
    )

IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]

# Global model store: model_name -> {'model': ..., 'meta': ..., 'device': ...}
_models: dict = {}

# Separate from _models: the cloud model takes one 5-channel image, not two
# 3-channel images, so it doesn't belong in the change-detection registry
# above. None when disabled or no checkpoint is present -- every call site
# treats that as "cloud detection unavailable, proceed as before".
_cloud_model: Optional[dict] = None
# The snow segmenter (ED-CNN, ported to PyTorch): same rules as _cloud_model -- None means "no snow handling, proceed as before".
_snow_model: Optional[dict] = None

# FastAPI runs normal ``def`` routes in its thread pool.  The path-inference
# handler performs blocking image alignment, PyTorch inference, and output
# generation, so declaring it ``async`` made every request occupy the event
# loop and serialized the regular-scan workers.  Use a bounded semaphore after
# switching the route to a synchronous handler: two pairs can be processed in
# parallel on the shared GPU, while the cap prevents an arbitrary number of
# locations from exhausting GPU memory.
_INFERENCE_WORKERS = max(
    1,
    int(os.environ.get("GEOINT_CD_INFERENCE_WORKERS", "2")),
)
_INFERENCE_SLOTS = threading.BoundedSemaphore(_INFERENCE_WORKERS)


def _bounded_inference_route(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        with _INFERENCE_SLOTS:
            return func(*args, **kwargs)

    return wrapped

# ---------------------------------------------------------------------------
# SMB client  (reuses smbprotocol logic from Data_ingest/pipeline.py)
# ---------------------------------------------------------------------------
class SMBClient:
    def __init__(self, config: dict):
        self.cfg = config
        self.conn = self.session = None
        self._trees: dict[str, Any] = {}

    def connect(self, server: str = None, share: str = None):
        target_server = server or self.cfg.get('server', '')
        target_share = share or self.cfg.get('share', '')
        if not target_server or not target_share:
            logger.warning("SMB connect failed: server (%r) or share (%r) not specified", target_server, target_share)
            return None
        tree_key = f"\\\\{target_server}\\{target_share}"
        if tree_key in self._trees:
            return self._trees[tree_key]
        from smbprotocol.connection import Connection
        from smbprotocol.session import Session
        from smbprotocol.tree import TreeConnect
        try:
            if not self.conn or not self.session:
                self.conn = Connection(uuid.uuid4(), target_server, 445)
                self.conn.connect()
                self.session = Session(self.conn, self.cfg.get('user', ''), self.cfg.get('password', ''))
                self.session.connect()
            tree = TreeConnect(self.session, tree_key)
            tree.connect()
            self._trees[tree_key] = tree
            return tree
        except Exception as e:
            logger.warning("SMB connect failed for %s: %s", tree_key, e)
            return None

    def read_file_binary(self, rel_path: str, server: str = None, share: str = None) -> Optional[bytes]:
        from smbprotocol.open import (Open, CreateDisposition, FilePipePrinterAccessMask,
                                      ImpersonationLevel, FileAttributes, ShareAccess, CreateOptions)
        for attempt in range(2):
            tree = self.connect(server, share)
            if not tree:
                if attempt:
                    return None
                self._reconnect()
                continue
            f = Open(tree, rel_path)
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
            except Exception:
                if attempt:
                    return None
                self._reconnect()
            finally:
                try:
                    f.close()
                except Exception:
                    pass
        return None

    def _reconnect(self):
        self.close()

    def write_file_binary(self, rel_path: str, data: bytes, server: str = None, share: str = None) -> bool:
        from smbprotocol.open import (Open, CreateDisposition, FilePipePrinterAccessMask,
                                      ImpersonationLevel, FileAttributes, ShareAccess, CreateOptions)
        for attempt in range(2):
            tree = self.connect(server, share)
            if not tree:
                if attempt:
                    return False
                self._reconnect()
                continue
            f = Open(tree, rel_path)
            try:
                f.create(
                    impersonation_level=ImpersonationLevel.Impersonation,
                    desired_access=FilePipePrinterAccessMask.GENERIC_WRITE,
                    file_attributes=FileAttributes.FILE_ATTRIBUTE_NORMAL,
                    share_access=ShareAccess.FILE_SHARE_WRITE,
                    create_disposition=CreateDisposition.FILE_OPEN_IF,
                    create_options=CreateOptions.FILE_NON_DIRECTORY_FILE,
                )
                f.write(data, 0)
                return True
            except Exception:
                if attempt:
                    return False
                self._reconnect()
            finally:
                try:
                    f.close()
                except Exception:
                    pass
        return False

    def close(self):
        for tree in self._trees.values():
            try:
                tree.disconnect()
            except Exception:
                pass
        self._trees.clear()
        for x in ('session', 'conn'):
            try:
                obj = getattr(self, x, None)
                if obj:
                    obj.disconnect()
            except Exception:
                pass
        self.session = self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


# ---------------------------------------------------------------------------
# Image loader  —  handles both local files and SMB UNC paths
# ---------------------------------------------------------------------------
def _is_smb_path(path: str) -> bool:
    return path.startswith('\\\\') or path.startswith('//') or path.startswith('\\')


def _requested_output_dir(requested: Optional[str], file_id: str) -> Path:
    """Keep outputs inside an approved local root, including Fortress NAS."""
    if requested and not _is_smb_path(requested):
        candidate = Path(requested).resolve()
        allowed_roots = [OUTPUT_ROOT]
        fortress_root = os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "").strip()
        if fortress_root:
            allowed_roots.append(Path(fortress_root).expanduser().resolve())
        if any(candidate == root or root in candidate.parents for root in allowed_roots):
            return candidate
        logger.warning("Ignoring output directory outside approved roots: %s", requested)
    return OUTPUT_ROOT / file_id


def _parse_smb_unc(path: str) -> tuple[str, str, str]:
    """Convert \\\\server\\share\\rest or \\share\\rest to (server, share, rest)."""
    norm = path.replace('/', '\\').strip()
    is_full = norm.startswith(r"\\")
    parts = [p for p in norm.lstrip('\\').split('\\') if p]
    if not parts:
        raise ValueError(f'Cannot parse UNC path: {path}')

    server_from_env = (
        os.environ.get('GEOINT_CD_SMB_SERVER')
        or os.environ.get('GEOINT_MOSAIC_SMB_SERVER')
        or ''
    ).strip()
    share_from_env = (
        os.environ.get('GEOINT_CD_SMB_SHARE')
        or os.environ.get('GEOINT_MOSAIC_SMB_SHARE')
        or 'Data_Annotations'
    ).strip()

    if is_full:
        server = server_from_env or parts[0]
        share = parts[1] if len(parts) > 1 else share_from_env
        rel = '\\'.join(parts[2:]) if len(parts) > 2 else ''
    else:
        server = server_from_env
        first_lower = parts[0].lower()
        if share_from_env and first_lower == share_from_env.lower():
            share = parts[0]
            rel = '\\'.join(parts[1:])
        elif first_lower in ('data_annotations', 'nets', 'satellite_nets', 'geolibre-data-annotations'):
            share = parts[0]
            rel = '\\'.join(parts[1:])
        else:
            share = share_from_env
            rel = '\\'.join(parts)
    return server, share, rel


def _normalise_smb_path(path: str) -> str:
    """Convert \\\\server\\share\\rest or //server/share/rest to rest path."""
    _, _, rel = _parse_smb_unc(path)
    return rel


# The NAS share is already CIFS-mounted on the host (see `mount`) and bind-mounted
# read-only into this container -- same mechanism as the unified sidecar's mosaic reader
# uses. UNC paths resolve here FIRST; real SMB (below) is only a fallback for hosts
# without that mount.
MOSAIC_MOUNT = os.environ.get('GEOINT_MOSAIC_MOUNT', '/mnt/geoint-mosaics')


def _local_mount_path(path: str) -> Optional[str]:
    """Local file for a UNC path if it exists under MOSAIC_MOUNT, else None."""
    p = Path(path)
    if p.is_file():
        return str(p)
    try:
        rel = _normalise_smb_path(path)
    except ValueError:
        return None
    local = os.path.join(MOSAIC_MOUNT, *rel.split('\\'))
    if os.path.isfile(local):
        return local
    prefixes = (
        "Medium_Satellite_Image/Common_Team/Tiles/",
        "Medium_Satellite_Image/Common_Team/",
        "Tiles/",
        "Data_Annotations/",
    )
    norm_rel = rel.replace('\\', '/')
    for prefix in prefixes:
        if norm_rel.startswith(prefix):
            candidate = os.path.join(MOSAIC_MOUNT, *norm_rel[len(prefix):].split('/'))
            if os.path.isfile(candidate):
                return candidate
    return None


_smb_client: Optional[SMBClient] = None


def _get_smb_client(config: dict) -> SMBClient:
    global _smb_client
    if _smb_client is None:
        _smb_client = SMBClient(config['smb'])
    return _smb_client


def read_image(path: str, config: dict = None) -> Image.Image:
    """Read a PIL Image from a local path, the mounted NAS share, or SMB UNC path."""
    cfg = config or CONFIG
    if _is_smb_path(path):
        local = _local_mount_path(path)
        if local:
            return Image.open(local).convert('RGB')
        server, share, rel = _parse_smb_unc(path)
        client = _get_smb_client(cfg)
        data = client.read_file_binary(rel, server=server, share=share)
        if data is None:
            raise FileNotFoundError(f'Cannot read SMB path: {path}')
        return Image.open(io.BytesIO(data)).convert('RGB')
    else:
        return Image.open(path).convert('RGB')


def read_image_bytes(path: str, config: dict = None) -> bytes:
    """Read raw bytes from a local path, the mounted NAS share, or SMB UNC path."""
    cfg = config or CONFIG
    if _is_smb_path(path):
        local = _local_mount_path(path)
        if local:
            with open(local, 'rb') as f:
                return f.read()
        server, share, rel = _parse_smb_unc(path)
        client = _get_smb_client(cfg)
        data = client.read_file_binary(rel, server=server, share=share)
        if data is None:
            raise FileNotFoundError(f'Cannot read SMB path: {path}')
        return data
    else:
        with open(path, 'rb') as f:
            return f.read()


def _read_raster_georeferencing(path: str, config: dict = None) -> dict:
    """Read the authoritative transform/CRS from a raster input.

    PGW files are useful for PNG exports, but a Planet COG already carries its
    transform and CRS in the TIFF header.  Treating every input as a unit
    pixel image was the reason change polygons and exported masks could land
    in the wrong place.  A mounted NAS path is opened directly; an SMB-only
    path is read into Rasterio's in-memory file when necessary.
    """
    cfg = config or CONFIG
    try:
        import rasterio
        from rasterio.io import MemoryFile

        local = _local_mount_path(path) if _is_smb_path(path) else path
        if local:
            dataset = rasterio.open(local)
            close_dataset = True
        else:
            raw = read_image_bytes(path, cfg)
            memory_file = MemoryFile(raw)
            dataset = memory_file.open()
            close_dataset = True
        try:
            transform = dataset.transform
            # A plain PNG opened by rasterio has an identity transform and no
            # CRS. It is not georeferenced; the adjacent PGW remains the
            # authoritative source for these mosaics.
            if dataset.crs is None or transform.is_identity:
                return {}
            return {
                'pgw': [transform.a, transform.d, transform.b, transform.e, transform.c, transform.f],
                'crs': dataset.crs.to_string() if dataset.crs else 'EPSG:4326',
                'width': int(dataset.width),
                'height': int(dataset.height),
            }
        finally:
            if close_dataset:
                dataset.close()
                if 'memory_file' in locals():
                    memory_file.close()
    except Exception as exc:
        logger.debug("No raster georeferencing available for %r: %s", path, exc)
        return {}


def _scale_pgw(pgw: list[float], source_width: int, source_height: int, output_width: int, output_height: int) -> list[float]:
    """Scale a world file when PIL resized the model output grid."""
    if not source_width or not source_height or (source_width == output_width and source_height == output_height):
        return list(pgw)
    sx = float(source_width) / float(output_width)
    sy = float(source_height) / float(output_height)
    A, D, B, E, C, F = pgw[:6]
    return [A * sx, D * sy, B * sx, E * sy, C, F]


def _read_pgw_for_image(image_path: str, explicit_path: str | None = None) -> list[float] | None:
    """Read a sidecar PGW, including a mounted/SMB path when configured."""
    candidate = explicit_path or _re.sub(r'\.(png|jpg|jpeg|tif|tiff)$', '.pgw', image_path, flags=_re.I)
    try:
        local = _local_mount_path(candidate) if _is_smb_path(candidate) else candidate
        if local and os.path.isfile(local):
            return read_pgw(local)
        if _is_smb_path(candidate):
            server, share, rel = _parse_smb_unc(candidate)
            client = _get_smb_client(CONFIG)
            data = client.read_file_binary(rel, server=server, share=share)
            if data:
                values = [float(line.strip()) for line in data.decode('utf-8').splitlines() if line.strip()]
                if len(values) >= 6:
                    return values[:6]
    except Exception as exc:
        logger.warning("Could not read PGW %r: %s", candidate, exc)
    return None


def _discover_tile_bboxes(image_path: str) -> list[tuple[float, float, float, float]]:
    """Find source XYZ footprints for a date-scoped Planet mosaic."""
    # A Windows UNC string is not a real Path inside the Linux container.
    # Resolve it through the mounted NAS first; otherwise the valid-tile mask
    # is silently skipped and the aligned result can include black grid cells.
    local_path = _local_mount_path(image_path) if _is_smb_path(image_path) else image_path
    if not local_path:
        return []
    path = Path(local_path)
    match = _re.search(r'(\d{4}-\d{2}-\d{2})', path.stem)
    if not match:
        return []
    if path.parent.name.lower() == 'mosaics':
        # Mosaics live at <location>/mosaics/, while source XYZ tiles live at
        # <location>/<date>/. The old parent lookup scanned <location>/ and
        # silently disabled the valid-tile footprint mask.
        date_dir = path.parent.parent / match.group(1)
    else:
        date_dir = path.parent.parent / match.group(1)
    if not date_dir.is_dir():
        return []
    # Current Planet names end in ``..._T<z>_<x>_<y>.png``; accept the
    # historical ``..._<z>_<x>_<y>.png`` form too.
    tile_pattern = _re.compile(r'(?:_|T)(\d+)_(\d+)_(\d+)\.png$', _re.I)
    bboxes: set[tuple[float, float, float, float]] = set()
    for tile in date_dir.glob('*.png'):
        tile_match = tile_pattern.search(tile.name)
        if not tile_match:
            continue
        z, x, y = (int(value) for value in tile_match.groups())
        bboxes.add(tile_to_bbox(x, y, z))
    return sorted(bboxes)


# ---------------------------------------------------------------------------
# Preprocessing
# ---------------------------------------------------------------------------
def preprocess(img_bytes: bytes, img_size: int) -> tuple[torch.Tensor, Image.Image]:
    img = Image.open(io.BytesIO(img_bytes)).convert('RGB')
    if img.size != (img_size, img_size):
        img = img.resize((img_size, img_size), Image.BILINEAR)
    tensor = TF.normalize(TF.to_tensor(img), IMAGENET_MEAN, IMAGENET_STD)
    return tensor.unsqueeze(0), img


# ---------------------------------------------------------------------------
# Sliding window helpers for large images
# ---------------------------------------------------------------------------
def _sliding_window_extract(
    image: Image.Image, window_size: int = 256, stride: int = 240
) -> tuple[list[Image.Image], list[tuple[int, int]], int, int]:
    W, H = image.size
    n_cols = max(1, (W - window_size + stride - 1) // stride + 1)
    n_rows = max(1, (H - window_size + stride - 1) // stride + 1)

    patches = []
    positions = []
    for row in range(n_rows):
        for col in range(n_cols):
            y = row * stride
            x = col * stride
            positions.append((y, x))

            patch = Image.new('RGB', (window_size, window_size), (0, 0, 0))
            sx, sy = max(0, x), max(0, y)
            ex, ey = min(W, x + window_size), min(H, y + window_size)
            if sx < ex and sy < ey:
                region = image.crop((sx, sy, ex, ey))
                patch.paste(region, (sx - x, sy - y))
            patches.append(patch)

    return patches, positions, n_rows, n_cols


def _sliding_window_stitch(
    predictions: list[np.ndarray],
    positions: list[tuple[int, int]],
    output_size: tuple[int, int],
    window_size: int = 256,
) -> np.ndarray:
    H, W = output_size
    acc = np.zeros((H, W), dtype=np.float64)
    weight = np.zeros((H, W), dtype=np.float64)

    for (y, x), prob in zip(positions, predictions):
        y_start = max(0, y)
        x_start = max(0, x)
        y_end = min(H, y + window_size)
        x_end = min(W, x + window_size)
        if y_start >= y_end or x_start >= x_end:
            continue

        py_start = y_start - y
        px_start = x_start - x
        h = y_end - y_start
        w = x_end - x_start

        acc[y_start:y_end, x_start:x_end] += prob[py_start:py_start + h, px_start:px_start + w]
        weight[y_start:y_end, x_start:x_end] += 1.0

    weight = np.maximum(weight, 1e-8)
    return (acc / weight).astype(np.float32)


def _change_logits(output):
    """Normalize model-specific forward results to one logits tensor.

    The existing zoo returns a tensor (or SNUNet's deep-supervision tuple).
    The supplied MCCA-Net binary checkpoint returns a dictionary containing
    ``change_logits`` and auxiliary logits.  This adapter keeps all shared
    sliding-window, cloud, and geospatial post-processing model-independent.
    """
    if isinstance(output, dict):
        output = output.get('change_logits')
    elif isinstance(output, (tuple, list)):
        output = output[0]
    if not torch.is_tensor(output):
        raise TypeError(f"Change model returned unsupported output: {type(output).__name__}")
    return output


# ---------------------------------------------------------------------------
# Shared inference logic (used by both endpoints)
# ---------------------------------------------------------------------------
def _run_inference(
    model,
    model_name: str,
    device: torch.device,
    pre_img: Image.Image,
    post_img: Image.Image,
    size: int,
    threshold: float,
    overlap: int,
    meta: dict,
) -> dict:
    orig_w, orig_h = pre_img.size
    is_large = orig_w > size or orig_h > size

    if is_large:
        stride = size - overlap
        pre_patches, positions, n_rows, n_cols = _sliding_window_extract(pre_img, size, stride)
        post_patches, _, _, _ = _sliding_window_extract(post_img, size, stride)
        n_patches = len(pre_patches)

        t0 = time.time()
        predictions = []
        for i in range(n_patches):
            pre_t = TF.normalize(TF.to_tensor(pre_patches[i]), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            post_t = TF.normalize(TF.to_tensor(post_patches[i]), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            with torch.no_grad():
                out = _change_logits(model(pre_t, post_t))
                prob = torch.sigmoid(out)[0, 0].cpu().numpy()
            predictions.append(prob)
        inference_ms = round((time.time() - t0) * 1000, 1)

        full_prob = _sliding_window_stitch(predictions, positions, (orig_h, orig_w), size)
        mask = (full_prob > threshold).astype(np.uint8) * 255
        changed_pct = round(100.0 * (mask > 0).sum() / mask.size, 2)

        result = {
            'changed_area_pct': changed_pct,
            'inference_ms': inference_ms,
            'image_size': [orig_w, orig_h],
            'sliding_window': {
                'enabled': True,
                'window_size': size,
                'overlap': overlap,
                'stride': stride,
                'n_patches': n_patches,
                'grid_rows': n_rows,
                'grid_cols': n_cols,
            },
        }
    else:
        buf = io.BytesIO()
        pre_img.save(buf, format='PNG')
        pre_bytes = buf.getvalue()
        buf = io.BytesIO()
        post_img.save(buf, format='PNG')
        post_bytes = buf.getvalue()

        pre_tensor, _ = preprocess(pre_bytes, size)
        post_tensor, post_img_rz = preprocess(post_bytes, size)
        pre_tensor, post_tensor = pre_tensor.to(device), post_tensor.to(device)

        t0 = time.time()
        with torch.no_grad():
            out = _change_logits(model(pre_tensor, post_tensor))
            prob = torch.sigmoid(out)[0, 0].cpu().numpy()
        inference_ms = round((time.time() - t0) * 1000, 1)

        mask = (prob > threshold).astype(np.uint8) * 255
        changed_pct = round(100.0 * (mask > 0).sum() / mask.size, 2)

        result = {
            'changed_area_pct': changed_pct,
            'inference_ms': inference_ms,
            'image_size': size,
            'sliding_window': {'enabled': False},
        }

    # Encode mask as base64 PNG
    mask_pil = Image.fromarray(mask)
    buf = io.BytesIO()
    mask_pil.save(buf, format='PNG')
    mask_b64 = base64.b64encode(buf.getvalue()).decode('utf-8')

    val_f1 = meta.get('val_metrics', {}).get('f1') if isinstance(meta.get('val_metrics'), dict) else None
    if val_f1 is None:
        # MCCA-Net's training checkpoint stores its best validation score at
        # the top level rather than under GeoInt's val_metrics envelope.
        val_f1 = meta.get('best_f1')

    return {
        'mask_base64': mask_b64,
        'changed_area_pct': changed_pct,
        'inference_ms': inference_ms,
        'threshold': threshold,
        'image_size': result['image_size'],
        'checkpoint_val_f1': val_f1,
        'sliding_window': result['sliding_window'],
    }


# ---------------------------------------------------------------------------
# Startup: load models
# ---------------------------------------------------------------------------
def _load_models(config: dict):
    device = torch.device(config['device'])
    weights_dir = config['weights_dir']
    want = config.get('models', []) or MODEL_NAMES

    loaded = []
    skipped = []
    for name in want:
        if name not in MODEL_NAMES:
            skipped.append(f'{name} (unknown model)')
            continue
        ckpt_path = os.path.join(weights_dir, name, 'best_model.pt')
        if not os.path.isfile(ckpt_path):
            skipped.append(name)
            continue
        try:
            model = build_model(name, pretrained=False)
            model, meta = load_checkpoint(model, ckpt_path, device)
            _models[name] = {'model': model, 'meta': meta, 'device': device}
            loaded.append(name)
        except Exception as e:
            skipped.append(f'{name} (error: {e})')
    return loaded, skipped


def _load_cloud_model(config: dict) -> Optional[dict]:
    """Loads the cloud/haze segmentation checkpoint, if enabled and present.
    Failure here is never fatal to startup -- change detection has run
    without cloud filtering since before this feature existed, so a missing/
    bad checkpoint just means _detect_clouds() below returns None and every
    caller falls back to the old, unfiltered behavior."""
    global _cloud_model
    if not config.get('cloud_enabled', True):
        logger.info("Cloud detection: disabled via GEOINT_CD_CLOUD_ENABLED.")
        return None
    ckpt_path = config.get('cloud_weights_path', '')
    if not ckpt_path or not os.path.isfile(ckpt_path):
        logger.info("Cloud detection: no checkpoint at %r, skipping.", ckpt_path)
        return None
    try:
        device = torch.device(config['device'])
        model = build_cloud_model()
        model, meta = load_cloud_checkpoint(model, ckpt_path, device)
        _cloud_model = {'model': model, 'device': device, 'meta': meta}
        logger.info("Cloud detection: loaded %s (val_iou=%s)", ckpt_path, meta.get('val_iou'))
        return _cloud_model
    except Exception:
        logger.exception("Cloud detection: failed to load checkpoint %r; disabled for this run.", ckpt_path)
        _cloud_model = None
        return None


def _load_snow_model(config: dict) -> Optional[dict]:
    """Loads the snow segmentation checkpoint (weights/snow/best_model.pt), if enabled and present. Never fatal: without it the service
    still excludes clouds and runs change detection exactly as before."""
    global _snow_model
    if not config.get('snow_enabled', True):
        logger.info("Snow detection: disabled via GEOINT_CD_SNOW_ENABLED.")
        return None
    ckpt_path = config.get('snow_weights_path', '')
    if not ckpt_path or not os.path.isfile(ckpt_path):
        logger.info("Snow detection: no checkpoint at %r, skipping.", ckpt_path)
        return None
    try:
        device = torch.device(config['device'])
        model, meta = load_snow_checkpoint(build_snow_model(), ckpt_path, device)
        _snow_model = {'model': model, 'device': device, 'meta': meta}
        logger.info("Snow detection: loaded %s (%s)", ckpt_path, meta.get('arch'))
        return _snow_model
    except Exception:
        logger.exception("Snow detection: failed to load checkpoint %r; disabled for this run.", ckpt_path)
        _snow_model = None
        return None


def _within_valid(result: dict, valid_mask: Optional[np.ndarray], kind: str = 'cloud') -> dict:
    """Count clouds against the area that has a picture. A corridor block is a mosaic with empty (transparent) cells where no tile was
    downloaded; measuring cloud against the whole canvas understated it (a block with half its canvas empty showed half the real cloud)."""
    if valid_mask is None:
        return result
    valid = np.asarray(valid_mask, dtype=bool)
    mask = np.asarray(result['mask'])
    if valid.shape != mask.shape:
        return result
    inside = np.where(valid, mask, 0).astype(np.uint8)
    total = int(np.count_nonzero(valid))
    cloud = int(np.count_nonzero(inside))
    return {**result, 'mask': inside, f'{kind}_pixels': cloud, 'total_pixels': total, f'{kind}_pct': round(100.0 * cloud / total, 2) if total else 0.0}


def _detect_clouds(pre_img: Image.Image, post_img: Image.Image, request_id: str, valid_mask: Optional[np.ndarray] = None) -> Optional[dict]:
    """Runs the cloud model (if loaded) on both images. Returns None when
    cloud detection is unavailable -- callers must treat that as "skip cloud
    handling entirely", not as "both images are clear". Otherwise returns:
      'before'/'after' : predict_cloud_mask() output for each image
      'union_mask'      : per-pixel OR of both masks (0/255), the pixels to
                          exclude from the change mask
      'scenario'        : 'clear' | 'one_cloudy' | 'both_cloudy'
      'data_quality'    : 'good' | 'partial' | 'poor'
    """
    if _cloud_model is None:
        return None
    model = _cloud_model['model']
    device = _cloud_model['device']
    threshold = CONFIG['cloud_threshold']
    try:
        before = predict_cloud_mask(model, device, np.array(pre_img), threshold)
        after = predict_cloud_mask(model, device, np.array(post_img), threshold)
    except Exception:
        logger.exception("cloud_detect[%s] failed; proceeding without cloud exclusion.", request_id)
        return None
    before, after = _within_valid(before, valid_mask), _within_valid(after, valid_mask)

    union_mask = np.maximum(before['mask'], after['mask'])
    scenario = classify_cloud_scenario(before['cloud_pct'], after['cloud_pct'], CONFIG['cloud_negligible_pct'])
    worst_pct = max(before['cloud_pct'], after['cloud_pct'])
    data_quality = classify_data_quality(scenario, worst_pct, CONFIG['cloud_severe_pct'])
    return {
        'before': before,
        'after': after,
        'union_mask': union_mask,
        'scenario': scenario,
        'data_quality': data_quality,
    }


def _detect_snow(pre_img: Image.Image, post_img: Image.Image, request_id: str, valid_mask: Optional[np.ndarray] = None) -> Optional[dict]:
    """Runs the snow model (if loaded) on both images. Returns None when snow detection is unavailable (callers then skip snow handling,
    never read it as "no snow"). Otherwise: 'before' / 'after' (predict_snow_mask output) and 'union_mask' (OR of both, 0/255)."""
    if _snow_model is None:
        return None
    model, device, threshold = _snow_model['model'], _snow_model['device'], CONFIG['snow_threshold']
    try:
        before = predict_snow_mask(model, device, np.array(pre_img), threshold)
        after = predict_snow_mask(model, device, np.array(post_img), threshold)
    except Exception:
        logger.exception("snow_detect[%s] failed; proceeding without snow exclusion.", request_id)
        return None
    before, after = _within_valid(before, valid_mask, 'snow'), _within_valid(after, valid_mask, 'snow')
    return {'before': before, 'after': after, 'union_mask': np.maximum(before['mask'], after['mask'])}


def _combine_preprocess(cloud_info: Optional[dict], snow_info: Optional[dict], valid_mask: Optional[np.ndarray] = None) -> tuple[Optional[np.ndarray], dict]:
    """The pixels the change model must not judge: the union of the cloud and snow of BOTH dates. Returns (excluded boolean mask or None when
    neither model ran, figures). The figures also hold the data-quality label, which now counts what is hidden by cloud OR snow in the worse picture."""
    parts = [np.asarray(i['union_mask']) > 0 for i in (cloud_info, snow_info) if i is not None]
    if not parts:
        return None, {'excluded_pixels': 0, 'snow_excluded_pixels': 0, 'obscured_before_pct': None, 'obscured_after_pct': None}
    excluded = np.logical_or.reduce(parts)
    if valid_mask is not None and np.asarray(valid_mask).shape == excluded.shape:
        excluded = excluded & np.asarray(valid_mask, dtype=bool)
    figures = {'excluded_pixels': int(np.count_nonzero(excluded)), 'snow_excluded_pixels': 0, 'obscured_before_pct': None, 'obscured_after_pct': None}
    if snow_info is not None:
        snow_union = (np.asarray(snow_info['union_mask']) > 0)
        if valid_mask is not None and np.asarray(valid_mask).shape == snow_union.shape:
            snow_union = snow_union & np.asarray(valid_mask, dtype=bool)
        figures['snow_excluded_pixels'] = int(np.count_nonzero(snow_union))
    # per-picture share of the picture that is cloud or snow (what a reader should trust less)
    total = int(np.count_nonzero(valid_mask)) if valid_mask is not None else excluded.size
    for side in ('before', 'after'):
        side_parts = [np.asarray(i[side]['mask']) > 0 for i in (cloud_info, snow_info) if i is not None]
        side_mask = np.logical_or.reduce(side_parts)
        if valid_mask is not None and np.asarray(valid_mask).shape == side_mask.shape:
            side_mask = side_mask & np.asarray(valid_mask, dtype=bool)
        figures[f'obscured_{side}_pct'] = round(100.0 * int(np.count_nonzero(side_mask)) / total, 2) if total else 0.0
    return excluded, figures


def _preprocess_quality(cloud_info: Optional[dict], snow_info: Optional[dict], figures: dict) -> tuple[str, str]:
    """(scenario, data_quality) for a run. The scenario stays the cloud one ('clear' | 'one_cloudy' | 'both_cloudy' | 'unavailable'); the
    quality also counts snow: a snowy pair is at best 'partial', and 'poor' when the worse picture is mostly hidden by cloud and/or snow."""
    if cloud_info is None and snow_info is None:
        return 'unavailable', 'unknown'
    scenario = cloud_info['scenario'] if cloud_info else 'unavailable'
    worst = max(figures.get('obscured_before_pct') or 0.0, figures.get('obscured_after_pct') or 0.0)
    snowy = snow_info is not None and max(snow_info['before']['snow_pct'], snow_info['after']['snow_pct']) > CONFIG['snow_negligible_pct']
    base = 'clear' if (scenario in ('clear', 'unavailable') and not snowy) else ('one_cloudy' if scenario in ('clear', 'unavailable') else scenario)
    return scenario, classify_data_quality(base, worst, CONFIG['cloud_severe_pct'])


def _snow_stats(snow_info: Optional[dict], side: str) -> Optional[dict]:
    return {'snow_pixels': snow_info[side]['snow_pixels'], 'snow_pct': snow_info[side]['snow_pct']} if snow_info else None


# ---------------------------------------------------------------------------
# Aircraft detection (same service, same GPU, same bounded slots as change detection)
# ---------------------------------------------------------------------------
from geoint.modules.medium_resolution.flight_detection.postprocessing import rot_nms as _fg
from geoint.modules.medium_resolution.flight_detection.models.yolo_obb import ModelUnavailable, load_backend
from geoint.modules.medium_resolution.flight_detection.infrastructure.config import load_config as _load_aircraft_config
from geoint.modules.medium_resolution.flight_detection.engine.detector import AircraftEngine

# {'engine', 'cfg', 'name', 'version', 'backend'} once a model is loaded; None otherwise. `_aircraft_error` says why (shown on /health and in the 503 answer).
_aircraft: Optional[dict] = None
_aircraft_error: Optional[str] = None


def _load_aircraft(config: dict) -> Optional[dict]:
    """Load the aircraft model if there is one. Never fatal: without it the service still does change detection and answers 503 to aircraft requests."""
    global _aircraft, _aircraft_error
    _aircraft, _aircraft_error = None, None
    cfg = _load_aircraft_config(config['weights_dir'], config['device'])
    if not cfg.enabled:
        _aircraft_error = "Aircraft detection is switched off (GEOINT_AIRCRAFT_ENABLED=false)."
        return None
    if not cfg.model_path:
        _aircraft_error = f"No aircraft model found: put model.onnx / model.torchscript / best.pt in {os.path.join(config['weights_dir'], 'aircraft')} or set GEOINT_AIRCRAFT_MODEL."
        logger.info("Aircraft detection: %s", _aircraft_error)
        return None
    try:
        backend = load_backend(cfg.model_path, cfg.imgsz, len(cfg.labels), cfg.layout, cfg.device)
        names = getattr(backend, 'names', None)
        labels = tuple(str(names[i]) for i in sorted(names)) if names else cfg.labels
        st = os.stat(cfg.model_path)
        engine = AircraftEngine(backend, labels, tile=cfg.tile, overlap=cfg.overlap, upscale=cfg.upscale, conf=cfg.conf, iou=cfg.iou, batch=cfg.batch,
                                max_pixels=cfg.max_pixels, edge_margin=cfg.edge_margin)
        _aircraft = {'engine': engine, 'cfg': cfg, 'backend': backend.name, 'labels': labels,
                     'name': os.environ.get('GEOINT_AIRCRAFT_NAME') or Path(cfg.model_path).stem,
                     'version': os.environ.get('GEOINT_AIRCRAFT_VERSION') or f"{st.st_size}-{int(st.st_mtime)}"}
        logger.info("Aircraft detection: loaded %s with %s (%s)", cfg.model_path, backend.name, _aircraft['version'])
        return _aircraft
    except ModelUnavailable as exc:
        _aircraft_error = str(exc)
    except Exception as exc:  # noqa: BLE001
        _aircraft_error = f"The aircraft model could not be loaded: {type(exc).__name__}: {exc}"
    logger.error("Aircraft detection: %s", _aircraft_error)
    return None


def _aircraft_health() -> dict:
    if _aircraft is None:
        return {'loaded': False, 'error': _aircraft_error}
    cfg = _aircraft['cfg']
    return {'loaded': True, 'name': _aircraft['name'], 'version': _aircraft['version'], 'backend': _aircraft['backend'], 'labels': list(_aircraft['labels']),
            'imgsz': cfg.imgsz, 'tile': cfg.tile, 'upscale': cfg.upscale, 'cloud_aware': _cloud_model is not None}


def _georef_of_path(path: str):
    """(affine, crs) of a picture from its GeoTIFF header or its world file, or None."""
    geo = _read_raster_georeferencing(path)
    if geo.get('pgw'):
        return _fg.affine_from_header(geo['pgw']), geo.get('crs') or 'EPSG:4326'
    pgw = _read_pgw_for_image(path)
    if pgw:
        a = _fg.affine_from_world_file(pgw)
        return a, _fg.guess_crs(a)
    return None


def _georef_of_bytes(raw: bytes, pgw_text: Optional[str]):
    if pgw_text:
        try:
            values = [float(line.strip()) for line in pgw_text.splitlines() if line.strip()]
            if len(values) >= 6:
                a = _fg.affine_from_world_file(values[:6])
                return a, _fg.guess_crs(a)
        except ValueError:
            pass
    try:
        import rasterio
        from rasterio.io import MemoryFile

        with MemoryFile(raw) as mem, mem.open() as ds:
            if ds.crs is not None and not ds.transform.is_identity:
                t = ds.transform
                return (t.a, t.b, t.c, t.d, t.e, t.f), ds.crs.to_string()
    except Exception:  # noqa: BLE001 - a plain PNG/JPEG simply has no position
        pass
    return None


def _aircraft_answer(img: Image.Image, georef, min_confidence: float) -> dict:
    """Run the engine on one picture and shape the answer: boxes, positions, how much of the ground could be seen."""
    t0 = time.time()
    rgb = np.array(img.convert('RGB'))
    h, w = rgb.shape[:2]
    engine = _aircraft['engine']
    found = [d for d in engine.detect(rgb) if d['score'] >= min_confidence]
    cloud_mask, visible, cloud_pct = None, None, None
    if _cloud_model is not None:
        try:
            valid = rgb.max(axis=2) > 0
            res = _within_valid(predict_cloud_mask(_cloud_model['model'], _cloud_model['device'], rgb, CONFIG['cloud_threshold']), valid)
            cloud_mask, cloud_pct = np.asarray(res['mask']), float(res['cloud_pct'])
            visible = round(100.0 - cloud_pct, 2)
        except Exception:  # noqa: BLE001 - the count stands without the cloud figure; the caller sees visible_percent = None
            logger.exception("aircraft: cloud estimate failed")
    out = []
    for d in found:
        x1, y1, x2, y2 = d['box']
        item = {'box': [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)], 'confidence': round(d['score'], 4), 'label': d['label'], 'lon': None, 'lat': None, 'polygon': None,
                'in_cloud': bool(cloud_mask is not None and cloud_mask.shape[:2] == (h, w) and cloud_mask[min(h - 1, int((y1 + y2) / 2)), min(w - 1, int((x1 + x2) / 2))])}
        if georef:
            item['lon'], item['lat'], item['polygon'] = _fg.box_to_lonlat(georef[0], georef[1], tuple(d['box']))
        out.append(item)
    out.sort(key=lambda r: -r['confidence'])
    return {'model': _aircraft['name'], 'model_version': _aircraft['version'], 'width': w, 'height': h, 'georeferenced': georef is not None,
            'resolution_m': _fg.ground_size_m(georef[0], georef[1], w, h) if georef else None, 'visible_percent': visible, 'cloud_percent': cloud_pct,
            'count': len(out), 'detections': out, 'seconds': round(time.time() - t0, 2)}



@asynccontextmanager
async def lifespan(app: FastAPI):
    cleanup_stale_outputs(force=True)
    loaded, skipped = _load_models(CONFIG)
    logger.info("Startup: loaded %d model(s): %s", len(loaded), loaded)
    if skipped:
        logger.info("Startup: skipped %d model(s): %s", len(skipped), skipped)
    _load_cloud_model(CONFIG)
    _load_snow_model(CONFIG)
    _load_aircraft(CONFIG)
    yield
    _models.clear()
    global _cloud_model, _snow_model, _aircraft
    _cloud_model = None
    _snow_model = None
    _aircraft = None


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title='Change Detection API',
    description='Serves change-detection models. Supports file upload and SMB/local path input.',
    version='1.1.0',
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)

from fastapi.responses import FileResponse
@app.get('/')
def serve_ui():
    return FileResponse(os.path.join(os.path.dirname(__file__), 'index.html'))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get('/health')
def health():
    gpu_name = 'N/A'
    if torch.cuda.is_available():
        gpu_name = torch.cuda.get_device_name(0)
    return {
        'status': 'ok',
        'device': CONFIG['device'],
        'gpu': gpu_name,
        'weights_dir': CONFIG['weights_dir'],
        'models_loaded': list(_models.keys()),
        'img_size': CONFIG['img_size'],
        'cloud_detection_loaded': _cloud_model is not None,
        'snow_detection_loaded': _snow_model is not None,
        'aircraft': _aircraft_health(),
    }


@app.get('/models')
def list_models():
    result = []
    for name in MODEL_NAMES:
        entry = {'name': name, 'loaded': name in _models}
        if name in _models:
            meta = _models[name]['meta']
            val_f1 = meta.get('val_metrics', {}).get('f1') if isinstance(meta.get('val_metrics'), dict) else None
            if val_f1 is None:
                val_f1 = meta.get('best_f1')
            entry['checkpoint_val_f1'] = val_f1
            entry['checkpoint_threshold'] = meta.get('best_threshold')
            entry['deep_supervision'] = name in DEEP_SUPERVISION_MODELS
        result.append(entry)
    return result


@app.post('/detect_paths/aircraft')
@_bounded_inference_route
def detect_aircraft_paths(
    path: str = Form(..., description='Path to the picture (local or SMB UNC)'),
    min_confidence: float = Form(0.0, ge=0.0, le=1.0),
):
    """Count aircraft in one picture on disk. 503 (with the reason) when no aircraft model is loaded: never an empty answer that could read as "no aircraft"."""
    if _aircraft is None:
        raise HTTPException(status_code=503, detail=_aircraft_error or 'No aircraft model is loaded.')
    try:
        img = read_image(path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - a corrupt picture is the caller's gap, not a crash
        raise HTTPException(status_code=422, detail=f"The picture could not be read: {type(exc).__name__}")
    return JSONResponse(_aircraft_answer(img, _georef_of_path(path), min_confidence))


@app.post('/detect/aircraft')
@_bounded_inference_route
def detect_aircraft_upload(
    file: UploadFile = File(..., description='The picture'),
    pgw: Optional[UploadFile] = File(None, description='Optional world file'),
    min_confidence: float = Form(0.0, ge=0.0, le=1.0),
):
    """Count aircraft in an uploaded picture (nothing is stored). Positions are returned only when the picture carries one (GeoTIFF header or a world file)."""
    if _aircraft is None:
        raise HTTPException(status_code=503, detail=_aircraft_error or 'No aircraft model is loaded.')
    raw = file.file.read()
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=422, detail='The file is not a picture this service can read (PNG, JPEG or GeoTIFF).')
    pgw_text = pgw.file.read().decode('utf-8', 'ignore') if pgw is not None and pgw.filename else None
    return JSONResponse(_aircraft_answer(img, _georef_of_bytes(raw, pgw_text), min_confidence))


@app.post('/predict/{model_name}')
async def predict(
    model_name: str,
    pre: UploadFile = File(..., description='Pre-change image (A)'),
    post: UploadFile = File(..., description='Post-change image (B)'),
    threshold: float = Form(0.5),
    img_size: Optional[int] = Form(None),
    window_overlap: int = Form(16, ge=0, le=255),
    generate_outputs: bool = Form(False),
    output_dir: Optional[str] = Form(None),
):
    model_name = model_name.lower()
    request_id = uuid.uuid4().hex[:8]
    size = img_size or CONFIG['img_size']
    logger.info(
        "Inference started: endpoint=predict request_id=%s model=%s pre=%r post=%r threshold=%s image_size=%s outputs=%s",
        request_id, model_name, getattr(pre, 'filename', None), getattr(post, 'filename', None), threshold, size, generate_outputs,
    )
    cleanup_stale_outputs()
    if model_name not in _models:
        logger.error(
            "Inference rejected: endpoint=predict request_id=%s status=404 model=%s not_loaded",
            request_id, model_name,
        )
        raise HTTPException(status_code=404, detail=f"Model '{model_name}' not loaded. Available: {list(_models.keys())}")

    entry = _models[model_name]
    model = entry['model']
    device = entry['device']
    meta = entry['meta']
    t_start = time.time()
    try:
        pre_bytes = await pre.read()
        post_bytes = await post.read()

        pre_img = Image.open(io.BytesIO(pre_bytes)).convert('RGB')
        post_img = Image.open(io.BytesIO(post_bytes)).convert('RGB')

        orig_w, orig_h = pre_img.size
        is_large = orig_w > size or orig_h > size

        if is_large:
            stride = size - window_overlap
            pre_patches, positions, n_rows, n_cols = _sliding_window_extract(pre_img, size, stride)
            post_patches, _, _, _ = _sliding_window_extract(post_img, size, stride)
            logger.debug(
                "predict[%s]: sliding window %dx%d image, %d patches (%dx%d grid)",
                request_id, orig_w, orig_h, len(pre_patches), n_rows, n_cols,
            )
            t0 = time.time()
            predictions = []
            for i in range(len(pre_patches)):
                pt = TF.normalize(TF.to_tensor(pre_patches[i]), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
                qt = TF.normalize(TF.to_tensor(post_patches[i]), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
                with torch.no_grad():
                    out = _change_logits(model(pt, qt))
                    predictions.append(torch.sigmoid(out)[0, 0].cpu().numpy())
            inference_ms = round((time.time() - t0) * 1000, 1)
            full_prob = _sliding_window_stitch(predictions, positions, (orig_h, orig_w), size)
        else:
            pre_t = TF.normalize(TF.to_tensor(pre_img), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            post_t = TF.normalize(TF.to_tensor(post_img), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            t0 = time.time()
            with torch.no_grad():
                out = _change_logits(model(pre_t, post_t))
                full_prob = torch.sigmoid(out)[0, 0].cpu().numpy()
            inference_ms = round((time.time() - t0) * 1000, 1)
            if full_prob.shape != (orig_h, orig_w):
                import cv2 as _cv2
                full_prob = _cv2.resize(full_prob, (orig_w, orig_h), interpolation=_cv2.INTER_LINEAR)

        mask = (full_prob > threshold).astype(np.uint8)

        # ── Cloud detection (see predict_paths() for the full explanation) ──
        cloud_info = _detect_clouds(pre_img, post_img, request_id)
        snow_info = _detect_snow(pre_img, post_img, request_id)
        union, pp_figures = _combine_preprocess(cloud_info, snow_info)      # cloud + snow of both dates: the change model must not judge these pixels
        cloud_excluded_pixels = pp_figures['excluded_pixels']
        if union is not None and cloud_excluded_pixels:
            full_prob = np.where(union, 0.0, full_prob).astype(np.float32)
            mask = np.where(union, 0, mask).astype(np.uint8)
        pp_scenario, pp_quality = _preprocess_quality(cloud_info, snow_info, pp_figures)

        valid_pixels = mask.size - cloud_excluded_pixels
        changed_pct = round(float(mask.sum() / valid_pixels * 100), 2) if valid_pixels else 0.0

        _mask_pil = Image.fromarray(mask * 255)
        _buf = io.BytesIO()
        _mask_pil.save(_buf, format='PNG')
        mask_b64 = base64.b64encode(_buf.getvalue()).decode()

        result = {
            'model': model_name, 'image_size': [orig_w, orig_h], 'inference_ms': inference_ms,
            'changed_area_pct': changed_pct, 'mask_base64': mask_b64,
            'cloud': {
                'scenario': pp_scenario,
                'data_quality': pp_quality,
                'before_pct': cloud_info['before']['cloud_pct'] if cloud_info else None,
                'after_pct': cloud_info['after']['cloud_pct'] if cloud_info else None,
                'excluded_pixels': cloud_excluded_pixels,
            },
            'snow': {
                'before_pct': snow_info['before']['snow_pct'] if snow_info else None,
                'after_pct': snow_info['after']['snow_pct'] if snow_info else None,
                'excluded_pixels': pp_figures['snow_excluded_pixels'],
            },
        }

        if generate_outputs:
            fid = f'upload_{int(time.time())}_{model_name}'
            out_dir = str(_requested_output_dir(output_dir, fid))
            os.makedirs(out_dir, exist_ok=True)
            _meta = {
                'cloud_before': (
                    {'cloud_pixels': cloud_info['before']['cloud_pixels'], 'cloud_pct': cloud_info['before']['cloud_pct']}
                    if cloud_info else None
                ),
                'cloud_after': (
                    {'cloud_pixels': cloud_info['after']['cloud_pixels'], 'cloud_pct': cloud_info['after']['cloud_pct']}
                    if cloud_info else None
                ),
                'cloud_scenario': pp_scenario,
                'data_quality': pp_quality,
                'cloud_excluded_pixels': cloud_excluded_pixels,
                'snow_before': _snow_stats(snow_info, 'before'),
                'snow_after': _snow_stats(snow_info, 'after'),
                'snow_excluded_pixels': pp_figures['snow_excluded_pixels'],
            }
            pp_result = run_postprocess(
                mask, full_prob, pre_img, post_img, [1, 0, 0, -1, 0, 0], out_dir, fid, _meta,
                cloud_before_mask=cloud_info['before']['mask'] if cloud_info else None,
                cloud_after_mask=cloud_info['after']['mask'] if cloud_info else None,
                cloud_union_mask=cloud_info['union_mask'] if cloud_info else None,
                snow_before_mask=snow_info['before']['mask'] if snow_info else None,
                snow_after_mask=snow_info['after']['mask'] if snow_info else None,
                snow_union_mask=snow_info['union_mask'] if snow_info else None,
            )
            result['area_changed'] = round(pp_result['changed_area'], 2)
            result['total_area'] = round(pp_result['total_area'], 2)
            result['polygon_count'] = pp_result['poly_count']
            result['geojson'] = pp_result['geojson']
            if pp_result.get('overlay_bytes'):
                result['overlay_base64'] = base64.b64encode(pp_result['overlay_bytes']).decode()
            if pp_result.get('heatmap_bytes'):
                result['heatmap_base64'] = base64.b64encode(pp_result['heatmap_bytes']).decode()
    except Exception as exc:
        logger.error(
            "Inference failed: endpoint=predict request_id=%s model=%s duration=%.2fs error=%s",
            request_id, model_name, time.time() - t_start, exc,
        )
        raise HTTPException(status_code=500, detail=f"Inference failed for model {model_name!r}.")

    logger.info(
        "Inference completed: endpoint=predict request_id=%s model=%s duration=%.2fs image_size=%s changed_area_pct=%.2f",
        request_id, model_name, time.time() - t_start, result['image_size'], changed_pct,
    )
    return JSONResponse(result)


# Pictures with no position (no world file, no GeoTIFF header) are compared on a PRETEND grid: 1 m pixels just south-east of (0, 0), a place that is always valid on the world map. The
# older fallback of "1 degree per pixel" put a 500 px picture far beyond the poles, the area figures became NaN and the answer could not even be sent. With the pretend grid the
# polygons are in picture pixels (x east, y south of the origin) and an area in "square metres" simply counts pixels. ``pgw_used`` stays False so callers know there was no position.
PIXEL_SPACE_PGW = [1 / 111320.0, 0.0, 0.0, -1 / 111320.0, 0.5 / 111320.0, -0.5 / 111320.0]


@app.post('/predict_paths/{model_name}')
@_bounded_inference_route
def predict_paths(
    model_name: str,
    pre_path: str = Form(..., description='Path to pre-change image (local or SMB UNC)'),
    post_path: str = Form(..., description='Path to post-change image (local or SMB UNC)'),
    threshold: float = Form(0.5),
    img_size: Optional[int] = Form(None),
    window_overlap: int = Form(16, ge=0, le=255),
    generate_outputs: bool = Form(False, description='Save mask/overlay/heatmap/shapefile/geojson to disk'),
    output_dir: Optional[str] = Form(None, description='Directory for saved outputs (default: server temp dir)'),
    pgw_path: Optional[str] = Form(None, description='Path to PGW world file (auto-derived from pre_path if omitted)'),
    file_id: Optional[str] = Form(None, description='Base name for output files (default: auto from dates)'),
):
    model_name = model_name.lower()
    request_id = uuid.uuid4().hex[:8]
    size = img_size or CONFIG['img_size']
    logger.info(
        "Inference started: endpoint=predict_paths request_id=%s model=%s pre_path=%r post_path=%r threshold=%s image_size=%s outputs=%s",
        request_id, model_name, pre_path, post_path, threshold, size, generate_outputs,
    )
    cleanup_stale_outputs()
    t_start = time.time()
    if model_name not in _models:
        logger.error(
            "Inference rejected: endpoint=predict_paths request_id=%s status=404 model=%s not_loaded",
            request_id, model_name,
        )
        raise HTTPException(status_code=404, detail=f"Model '{model_name}' not loaded. Available: {list(_models.keys())}")
    entry = _models[model_name]
    model = entry['model']
    device = entry['device']
    meta = entry['meta']

    try:
        pre_img = read_image(pre_path)
        post_img = read_image(post_path)
    except FileNotFoundError as e:
        logger.warning("predict_paths[%s] input not found: %s", request_id, e)
        raise HTTPException(status_code=400, detail=str(e))

    # Read the COG/TIFF header before PIL normalizes the images.  This metadata
    # is the source of truth for pixel-to-map coordinates; a sidecar PGW is a
    # fallback for legacy PNG/JPEG inputs only.
    raster_geo = _read_raster_georeferencing(pre_path)

    # ── Extract dates from filenames ──
    pre_base = os.path.splitext(os.path.basename(pre_path.rstrip('/\\')))[0]
    post_base = os.path.splitext(os.path.basename(post_path.rstrip('/\\')))[0]
    _dates_pre = _re.findall(r'\d{4}-\d{2}-\d{2}', pre_base)
    _dates_post = _re.findall(r'\d{4}-\d{2}-\d{2}', post_base)
    pre_date = _dates_pre[0] if _dates_pre else None
    post_date = _dates_post[0] if _dates_post else None

    # ── Extract place name from path ──
    _parts = [p for p in pre_path.replace('\\', '/').split('/') if p]
    _place = None
    for _i, _p in enumerate(_parts):
        if _p.lower() in ('zoom_15', 'zoom_14', 'zoom_13', 'zoom_12', 'zoom_16', 'zoom_17', 'zoom_18'):
            if _i + 1 < len(_parts) and _parts[_i + 1] != 'mosaics':
                _place = _parts[_i + 1].replace('_', ' ').replace('-', ' ').title()
            break

    # ── File ID ──
    if not file_id and pre_date and post_date:
        _name = f'{_place}_{pre_date}_{post_date}'.replace(' ', '_') if _place else f'{pre_date}_{post_date}'
        fid = f'{_name}_{model_name}'
    elif not file_id:
        fid = f'{model_name}_inference'
    else:
        fid = file_id

    _fmt_date = lambda d: d[-2:] + '-' + d[5:7] + '-' + d[2:4] if d and len(d) >= 10 else (d or '')
    _meta = {
        'file_name': fid,
        'place': _place or '',
        'past_date': _fmt_date(pre_date),
        'present_date': _fmt_date(post_date),
        # Raw ISO dates and the model name, for the structured
        # metadata.dates/model block in the GeoJSON output (see
        # postprocess.export_shapefile) -- past_date/present_date above stay
        # as the display-formatted strings other response fields already
        # depend on.
        'before_date': pre_date or '',
        'after_date': post_date or '',
        'model_name': model_name,
    }

    # ── PGW alignment ──
    # Match the chatbot's geo_align flow: use both image world files, crop to
    # their geographic intersection, choose the tighter source resolution,
    # warp both images onto one grid, and retain only pixels covered by both
    # source images/XYZ tile footprints.
    pre_pgw = _read_pgw_for_image(pre_path, pgw_path)
    post_pgw = _read_pgw_for_image(post_path)
    alignment_meta = None
    if pre_pgw is not None and post_pgw is not None:
        try:
            pre_img, post_img, pgw, alignment_meta = align_pair(
                pre_img,
                pre_pgw,
                post_img,
                post_pgw,
                pre_tile_bboxes=_discover_tile_bboxes(pre_path),
                post_tile_bboxes=_discover_tile_bboxes(post_path),
            )
        except ValueError as exc:
            logger.warning("predict_paths[%s] PGW alignment rejected: %s", request_id, exc)
            raise HTTPException(status_code=422, detail=f"Before/after geospatial alignment failed: {exc}") from exc
    else:
        # Legacy inputs without a pair of PGWs retain the previous behavior,
        # but never pretend that their pixel grid is geographically exact.
        pw, ph = pre_img.size
        cw, ch = post_img.size
        if (pw, ph) != (cw, ch):
            max_w = max(pw, cw)
            max_h = max(ph, ch)
            if pw != max_w or ph != max_h:
                pre_img = pre_img.resize((max_w, max_h), Image.LANCZOS)
            if cw != max_w or ch != max_h:
                post_img = post_img.resize((max_w, max_h), Image.LANCZOS)
        if pre_pgw is not None:
            pgw = _scale_pgw(pre_pgw, pw, ph, *pre_img.size)
        elif raster_geo.get('pgw'):
            pgw = _scale_pgw(raster_geo['pgw'], int(raster_geo.get('width') or pre_img.width), int(raster_geo.get('height') or pre_img.height), pre_img.width, pre_img.height)
        else:
            pgw = None
        alignment_meta = {
            'reference_grid_from': 'legacy-unverified',
            'output_size': pre_img.size,
            'valid_pixels': pre_img.width * pre_img.height,
            'common_pgw': pgw or [],
        }
    valid_mask = alignment_meta.get('valid_mask') if alignment_meta else None
    if valid_mask is None:
        valid_mask = np.ones((pre_img.height, pre_img.width), dtype=bool)
    if alignment_meta:
        _meta['alignment'] = {
            key: value for key, value in alignment_meta.items() if key not in {'valid_mask', 'pre_valid_mask', 'post_valid_mask'}
        }
        _meta['alignment']['common_pgw'] = pgw or []

    # ── Run inference ──
    orig_w, orig_h = pre_img.size
    is_large = orig_w > size or orig_h > size

    try:
        if is_large:
            stride = size - window_overlap
            pre_patches, positions, n_rows, n_cols = _sliding_window_extract(pre_img, size, stride)
            post_patches, _, _, _ = _sliding_window_extract(post_img, size, stride)
            n_patches = len(pre_patches)
            logger.debug(
                "predict_paths[%s]: sliding window %dx%d image, %d patches (%dx%d grid)",
                request_id, orig_w, orig_h, n_patches, n_rows, n_cols,
            )
            t0 = time.time()
            predictions = []
            batch_size = 16 if device.type == "cuda" else 4
            for i in range(0, n_patches, batch_size):
                chunk_pre = pre_patches[i : i + batch_size]
                chunk_post = post_patches[i : i + batch_size]
                pts = torch.stack(
                    [TF.normalize(TF.to_tensor(p), IMAGENET_MEAN, IMAGENET_STD) for p in chunk_pre]
                ).to(device)
                qts = torch.stack(
                    [TF.normalize(TF.to_tensor(p), IMAGENET_MEAN, IMAGENET_STD) for p in chunk_post]
                ).to(device)
                with torch.no_grad():
                    out = _change_logits(model(pts, qts))
                    probs = torch.sigmoid(out)[:, 0].cpu().numpy()
                    for p_arr in probs:
                        predictions.append(p_arr)
            inference_ms = round((time.time() - t0) * 1000, 1)
            full_prob = _sliding_window_stitch(predictions, positions, (orig_h, orig_w), size)
        else:
            pre_t = TF.normalize(TF.to_tensor(pre_img), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            post_t = TF.normalize(TF.to_tensor(post_img), IMAGENET_MEAN, IMAGENET_STD).unsqueeze(0).to(device)
            t0 = time.time()
            with torch.no_grad():
                out = _change_logits(model(pre_t, post_t))
                full_prob = torch.sigmoid(out)[0, 0].cpu().numpy()
            inference_ms = round((time.time() - t0) * 1000, 1)
            if full_prob.shape != (orig_h, orig_w):
                import cv2 as _cv2
                full_prob = _cv2.resize(full_prob, (orig_w, orig_h), interpolation=_cv2.INTER_LINEAR)
    except Exception as exc:
        logger.error(
            "Inference failed: endpoint=predict_paths request_id=%s model=%s duration=%.2fs error=%s",
            model_name, request_id, model_name, time.time() - t_start, exc,
        )
        raise HTTPException(status_code=500, detail=f"Inference failed for model {model_name!r}.")

    # The alignment stage returns the exact geographic overlap of the two
    # mosaics.  Never let replicated border pixels or transparent square-grid
    # cells enter either the model statistics or the exported polygons.
    full_prob = np.where(valid_mask, full_prob, 0.0).astype(np.float32)
    mask = np.where(valid_mask, (full_prob > threshold).astype(np.uint8), 0).astype(np.uint8)

    # ── Cloud detection: exclude cloud-covered pixels from the change mask ──
    # A cloud over either date can either hide a real change or get read as
    # one itself, so pixels either image's cloud model flags are zeroed out
    # of the change mask entirely rather than left to the change model's own
    # (cloud-naive) judgment. cloud_info stays None -- and every field below
    # keeps its pre-cloud-detection behavior -- when the model never loaded.
    cloud_info = _detect_clouds(pre_img, post_img, request_id, valid_mask)
    # Snow is the second preprocess model: the union of snow and cloud of BOTH dates is what the change model may not judge.
    snow_info = _detect_snow(pre_img, post_img, request_id, valid_mask)
    union, pp_figures = _combine_preprocess(cloud_info, snow_info, valid_mask)
    cloud_excluded_pixels = pp_figures['excluded_pixels']
    pp_scenario, pp_quality = _preprocess_quality(cloud_info, snow_info, pp_figures)
    if union is not None and cloud_excluded_pixels:
        full_prob = np.where(union, 0.0, full_prob).astype(np.float32)
        mask = np.where(union, 0, mask).astype(np.uint8)
    if snow_info is not None:
        logger.debug("predict_paths[%s]: snow before=%.2f%% after=%.2f%% excluded_px(cloud+snow)=%d",
                     request_id, snow_info['before']['snow_pct'], snow_info['after']['snow_pct'], cloud_excluded_pixels)
    if cloud_info is not None:
        logger.debug(
            "predict_paths[%s]: cloud scenario=%s quality=%s before=%.2f%% after=%.2f%% excluded_px=%d",
            request_id, cloud_info['scenario'], cloud_info['data_quality'],
            cloud_info['before']['cloud_pct'], cloud_info['after']['cloud_pct'], cloud_excluded_pixels,
        )

    # Percentage is of the area the cloud detector left eligible, not the
    # whole frame -- falls back to mask.size when cloud detection didn't run
    # (cloud_excluded_pixels == 0), so this is a strict accuracy improvement,
    # not a behavior change for a deployment without the cloud checkpoint.
    valid_pixels = max(0, int(np.count_nonzero(valid_mask)) - cloud_excluded_pixels)
    changed_pct = round(float(mask.sum() / valid_pixels * 100), 2) if valid_pixels else 0.0

    # Feeds postprocess.py's metadata.cloud block (see _structured_metadata)
    # and the statistics.cloud_excluded_* fields -- only pixel counts/
    # percentages travel here, never the mask arrays themselves (those are
    # saved directly to disk below via run_postprocess's cloud_before_mask/
    # cloud_after_mask args).
    _meta['cloud_before'] = (
        {'cloud_pixels': cloud_info['before']['cloud_pixels'], 'cloud_pct': cloud_info['before']['cloud_pct']}
        if cloud_info else None
    )
    _meta['cloud_after'] = (
        {'cloud_pixels': cloud_info['after']['cloud_pixels'], 'cloud_pct': cloud_info['after']['cloud_pct']}
        if cloud_info else None
    )
    _meta['snow_before'] = _snow_stats(snow_info, 'before')
    _meta['snow_after'] = _snow_stats(snow_info, 'after')
    _meta['snow_excluded_pixels'] = pp_figures['snow_excluded_pixels']
    _meta['cloud_scenario'] = pp_scenario
    _meta['data_quality'] = pp_quality
    _meta['cloud_excluded_pixels'] = cloud_excluded_pixels         # cloud AND snow of both dates (the pixels taken out of the change result)
    _meta['threshold'] = float(threshold)
    _meta['threshold_percent'] = round(float(threshold) * 100.0, 2)
    _meta['change_class'] = 'major' if changed_pct >= 5 else 'notable' if changed_pct >= 1 else 'minor'

    # ── Base64 mask PNG ──
    _mask_pil = Image.fromarray(mask * 255)
    _buf = io.BytesIO()
    _mask_pil.save(_buf, format='PNG')
    mask_b64 = base64.b64encode(_buf.getvalue()).decode()

    _pre_buf = io.BytesIO(); pre_img.save(_pre_buf, format='PNG'); pre_b64 = base64.b64encode(_pre_buf.getvalue()).decode()
    _post_buf = io.BytesIO(); post_img.save(_post_buf, format='PNG'); post_b64 = base64.b64encode(_post_buf.getvalue()).decode()

    # ── Build result ──
    result = {
        'status': 'success',
        'model': model_name,
        'pre_date': pre_date,
        'post_date': post_date,
        'image_size': [orig_w, orig_h],
        'inference_ms': inference_ms,
        'changed_area_pct': changed_pct,
        'pre_base64': pre_b64,
        'post_base64': post_b64,
        'mask_base64': mask_b64,
    }
    if is_large:
        result['sliding_window'] = {'enabled': True, 'window_size': size, 'overlap': window_overlap, 'stride': stride, 'n_patches': n_patches, 'grid_rows': n_rows, 'grid_cols': n_cols}
    else:
        result['sliding_window'] = {'enabled': False}

    # ``pgw`` is the common grid created above.  Do not read a second header
    # here: doing so used to overwrite the aligned transform with the before
    # image's transform and made the GeoJSON/shapefile drift from the pixels.
    source_crs = str(raster_geo.get('crs') or 'EPSG:4326')
    _meta['source_crs'] = source_crs
    result['pgw_used'] = pgw is not None
    result['georeferencing'] = {
        'source': 'common_pgw' if pre_pgw is not None and post_pgw is not None else ('world_file' if pgw is not None else 'pixel_fallback'),
        'crs': source_crs,
    }
    if alignment_meta:
        result['alignment'] = {
            key: value for key, value in alignment_meta.items() if key not in {'valid_mask', 'pre_valid_mask', 'post_valid_mask'}
        }
        result['alignment']['common_pgw'] = pgw or []

    # ── Save outputs + base64 images + geojson ──
    _smb_out = output_dir and _is_smb_path(output_dir)
    out_dir = str(_requested_output_dir(output_dir, fid))
    os.makedirs(out_dir, exist_ok=True)

    try:
        pp_result = run_postprocess(
            mask, full_prob, pre_img, post_img, pgw or PIXEL_SPACE_PGW, out_dir, fid, _meta,
            source_crs=source_crs,
            cloud_before_mask=cloud_info['before']['mask'] if cloud_info else None,
            cloud_after_mask=cloud_info['after']['mask'] if cloud_info else None,
            cloud_union_mask=cloud_info['union_mask'] if cloud_info else None,
            snow_before_mask=snow_info['before']['mask'] if snow_info else None,
            snow_after_mask=snow_info['after']['mask'] if snow_info else None,
            snow_union_mask=snow_info['union_mask'] if snow_info else None,
            valid_mask=valid_mask,
            pre_valid_mask=alignment_meta.get('pre_valid_mask') if alignment_meta else None,
            post_valid_mask=alignment_meta.get('post_valid_mask') if alignment_meta else None,
        )

        if _smb_out:
            server, share, _rel = _parse_smb_unc(output_dir)
            _client = _get_smb_client(CONFIG)
            # Mirrors run_postprocess's own on-disk layout 1:1 -- images/,
            # change/, cloud/ (if present), shapefile/, geojson/ -- so an SMB
            # destination looks identical to a local one instead of the old
            # SMB-specific mask/overlay/heatmap-only subset.
            for _sub in ['images', 'change', 'cloud', 'snow', 'shapefile', 'geojson']:
                _sub_src = os.path.join(out_dir, _sub)
                if os.path.isdir(_sub_src):
                    for _fn in os.listdir(_sub_src):
                        with open(os.path.join(_sub_src, _fn), 'rb') as _f:
                            _client.write_file_binary(f'{_rel}\\{_sub}\\{_fn}', _f.read(), server=server, share=share)
            out_dir = output_dir
    except Exception:
        logger.exception(
            "predict_paths[%s] post-processing failed: file_id=%r out_dir=%r after %.1fs",
            request_id, fid, out_dir, time.time() - t_start,
        )
        raise HTTPException(status_code=500, detail=f"Post-processing failed for {fid!r}.")

    result['area_changed'] = round(pp_result['changed_area'], 2)
    result['total_area'] = round(pp_result['total_area'], 2)
    result['polygon_count'] = pp_result['poly_count']
    result['geojson'] = pp_result['geojson']
    result['files'] = pp_result['files']
    result['output_dir'] = out_dir
    result['file_id'] = fid
    result['cloud_guard'] = pp_result.get('cloud_guard')
    result['cloud'] = {
        'scenario': _meta['cloud_scenario'],
        'data_quality': _meta['data_quality'],
        'before_pct': cloud_info['before']['cloud_pct'] if cloud_info else None,
        'after_pct': cloud_info['after']['cloud_pct'] if cloud_info else None,
        'excluded_pixels': cloud_excluded_pixels,
    }
    result['snow'] = {
        'before_pct': snow_info['before']['snow_pct'] if snow_info else None,
        'after_pct': snow_info['after']['snow_pct'] if snow_info else None,
        'excluded_pixels': pp_figures['snow_excluded_pixels'],
    }

    # ── Base64 overlay + heatmap (from memory, no disk read) ──
    if pp_result.get('overlay_bytes'):
        result['overlay_base64'] = base64.b64encode(pp_result['overlay_bytes']).decode()
    if pp_result.get('heatmap_bytes'):
        result['heatmap_base64'] = base64.b64encode(pp_result['heatmap_bytes']).decode()

    # ── Input metadata ──
    result['input'] = {
        'name': _place or fid,
        'place': _place or '',
        'pre_path': pre_path,
        'post_path': post_path,
        'pre_date': _meta['past_date'],
        'post_date': _meta['present_date'],
        'pgw_auto': pgw_path,
        'pgw_found': pgw is not None,
    }
    # ── Output metadata ──
    result['output'] = {
        'model': model_name,
        'threshold': threshold,
        'image_size': [orig_w, orig_h],
        'inference_ms': inference_ms,
        'sliding_window': result.pop('sliding_window', {'enabled': False}),
        'changed_area_pct': changed_pct,
        'area_changed': round(pp_result['changed_area'], 2),
        'total_area': round(pp_result['total_area'], 2),
        'polygon_count': pp_result['poly_count'],
        'cloud': result['cloud'],
        'snow': result['snow'],
    }

    logger.info(
        "Inference completed: endpoint=predict_paths request_id=%s model=%s duration=%.2fs dates=%s->%s changed_area_pct=%.2f polygons=%s data_quality=%s output_file_id=%r",
        request_id, model_name, time.time() - t_start, _meta['past_date'], _meta['present_date'],
        changed_pct, pp_result['poly_count'], _meta['data_quality'], fid,
    )
    return JSONResponse(result)


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8005)
