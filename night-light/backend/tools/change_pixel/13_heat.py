#!/usr/bin/env python3
"""BBOX heat-map change detection (USER SPEC). Everything is computed inside the selected BBOX (radius 5..50 km around the monitored site) only.
 1  Per night: cloud share of the box (confident cloud only, Step 3 mask). Mostly cloudy nights are ELIMINATED with a message:  >= 50 % "Fully cloudy", 10-50 % "Partly cloudy - not used"
    (also: swath does not cover the box; cloud mask missing).  USABLE night = swath covers the box and at most HEAT_CLEAR_MAX of it is cloud.
 2  Heat map of every usable night: every clear pixel's radiance (nW), fixed colour scale taken from the FIRST usable night of the box:
    black = no intensity (< 0.5 nW), green = low, yellow = average (mean of the lit pixels), red = peak (>= 95th percentile; colour saturates at the 99th). Cloud / unobserved pixels are transparent (gray in the page).
 3  Peak intensity of every night is stored (peak_table -> dashboard table): peak nW + where, mean, lit pixels, red pixels, cloud %, status.
 4  FLAG: if the whole box is much brighter than the other usable nights (mean >= 2x median) the date is flagged and the quality mask + cloud mask are summarised in the flag
    (cloud, probably-cloudy, quality-flagged, twilight, moon). Flagged nights are not used as 'before' and give no alerts.
 5  CHANGE = AFTER minus BEFORE: each usable, unflagged night minus the previous one. A global offset (median of the differences = moonlight/haze) is removed, noise = robust sigma of the differences.
    Alerts:  NEW PEAK LIGHT (pixels now in the red class, were not red anywhere in their 3x3 neighbourhood, rise >= max(2 nW, 4 sigma))  |  NEW LIGHT (was black, now >= threshold, not red)  |  LOST LIGHT (was yellow/red, now black/green, drop >= threshold)
             |  PATTERN CHANGE (correlation of before/after < 0.6, or lit area changed > 50 %; the peak shift is reported).
Output: outputs/change_pixel/heat/<region>_r<R>.json , heat/<region>/r<R>/<night>.png (box crop, 1 px = 1 cell) , region_alerts.json (the page's dashboard feed, radius 20).
Usage: python 13_heat.py [--regions ...]"""
import argparse, glob, json, os
import numpy as np, pandas as pd
from PIL import Image
from scipy import ndimage
import config as C, common as K

def clean(o):
    if isinstance(o, dict): return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)): return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)): return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.integer): return int(o)
    if isinstance(o, np.bool_): return bool(o)
    return o

ST = np.ones((3, 3), bool); SATN = {1: "NOAA-20", 2: "NOAA-21"}
GREEN, YELLOW, RED = np.array([0, 230, 118]), np.array([255, 234, 0]), np.array([255, 23, 68])      # vivid

_MAN = None
def cloud_sources(night, sats, lat, lon):
    """name(s) of the CLDMSK granule(s) that cover the site on that night (from data/manifest.csv)"""
    global _MAN
    if _MAN is None: _MAN = pd.read_csv(C.PROJECT / "data" / "manifest.csv", dtype=str)
    out = []
    for sat in sats:
        m = _MAN[(_MAN["date"] == night) & (_MAN["satellite"] == sat.replace("-", "").lower())]
        for _, r in m.iterrows():
            try: ok = float(r["s_coord"]) <= lat <= float(r["n_coord"]) and float(r["w_coord"]) <= lon <= float(r["e_coord"])
            except Exception: ok = False
            if ok and isinstance(r["cld_path"], str) and r["cld_path"]: out.append(os.path.basename(r["cld_path"]))
    return out

