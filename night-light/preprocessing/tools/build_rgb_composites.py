#!/usr/bin/env python3
"""Build RGB temporal composites (change detection) from VIIRS DNB night data.

Per day: grid DNB radiance to ONE common AOI grid, cloud-mask with M-band M15
brightness temperature (fallback: CLDMSK), drop < 0.5 nW/cm2/sr, take log10.
Then Red/Green/Blue = earliest/middle/latest of three dates, with ONE global
stretch (2nd..99.5th percentile over all days) so every composite is comparable.

Inputs are NetCDF4 (.nc) VIIRS L1B files, e.g.
  dnb/NOAA21/<date>/VJ202DNB.A2026320.1400.021.*.nc   (+ geo/.../VJ203DNB...)
  mod/NOAA21/<date>/VJ202MOD.A2026320.1400.021.*.nc   (+ VJ203MOD if present)
The day is parsed from the filename token A<YYYY><DOY>.

Outputs (OUT_DIR, default ./data/rgb_composites):
  day_png/<date>.png           8-bit globally stretched log radiance (0 = masked)
  meta.json                    AOI, dates, cloud %, stretch, triplets (used by the UI)
  sliding/*.png, random/*.png  titled RGB composites + *_intensity.png heat maps
  contact_sheet_sliding.png, contact_sheet_random.png
  viewer.html                  self-contained slider / randomise viewer
  aligned_stack.tif            12-band GeoTIFF of log10 radiance (QGIS)

Gridding uses pyresample when installed, otherwise a numpy nearest-cell binning
(mean of all pixels falling into a grid cell). satpy is not required.
"""
from __future__ import annotations

import argparse
import base64
import glob
import io
import itertools
import json
import os
import random
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

# =============================== SETTINGS ====================================
# Everything you may want to change lives here (most also have CLI flags).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_ROOT = Path(os.environ.get(
    "VIIRS_RAW_ROOT",
    "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/raw"))
SATELLITE = "NOAA21"                       # folder name under dnb/, geo/, mod/, cloud/
OUT_DIR = PROJECT_ROOT / "data" / "rgb_composites"

AOI = dict(W=77.0, S=12.5, E=80.8, N=14.5)  # lon/lat box (Chennai–Bengaluru region)
GRID_RES_DEG = 0.0075                      # ~750 m, the native DNB resolution
N_DAYS = 12                                # use the latest N days that cover the AOI
DAYS = None                                # or an explicit list ["2026-11-04", ...]

MIN_RADIANCE_NW = 0.5                      # nW/cm2/sr; below -> NaN
M15_COLD_K = 270.0                         # M15 BT below this = cloud
CLOUD_FLAG_PCT = 50.0                      # flag/skip days with more cloud than this
MIN_COVERAGE_PCT = 40.0                    # sparse-night gate: % of AOI cells with ANY DNB pixel (before cloud masking)
MIN_GRANULES = 1                           # sparse-night gate: need at least this many granules touching the AOI (a single pass covers the small AOI with ~2)
N_RANDOM = 8                               # random triplets
SEED = 42
PCT_LO, PCT_HI = 2.0, 99.5                 # global stretch percentiles
# ============================================================================

KEY_RE = re.compile(r"\.A(\d{4})(\d{3})\.(\d{4})\.")
W_TO_NW = 1e9                              # W/cm2/sr -> nW/cm2/sr

LEGEND = [
    ("white/grey", "no change"),
    ("red", "bright only early"),
    ("blue", "bright only late"),
    ("yellow", "bright early + middle, then dark"),
    ("cyan", "dark early, then bright"),
    ("green/magenta", "temporary change in the middle"),
]


def log(msg: str) -> None:
    print(msg, flush=True)


# ------------------------------ file discovery ------------------------------
def parse_key(path: str):
    """'...A2026320.1400...' -> (date 'YYYY-MM-DD', 'HHMM')."""
    m = KEY_RE.search(os.path.basename(path))
    if not m:
        return None
    day = datetime(int(m.group(1)), 1, 1) + timedelta(days=int(m.group(2)) - 1)
    return day.strftime("%Y-%m-%d"), m.group(3)


def index_dir(pattern: str) -> dict:
    """{(date, hhmm): path} for all files matching a glob."""
    out = {}
    for p in sorted(glob.glob(pattern)):
        k = parse_key(p)
        if k:
            out[k] = p
    return out


