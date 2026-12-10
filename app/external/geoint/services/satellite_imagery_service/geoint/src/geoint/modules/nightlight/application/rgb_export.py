"""RGB composite as files to keep and share: a titled picture (title, longitude / latitude ticks, colour legend, how much of the region each night saw), GeoTIFFs for QGIS (the picture, and the
three nights as log10 radiance), and a contact sheet of many composites side by side. Built from the same pixels as the map layer (``rgb._render``), so the file and the screen always agree."""
from __future__ import annotations

import io
from datetime import date
from typing import Any

import numpy as np

from . import rgb
from .rgb import LEGEND, LEGEND_COLOURS

BG = (16, 18, 24)
FG = (232, 234, 240)
MUTED = (150, 156, 170)
MAX_SHEET = 24


def _font(size: int):
    from PIL import ImageFont

    return ImageFont.load_default(size=size)


def _hex(c: str) -> tuple[int, int, int]:
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def _ticks(lo: float, hi: float, target: int = 6) -> list[float]:
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / target
    mag = 10 ** np.floor(np.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = np.ceil(lo / step) * step
    return [round(float(v), 6) for v in np.arange(first, hi + step * 1e-6, step)]


def _fmt(v: float, step_hint: float) -> str:
    return f"{v:.{0 if step_hint >= 1 else (1 if step_hint >= 0.1 else 2)}f}"


def _picture(r: dict[str, Any], width: int) -> Any:
    """The composite scaled to `width` px wide on an almost-black ground (no light and no data are black), smooth when shrunk, blocky (honest cells) when enlarged."""
    from PIL import Image

    h, w = r["alpha"].shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., :3] = r["img"]
    rgba[..., 3] = r["alpha"]
    im = Image.fromarray(rgba, "RGBA")
    height = max(1, round(width * h / w))
    im = im.resize((width, height), Image.NEAREST if width > w else Image.LANCZOS)
    ground = Image.new("RGB", im.size, (0, 0, 0))
    ground.paste(im, mask=im.getchannel("A"))
    return ground


