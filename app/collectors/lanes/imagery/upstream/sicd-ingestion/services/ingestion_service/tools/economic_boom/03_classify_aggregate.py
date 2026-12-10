#!/usr/bin/env python3
"""Step 3: Jenks classes + country/state statistics + top-20 booming regions.

1. Jenks natural breaks (3 classes: Low/Mid/High) on log10(radiance) from a ~1M-pixel random sample PER YEAR, pooled over all years
   (one set of breaks so classes are comparable across years). Fisher-Jenks is solved exactly on a fine histogram of the sample.
2. Per tile (parallel) and per year: class counts, class area (km2), sum of light, valid pixels -> per ADM0 and ADM1 via np.bincount.
   Also from the trend tiles: mean relative Sen slope, share of pixels with a significant increase / decrease.
3. Ranking of nighttime-light growth (first -> last year). For every country / state: absolute change (sum of light, nW units) AND % change.
   Eligible = >= MIN_LIT_PX_FIRST_YEAR lit pixels in the first year AND first-year total light above the RANK_MIN_START_PERCENTILE-th
   percentile of all regions of that level (removes tiny dark regions that "grow" 900 %). Three top-20 lists: absolute, %, and combined
   (average of the absolute rank and the % rank = DEFAULT in the UI and figures). Regions whose first-year mean radiance is below
   LOW_BASE_MEAN_NW are flagged "low-base growth". Everything is saved to region_ranking.csv.
   `--rank-only` redoes step 3 from adm0_stats.csv / adm1_stats.csv without re-reading any raster.
Outputs (WEB_DIR): summary.json (UI + figures), adm0_stats.csv, adm1_stats.csv, region_ranking.csv, top20_{adm1,adm0}[_abs|_pct].csv
"""
import argparse, json
import numpy as np, pandas as pd, geopandas as gpd, rasterio
import config as C, common as K

def jenks3_hist(values, nbins=3000):
    """Exact Fisher-Jenks for 3 classes on a weighted histogram. Returns 2 break values (same units as `values`)."""
    lo, hi = float(values.min()), float(values.max())
    cnt, edges = np.histogram(values, bins=nbins, range=(lo, hi)); mid = (edges[:-1] + edges[1:]) / 2
    W = np.concatenate([[0], np.cumsum(cnt)]).astype(float); S1 = np.concatenate([[0], np.cumsum(cnt * mid)]); S2 = np.concatenate([[0], np.cumsum(cnt * mid ** 2)])
    def sse(a, b):  # bins a..b-1
        w = W[b] - W[a]; return np.where(w > 0, (S2[b] - S2[a]) - (S1[b] - S1[a]) ** 2 / np.maximum(w, 1), 0.0)
    best, bi, bj = np.inf, 0, 0
    for i in range(1, nbins - 1):
        j = np.arange(i + 1, nbins)
        tot = sse(0, i) + sse(i, j) + sse(j, nbins)
        k = int(np.argmin(tot))
        if tot[k] < best: best, bi, bj = float(tot[k]), i, int(j[k])
    return float(edges[bi]), float(edges[bj])

def sample_job(job):
    year, tile, p, seed = job
    with rasterio.open(K.clean_path(year, tile)) as s: r = s.read(1)
    r = r[np.isfinite(r)]
    if not len(r): return np.empty(0, "float32")
    return r[np.random.default_rng(seed).random(len(r)) < p]