def discover_granules(raw: Path, sat: str) -> dict:
    """{date: [granule dict]} where each granule lists DNB/GEO/MOD/CLD paths."""
    dnb = index_dir(str(raw / "dnb" / sat / "*" / "VJ[12]02DNB.*.nc"))
    geo = index_dir(str(raw / "geo" / sat / "*" / "VJ[12]03DNB.*.nc"))
    mod = index_dir(str(raw / "mod" / sat / "*" / "VJ[12]02MOD.*.nc"))
    mgeo = {**index_dir(str(raw / "geo" / sat / "*" / "VJ[12]03MOD.*.nc")),
            **index_dir(str(raw / "img_geo" / sat / "*" / "VJ[12]03MOD.*.nc"))}
    cld = index_dir(str(raw / "cloud" / sat / "*" / "CLDMSK_L2_VIIRS_*.nc"))
    days = defaultdict(list)
    for key, dpath in dnb.items():
        if key not in geo:
            log(f"  [skip] {os.path.basename(dpath)}: no matching VJ103DNB")
            continue
        days[key[0]].append(dict(key=key, dnb=dpath, geo=geo[key], mod=mod.get(key),
                                 mod_geo=mgeo.get(key), cld=cld.get(key)))
    return days


# ------------------------------- netCDF helpers -----------------------------
def read_var(ds, path: str) -> np.ndarray:
    """Read variable as float32 with fill values -> NaN (scale handled by netCDF4)."""
    v = ds[path]
    v.set_auto_maskandscale(True)
    a = v[:]
    if np.ma.isMaskedArray(a):
        a = a.astype("float32").filled(np.nan)
    return np.asarray(a, dtype="float32")


class Grid:
    """Regular lon/lat grid, row 0 = north edge."""

    def __init__(self, aoi: dict, res: float):
        self.W, self.S, self.E, self.N, self.res = aoi["W"], aoi["S"], aoi["E"], aoi["N"], res
        self.nx = int(round((self.E - self.W) / res))
        self.ny = int(round((self.N - self.S) / res))
        try:  # optional pyresample path, same grid definition
            from pyresample.geometry import AreaDefinition  # noqa: F401
            self.have_pyresample = True
        except Exception:
            self.have_pyresample = False

    def bin(self, lat, lon, val):
        """Mean of `val` per grid cell; NaN where no pixel fell in the cell."""
        ok = np.isfinite(lat) & np.isfinite(lon) & np.isfinite(val)
        ok &= (lon >= self.W) & (lon < self.E) & (lat > self.S) & (lat <= self.N)
        if not ok.any():
            return None, None
        ix = ((lon[ok] - self.W) / self.res).astype(np.int64)
        iy = ((self.N - lat[ok]) / self.res).astype(np.int64)
        flat = np.clip(iy, 0, self.ny - 1) * self.nx + np.clip(ix, 0, self.nx - 1)
        n = self.ny * self.nx
        s = np.bincount(flat, weights=val[ok].astype("float64"), minlength=n)
        c = np.bincount(flat, minlength=n)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.where(c > 0, s / c, np.nan).reshape(self.ny, self.nx)
        return mean.astype("float32"), c.reshape(self.ny, self.nx)


def merge_mean(acc_sum, acc_cnt, mean, cnt):
    """Accumulate per-granule cell means (weighted by pixel counts)."""
    m = np.isfinite(mean)
    acc_sum[m] += np.nan_to_num(mean[m]) * cnt[m]
    acc_cnt[m] += cnt[m]