def load_region(region):
    g = json.loads((K.grid_dir(region) / "grid.json").read_text()); out = []
    ql = pd.read_csv(C.WORK_DIR / "quality" / "quality_log.csv"); ql = ql[ql.which == "MERGED"]; ql = ql[ql.region.map(K.tag) == region].set_index("night")
    for f in sorted(glob.glob(str(K.grid_dir(region) / "*_MERGED.tif"))):
        n = os.path.basename(f)[:10]
        which = "MERGED"
        try: G = K.read_layers(f); Q = K.read_layers(K.quality_path(region, n, "MERGED")); M = K.read_layers(K.mask_path(region, n, "MERGED"))
        except Exception: continue
        vv = np.nan_to_num(G["valid"]) > 0
        if vv.any() and np.nan_to_num(M["cloud_unknown"])[vv].mean() > C.HEAT_MAX_UNKNOWN:          # one satellite has no cloud mask this night (e.g. NOAA-21, 1-3 Nov): use the satellite whose cloud mask exists
            best = None
            for sat in K.SATS:
                try: G2 = K.read_layers(K.grid_path(region, n, sat)); M2 = K.read_layers(K.mask_path(region, n, sat)); Q2 = K.read_layers(K.quality_path(region, n, sat))
                except Exception: continue
                v2 = np.nan_to_num(G2["valid"]) > 0
                if v2.sum() < 0.6 * vv.sum(): continue
                u2 = float(np.nan_to_num(M2["cloud_unknown"])[v2].mean())
                if u2 <= C.HEAT_MAX_UNKNOWN and (best is None or u2 < best[0]): best = (u2, sat, G2, Q2, M2)
            if best: _, which, G, Q, M = best
        nz = lambda a: np.nan_to_num(a, nan=0.0)
        obs = (nz(G["valid"]) > 0) & (nz(Q["night_ok"]) > 0) & (nz(Q["flagged"]) == 0)
        _sats = sorted({SATN[int(v)] for v in np.unique(G["sat"][np.isfinite(G["sat"])]) if int(v) in SATN}) if which == "MERGED" else [SATN[K.SATS[which]]]
        out.append(dict(night=n, lat0=g["lat0"], lon0=g["lon0"], src=cloud_sources(n, _sats, g["lat0"], g["lon0"]), rad=G["rad"], obs=obs, cloud=nz(M["cloud_mask"]) > 0, core=nz(M["cloudy"]) > 0, cfrac=nz(M["cloud_frac"]), unk=nz(M["cloud_unknown"]) > 0, prob=nz(M["cloud_prob"]), thermal=nz(M["thermal"]) > 0, flagged=nz(Q["flagged"]) > 0, twi=nz(Q["twilight"]) > 0,
                        valid=nz(G["valid"]) > 0, sats=sorted({SATN[int(v)] for v in np.unique(G["sat"][np.isfinite(G["sat"])]) if int(v) in SATN}) if which == "MERGED" else [SATN[K.SATS[which]]],
                        moon=float(ql.loc[n, "moon_illum_pct"]) if n in ql.index else None, moon_el=float(ql.loc[n, "moon_elev_deg"]) if n in ql.index else None))
    return g, out

def color(v, st):
    """RGBA for radiance v (nW): black below the no-light level, green -> yellow (median) -> red (99th) in log space."""
    lo, mid, hi = np.log(st["lo"]), np.log(st["mid"]), np.log(st["p99"]); lv = np.log(np.clip(v, st["lo"], None))
    a = np.clip((lv - lo) / max(mid - lo, 1e-6), 0, 1)[..., None]; b = np.clip((lv - mid) / max(hi - mid, 1e-6), 0, 1)[..., None]
    rgb = np.where(lv[..., None] < mid, GREEN + (YELLOW - GREEN) * a, YELLOW + (RED - YELLOW) * b)
    out = np.zeros(v.shape + (4,), np.uint8); out[..., :3] = rgb.astype(np.uint8); out[..., 3] = 255
    out[v < st["lo"]] = (0, 0, 0, 255); return out

def klass(v, st): return np.where(v < st["lo"], 0, np.where(v < st["mid"], 1, np.where(v < st["p95"], 2, 3)))     # 0 black, 1 green low, 2 yellow average, 3 red peak