_G = {}
def agg_job(tile):
    b0, b1 = _G["breaks"]; n0, n1 = _G["n0"], _G["n1"]; years = _G["years"]
    with rasterio.open(K.zones_path(tile)) as z: z0 = z.read(1).astype("int64"); z1 = z.read(2).astype("int64")
    area = np.broadcast_to(K.pixel_area_km2(tile), z0.shape)
    res = {"year": {}, "trend": None}
    for y in years:
        p = K.clean_path(y, tile)
        if not p.exists(): continue
        with rasterio.open(p) as s: rad, val = s.read(1), s.read(2)
        lit = np.isfinite(rad); cls = np.where(rad < b0, 0, np.where(rad < b1, 1, 2))
        d = {}
        for lvl, zz, n in (("adm0", z0, n0), ("adm1", z1, n1)):
            key = zz[lit] * 3 + cls[lit]; m = (n + 1) * 3
            d[lvl] = dict(px=np.bincount(key, minlength=m).reshape(-1, 3), sol=np.bincount(key, weights=rad[lit], minlength=m).reshape(-1, 3),
                          km2=np.bincount(key, weights=area[lit], minlength=m).reshape(-1, 3),
                          valid=np.bincount(zz[val > 0], minlength=n + 1))
        res["year"][y] = d
    tp = K.trend_path(tile)
    if tp.exists():
        with rasterio.open(tp) as s: rel, pv = s.read(2), s.read(4)
        ok = np.isfinite(rel); sig = ok & (pv < C.ALPHA)
        t = {}
        for lvl, zz, n in (("adm0", z0, n0), ("adm1", z1, n1)):
            t[lvl] = dict(rel_sum=np.bincount(zz[ok], weights=rel[ok], minlength=n + 1), rel_n=np.bincount(zz[ok], minlength=n + 1),
                          up=np.bincount(zz[sig & (rel > 0)], minlength=n + 1), down=np.bincount(zz[sig & (rel < 0)], minlength=n + 1))
        res["trend"] = t
    return res

def rank_level(df, y0, y1):
    """Adds absolute / % change, first-year mean radiance, eligibility, low-base flag and the three ranks to a region table."""
    df = df.copy(); a, b, n0 = df[f"sol_{y0}"], df[f"sol_{y1}"], df[f"lit_px_{y0}"]
    df["abs_change"] = b - a; df["pct_change"] = np.where(a > 0, (b - a) / a.where(a > 0, np.nan) * 100, np.nan)
    df["mean_rad_first_year"] = np.where(n0 > 0, a / n0.where(n0 > 0, np.nan), np.nan)
    thr = float(np.percentile(a[a > 0], C.RANK_MIN_START_PERCENTILE)) if (a > 0).any() else 0.0
    df["eligible"] = (n0 >= C.MIN_LIT_PX_FIRST_YEAR) & (a > thr) & df["pct_change"].notna()
    df["low_base_growth"] = (df["mean_rad_first_year"] < C.LOW_BASE_MEAN_NW) & (df["abs_change"] > 0)
    e = df["eligible"]
    df["rank_abs"] = np.nan; df["rank_pct"] = np.nan; df["rank_combined"] = np.nan; df["combined_score"] = np.nan
    df.loc[e, "rank_abs"] = df.loc[e, "abs_change"].rank(ascending=False, method="min")
    df.loc[e, "rank_pct"] = df.loc[e, "pct_change"].rank(ascending=False, method="min")
    df.loc[e, "combined_score"] = (df.loc[e, "rank_abs"] + df.loc[e, "rank_pct"]) / 2
    order = df[e].sort_values(["combined_score", "abs_change"], ascending=[True, False]).index
    df.loc[order, "rank_combined"] = np.arange(1, len(order) + 1)
    return df, thr