# ----------------------------- per-day processing ---------------------------
def process_day(date: str, granules: list, grid: Grid):
    """Return (log10 radiance array with NaN, cloud % of observed cells, n_granules_used, coverage %).

    coverage % = share of AOI grid cells that received at least one DNB pixel, measured BEFORE cloud /
    low-radiance masking. It tells "the satellite barely saw the AOI" (sparse) apart from "it saw it but
    it was cloudy / dark".
    """
    import netCDF4 as nc
    shape = (grid.ny, grid.nx)
    r_sum, r_cnt = np.zeros(shape), np.zeros(shape)       # DNB radiance
    t_sum, t_cnt = np.zeros(shape), np.zeros(shape)       # M15 BT (or cloud flag)
    used, cloud_src = 0, set()
    for g in granules:
        try:
            with nc.Dataset(g["geo"]) as ds:
                lat = read_var(ds, "geolocation_data/latitude")
                lon = read_var(ds, "geolocation_data/longitude")
            # quick reject: granule footprint does not touch the AOI
            if not (np.nanmax(lon) >= grid.W and np.nanmin(lon) <= grid.E and
                    np.nanmax(lat) >= grid.S and np.nanmin(lat) <= grid.N):
                continue
            with nc.Dataset(g["dnb"]) as ds:
                rad = read_var(ds, "observation_data/DNB_observations") * W_TO_NW
            mean, cnt = grid.bin(lat, lon, rad)
            if mean is None:
                continue
            merge_mean(r_sum, r_cnt, mean, cnt)
            used += 1
            _add_cloud(g, grid, t_sum, t_cnt, cloud_src)
        except Exception as exc:  # corrupt / truncated file: keep going
            log(f"  [warn] {date} {g['key'][1]}: {type(exc).__name__}: {exc}")
    if used == 0:
        return None, None, 0, 0.0
    coverage = float(100.0 * (r_cnt > 0).mean())
    with np.errstate(invalid="ignore", divide="ignore"):
        rad = np.where(r_cnt > 0, r_sum / r_cnt, np.nan)
        tmean = np.where(t_cnt > 0, t_sum / t_cnt, np.nan)
    if "m15" in cloud_src:
        cloud = tmean < M15_COLD_K            # cold BT -> cloud
    else:
        cloud = tmean >= 0.5                  # mean cloud flag
    cloud &= np.isfinite(tmean)
    observed = np.isfinite(rad) | np.isfinite(tmean)
    cloud_pct = 100.0 * cloud.sum() / max(1, observed.sum())
    rad = np.where(cloud, np.nan, rad)        # cloudy + fill -> NaN
    rad = np.where(rad < MIN_RADIANCE_NW, np.nan, rad)
    return np.log10(rad).astype("float32"), float(cloud_pct), used, coverage


def _add_cloud(g, grid, t_sum, t_cnt, cloud_src):
    """Add M15 BT (preferred) or CLDMSK flags of one granule to the cloud accumulators."""
    import netCDF4 as nc
    # Geolocation for the M-band: VJ103MOD if present, else CLDMSK lat/lon
    # (CLDMSK is on the same 750 m swath grid as the M-bands).
    geo_src = g["mod_geo"] or g["cld"]
    if g["mod"] and geo_src:
        try:
            with nc.Dataset(g["mod"]) as ds:
                raw = ds["observation_data/M15"][:]
                lut = np.asarray(ds["observation_data/M15_brightness_temperature_lut"][:], "float32")
            with nc.Dataset(geo_src) as ds:
                lat = read_var(ds, "geolocation_data/latitude")
                lon = read_var(ds, "geolocation_data/longitude")
            if lat.shape == raw.shape:
                idx = np.ma.filled(raw, 65535).astype(np.int64)
                bt = np.where(idx < lut.size, lut[np.clip(idx, 0, lut.size - 1)], np.nan).astype("float32")
                bt[bt <= 0] = np.nan
                mean, cnt = grid.bin(lat, lon, bt)
                if mean is not None:
                    merge_mean(t_sum, t_cnt, mean, cnt)
                    cloud_src.add("m15")
                    return
        except Exception as exc:
            log(f"    [warn] M15 unreadable ({exc}); trying CLDMSK")
    if g["cld"]:
        try:
            with nc.Dataset(g["cld"]) as ds:
                lat = read_var(ds, "geolocation_data/latitude")
                lon = read_var(ds, "geolocation_data/longitude")
                m = np.ma.filled(ds["geophysical_data/Integer_Cloud_Mask"][:], 255).astype("float32")
            flag = np.where(m <= 1, 1.0, np.where(m <= 3, 0.0, np.nan)).astype("float32")  # 0/1 cloudy
            mean, cnt = grid.bin(lat, lon, flag)
            if mean is not None:
                merge_mean(t_sum, t_cnt, mean, cnt)
                cloud_src.add("cldmsk")
        except Exception as exc:
            log(f"    [warn] CLDMSK unreadable: {exc}")