def titled_png(geometry: dict[str, Any], days: list[date], view: str = "rgb", name: str = "", keep_order: bool = False, width: int = 1400, smooth: float = 0.0) -> bytes:
    """One picture with everything needed to read it: the three nights (R, G, B), longitude / latitude, the legend and the coverage of each night."""
    from PIL import Image, ImageDraw

    days = rgb._check(days, view, keep_order)
    r = rgb._render(geometry, days, view, smooth)
    pic = _picture(r, width)
    west, south, east, north = r["bounds"]
    w, s, e, n = (r["tr"] * (0, 0))[0], (r["tr"] * (0, r["alpha"].shape[0]))[1], (r["tr"] * (r["alpha"].shape[1], 0))[0], (r["tr"] * (0, 0))[1]
    left, top, right, bottom = 96, 118, 40, 210
    W, H = pic.width + left + right, pic.height + top + bottom
    canvas = Image.new("RGB", (W, H), BG)
    canvas.paste(pic, (left, top))
    d = ImageDraw.Draw(canvas)
    f_big, f, f_small = _font(26), _font(17), _font(14)
    if view == "rgb":
        parts = [("R", days[0], (255, 80, 70)), ("G", days[1], (90, 220, 110)), ("B", days[2], (90, 130, 255))]
        x = left
        d.text((left, 18), f"{name} · RGB composite" if name else "RGB composite", fill=FG, font=f_big)
        for tag, day, col in parts:
            d.text((x, 62), tag, fill=col, font=f_big)
            d.text((x + 24, 66), day.isoformat(), fill=FG, font=f)
            x += 190
    else:
        d.text((left, 18), f"{name} · change intensity" if name else "Change intensity", fill=FG, font=f_big)
        d.text((left, 64), "  ·  ".join(x.isoformat() for x in days), fill=FG, font=f)
    d.rectangle([left - 1, top - 1, left + pic.width, top + pic.height], outline=MUTED)
    xs, ys = _ticks(w, e), _ticks(s, n)
    for v in xs:
        px = left + (v - w) / (e - w) * pic.width
        d.line([px, top + pic.height, px, top + pic.height + 6], fill=MUTED)
        d.text((px, top + pic.height + 9), _fmt(v, (xs[1] - xs[0]) if len(xs) > 1 else 1), fill=MUTED, font=f_small, anchor="ma")
    for v in ys:
        py = top + pic.height - (v - s) / (n - s) * pic.height
        d.line([left - 6, py, left, py], fill=MUTED)
        d.text((left - 10, py), _fmt(v, (ys[1] - ys[0]) if len(ys) > 1 else 1), fill=MUTED, font=f_small, anchor="rm")
    d.text((left + pic.width / 2, top + pic.height + 32), "longitude", fill=MUTED, font=f_small, anchor="ma")
    ty = top + pic.height + 62
    if view == "rgb":
        cols = 2
        for i, ((label, text), colour) in enumerate(zip(LEGEND, LEGEND_COLOURS)):
            cx = left + (i % cols) * (pic.width // cols)
            cy = ty + (i // cols) * 26
            d.rectangle([cx, cy + 3, cx + 22, cy + 17], fill=_hex(colour))
            d.text((cx + 32, cy), f"{label}: {text}", fill=FG, font=f_small)
        note_y = ty + 3 * 26 + 6
    else:
        for i, v in enumerate(np.linspace(0, 1, 160)):
            c = rgb._heat(np.array([v]))[0]
            d.rectangle([left + i * 2, ty, left + i * 2 + 2, ty + 14], fill=tuple(int(x) for x in c))
        d.text((left, ty + 20), "no change", fill=MUTED, font=f_small)
        d.text((left + 320, ty + 20), "largest change", fill=MUTED, font=f_small, anchor="ra")
        note_y = ty + 50
    lo, hi = r["stretch"]
    seen = ", ".join(f"{day.isoformat()} {round(c * 100)}%" for day, c in zip(days, r["coverage"]))
    d.text((left, note_y), f"One stretch for all nights: log10 radiance {lo:.2f} to {hi:.2f} (2nd to 99.5th percentile). Share of the region seen: {seen}.", fill=MUTED, font=f_small)
    if smooth > 0:
        d.text((left, note_y + 22), f"Smoothed: each night is averaged over a Gaussian of {smooth:g} cell{'s' if smooth != 1 else ''} (only over cells that had data); no light is added anywhere.", fill=MUTED, font=f_small)
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def geotiff(geometry: dict[str, Any], days: list[date], kind: str = "rgb", view: str = "rgb", keep_order: bool = False, smooth: float = 0.0) -> bytes:
    """A GeoTIFF (EPSG:4326) for QGIS. kind 'rgb': the picture as 3 colour bands + an opacity band. kind 'stack': the three nights as log10 radiance (float32, no data = NaN), band 1 = first night."""
    import rasterio

    days = rgb._check(days, view, keep_order)
    r = rgb._render(geometry, days, view, smooth)
    h, w = r["alpha"].shape
    prof = {"driver": "GTiff", "height": h, "width": w, "crs": "EPSG:4326", "transform": r["tr"], "compress": "deflate", "tiled": False}
    mem = io.BytesIO()
    from rasterio.io import MemoryFile

    with MemoryFile() as mf:
        if kind == "stack":
            with mf.open(count=3, dtype="float32", nodata=float("nan"), **prof) as dst:
                dst.write(r["logs"].astype("float32"))
                dst.update_tags(dates=",".join(x.isoformat() for x in days), unit="log10(nW/cm2/sr)")
                for i, day in enumerate(days, start=1):
                    dst.set_band_description(i, day.isoformat())
        else:
            with mf.open(count=4, dtype="uint8", **prof) as dst:
                dst.write(np.moveaxis(r["img"], -1, 0), indexes=[1, 2, 3])
                dst.write(r["alpha"], 4)
                from rasterio.enums import ColorInterp
                dst.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
                dst.update_tags(dates=",".join(x.isoformat() for x in days), view=view)
        mem.write(mf.read())
    return mem.getvalue()


def contact_sheet(geometry: dict[str, Any], triplets: list[list[date]], name: str = "", view: str = "rgb", columns: int = 4, thumb: int = 420, smooth: float = 0.0) -> bytes:
    """Many composites in one picture (each with its three nights as the caption): the quick way to see which nights changed."""
    from PIL import Image, ImageDraw

    triplets = triplets[-MAX_SHEET:]
    if not triplets:
        raise ValueError("There are no triplets to show.")
    f_big, f_small = _font(24), _font(14)
    tiles = []
    for days in triplets:
        r = rgb._render(geometry, rgb._check(days, view, False), view, smooth)
        tiles.append((sorted(days), _picture(r, thumb)))
    th = max(t[1].height for t in tiles)
    cols = min(columns, len(tiles))
    rows = -(-len(tiles) // cols)
    pad, cap, head = 14, 40, 62
    W, H = cols * (thumb + pad) + pad, head + rows * (th + cap + pad)
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    d.text((pad, 16), f"{name} · {'RGB composites' if view == 'rgb' else 'change intensity'} · {len(tiles)} sets of three nights" if name else f"{len(tiles)} sets of three nights", fill=FG, font=f_big)
    for i, (days, im) in enumerate(tiles):
        x, y = pad + (i % cols) * (thumb + pad), head + (i // cols) * (th + cap + pad)
        canvas.paste(im, (x, y + cap))
        d.text((x, y + 4), f"R {days[0].isoformat()}", fill=(255, 90, 80), font=f_small)
        d.text((x + 140, y + 4), f"G {days[1].isoformat()}", fill=(100, 220, 120), font=f_small)
        d.text((x, y + 21), f"B {days[2].isoformat()}", fill=(100, 140, 255), font=f_small)
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()