def apply_rankings(out, summary, y0, y1):
    """out = {'adm0': df, 'adm1': df}. Writes region_ranking.csv + top-20 CSVs and fills summary['rankings'|'top_adm*'|'ranking_rule']."""
    ranked, rules, allrows = {}, {}, []
    for lvl in ("adm1", "adm0"):
        df, thr = rank_level(out[lvl], y0, y1); ranked[lvl] = df; rules[lvl] = dict(min_first_year_total_light=thr, eligible_regions=int(df["eligible"].sum()), all_regions=int((df[f"sol_{y0}"] > 0).sum()))
        d = df.drop(columns=["bbox"], errors="ignore").copy(); d.insert(0, "level", lvl); allrows.append(d)
    lead = ["level", "id", "name", "country", "iso3", f"lit_px_{y0}", f"sol_{y0}", f"sol_{y1}", "mean_rad_first_year", "abs_change", "pct_change",
            "eligible", "low_base_growth", "rank_abs", "rank_pct", "rank_combined", "combined_score"]
    rr = pd.concat(allrows); rr = rr[lead + [c for c in rr.columns if c not in lead]]
    rr = rr.sort_values(["level", "rank_combined", "name"], na_position="last"); rr.to_csv(C.WEB_DIR / "region_ranking.csv", index=False)
    cols = ["id", "name", "country", "iso3", "bbox", f"sol_{y0}", f"sol_{y1}", "sol_pct_change", "sol_abs_change", "mean_sen_rel_pct", "share_sig_up", "share_sig_down",
            f"lit_px_{y0}", f"lit_px_{y1}", "mean_rad_first_year", "low_base_growth", "rank_abs", "rank_pct", "rank_combined", "combined_score"] + [f"share_{n.lower()}_{y}" for n in C.CLASS_NAMES for y in (y0, y1)]
    summary["rankings"] = {}
    for lvl in ("adm1", "adm0"):
        df = ranked[lvl]; e = df[df["eligible"]]; summary["rankings"][lvl] = {}
        for key, col, asc in (("combined", "rank_combined", True), ("abs", "rank_abs", True), ("pct", "rank_pct", True)):
            t = e.sort_values([col, "abs_change"], ascending=[asc, False]).head(C.TOP_N).copy(); t.insert(0, "rank", range(1, len(t) + 1))
            suffix = "" if key == "combined" else f"_{key}"
            t.drop(columns=["bbox"], errors="ignore").to_csv(C.WEB_DIR / f"top20_{lvl}{suffix}.csv", index=False)
            summary["rankings"][lvl][key] = json.loads(t[["rank"] + [c for c in cols if c in t.columns]].to_json(orient="records"))
        summary[f"top_{lvl}"] = summary["rankings"][lvl]["combined"]                   # default = combined ranking
    # compact full region table: lets the UI re-rank inside a focus area (e.g. India-Pakistan-China) and draw bboxes without more files
    summary["regions"] = {}
    for lvl in ("adm1", "adm0"):
        df = ranked[lvl]; df = df[df[f"sol_{y0}"] > 0]
        summary["regions"][lvl] = json.loads(df[["id", "name", "country", "iso3", "bbox", f"sol_{y0}", f"sol_{y1}", "abs_change", "pct_change", "mean_rad_first_year",
                                                 "eligible", "low_base_growth", f"lit_px_{y0}"]].rename(columns={f"sol_{y0}": "sol_first", f"sol_{y1}": "sol_last", f"lit_px_{y0}": "lit_px_first"}).to_json(orient="records"))
    summary["ranking_rule"] = dict(default="combined", min_lit_px_first_year=C.MIN_LIT_PX_FIRST_YEAR, min_start_percentile=C.RANK_MIN_START_PERCENTILE,
                                   low_base_mean_nw=C.LOW_BASE_MEAN_NW, levels=rules, first_year=y0, last_year=y1)
    for lvl in ("adm1", "adm0"):
        print(f"\nTOP {C.TOP_N} {lvl.upper()} by COMBINED rank  (eligible {rules[lvl]['eligible_regions']}/{rules[lvl]['all_regions']}; 1st-yr light > {rules[lvl]['min_first_year_total_light']:.0f})")
        for r in summary["rankings"][lvl]["combined"]:
            print(f"  {r['rank']:2d} {r['name'][:26]:26s} {r['country'][:18]:18s} abs {r['sol_abs_change']:12,.0f}  {r['sol_pct_change']:7.1f}%  (rank abs {int(r['rank_abs'])}, % {int(r['rank_pct'])}){'  LOW-BASE' if r.get('low_base_growth') else ''}")