# ------------------------------- per-day cache -------------------------------
def _day_signature(granules: list, grid: Grid) -> str:
    """Changes whenever the AOI/grid/thresholds change or any input granule is added, replaced or resized."""
    import hashlib
    h = hashlib.sha1()
    h.update(json.dumps([grid.W, grid.S, grid.E, grid.N, grid.res, MIN_RADIANCE_NW, M15_COLD_K], sort_keys=True).encode())
    for g in sorted(granules, key=lambda x: x["key"]):
        for k in ("dnb", "geo", "mod", "mod_geo", "cld"):
            pth = g.get(k)
            if pth:
                try:
                    st = os.stat(pth)
                    h.update(f"{k}|{os.path.basename(pth)}|{st.st_size}|{st.st_mtime_ns}".encode())
                except OSError:
                    h.update(f"{k}|{pth}|missing".encode())
            else:
                h.update(f"{k}|none".encode())
    return h.hexdigest()


def process_day_cached(date: str, granules: list, grid: Grid, cache_dir: Path, sat: str, use_cache: bool = True):
    """process_day() with an on-disk cache so a daily run only processes nights whose inputs changed."""
    sig = _day_signature(granules, grid)
    path = cache_dir / f"{sat}_{date}.npz"
    if use_cache and path.is_file():
        try:
            with np.load(path, allow_pickle=False) as z:
                if str(z["signature"]) == sig:
                    arr = z["arr"] if bool(z["has_arr"]) else None
                    log(f"  [cache] {date}: reusing processed day")
                    return arr, float(z["cloud_pct"]), int(z["used"]), float(z["coverage"])
        except Exception as exc:
            log(f"  [cache] {date}: unreadable ({exc}); recomputing")
    arr, cpct, used, cov = process_day(date, granules, grid)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp.npz")
        np.savez_compressed(tmp, signature=sig, has_arr=arr is not None,
                            arr=arr if arr is not None else np.zeros((1, 1), "float32"),
                            cloud_pct=cpct if cpct is not None else 0.0, used=used, coverage=cov)
        os.replace(tmp, path)
    except Exception as exc:
        log(f"  [warn] could not cache {date}: {exc}")
    return arr, cpct, used, cov


def sparse_reason(used: int, coverage: float, min_cov: float, min_gran: int):
    """None if the night is usable, otherwise a short human reason."""
    if used < min_gran:
        return f"only {used} granule(s) touch the AOI (< {min_gran})"
    if coverage < min_cov:
        return f"DNB covers only {coverage:.0f}% of the AOI (< {min_cov:.0f}%)"
    return None


# ------------------------------- compositing --------------------------------
def to_unit(a, lo, hi):
    """Global stretch -> 0..1 (NaN stays NaN)."""
    return np.clip((a - lo) / (hi - lo), 0, 1)


def make_rgb(stack, idx3, lo, hi):
    """(H,W,3) float RGB in 0..1 for dates idx3 = (R,G,B); NaN -> black."""
    rgb = np.stack([to_unit(stack[i], lo, hi) for i in idx3], axis=-1)
    valid = np.isfinite(rgb).any(axis=-1)
    return np.nan_to_num(rgb, nan=0.0), valid


def change_intensity(stack, idx3):
    """Per-pixel std of the three log-radiance values (NaN where any is missing)."""
    return np.nanstd(np.stack([stack[i] for i in idx3]), axis=0)


def sliding_triplets(n):
    return [(i, i + 1, i + 2) for i in range(n - 2)]


def random_triplets(n, k, seed):
    all_sets = list(itertools.combinations(range(n), 3))   # already sorted & unique
    rng = random.Random(seed)
    return sorted(rng.sample(all_sets, min(k, len(all_sets))))


# --------------------------------- plotting ---------------------------------
def draw_composite(ax, rgb, valid, grid, dates, title_extra=""):
    ax.set_facecolor("black")
    ax.imshow(rgb, extent=(grid.W, grid.E, grid.S, grid.N), interpolation="nearest")
    ax.set_title(f"R {dates[0]}  ·  G {dates[1]}  ·  B {dates[2]}{title_extra}", fontsize=9, color="w")
    ax.tick_params(colors="0.7", labelsize=7)
    for sp in ax.spines.values():
        sp.set_color("0.4")


