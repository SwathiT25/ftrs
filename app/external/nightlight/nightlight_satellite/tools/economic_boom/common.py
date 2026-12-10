import re, subprocess, sys, time
from multiprocessing import Pool
import numpy as np
import rasterio
from rasterio.transform import from_origin
import config as C

TILE_RE = re.compile(r"\.A(\d{4})\d{3}\.(h\d{2}v\d{2})\.")

def scan_raw():
    """{year: {tile: path}} for every VJ146A4 file in RAW_DIR."""
    out = {}
    for p in sorted(C.RAW_DIR.glob("VJ146A4.A*.h5")):
        m = TILE_RE.search(p.name)
        if m:
            out.setdefault(int(m.group(1)), {})[m.group(2)] = p
    return out

def tile_hv(tile): return int(tile[1:3]), int(tile[4:6])
def tile_bounds(tile):
    h, v = tile_hv(tile); w, n = -180 + C.TILE_DEG * h, 90 - C.TILE_DEG * v
    return w, n - C.TILE_DEG, w + C.TILE_DEG, n          # west, south, east, north
def tile_transform(tile):
    w, s, e, n = tile_bounds(tile); px = C.TILE_DEG / C.TILE_PX
    return from_origin(w, n, px, px)
def pixel_area_km2(tile):
    """(2400,1) array: pixel area in km2 for each row (shrinks with cos(lat))."""
    w, s, e, n = tile_bounds(tile); px = np.deg2rad(C.TILE_DEG / C.TILE_PX)
    lat = np.deg2rad(n - (np.arange(C.TILE_PX) + 0.5) * C.TILE_DEG / C.TILE_PX)
    return ((6371.0088 * px) ** 2 * np.cos(lat))[:, None].astype("float64")

def read_h5(path, layer):
    import h5py
    with h5py.File(path, "r") as f:
        return f[f"{C.H5_GROUP}/{layer}"][:]

def clean_path(year, tile): return C.WORK_DIR / "clean" / str(year) / f"{tile}.tif"
def trend_path(tile): return C.WORK_DIR / "trend" / f"{tile}.tif"
def zones_path(tile): return C.WORK_DIR / "zones" / f"{tile}.tif"

def tile_profile(count, dtype, nodata=None, **kw):
    p = dict(driver="GTiff", height=C.TILE_PX, width=C.TILE_PX, count=count, dtype=dtype, crs="EPSG:4326",
             tiled=True, blockxsize=256, blockysize=256, compress="deflate", zlevel=6)
    if nodata is not None: p["nodata"] = nodata
    p.update(kw); return p

def sh(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: raise RuntimeError(f"{' '.join(map(str, cmd))}\n{r.stderr[-1500:]}")
    return r.stdout

def run_pool(func, items, workers, label=""):
    items = list(items); t0 = time.time(); out = []
    if workers <= 1:
        it = map(func, items)
        pool = None
    else:
        pool = Pool(workers); it = pool.imap_unordered(func, items, chunksize=1)
    for i, r in enumerate(it, 1):
        out.append(r)
        if i % max(1, len(items) // 20) == 0 or i == len(items):
            print(f"  {label} {i}/{len(items)}  {time.time() - t0:.0f}s", flush=True)
    if pool: pool.close(); pool.join()
    return out

def common_args(ap):
    ap.add_argument("--tiles", help="comma list of tiles to process (testing), e.g. h25v06,h29v06")
    ap.add_argument("--years", help="comma list, default all configured years")
    ap.add_argument("--workers", type=int, default=8)
    return ap
def sel_tiles(args, all_tiles):
    if args.tiles: want = set(args.tiles.split(",")); return [t for t in all_tiles if t in want]
    return list(all_tiles)
def sel_years(args): return [int(y) for y in args.years.split(",")] if args.years else list(C.YEARS)

def trend_rgba(sen_rel):
    """(kept for compatibility) RGBA uint8 from relative Sen slope (%/yr); NaN -> transparent."""
    xs = [r[0] for r in C.TREND_RAMP]; out = np.zeros(sen_rel.shape + (4,), np.uint8)
    ok = np.isfinite(sen_rel)
    for k in range(3): out[..., k][ok] = np.interp(sen_rel[ok], xs, [r[1][k] for r in C.TREND_RAMP]).astype(np.uint8)
    out[..., 3][ok] = 255
    return out

def hex_rgb(h): return [int(h[i:i + 2], 16) for i in (1, 3, 5)]

def trend_class_codes(rel_cap, p, newly, breaks):
    """uint8 class code per pixel (see config.TREND_CLASSES). rel_cap = capped relative Sen slope, p = Mann-Kendall p, newly = 0/1.
    breaks = (b0, b1) Jenks breaks on the capped slope of significant increasing pixels."""
    code = np.zeros(rel_cap.shape, np.uint8); fin = np.isfinite(rel_cap) & np.isfinite(p)
    nl = np.nan_to_num(newly, nan=0.0) > 0.5
    strong = fin & (p < C.ALPHA); weak = fin & (p >= C.ALPHA) & (p < C.ALPHA_WEAK)
    inc, dec = rel_cap > 0, rel_cap < 0
    lvl = np.where(rel_cap < breaks[0], 0, np.where(rel_cap < breaks[1], 1, 2))          # 0 Low, 1 Mid, 2 High
    for m, base, dcode in ((strong, 2, 5), (weak, 6, 9)):
        for k in range(3): code[m & inc & ~nl & (lvl == k)] = base + k
        code[m & dec & ~nl] = dcode
    code[nl] = 1                                                                          # newly lit: own class, whatever p says
    return code

def trend_class_rgba(rel_cap, p, newly, breaks):
    code = trend_class_codes(rel_cap, p, newly, breaks); out = np.zeros(code.shape + (4,), np.uint8)
    for cl in C.TREND_CLASSES:
        m = code == cl["code"]; rgb = hex_rgb(cl["color"])
        for k in range(3): out[..., k][m] = rgb[k]
    out[..., 3][code > 0] = 255                                                           # everything else stays alpha 0 (transparent)
    return out

def mask_rgba(mask, hex_colour):
    out = np.zeros(mask.shape + (4,), np.uint8); rgb = hex_rgb(hex_colour)
    for k in range(3): out[..., k][mask] = rgb[k]
    out[..., 3][mask] = 255
    return out

def class_rgba(rad, breaks):
    out = np.zeros(rad.shape + (4,), np.uint8); ok = np.isfinite(rad)
    cls = np.where(rad < breaks[0], 0, np.where(rad < breaks[1], 1, 2))
    for c, hexc in enumerate(C.CLASS_COLORS):
        rgb = [int(hexc[i:i + 2], 16) for i in (1, 3, 5)]; m = ok & (cls == c)
        for k in range(3): out[..., k][m] = rgb[k]
    out[..., 3][ok] = 255
    return out

def rgba_profile():
    """4-band uint8 profile whose 4th band is flagged as ALPHA (without ALPHA=YES gdalbuildvrt/gdal2tiles ignore it and
    paint every covered pixel opaque - that was the 'black sheet over the basemap' bug)."""
    return tile_profile(4, "uint8", photometric="RGB", alpha="YES")