def main():
    global _G
    ap = K.common_args(argparse.ArgumentParser()); ap.add_argument("--rank-only", action="store_true", help="redo only the ranking from adm0/adm1_stats.csv + summary.json")
    args = ap.parse_args()
    if args.rank_only:
        summary = json.loads((C.WEB_DIR / "summary.json").read_text()); y0, y1 = summary["first_year"], summary["last_year"]; out = {}
        for lvl in ("adm0", "adm1"):
            g = gpd.read_file(C.WORK_DIR / "boundaries" / f"asia_{lvl}.gpkg"); bb = {int(i): [round(v, 3) for v in geo.bounds] for i, geo in zip(g["id"], g.geometry)}
            d = pd.read_csv(C.WEB_DIR / f"{lvl}_stats.csv"); d["bbox"] = d["id"].map(bb); out[lvl] = d
        apply_rankings(out, summary, y0, y1); (C.WEB_DIR / "summary.json").write_text(json.dumps(summary, indent=1, default=float))
        print("\nwrote region_ranking.csv and updated summary.json (ranking only)"); return
    idx = json.loads((C.WORK_DIR / "zones" / "index.json").read_text())["tiles"]; tiles = K.sel_tiles(args, idx)
    years = K.sel_years(args); y0, y1 = years[0], years[-1]
    stats = pd.read_csv(C.WORK_DIR / "tile_stats.csv"); C.WEB_DIR.mkdir(parents=True, exist_ok=True)
    # ---- 1. Jenks ----
    chunks = []
    for y in years:
        st = stats[(stats.year == y) & stats.tile.isin(tiles)]; tot = max(int(st.lit_px.sum()), 1); p = min(1.0, C.JENKS_SAMPLE / tot)
        jobs = [(y, t, p, 1000 * y + i) for i, t in enumerate(st.tile) if K.clean_path(y, t).exists()]
        chunks += K.run_pool(sample_job, jobs, args.workers, f"sample {y}")
    samp = np.concatenate(chunks); lg = np.log10(samp.astype("float64"))
    lb0, lb1 = jenks3_hist(lg); breaks = (10 ** lb0, 10 ** lb1)
    print(f"\nJenks sample: {len(samp):,} px   breaks: Low < {breaks[0]:.2f} <= Mid < {breaks[1]:.2f} <= High  (nW/cm2/sr)")
    # ---- 2. aggregate ----
    a0 = gpd.read_file(C.WORK_DIR / "boundaries" / "asia_adm0.gpkg"); a1 = gpd.read_file(C.WORK_DIR / "boundaries" / "asia_adm1.gpkg")
    n0, n1 = int(a0["id"].max()), int(a1["id"].max())
    _G.update(breaks=breaks, n0=n0, n1=n1, years=years)
    import multiprocessing as mp
    ctx = mp.get_context("fork"); pool = ctx.Pool(args.workers)
    acc = {lvl: {y: dict(px=0, sol=0, km2=0, valid=0) for y in years} for lvl in ("adm0", "adm1")}
    tr = {lvl: dict(rel_sum=0, rel_n=0, up=0, down=0) for lvl in ("adm0", "adm1")}
    for k, r in enumerate(pool.imap_unordered(agg_job, tiles, chunksize=1), 1):
        for y, d in r["year"].items():
            for lvl in d:
                for f in d[lvl]: acc[lvl][y][f] = acc[lvl][y][f] + d[lvl][f]
        if r["trend"]:
            for lvl in r["trend"]:
                for f in r["trend"][lvl]: tr[lvl][f] = tr[lvl][f] + r["trend"][lvl][f]
        if k % 10 == 0 or k == len(tiles): print(f"  aggregate {k}/{len(tiles)}", flush=True)
    pool.close(); pool.join()
    # ---- tables ----
    out = {}
    for lvl, gdf in (("adm0", a0), ("adm1", a1)):
        rows = []
        for _, g in gdf.iterrows():
            i = int(g["id"]); b = g.geometry.bounds
            rec = dict(id=i, name=g["name"], country=g.get("country", g["name"]), iso3=g["iso3"], bbox=[round(v, 3) for v in b])
            for y in years:
                a = acc[lvl][y]; px = np.asarray(a["px"])[i] if np.ndim(a["px"]) else np.zeros(3)
                sol = np.asarray(a["sol"])[i] if np.ndim(a["sol"]) else np.zeros(3); km2 = np.asarray(a["km2"])[i] if np.ndim(a["km2"]) else np.zeros(3)
                tp = max(px.sum(), 1)
                rec.update({f"lit_px_{y}": int(px.sum()), f"sol_{y}": float(sol.sum()), f"lit_km2_{y}": float(km2.sum()),
                            f"valid_px_{y}": int(np.asarray(a["valid"])[i]) if np.ndim(a["valid"]) else 0})
                for c, nm in enumerate(C.CLASS_NAMES):
                    rec[f"share_{nm.lower()}_{y}"] = float(px[c] / tp * 100); rec[f"px_{nm.lower()}_{y}"] = int(px[c]); rec[f"sol_{nm.lower()}_{y}"] = float(sol[c])
            t = tr[lvl]
            n = float(np.asarray(t["rel_n"])[i]) if np.ndim(t["rel_n"]) else 0
            rec.update(mean_sen_rel_pct=float(np.asarray(t["rel_sum"])[i] / n) if n else None,
                       share_sig_up=float(np.asarray(t["up"])[i] / n * 100) if n else None, share_sig_down=float(np.asarray(t["down"])[i] / n * 100) if n else None)
            s0, s1 = rec[f"sol_{y0}"], rec[f"sol_{y1}"]
            rec["sol_pct_change"] = float((s1 - s0) / s0 * 100) if s0 > 0 else None
            rec["sol_abs_change"] = float(s1 - s0)
            rows.append(rec)
        df = pd.DataFrame(rows); df = df[df[[f"lit_px_{y}" for y in years]].sum(axis=1) > 0].copy()
        out[lvl] = df
        df.drop(columns=["bbox"]).to_csv(C.WEB_DIR / f"{lvl}_stats.csv", index=False)
    # Asia totals per year
    tot = []
    for y in years:
        px = sum(np.asarray(acc["adm0"][y]["px"]).sum(0) for _ in [0]); sol = np.asarray(acc["adm0"][y]["sol"]).sum(0); km2 = np.asarray(acc["adm0"][y]["km2"]).sum(0)
        tot.append(dict(year=y, px=[int(v) for v in px], sol=[float(v) for v in sol], km2=[float(v) for v in km2],
                        share=[float(v / max(px.sum(), 1) * 100) for v in px]))
    summary = dict(generated=pd.Timestamp.utcnow().isoformat(), product="VJ146A4 NearNadir_Composite_Snow_Free", years=years, first_year=y0, last_year=y1,
                   class_names=list(C.CLASS_NAMES), class_colors=list(C.CLASS_COLORS), jenks_breaks_nw=[breaks[0], breaks[1]], fixed_thresholds_nw=list(C.FIXED_THRESHOLDS),
                   jenks_sample_px=int(len(samp)), min_lit_px_first_year=C.MIN_LIT_PX_FIRST_YEAR, asia_totals=tot,
                   hotspots={k: list(v) for k, v in C.HOTSPOTS.items()}, n_tiles=len(tiles))
    apply_rankings(out, summary, y0, y1)
    (C.WEB_DIR / "summary.json").write_text(json.dumps(summary, indent=1, default=float))
    print("wrote", C.WEB_DIR / "summary.json")

if __name__ == "__main__":
    main()