def save_composite_png(path, rgb, valid, grid, dates):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    fig, ax = plt.subplots(figsize=(9, 6.4), facecolor="#111")
    draw_composite(ax, rgb, valid, grid, dates)
    ax.set_xlabel("longitude", color="0.7", fontsize=8)
    ax.set_ylabel("latitude", color="0.7", fontsize=8)
    swatch = {"white/grey": "#dddddd", "red": "#ff3030", "blue": "#3a6bff", "yellow": "#ffe14a",
              "cyan": "#35e6e6", "green/magenta": "#6fe36f"}
    handles = [Patch(facecolor=swatch[c], edgecolor="none", label=f"{c} = {t}") for c, t in LEGEND]
    leg = ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.09), ncol=2,
                    fontsize=7, frameon=False)
    for t in leg.get_texts():
        t.set_color("0.85")
    fig.tight_layout()
    fig.savefig(path, dpi=130, facecolor=fig.get_facecolor())
    plt.close(fig)


def save_intensity_png(path, std, grid, dates, vmax):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cmap = plt.get_cmap("inferno").copy()
    cmap.set_bad("black")
    fig, ax = plt.subplots(figsize=(9, 6), facecolor="#111")
    ax.set_facecolor("black")
    im = ax.imshow(np.ma.masked_invalid(std), extent=(grid.W, grid.E, grid.S, grid.N),
                   cmap=cmap, vmin=0, vmax=vmax, interpolation="nearest")
    ax.set_title(f"Change intensity (std of log10 radiance) · {dates[0]} / {dates[1]} / {dates[2]}",
                 fontsize=9, color="w")
    ax.tick_params(colors="0.7", labelsize=7)
    cb = fig.colorbar(im, ax=ax, fraction=0.04)
    cb.ax.tick_params(colors="0.8", labelsize=7)
    cb.set_label("std (log10 nW/cm²/sr)", color="0.8", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=120, facecolor=fig.get_facecolor())
    plt.close(fig)