def run(region, R, g, nights, mon, with_alerts=True):
    ckm = K.cell_area_km2(g); cell = ckm ** 0.5; H, W = g["nrow"], g["ncol"]; cy, cx = int(round(H / 2)), int(round(W / 2)); half = max(2, int(round(min(C.CONTEXT_HALF_KM if R == "aoi" else R, C.CONTEXT_HALF_KM) / cell)))
    y0, y1, x0, x1 = max(0, cy - half), min(H, cy + half), max(0, cx - half), min(W, cx + half); sl = (slice(y0, y1), slice(x0, x1)); ncell = (y1 - y0) * (x1 - x0)
    aoi = C.aoi_info(region) if R == "aoi" else None          # a user-drawn AOI: its bounding rows / columns and its exact outline instead of a centred square
    Rl = "aoi" if aoi else f"r{int(R)}"; inside = np.ones((y1 - y0, x1 - x0), bool)
    if aoi:
        from matplotlib.path import Path as _P
        s_, w_, n_, e_ = aoi["bounds"]
        y0, y1 = max(0, int(np.floor((g["north"] - n_) / g["dlat"]))), min(H, int(np.ceil((g["north"] - s_) / g["dlat"])))
        x0, x1 = max(0, int(np.floor((w_ - g["west"]) / g["dlon"]))), min(W, int(np.ceil((e_ - g["west"]) / g["dlon"])))
        sl = (slice(y0, y1), slice(x0, x1)); rr_, cc_ = np.mgrid[y0:y1, x0:x1]
        la_ = g["north"] - (rr_ + 0.5) * g["dlat"]; lo_ = g["west"] + (cc_ + 0.5) * g["dlon"]
        inside = _P([(p[1], p[0]) for p in aoi["polygon"]]).contains_points(np.c_[lo_.ravel(), la_.ravel()]).reshape(la_.shape); ncell = max(int(inside.sum()), 1)
    latc = lambda r: g["north"] - (y0 + r + 0.5) * g["dlat"]; lonc = lambda c: g["west"] + (x0 + c + 0.5) * g["dlon"]
    rows = []; keep = {}
    for N in nights:
        V = N["obs"][sl] & inside; cl = N["cloud"][sl]; un = N["unk"][sl]; nv = int(V.sum()); cover = nv / ncell
        cfm = V & ~un; cloud = float(N["cfrac"][sl][cfm].mean()) if cfm.any() else 0.0; masked = float((V & cl & ~un).sum() / max(nv, 1)); unk = float((V & un).sum() / max(nv, 1)); P = V & ~cl      # cloud = share of CONFIDENT cloud pixels in the box; 'masked' also contains the 1-cell safety buffer around clouds
        r = dict(night=N["night"], cover_pct=round(100 * cover, 1), cloud_pct=round(100 * cloud, 1), masked_pct=round(100 * masked, 1), unknown_pct=round(100 * unk, 1), moon_pct=N["moon"], sats=N["sats"], cloud_source=N["src"], cloud_png=False, usable=False, flag=None, peak_nw=None, peak_lat=None, peak_lon=None, mean_nw=None, median_lit_nw=None, lit_px=None, red_px=None, p99_nw=None)
        if cover < C.HEAT_MIN_COVER: r.update(status="No coverage", message=f"The swath covers only {r['cover_pct']:.0f}% of the box (or it is twilight): not used.")
        elif unk > C.HEAT_MAX_UNKNOWN: r.update(status="No cloud mask", message=f"Cloud mask missing for {r['unknown_pct']:.0f}% of the box: cloud cannot be judged, not used.")
        elif cloud >= C.HEAT_FULL_CLOUD: r.update(status="Fully cloudy", message=f"Fully cloudy: {r['cloud_pct']:.0f}% of the box is confident cloud ({r['masked_pct']:.0f}% unusable with the safety buffer around clouds). Night eliminated.")
        elif cloud > C.HEAT_CLEAR_MAX: r.update(status="Partly cloudy", message=f"Partly cloudy: {r['cloud_pct']:.0f}% of the box is confident cloud (limit {100 * C.HEAT_CLEAR_MAX:.0f}%; {r['masked_pct']:.0f}% unusable with the safety buffer). Not used.")
        else:
            rad = N["rad"][sl]; v = rad[P & np.isfinite(rad)]
            if v.size < 50: r.update(status="No coverage", message="Too few observed pixels in the box."); rows.append(r); continue
            ia = np.nanargmax(np.where(P & np.isfinite(rad), rad, -np.inf)); pr, pc = np.unravel_index(ia, rad.shape)
            lit = v[v >= C.HEAT_NO_LIGHT_NW]
            r.update(usable=True, status="Clear", message=f"Clear: {r['cloud_pct']:.1f}% cloud.", peak_nw=round(float(v.max()), 2), peak_lat=round(float(latc(pr)), 5), peak_lon=round(float(lonc(pc)), 5), mean_nw=round(float(v.mean()), 3),
                     median_lit_nw=round(float(np.median(lit)), 2) if lit.size else None, lit_px=int(lit.size), p99_nw=round(float(np.percentile(lit, 99)), 2) if lit.size else None)
            keep[N["night"]] = dict(N=N, P=P, rad=np.where(P, rad, np.nan), pr=pr, pc=pc)
        rows.append(r)
    d0 = C.WEB_DIR / "heat" / region / Rl; d0.mkdir(parents=True, exist_ok=True)
    for r in rows:                                                    # cloud mask picture for the nights eliminated because of cloud: transparent white = cloud (confident cloud + 1-cell buffer)
        if r["status"] in ("Fully cloudy", "Partly cloudy"):
            N = next(x for x in nights if x["night"] == r["night"]); core, ring, V = N["core"][sl], N["cloud"][sl], N["obs"][sl] & inside
            im = np.zeros(core.shape + (4,), np.uint8); im[V & (ring | core)] = (255, 255, 255, 140);       # one style for every night: transparent white = cloud (confident cloud + its 1-cell buffer), clear cells fully transparent
            Image.fromarray(im, "RGBA").save(d0 / f"cloud_{r['night']}.png", optimize=True); r["cloud_png"] = True
    use = [r for r in rows if r["usable"]]
    # ---- flag very bright boxes (check quality + cloud masks) ----
    for r in use:
        oth = [x["mean_nw"] for x in use if x is not r]
        if oth and r["mean_nw"] >= C.HEAT_FLAG_X * np.median(oth) and r["mean_nw"] > 0.3:
            N = keep[r["night"]]["N"]; V = N["obs"][sl]; nvalid = max(int(N["valid"][sl].sum()), 1)
            r["flag"] = (f"Whole box is {r['mean_nw'] / max(np.median(oth), 1e-6):.1f}x brighter than the other clear nights ({r['mean_nw']:.2f} vs {np.median(oth):.2f} nW). Masks: confident cloud {r['cloud_pct']:.1f}%, probably-cloudy cells {100 * float(N['prob'][sl][V].mean()):.0f}%, "
                         f"quality-flagged {100 * float(N['flagged'][sl].sum() / nvalid):.0f}%, twilight {100 * float(N['twi'][sl].mean()):.0f}%, moon {r['moon_pct'] if r['moon_pct'] is not None else '?'}% lit"
                         f"{'' if N['moon_el'] is None else f', {N['moon_el']:.0f}° up'}. Likely moonlight / thin cloud / haze, not a real brightening.")
    # ---- stretch from the first usable night (fixed for the whole box) ----
    st = None
    if use:
        ref = keep[use[0]["night"]]; lit = ref["rad"][np.isfinite(ref["rad"]) & (ref["rad"] >= C.HEAT_NO_LIGHT_NW)]
        if lit.size >= 20: st = dict(lo=C.HEAT_NO_LIGHT_NW, mid=float(np.mean(lit)), p95=float(np.percentile(lit, 95)), p99=float(max(np.percentile(lit, 99), np.mean(lit) * 2)), ref_night=use[0]["night"])
        else: st = dict(lo=C.HEAT_NO_LIGHT_NW, mid=2.0, p95=6.0, p99=12.0, ref_night=use[0]["night"])
        st["p95"] = max(st["p95"], st["mid"] * 1.2)
    # ---- PNGs ----
    d = C.WEB_DIR / "heat" / region / Rl; d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("[0-9]*.png"): f.unlink()
    for r in use:
        k = keep[r["night"]]; im = color(np.where(np.isfinite(k["rad"]), k["rad"], 0), st); im[~np.isfinite(k["rad"])] = (0, 0, 0, 0)
        r["red_px"] = int(((klass(np.where(np.isfinite(k["rad"]), k["rad"], 0), st) == 3) & np.isfinite(k["rad"])).sum()); Image.fromarray(im, "RGBA").save(d / f"{r['night']}.png", optimize=True)
    # ---- CHANGE = after - before (previous usable, unflagged night) ----
    alerts = []; ok = [r for r in use if not r["flag"]] if with_alerts else []; seq = 0          # a draft AOI (not yet a monitor) gets no alerts
    from datetime import date as _d
    for ii, (a, b) in enumerate(zip(ok[:-1], ok[1:])):
        if (_d.fromisoformat(b["night"]) - _d.fromisoformat(a["night"])).days > C.HEAT_MAX_GAP_DAYS: continue          # 'before' too old (summer vs winter etc.): no comparison
        A, B = keep[a["night"]], keep[b["night"]]; both = np.isfinite(A["rad"]) & np.isfinite(B["rad"]); lit_e = both & ((A["rad"] >= st["lo"]) | (B["rad"] >= st["lo"]))
        if lit_e.sum() < 30: continue
        dd = np.where(both, B["rad"] - A["rad"], np.nan); off = float(np.nanmedian(dd[lit_e])); dp = dd - off; mm = np.clip((A['rad'] + B['rad']) / 2, 0, None) + 0.5; rel = dp / mm; srel = max(0.15, 1.4826 * float(np.nanmedian(np.abs(rel[lit_e] - np.nanmedian(rel[lit_e]))))); zz = dp / (srel * mm)     # a cell's night-to-night noise grows with its brightness: robust RELATIVE sigma of this box
        thr = C.HEAT_DIFF_MIN_NW; sig = np.abs(zz) >= C.HEAT_DIFF_SIGMA
        ca, cb = klass(np.where(both, A["rad"], 0), st), klass(np.where(both, B["rad"], 0), st); th = B["N"]["thermal"][sl] | A["N"]["thermal"][sl]
        # a light that only moved by one cell between nights (swath geometry / geolocation jitter) is not a change: the other night must be quiet in the whole 3x3 neighbourhood too
        ca3 = ndimage.maximum_filter(np.where(np.isfinite(A["rad"]), ca, 0), size=3); cb3 = ndimage.maximum_filter(np.where(np.isfinite(B["rad"]), cb, 0), size=3)
        specs = [("NEW PEAK LIGHT", both & ~th & (cb == 3) & (ca3 < 3) & (dp >= thr) & sig, "HIGH"), ("NEW LIGHT", both & ~th & (ca3 == 0) & (cb < 3) & (dp >= thr) & sig, "AVERAGE"), ("LOST LIGHT", both & ~th & (ca >= 2) & (cb3 <= 1) & (dp <= -thr) & sig, "AVERAGE")]
        for kind, m, level in specs:
            lab, n = ndimage.label(m, structure=ST)
            for l in range(1, n + 1):
                c = lab == l; ys, xs = np.nonzero(c); j = np.argmax(np.abs(dp[c])); pr_, pc_ = ys[j], xs[j]
                conf = "2+ pixels" if c.sum() >= C.HEAT_MIN_PX else "extreme single pixel"
                if c.sum() < C.HEAT_MIN_PX and not (abs(zz[pr_, pc_]) >= C.HEAT_SINGLE_Z and abs(dp[pr_, pc_]) >= C.HEAT_SINGLE_NW):
                    # a lone pixel is noise unless it PERSISTS: a real new light is still bright on the next clear night (same 3x3), a random fluctuation is not
                    if kind != "NEW PEAK LIGHT": continue
                    nx = ok[ii + 2] if ii + 2 < len(ok) and (_d.fromisoformat(ok[ii + 2]["night"]) - _d.fromisoformat(b["night"])).days <= C.HEAT_MAX_GAP_DAYS else None
                    if nx is None: conf = "pending: no clear night after it yet"
                    else:
                        rc = keep[nx["night"]]["rad"]; mx = float(ndimage.maximum_filter(np.where(np.isfinite(rc), rc, 0), size=3)[c].max())
                        if mx >= st["mid"] and mx >= float(A["rad"][c].max()) + 0.5 * float(dp[c].max()): conf = f"single pixel, still bright on {nx['night']} ({mx:.1f} nW)"
                        else: continue
                seq += 1
                alerts.append(dict(id=f"{region}-{Rl}-{b['night']}-{seq}", region=region, kind=kind, level=level, night=b["night"], before_night=a["night"], lat=round(float(latc(ys.mean())), 5), lon=round(float(lonc(xs.mean())), 5),
                                   before_nw=round(float(A["rad"][pr_, pc_]), 2), after_nw=round(float(B["rad"][pr_, pc_]), 2), delta_nw=round(float(dp[pr_, pc_]), 2), px=int(c.sum()), area_km2=round(float(c.sum() * ckm), 2),
                                   bounds=[[round(float(g["north"] - (y0 + ys.max() + 1) * g["dlat"]), 5), round(float(g["west"] + (x0 + xs.min()) * g["dlon"]), 5)], [round(float(g["north"] - (y0 + ys.min()) * g["dlat"]), 5), round(float(g["west"] + (x0 + xs.max() + 1) * g["dlon"]), 5)]],
                                   thr_nw=round(thr, 2), offset_nw=round(off, 2), rel_sigma=round(srel, 2), z=round(float(zz[pr_, pc_]), 1), confirm=conf))
        sm = lambda X: ndimage.uniform_filter(np.where(both, X, 0.0), size=3)           # pattern = the 3x3-smoothed picture (a light shifting by one cell must not look like a new pattern)
        As, Bs = sm(A["rad"]), sm(B["rad"]); lit_s = both & ((As >= st["lo"]) | (Bs >= st["lo"]))
        la, lb = np.log1p(As[lit_s]), np.log1p(Bs[lit_s]); rr = float(np.corrcoef(la, lb)[0, 1]) if la.size > 10 and la.std() > 0 and lb.std() > 0 else 1.0
        shift = float(np.hypot(A["pr"] - B["pr"], A["pc"] - B["pc"]) * cell); lit_ch = abs(int((Bs[both] >= st["mid"]).sum()) - int((As[both] >= st["mid"]).sum())) / max(int((As[both] >= st["mid"]).sum()), 1)      # bright area (average class and above)
        if rr < C.HEAT_PATTERN_R or lit_ch > C.HEAT_PATTERN_LIT:
            seq += 1; alerts.append(dict(id=f"{region}-{Rl}-{b['night']}-{seq}", region=region, kind="PATTERN CHANGE", level="INFO", night=b["night"], before_night=a["night"], lat=b["peak_lat"], lon=b["peak_lon"], before_nw=a["peak_nw"], after_nw=b["peak_nw"], delta_nw=round(b["peak_nw"] - a["peak_nw"], 2),
                                         px=0, area_km2=0.0, bounds=None, corr=round(rr, 2), peak_shift_km=round(shift, 2), lit_change_pct=round(100 * lit_ch, 1), thr_nw=round(thr, 2), offset_nw=round(off, 2)))
    for r in rows: r["alerts"] = sum(1 for x in alerts if x["night"] == r["night"])
    box = [[g["north"] - y1 * g["dlat"], g["west"] + x0 * g["dlon"]], [g["north"] - y0 * g["dlat"], g["west"] + x1 * g["dlon"]]]
    return dict(region=region, radius_km=0 if aoi else int(R), dir=Rl, aoi=bool(aoi), name=aoi["name"] if aoi else None, polygon=aoi["polygon"] if aoi else None, cell_km=round(cell, 3), bounds=box, cells=[y1 - y0, x1 - x0], stretch=st, nights=rows, alerts=alerts)


