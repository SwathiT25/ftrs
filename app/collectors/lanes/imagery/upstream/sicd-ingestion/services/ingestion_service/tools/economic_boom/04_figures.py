#!/usr/bin/env python3
"""Step 4: static figures from overviews (~3 km) + zoomed full-resolution hotspot insets.
  fig_asia_overview.png  Panel 1 Asia nighttime-light trend map (relative Sen slope, p<0.10, newly-lit pixels excluded)
                         | Panel 2 top-20 ADM1 by COMBINED rank (absolute + % growth) | Panel 3 class share by year
  fig_hotspots.png       6 hotspots x (first year classes | last year classes | trend), read from the FULL-resolution mosaics
Overview rasters are kept in WORK_DIR/overviews; full-resolution GeoTIFFs are untouched."""
import argparse, json
import numpy as np, rasterio, geopandas as gpd
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import ListedColormap, LinearSegmentedColormap, Normalize
import config as C, common as K

def ramp_cmap():
    xs = np.array([r[0] for r in C.TREND_RAMP], float); lo, hi = xs[0], xs[-1]
    return LinearSegmentedColormap.from_list("trend", [((x - lo) / (hi - lo), tuple(v / 255 for v in c)) for x, c in C.TREND_RAMP]), Normalize(lo, hi)

def trend_reader(t):
    """Capped relative slope for significant (p<ALPHA_WEAK) pixels that are not newly lit; NaN elsewhere."""
    with rasterio.open(K.trend_path(t)) as s: rel, p, nl = s.read(8), s.read(4), s.read(9)
    return np.where(np.isfinite(rel) & np.isfinite(p) & (p < C.ALPHA_WEAK) & ~(np.nan_to_num(nl) > 0.5), rel, np.nan)

def overview(tile_path_fn, band, dst, tiles, reader=None):
    """Block-average (OVERVIEW_PX x OVERVIEW_PX, NaN-aware) every tile into one small global-grid array; cached as .npz."""
    if dst.exists():
        z = np.load(dst); return z["a"], tuple(z["ext"])
    hv = [K.tile_hv(t) for t in tiles]; h0, h1 = min(h for h, v in hv), max(h for h, v in hv); v0, v1 = min(v for h, v in hv), max(v for h, v in hv)
    k = C.OVERVIEW_PX; m = C.TILE_PX // k
    out = np.full(((v1 - v0 + 1) * m, (h1 - h0 + 1) * m), np.nan, "float32")
    for t in tiles:
        p = tile_path_fn(t)
        if not p.exists(): continue
        if reader is not None: a = reader(t)
        else:
            with rasterio.open(p) as s: a = s.read(band)
        f = np.isfinite(a); cnt = f.reshape(m, k, m, k).sum((1, 3)); tot = np.where(f, a, 0).reshape(m, k, m, k).sum((1, 3))
        h, v = K.tile_hv(t); out[(v - v0) * m:(v - v0 + 1) * m, (h - h0) * m:(h - h0 + 1) * m] = np.where(cnt > 0, tot / np.maximum(cnt, 1), np.nan)
    ext = (-180 + 10 * h0, -180 + 10 * (h1 + 1), 90 - 10 * (v1 + 1), 90 - 10 * v0)      # left, right, bottom, top
    dst.parent.mkdir(parents=True, exist_ok=True); np.savez_compressed(dst, a=out, ext=np.array(ext)); return out, ext

def read_all(p):
    with rasterio.open(p) as s: return s.read(1), s.bounds

