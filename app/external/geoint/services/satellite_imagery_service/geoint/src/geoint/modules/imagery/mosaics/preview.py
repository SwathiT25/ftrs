"""Smaller copies of a picture, made once and cached, for places that show a picture in a small frame or need something on screen before the full file arrives.

``preview(path, max_side)`` returns the picture itself when it is already small enough, otherwise a WebP whose longer side is ``max_side`` (same shape, so overlays
of one size stay in step). A photograph is saved lossy (about a tenth of the size of a PNG); a mask with few colours is saved lossless so its edges stay crisp. Colour is premultiplied by alpha while shrinking, so a transparent edge does not darken. The copy lives in the mosaic cache
(``<cache>/previews/``), is keyed by the source's size and modified time (a repaired picture gets a new copy) and is written atomically. Old copies are removed
after ``GEOINT_PREVIEW_KEEP_DAYS`` (30): they are always safe to make again.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

from geoint.platform.config import get_settings

logger = logging.getLogger("geoint.mosaic.preview")

MIN_SIDE, MAX_SIDE = 64, 4096
_slots = threading.Semaphore(max(1, int(os.environ.get("GEOINT_TILE_BUILD_WORKERS", "2"))))
_KEEP_SECONDS = float(os.environ.get("GEOINT_PREVIEW_KEEP_DAYS", "30")) * 86400
_last_prune = 0.0


def _prune(root: Path) -> None:
    global _last_prune
    now = time.time()
    if now - _last_prune < 3600:
        return
    _last_prune = now
    try:
        for item in root.glob("*/*.webp"):
            try:
                if now - item.stat().st_mtime > _KEEP_SECONDS:
                    item.unlink()
            except OSError:
                continue
    except OSError:
        pass


def preview(path: Path, max_side: int) -> Path:
    """The picture at ``path``, or a cached smaller copy of it whose longer side is ``max_side`` pixels (clamped to 64..4096)."""
    max_side = max(MIN_SIDE, min(MAX_SIDE, int(max_side)))
    stat = path.stat()
    key = hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}|{max_side}".encode()).hexdigest()[:24]
    root = Path(get_settings().mosaic_cache) / "previews"
    out = root / key[:2] / f"{key}.webp"
    if out.is_file():
        return out
    with _slots:
        if out.is_file():
            return out
        Image.MAX_IMAGE_PIXELS = None
        with Image.open(path) as opened:
            width, height = opened.size
            if max(width, height) <= max_side:
                return path                                              # already small: the picture itself
            scale = max_side / max(width, height)
            size = (max(1, round(width * scale)), max(1, round(height * scale)))
            has_alpha = "A" in opened.getbands() or opened.mode in ("P", "LA")
            if has_alpha:
                rgba = opened.convert("RGBA")
                if rgba.getchannel("A").getextrema() == (255, 255):      # an alpha channel that is fully opaque: an ordinary picture
                    small, has_alpha = rgba.convert("RGB").resize(size, Image.LANCZOS), False
                else:
                    small = rgba.convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA")
            else:
                small = opened.convert("RGB").resize(size, Image.LANCZOS)
        mask_like = has_alpha and small.convert("RGB").getcolors(maxcolors=64) is not None
        buffer = io.BytesIO()
        if mask_like:
            small.save(buffer, "WEBP", lossless=True, quality=100, method=4)                 # few colours (a mask): lossless keeps the edges exact
        else:
            small.save(buffer, "WEBP", quality=85, method=4, alpha_quality=100)              # a photograph, with or without transparency
        out.parent.mkdir(parents=True, exist_ok=True)
        temp = out.with_name(f".{out.name}.{uuid.uuid4().hex}.tmp")
        temp.write_bytes(buffer.getvalue())
        os.replace(temp, out)
    _prune(root)
    return out
