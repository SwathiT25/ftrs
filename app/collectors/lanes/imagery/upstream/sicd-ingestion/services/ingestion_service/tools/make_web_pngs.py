"""Halve the resolution of the big overlay PNGs so browsers decode them quickly.

6200x5254 RGBA (~130 MB decoded) -> 3100x2627 (~33 MB). Each 2x2 block keeps its most opaque
pixel (max-pool on alpha) so small bright lights are not averaged away. Same geographic bounds.
Originals are moved to <dir>_full/ the first time (never overwritten).
Usage: python tools/make_web_pngs.py
"""
import shutil, sys
from pathlib import Path
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
ROOT = Path(__file__).resolve().parents[1] / "outputs"


def halve(src: Path, dst: Path) -> None:
    a = np.asarray(Image.open(src).convert("RGBA"))
    h, w = a.shape[0] // 2 * 2, a.shape[1] // 2 * 2
    out = np.zeros((h // 2, w // 2, 4), np.uint8)
    for y0 in range(0, h, 512):                       # strips keep memory small
        s = a[y0:min(y0 + 512, h), :w]
        blocks = [s[i::2, j::2] for i in (0, 1) for j in (0, 1)]
        best = blocks[0]
        for b in blocks[1:]:
            best = np.where((b[..., 3:4] > best[..., 3:4]), b, best)
        out[y0 // 2: y0 // 2 + best.shape[0]] = best
    Image.fromarray(out, "RGBA").quantize(colors=128, method=Image.FASTOCTREE, dither=Image.NONE).save(dst.with_suffix(".tmp.png"), "PNG", optimize=True)
    dst.with_suffix(".tmp.png").replace(dst)


def run(folder: Path):
    full = folder.parent / (folder.name + "_full") if folder.name in ("pngs_bright",) else folder.parent / folder.name / "_full"
    full.mkdir(parents=True, exist_ok=True)
    for f in sorted(folder.glob("*.png")):
        keep = full / f.name
        if not keep.exists():
            shutil.copy2(f, keep)
        if Image.open(keep).size[0] < 6000:           # already halved
            continue
        halve(keep, f)
        print(f"{f.relative_to(ROOT)}  {keep.stat().st_size // 1024} KB -> {f.stat().st_size // 1024} KB", flush=True)


if __name__ == "__main__":
    run(ROOT / "pngs_bright")
    for kind in ("cloud", "quality"):
        run(ROOT / "pngs_masks" / kind)