def save_contact_sheet(path, items, grid, title):
    """items: list of (rgb, valid, dates)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    if not items:
        return
    cols = min(4, len(items))
    rows = int(np.ceil(len(items) / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(4.2 * cols, 3.4 * rows), facecolor="#111", squeeze=False)
    for ax in axes.ravel():
        ax.axis("off")
    for ax, (rgb, valid, dates) in zip(axes.ravel(), items):
        ax.axis("on")
        draw_composite(ax, rgb, valid, grid, dates)
        ax.set_title(f"R {dates[0][5:]} · G {dates[1][5:]} · B {dates[2][5:]}", fontsize=8, color="w")
    fig.suptitle(title, color="w", fontsize=12)
    fig.tight_layout()
    fig.savefig(path, dpi=110, facecolor=fig.get_facecolor())
    plt.close(fig)


def day_png_bytes(a, lo, hi):
    """8-bit globally stretched PNG; 0 = masked, 1..255 = stretched value."""
    from PIL import Image
    u = to_unit(a, lo, hi)
    g8 = np.where(np.isfinite(u), 1 + np.round(u * 254), 0).astype("uint8")
    buf = io.BytesIO()
    Image.fromarray(g8, "L").save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ----------------------------------- HTML -----------------------------------
VIEWER_HTML = r"""<!doctype html><meta charset="utf-8"><title>RGB temporal composites</title>
<style>body{margin:0;background:#0b0d12;color:#dde;font:14px system-ui,sans-serif}
header{padding:10px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
canvas{display:block;margin:0 auto;max-width:96vw;image-rendering:pixelated;background:#000;border:1px solid #333}
input[type=range]{width:260px}button{background:#243;color:#dfe;border:1px solid #476;padding:6px 12px;border-radius:6px;cursor:pointer}
.r{color:#ff5555}.g{color:#55dd66}.b{color:#6f8cff}#legend{padding:8px 16px;font-size:12px;color:#aab}
#days span{display:inline-block;margin:2px;padding:2px 6px;border-radius:4px;background:#1b2230;font-size:11px}
#days .cloudy{background:#4a2020}</style>
<header><button id=prev>◀</button><input id=sl type=range min=0 max=0 value=0><button id=next>▶</button>
<button id=rnd>🎲 randomise</button><b id=ttl></b></header>
<canvas id=cv></canvas><div id=legend></div><div id=days style="padding:0 16px 16px"></div>
<script>
const META=__META__, IMGS=__IMGS__;
const W=META.nx,H=META.ny,cv=document.getElementById('cv');cv.width=W;cv.height=H;
const ctx=cv.getContext('2d'),data=[];let loaded=0;
const off=document.createElement('canvas');off.width=W;off.height=H;const oc=off.getContext('2d');
IMGS.forEach((u,i)=>{const im=new Image();im.onload=()=>{oc.clearRect(0,0,W,H);oc.drawImage(im,0,0);
 const d=oc.getImageData(0,0,W,H).data,a=new Uint8Array(W*H);for(let p=0;p<W*H;p++)a[p]=d[p*4];
 data[i]=a;if(++loaded==IMGS.length)show(0)};im.src='data:image/png;base64,'+u});
const sl=META.sliding;sl_el=document.getElementById('sl');sl_el.max=sl.length-1;
function draw(t){const o=ctx.createImageData(W,H),a=data[t[0]],b=data[t[1]],c=data[t[2]];
 for(let p=0;p<W*H;p++){o.data[p*4]=a[p];o.data[p*4+1]=b[p];o.data[p*4+2]=c[p];o.data[p*4+3]=255}
 ctx.putImageData(o,0,0);const d=t.map(i=>META.days[i].date);
 document.getElementById('ttl').innerHTML=`<span class=r>R ${d[0]}</span> · <span class=g>G ${d[1]}</span> · <span class=b>B ${d[2]}</span>`}
function show(i){sl_el.value=i;draw(sl[i])}
sl_el.oninput=()=>show(+sl_el.value);
prev.onclick=()=>show((+sl_el.value+sl.length-1)%sl.length);next.onclick=()=>show((+sl_el.value+1)%sl.length);
rnd.onclick=()=>{const n=META.days.length,s=new Set();while(s.size<3)s.add(Math.floor(Math.random()*n));draw([...s].sort((x,y)=>x-y))};
legend.innerHTML=META.legend.map(l=>`<div><b>${l[0]}</b> = ${l[1]}</div>`).join('');
days.innerHTML=META.days.map(d=>`<span class="${d.cloud_pct>META.cloud_flag_pct?'cloudy':''}">${d.date} · ${d.cloud_pct.toFixed(0)}% cloud</span>`).join('');
</script>"""


def write_viewer(path, meta, day_bytes):
    imgs = [base64.b64encode(b).decode() for b in day_bytes]
    html = VIEWER_HTML.replace("__META__", json.dumps(meta)).replace("__IMGS__", json.dumps(imgs))
    Path(path).write_text(html, encoding="utf-8")


# ------------------------------------ main ----------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw-root", type=Path, default=RAW_ROOT)
    ap.add_argument("--satellite", default=SATELLITE)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--aoi", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    ap.add_argument("--res", type=float, default=GRID_RES_DEG, help="grid cell size in degrees")
    ap.add_argument("--days", nargs="+", default=DAYS, help="explicit YYYY-MM-DD list")
    ap.add_argument("--n-days", type=int, default=N_DAYS)
    ap.add_argument("--n-random", type=int, default=N_RANDOM)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--cloud-threshold", type=float, default=CLOUD_FLAG_PCT)
    ap.add_argument("--skip-cloudy", action="store_true", help="drop days above the cloud threshold")
    ap.add_argument("--min-coverage", type=float, default=MIN_COVERAGE_PCT,
                    help="sparse-night gate: min %% of AOI cells with any DNB pixel (default %(default)s)")
    ap.add_argument("--min-granules", type=int, default=MIN_GRANULES,
                    help="sparse-night gate: min granules touching the AOI (default %(default)s)")
    ap.add_argument("--keep-sparse", action="store_true", help="do not exclude sparse nights (old behaviour)")
    ap.add_argument("--no-cache", action="store_true", help="ignore/rebuild the per-day cache")
    ap.add_argument("--process-only", action="store_true",
                    help="process + cache the selected day(s), print the table, then stop (no composites; use to test one date)")
    args = ap.parse_args()

    aoi = dict(zip("WSEN", args.aoi)) if args.aoi else AOI
    grid = Grid(aoi, args.res)
    out = args.out
    for sub in ("sliding", "random", "day_png"):
        (out / sub).mkdir(parents=True, exist_ok=True)

    # ---- 1. discover + sort days chronologically (date comes from the filename)
    log(f"Scanning {args.raw_root} ({args.satellite}) …")
    by_day = discover_granules(args.raw_root, args.satellite)
    if not by_day:
        log("ERROR: no DNB granules found. Check --raw-root / --satellite.")
        return 1
    dates = sorted(by_day)
    if args.days:
        missing = [d for d in args.days if d not in by_day]
        if missing:
            log(f"  [warn] requested days without files: {missing}")
        dates = sorted(d for d in args.days if d in by_day)
    log(f"  {len(dates)} candidate days: {dates[0]} … {dates[-1]}")

    # ---- 2. per-day preprocessing (walk newest -> oldest until we have N days
    #         that really cover the AOI, then restore chronological order)
    results = {}
    excluded = []          # nights that were processed but are too sparse to compare
    seen_stats = {}        # every processed night, for the table
    cache_dir = out / "cache"
    for d in (dates if args.days else reversed(dates)):
        if len(results) >= args.n_days and not args.days:
            break
        log(f"Processing {d}  ({len(by_day[d])} granules)")
        arr, cpct, used, cov = process_day_cached(d, by_day[d], grid, cache_dir, args.satellite,
                                                  use_cache=not args.no_cache)
        if arr is None:
            log(f"  [skip] {d}: no granule covers the AOI")
            excluded.append(dict(date=d, reason="no granule covers the AOI", granules=0, coverage_pct=0.0))
            seen_stats[d] = (None, 0.0, 0, 0.0)
            continue
        seen_stats[d] = (arr, cpct, used, cov)
        why = None if args.keep_sparse else sparse_reason(used, cov, args.min_coverage, args.min_granules)
        if why:
            log(f"  [sparse] {d}: {why} -> excluded from composites")
            excluded.append(dict(date=d, reason=why, granules=used, coverage_pct=round(cov, 2)))
            continue
        results[d] = (arr, cpct, used, cov)
    if args.process_only:
        log("\nDate        granules  coverage %  cloud %   status")
        log("-" * 56)
        for d in sorted(seen_stats):
            arr, cpct, used, cov = seen_stats[d]
            why = next((e["reason"] for e in excluded if e["date"] == d), None)
            log(f"{d}  {used:8d}  {cov:9.1f}  {(cpct or 0):7.1f}   {'EXCLUDED: ' + why if why else 'ok'}")
        log("\n[process-only] done (day cache updated, no composites written).")
        return 0
    if len(results) < 3:
        log(f"ERROR: need at least 3 usable days, found {len(results)}.")
        return 1
    all_dates = sorted(results)

    # ---- 3. cloud table + optional skipping
    log("\nDate        granules  coverage %  cloud %   valid DNB %   flag")
    log("-" * 66)
    days_meta = []
    for d in all_dates:
        arr, cpct, used, cov = results[d]
        valid = 100.0 * np.isfinite(arr).mean()
        flag = "CLOUDY >%d%%" % args.cloud_threshold if cpct > args.cloud_threshold else ""
        log(f"{d}  {used:8d}  {cov:9.1f}  {cpct:7.1f}  {valid:11.1f}   {flag}")
        days_meta.append(dict(date=d, granules=used, cloud_pct=round(cpct, 2),
                              valid_pct=round(valid, 2), coverage_pct=round(cov, 2), cloudy=bool(flag)))
    if excluded:
        log("\nExcluded (sparse) nights: " + "; ".join(f"{e['date']} ({e['reason']})" for e in excluded))
    kept = [m["date"] for m in days_meta if not (args.skip_cloudy and m["cloudy"])]
    if args.skip_cloudy and len(kept) < len(all_dates):
        log(f"\n--skip-cloudy: dropped {[d for d in all_dates if d not in kept]}")
    if len(kept) < 3:
        log("ERROR: fewer than 3 days remain after cloud filtering.")
        return 1
    stack_dates = kept
    stack = np.stack([results[d][0] for d in stack_dates])
    days_meta = [m for m in days_meta if m["date"] in stack_dates]

    # ---- 4. ONE global stretch for every channel of every composite
    finite = stack[np.isfinite(stack)]
    if finite.size == 0:
        log("ERROR: no valid pixels after masking.")
        return 1
    lo, hi = (float(x) for x in np.percentile(finite, [PCT_LO, PCT_HI]))
    if hi <= lo:
        hi = lo + 1e-3
    log(f"\nGlobal stretch (log10 nW/cm²/sr): {lo:.3f} … {hi:.3f}  "
        f"(= {10**lo:.2f} … {10**hi:.1f} nW/cm²/sr)")

    # ---- 5. composites
    sliding = sliding_triplets(len(stack_dates))
    rnd = random_triplets(len(stack_dates), args.n_random, args.seed)
    std_max = float(np.nanpercentile(
        np.concatenate([change_intensity(stack, t)[np.isfinite(change_intensity(stack, t))]
                        for t in sliding + rnd]), 99)) or 1.0
    sheets = {"sliding": [], "random": []}
    n_png = 0
    for kind, triplets in (("sliding", sliding), ("random", rnd)):
        for t in triplets:
            ds = [stack_dates[i] for i in t]
            rgb, valid = make_rgb(stack, t, lo, hi)
            stem = f"{kind}_{ds[0]}_{ds[1]}_{ds[2]}"
            save_composite_png(out / kind / f"{stem}.png", rgb, valid, grid, ds)
            save_intensity_png(out / kind / f"{stem}_intensity.png", change_intensity(stack, t), grid, ds, std_max)
            sheets[kind].append((rgb, valid, ds))
            n_png += 2
    save_contact_sheet(out / "contact_sheet_sliding.png", sheets["sliding"], grid, "Sliding-window RGB composites")
    save_contact_sheet(out / "contact_sheet_random.png", sheets["random"], grid, f"Random RGB composites (seed {args.seed})")

    # ---- 6. per-day PNGs + meta.json (consumed by the web UI) + HTML viewer
    day_bytes = []
    for d, a in zip(stack_dates, stack):
        b = day_png_bytes(a, lo, hi)
        (out / "day_png" / f"{d}.png").write_bytes(b)
        day_bytes.append(b)
    meta = dict(
        satellite=args.satellite, aoi=aoi, bounds=[[aoi["S"], aoi["W"]], [aoi["N"], aoi["E"]]],
        nx=grid.nx, ny=grid.ny, res_deg=grid.res, days=days_meta,
        stretch=dict(lo=lo, hi=hi, pct=[PCT_LO, PCT_HI]), std_max=std_max,
        cloud_flag_pct=args.cloud_threshold, min_radiance_nw=MIN_RADIANCE_NW, m15_cold_k=M15_COLD_K,
        sliding=[list(t) for t in sliding], random=[list(t) for t in rnd], seed=args.seed,
        legend=LEGEND, generated=datetime.utcnow().isoformat(timespec="seconds") + "Z",
        excluded=excluded, min_coverage_pct=args.min_coverage, min_granules=args.min_granules,
    )
    (out / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    write_viewer(out / "viewer.html", meta, day_bytes)

    # ---- 7. aligned GeoTIFF stack (log10 radiance, one band per day)
    try:
        import rasterio
        from rasterio.transform import from_origin
        with rasterio.open(out / "aligned_stack.tif", "w", driver="GTiff", height=grid.ny, width=grid.nx,
                           count=len(stack_dates), dtype="float32", crs="EPSG:4326", nodata=np.nan,
                           transform=from_origin(grid.W, grid.N, grid.res, grid.res), compress="deflate") as dst:
            for i, (d, a) in enumerate(zip(stack_dates, stack), start=1):
                dst.write(a, i)
                dst.set_band_description(i, f"log10 radiance {d}")
    except Exception as exc:
        log(f"[warn] GeoTIFF not written: {exc}")

    # ---- 8. summary
    log("\n=== SUMMARY ===")
    log(f"AOI W{aoi['W']} S{aoi['S']} E{aoi['E']} N{aoi['N']}  grid {grid.nx}×{grid.ny} @ {grid.res}°")
    log(f"Days used ({len(stack_dates)}): {', '.join(stack_dates)}")
    if excluded:
        log(f"Excluded sparse    : {', '.join(e['date'] for e in excluded)}")
    log(f"Sliding composites : {len(sliding)}  -> {out/'sliding'}")
    log(f"Random composites  : {len(rnd)} (seed {args.seed})  -> {out/'random'}")
    log(f"PNG files          : {n_png} (RGB + intensity) + 2 contact sheets")
    log(f"Viewer             : {out/'viewer.html'}")
    log(f"GeoTIFF stack      : {out/'aligned_stack.tif'}")
    log(f"Web UI metadata    : {out/'meta.json'}  (open the RGB tab in the NightLight UI)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