def main():
    ap = argparse.ArgumentParser(); ap.parse_args()
    S = json.loads((C.WEB_DIR / "summary.json").read_text()); y0, y1 = S["first_year"], S["last_year"]; br = S["jenks_breaks_nw"]
    ov = C.WORK_DIR / "overviews"; cm, nm = ramp_cmap()
    tmos = C.WORK_DIR / "trend" / "trend_mosaic.vrt"
    a0 = gpd.read_file(C.WORK_DIR / "boundaries" / "asia_adm0.gpkg")
    # ---------- overview figure ----------
    idx = json.loads((C.WORK_DIR / "zones" / "index.json").read_text())["tiles"]
    arr, ext = overview(K.trend_path, 8, ov / "trend_p10_cap_overview.npz", [t for t in idx if K.trend_path(t).exists()], reader=trend_reader)
    fig = plt.figure(figsize=(20, 11), facecolor="#0b1220")
    gs = fig.add_gridspec(2, 2, width_ratios=[1.55, 1], height_ratios=[1.15, 1], wspace=0.32, hspace=0.30)
    ax = fig.add_subplot(gs[:, 0]); ax.set_facecolor("#0b1220")
    a0.boundary.plot(ax=ax, color="#334155", linewidth=0.35)
    im = ax.imshow(np.ma.masked_invalid(arr), extent=[ext[0], ext[1], ext[2], ext[3]], cmap=cm, norm=nm, interpolation="nearest", zorder=3)
    ax.set_xlim(max(ext[0], 25), min(ext[1], 150)); ax.set_ylim(max(ext[2], -12), min(ext[3], 80)); ax.set_aspect("equal"); ax.tick_params(colors="#94a3b8")
    ax.set_title(f"Panel 1 · Nighttime-light growth {y0}-{y1}: relative Sen's slope (p<{C.ALPHA_WEAK:.2f}, capped ±{C.REL_CAP_PCT:.0f}%/yr, newly-lit pixels excluded)", color="#e2e8f0", fontsize=11, loc="left")
    cb = fig.colorbar(im, ax=ax, orientation="horizontal", fraction=0.035, pad=0.07); cb.set_label("% of mean radiance per year", color="#cbd5e1"); cb.ax.tick_params(colors="#94a3b8")
    # panel 2: combined ranking (average of absolute-growth rank and %-growth rank)
    ax2 = fig.add_subplot(gs[0, 1]); ax2.set_facecolor("#0f172a"); t = S["top_adm1"][::-1]
    cols = plt.cm.tab20(np.linspace(0, 1, 20)); ctry = {c: cols[i % 20] for i, c in enumerate(sorted({r["country"] for r in t}))}
    bars = ax2.barh([f'{r["name"]} ({r["iso3"]})' + (" ⚠" if r.get("low_base_growth") else "") for r in t], [r["sol_abs_change"] / 1e3 for r in t], color=[ctry[r["country"]] for r in t])
    for bar, r in zip(bars, t):
        ax2.text(bar.get_width(), bar.get_y() + bar.get_height() / 2, f' +{r["sol_pct_change"]:.0f}%', va="center", color="#cbd5e1", fontsize=7)
    ax2.set_title(f"Panel 2 · Top {len(t)} states/provinces by combined rank (abs + % growth of nighttime light {y0}-{y1})", color="#e2e8f0", fontsize=10, loc="left")
    ax2.tick_params(colors="#cbd5e1", labelsize=8); ax2.set_xlabel(f"Absolute change in sum of light (thousand nW/cm²/sr); label = % change; ⚠ = low-base (1st-yr mean < {C.LOW_BASE_MEAN_NW:.0f} nW)", color="#94a3b8", fontsize=7)
    ax2.margins(x=0.15)
    for sp in ax2.spines.values(): sp.set_color("#334155")
    # panel 3
    ax3 = fig.add_subplot(gs[1, 1]); ax3.set_facecolor("#0f172a"); yrs = [r["year"] for r in S["asia_totals"]]
    sh = np.array([r["share"] for r in S["asia_totals"]]).T; bot = np.zeros(len(yrs))
    for c in range(3): ax3.bar(yrs, sh[c], bottom=bot, color=S["class_colors"][c], label=f'{S["class_names"][c]}'); bot += sh[c]
    ax3.set_title(f"Panel 3 · Share of lit pixels by Jenks class (breaks {br[0]:.1f} / {br[1]:.1f} nW)", color="#e2e8f0", fontsize=11, loc="left")
    ax3.tick_params(colors="#cbd5e1"); ax3.set_ylabel("% of lit pixels", color="#94a3b8"); ax3.legend(facecolor="#0f172a", labelcolor="#e2e8f0", fontsize=8, loc="lower right")
    ax4 = ax3.twinx(); ax4.plot(yrs, [sum(r["sol"]) / 1e6 for r in S["asia_totals"]], color="white", marker="o"); ax4.set_ylabel("Sum of light (M nW/cm²/sr)", color="white"); ax4.tick_params(colors="white")
    for sp in ax3.spines.values(): sp.set_color("#334155")
    fig.suptitle("Economic Boom (Asia): nighttime-light growth", color="#e2e8f0", fontsize=15, y=0.97)
    fig.text(0.01, 0.005, f"Night-time lights are a proxy for economic activity, not a direct measure (electrification, recovery, lighting changes also raise them). Ranking: eligible regions only (>= {C.MIN_LIT_PX_FIRST_YEAR} lit px and 1st-yr light above the {C.RANK_MIN_START_PERCENTILE}th percentile).", color="#94a3b8", fontsize=8)
    fig.savefig(C.WEB_DIR / "fig_asia_overview.png", dpi=150, facecolor=fig.get_facecolor(), bbox_inches="tight"); plt.close(fig)
    print("wrote fig_asia_overview.png")
    # ---------- hotspots ----------
    ccm = ListedColormap(["#0b1220"] + list(S["class_colors"]))
    vrt0, vrt1 = (C.WORK_DIR / "clean" / f"clean_{y}.vrt" for y in (y0, y1))
    hs = list(C.HOTSPOTS.items()); fig, axs = plt.subplots(len(hs), 3, figsize=(13, 4.2 * len(hs)), facecolor="#0b1220")
    for r, (name, (w, s, e, n)) in enumerate(hs):
        for c, (src, band, kind, ttl) in enumerate([(vrt0, 1, "cls", str(y0)), (vrt1, 1, "cls", str(y1)), (tmos, 8, "trend", f"nighttime-light trend {y0}-{y1}")]):
            a = axs[r, c]; a.set_facecolor("#0b1220")
            try:
                with rasterio.open(src) as ds:
                    d = ds.read(band, window=ds.window(w, s, e, n), boundless=True, fill_value=np.nan).astype("float32")
                if kind == "cls":
                    z = np.where(np.isfinite(d), np.where(d < br[0], 1, np.where(d < br[1], 2, 3)), 0); a.imshow(z, cmap=ccm, vmin=0, vmax=3, interpolation="nearest")
                else:
                    with rasterio.open(src) as ds:
                        win = ds.window(w, s, e, n)
                        pv = ds.read(4, window=win, boundless=True, fill_value=np.nan).astype("float32"); nl = ds.read(9, window=win, boundless=True, fill_value=0).astype("float32")
                    keep = np.isfinite(d) & np.isfinite(pv) & (pv < C.ALPHA_WEAK) & ~(nl > 0.5)
                    a.imshow(np.ma.masked_invalid(np.where(keep, d, np.nan)), cmap=cm, norm=nm, interpolation="nearest")
                    a.imshow(np.ma.masked_where(~(nl > 0.5), np.ones_like(nl)), cmap=ListedColormap(["#a855f7"]), vmin=0, vmax=1, interpolation="nearest")   # newly lit
            except Exception as ex:
                a.text(0.5, 0.5, f"no data\n{str(ex)[:40]}", color="#94a3b8", ha="center", transform=a.transAxes)
            a.set_xticks([]); a.set_yticks([]); a.set_title(f"{name} · {ttl}", color="#e2e8f0", fontsize=10)
    fig.savefig(C.WEB_DIR / "fig_hotspots.png", dpi=110, facecolor=fig.get_facecolor(), bbox_inches="tight"); plt.close(fig)
    print("wrote fig_hotspots.png")

if __name__ == "__main__":
    main()