def write_feed(allj, merge=False):
    """The page's dashboard feed (same schema as the old outputs/change/region_alerts.json) built from the heat-map approach at the default 20 km box, + the peak-intensity table."""
    disp = lambda r: (C.aoi_info(r) or {}).get("name") or r.replace("_", " "); alerts, events, peaks, obs = [], [], [], {}
    for (r, R), j in sorted(allj.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        if R != 20 and not (R == "aoi" and (C.aoi_info(r) or {}).get("monitor")): continue          # the 20 sites at their 20 km box, and the user's AOI monitors at their own outline
        nd = {n["night"]: n for n in j["nights"]}; obs[disp(r)] = sum(n["usable"] for n in j["nights"])
        for n in j["nights"]:
            peaks.append(dict(region=disp(r), date=n["night"], status=n["status"] + (" · FLAG" if n["flag"] else ""), message=n["message"], cloud_pct=n["cloud_pct"], cover_pct=n["cover_pct"], moon_pct=n["moon_pct"], sats=" + ".join(n["sats"]), peak_nw=n["peak_nw"], peak_lat=n["peak_lat"], peak_lon=n["peak_lon"],
                              mean_nw=n["mean_nw"], median_lit_nw=n["median_lit_nw"], lit_px=n["lit_px"], red_px=n["red_px"], flag=n["flag"], alerts=n["alerts"]))
        for a in j["alerts"]:
            n = nd[a["night"]]; conf = "LOW" if a["kind"] == "PATTERN CHANGE" else ("HIGH" if (a["px"] >= 3 and n["cloud_pct"] <= 5) else "MEDIUM")
            cause = (f"{a['kind'].title()}: {a['before_nw']} → {a['after_nw']} nW vs {a['before_night']}" + (f" · {a['px']} px ({a['area_km2']} km²)" if a["px"] else f" · correlation {a['corr']}, peak moved {a['peak_shift_km']} km, bright area {a['lit_change_pct']}%") + f" · cloud {n['cloud_pct']}% · moon {n['moon_pct']}%")
            base = dict(id=a["id"], region=disp(r), first_date=a["night"], lat=a["lat"], lon=a["lon"], cause=cause, confidence=conf, first_seen_utc=a["night"], first_seen_ist=a["night"], kind=a["kind"], confirm=a.get("confirm"), before_night=a["before_night"], before_nw=a["before_nw"], after_nw=a["after_nw"], px=a["px"], cloud_pct=n["cloud_pct"], moon_pct=n["moon_pct"])
            if a["kind"] == "LOST LIGHT": events.append(dict(date=a["night"], region=disp(r), type="BLACKOUT", level="AVERAGE", state="NEW", alert_id=a["id"], lat=a["lat"], lon=a["lon"], ratio=round(max(a["after_nw"], 0.01) / max(a["before_nw"], 0.01), 2), footprint_km2=a["area_km2"], lit_cells=a["px"], cause=cause, confidence=conf, first_utc=a["night"], first_ist=a["night"]))
            else: alerts.append(dict(base, type="SPIKE", level=a["level"], state="DETECTED", first_peak_nw=a["after_nw"], baseline_nw=max(a["before_nw"], 0.1), z=None, cells=a["px"], footprint_km2=a["area_km2"], history=[], escalated_date=None, resolved_date=None))
    if merge:                                                           # a partial run (one AOI): keep everything the feed already says about the other regions
        try: old = json.loads((C.WEB_DIR / "region_alerts.json").read_text())
        except Exception: old = None
        if old:
            mine = set(obs)
            alerts = [x for x in old.get("alerts", []) if x.get("region") not in mine] + alerts
            events = [x for x in old.get("region_events", []) if x.get("region") not in mine] + events
            peaks = [x for x in old.get("peak_table", []) if x.get("region") not in mine] + peaks
            obs = {**old.get("observed_nights", {}), **obs}
    nights = sorted({p["date"] for p in peaks}); rp = {n: dict(new=sum(1 for a in alerts + events if (a.get("first_date") or a.get("date")) == n), escalated=0, faded=0, suppressed=sum(1 for p in peaks if p["date"] == n and p["flag"])) for n in nights}
    method_html = ("<b>How BBOX heat-map change detection works:</b> everything is computed inside the selected box. Nights that are mostly cloud (confident cloud mask) are eliminated and shown as <i>Fully cloudy</i>. "
                   f"Each usable night (cloud ≤ {100 * C.HEAT_CLEAR_MAX:.0f}% of the box) becomes a heat map of every pixel's radiance: black = no light, green = low, yellow = average, red = peak. The peak intensity of every night is stored in the <i>Peak Intensity per Night</i> table. "
                   f"If the whole box is ≥ {C.HEAT_FLAG_X:g}× brighter than the other clear nights, the date is flagged together with its quality-mask and cloud-mask summary. "
                   "Change = <b>after minus before</b> (previous clear, unflagged night), with the global offset removed (moonlight/haze). <b>New peak light</b> = pixels that are now in the red class; <b>new light</b> = was black, now lit; <b>lost light</b> = was yellow/red, now black/green; "
                   "<b>pattern change</b> = the intensity pattern of the box no longer correlates with the earlier night or its bright area changed a lot.")
    kpi = dict(active="Alerts from after − before", high="New peak light (now in the red class)", average="New light (was black)", info="Pattern of intensity changed", blackout="Lost light (was yellow/red, now black/green)", resolved="—")
    out = dict(generated_utc=pd.Timestamp.now("UTC").strftime("%Y-%m-%d %H:%M"), method="heat", params=dict(radius_km=20, clear_max=C.HEAT_CLEAR_MAX, flag_x=C.HEAT_FLAG_X, k=C.HEAT_DIFF_SIGMA, esc_avg=1, esc_high=1, min_nw=C.HEAT_DIFF_MIN_NW), method_html=method_html, kpi_notes=kpi,
               alerts=alerts, region_events=events, fades=[], peak_table=peaks, replay_per_night=rp, observed_nights=obs, moonlit_nights={})
    (C.WEB_DIR / "region_alerts.json").write_text(json.dumps(clean(out), allow_nan=False)); print("feed:", len(alerts), "alerts,", len(events), "lost-light events,", len(peaks), "peak-table rows")

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--regions", nargs="*"); a = ap.parse_args()
    regs = sorted(os.path.basename(p) for p in glob.glob(str(C.WORK_DIR / "grid" / "*")) if os.path.isdir(p) and (C.WORK_DIR / "quality" / os.path.basename(p)).exists())
    aoi = {e["id"]: e for e in C.aoi_entries()}
    if a.regions: regs = [r for r in regs if r in [K.tag(x) for x in a.regions]]
    else: regs = [r for r in regs if r not in aoi or aoi[r].get("monitor")]          # the daily run: the 20 sites and the AOI monitors; a draft AOI is built on request only
    (C.WEB_DIR / "heat").mkdir(parents=True, exist_ok=True); allj = {}
    for r in regs:
        g, nights = load_region(r)
        if not nights: continue
        if r in aoi:                                                                     # the user's own outline: one heat map, alerts only when it is a monitor
            j = run(r, "aoi", g, nights, None, with_alerts=bool(aoi[r].get("monitor"))); (C.WEB_DIR / "heat" / f"{r}_aoi.json").write_text(json.dumps(clean(j), allow_nan=False)); allj[(r, "aoi")] = j
            print(f"{r:14s} aoi: usable {sum(n['usable'] for n in j['nights'])}/{len(j['nights'])}  flagged {sum(bool(n['flag']) for n in j['nights'])}  alerts {len(j['alerts'])}")
            continue
        for R in C.HEAT_RADII_KM:
            j = run(r, R, g, nights, None); (C.WEB_DIR / "heat" / f"{r}_r{R}.json").write_text(json.dumps(clean(j), allow_nan=False)); allj[(r, R)] = j
        j = allj[(r, 20)]; print(f"{r:14s} r20: usable {sum(n['usable'] for n in j['nights'])}/{len(j['nights'])}  flagged {sum(bool(n['flag']) for n in j['nights'])}  alerts {len(j['alerts'])} ({pd.Series([x['kind'] for x in j['alerts']]).value_counts().to_dict()})")
    names = {r for r, _ in allj}; rp = C.WEB_DIR / "heat" / "regions.json"
    if a.regions:                                                                        # partial run: add to the list, never replace it
        try: names |= set(json.loads(rp.read_text()))
        except Exception: pass
    rp.write_text(json.dumps(sorted(names)))
    if not a.regions or any(R == "aoi" and (aoi.get(r) or {}).get("monitor") for r, R in allj): write_feed(allj, merge=bool(a.regions))
if __name__ == "__main__": main()
