#!/usr/bin/env python3
"""Step 3: cloud and thermal masks (method doc, Pipeline step 3).

CLOUD   cloud mask (CLDMSK, 750 m) -> per 742 m cell: share of mask pixels that are cloudy (class 0).
          cloudy        cell share >= 0.5                                    -> unobserved (counts neither for nor against a change)
          ring          the cloud mask widened by ONE cell
          edge_img      IMG places the edge: a clear cell within 3 cells of cloud whose I05 (11 um) brightness temperature is colder than
                        the local clear-sky level by > 6 K is cloud the 750 m mask missed
          cloud_unknown no cloud-mask pixel in the cell (mask missing / gap) -> unobserved (config CLOUD_UNKNOWN_IS_UNOBSERVED)
          cloud_mask    = cloudy | ring | edge_img | unknown   (1 = unobserved because of cloud)
THERMAL hot sources are labelled, never reported as new light (they stay 'observed'):
          M-bands (750 m, Nightfire roles): M10 DN above the granule-box background by 5 robust sigma = detection, CONFIRMED by >= 2 of
                        M7 / M8 (DN excess) and M12 / M13 (brightness-temperature excess over the local background).
          I-bands (375 m, finer check): (I04 - I05) local excess >= 8 K.
          thermal = M-hot OR I-hot inside the cell, either satellite on that night.
Outputs data/change_pixel/masks/<region>/<night>_{MERGED,NOAA20,NOAA21}.tif with bands:
    cloud_frac cloud_n cloudy ring edge_img cloud_unknown cloud_mask  m_hot i_hot thermal  m_cov i_cov  i05_bt
(MERGED takes the cloud layers from the satellite Step 1 chose per cell; thermal is the union of both satellites.)
Usage: python 03_masks.py [--nights 2026-11-12] [--regions Jiuquan] [--workers 4] [--force]"""
import argparse, csv, glob, json, os
from multiprocessing import Pool
import numpy as np
from netCDF4 import Dataset
from scipy import ndimage
import config as C, common as K
from jpss_live import raw_dnb

MASK_LAYERS = ["cloud_frac", "cloud_prob", "cloud_n", "cloudy", "ring", "edge_img", "cloud_unknown", "cloud_mask", "m_hot", "i_hot", "thermal", "m_cov", "i_cov", "i05_bt", "i_exc", "i04_exc"]
RAW = "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/raw"


# ---------------------------------------------------------------- helpers
def rect(lat, lon, box, margin):
    s, w, n, e = box; ins = (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)
    if not ins.any(): return None
    rr, cc = np.nonzero(ins); r0, r1 = max(rr.min() - margin, 0), min(rr.max() + 1 + margin, lat.shape[0]); c0, c1 = max(cc.min() - margin, 0), min(cc.max() + 1 + margin, lat.shape[1])
    return slice(r0, r1), slice(c0, c1)

def cell_index(lat, lon, g):
    row = np.floor((g["north"] - lat) / g["dlat"]).astype(np.int64); col = np.floor((lon - g["west"]) / g["dlon"]).astype(np.int64)
    ok = (row >= 0) & (row < g["nrow"]) & (col >= 0) & (col < g["ncol"]); return row * g["ncol"] + col, ok

def local_bg(x, block):
    """Local background: block medians, smoothed over 3x3 blocks, upsampled (cheap stand-in for a big median filter). NaN-aware."""
    H, W = x.shape; Hp, Wp = -(-H // block) * block, -(-W // block) * block
    pad = np.full((Hp, Wp), np.nan, np.float32); pad[:H, :W] = x
    with np.errstate(all="ignore"):
        import warnings; warnings.simplefilter("ignore")
        coarse = np.nanmedian(pad.reshape(Hp // block, block, Wp // block, block).swapaxes(1, 2).reshape(Hp // block, Wp // block, block * block), axis=2)
    g = np.nanmedian(coarse) if np.isfinite(coarse).any() else 0.0; coarse = np.where(np.isfinite(coarse), coarse, g)
    coarse = ndimage.median_filter(coarse, size=3, mode="nearest")
    return np.repeat(np.repeat(coarse, block, 0), block, 1)[:H, :W]

def rsig(v):
    v = v[np.isfinite(v)]
    return 1.4826 * float(np.median(np.abs(v - np.median(v)))) if v.size else 0.0

def read_dn(path, names, sl):
    out = {}
    with Dataset(path) as d:
        o = d["observation_data"]
        for b in names:
            v = o[b]; v.set_auto_maskandscale(False); out[b] = v[sl].astype(np.float64)
            out[b + "_vmax"] = float(v.valid_max)
            if b + "_brightness_temperature_lut" in o.variables: out[b + "_lut"] = np.array(o[b + "_brightness_temperature_lut"][:])
    return out

def bt(D, b):
    dn, lut = D[b], D[b + "_lut"]; ok = dn <= D[b + "_vmax"]; x = np.full(dn.shape, np.nan, np.float32); x[ok] = lut[dn[ok].astype(np.int64)]; return x

def geo_path(p, kind):                      # raw/mod/NOAA21/<night>/VJ202MOD.A2026327.1336.021.<t>.nc -> raw/mod_geo/.../VJ203MOD.A2026327.1336.*
    d, f = os.path.split(p); parts = f.split("."); pre = parts[0].replace("02" + kind, "03" + kind)
    hits = glob.glob(os.path.join(d.replace("/" + kind.lower() + "/", "/" + kind.lower() + "_geo/"), f"{pre}.{parts[1]}.{parts[2]}.*"))
    return hits[0] if hits else None


# ---------------------------------------------------------------- hot-source detectors
def mod_hot(D, inside):
    """Nightfire-style M-band detection. Returns boolean array (True = hot pixel); background stats from the pixels inside the region box."""
    v10 = D["M10"] <= D["M10_vmax"]; valid = v10 & inside
    if valid.sum() < 500: return np.zeros(D["M10"].shape, bool)
    def z_dn(b, floor, K):
        v = (D[b] <= D[b + "_vmax"]); med = np.median(D[b][v & inside]); sg = max(rsig(D[b][v & inside]), floor); return v & (D[b] >= med + K * sg)
    cand = z_dn("M10", C.M10_SIGMA_FLOOR_DN, C.M10_Z) & (D["M10"] >= C.M10_MIN_DN)
    if not cand.any(): return cand
    conf = z_dn("M07", C.M7_FLOOR_DN, C.M7_Z).astype(int) + z_dn("M08", C.M8_FLOOR_DN, C.M8_Z).astype(int)
    for b, Kz in (("M12", C.M12_Z), ("M13", C.M13_Z)):
        x = bt(D, b); ex = x - local_bg(x, 8); sg = max(rsig(ex[inside]), C.BT_SIGMA_FLOOR_K); conf += (np.isfinite(ex) & (ex >= Kz * sg)).astype(int)
    return cand & (conf >= C.M_CONFIRM_MIN)

def img_hot(D):
    """(I04 - I05) and I04 local excess (K) per I-pixel. The hot test is applied later on the per-cell MAX excess (finish / --rethreshold), so the
    threshold can be re-tuned without re-reading the granules."""
    i4, i5 = bt(D, "I04"), bt(D, "I05"); d = i4 - i5
    return d - local_bg(d, 16), i4 - local_bg(i4, 16), i5


# ---------------------------------------------------------------- per granule, per region
def accumulate(acc, key, **kw):
    for k, (idx, w) in kw.items():
        n = acc[key]["cloud_n"].size; acc[key][k] += np.bincount(idx, weights=w, minlength=n)

def accumulate_max(acc, key, name, idx, vals):
    arr = acc[key][name]; ok = np.isfinite(vals)
    if ok.any(): np.maximum.at(arr, idx[ok], vals[ok])

def process_granule(row, regions, grids, acc):
    sat = row["satellite"].upper(); stats = {"cloud": 0, "mod": 0, "img": 0}
    # ---- cloud mask
    cp = row.get("cld_path")
    if cp and os.path.isfile(cp):
        try:
            with Dataset(cp) as c:
                lat = np.ma.filled(c["geolocation_data/latitude"][:], np.nan); lon = np.ma.filled(c["geolocation_data/longitude"][:], np.nan)
                icm = np.ma.filled(c["geophysical_data/Integer_Cloud_Mask"][:], -1).astype(np.int8)
            for rg in regions:
                g = grids[rg]; sl = rect(lat, lon, C.grid_bounds(g), 0)
                if sl is None: continue
                la, lo, cl = lat[sl], lon[sl], icm[sl]; ok = (cl >= 0) & np.isfinite(la)
                idx, ins = cell_index(la[ok], lo[ok], g); cloudy = np.isin(cl[ok], C.CLOUD_CLASSES_MASKED)[ins].astype(float); prob = (cl[ok] == 1)[ins].astype(float); idx = idx[ins]
                accumulate(acc, (rg, sat), cloud_n=(idx, np.ones(idx.size)), cloudy_n=(idx, cloudy), prob_n=(idx, prob)); stats["cloud"] += 1
        except Exception as ex: print(f"  [warn] cloud {cp.split('/')[-1]}: {ex}", flush=True)
    # ---- MOD (M10 detects, M7/M8/M12/M13 confirm)
    mp = row.get("mod_path"); gp = geo_path(mp, "MOD") if mp and os.path.isfile(mp) else None
    if gp:
        try:
            with Dataset(gp) as g_:
                lat = np.ma.filled(g_["geolocation_data/latitude"][:], np.nan); lon = np.ma.filled(g_["geolocation_data/longitude"][:], np.nan)
            for rg in regions:
                g = grids[rg]; sl = rect(lat, lon, C.grid_bounds(g), 30)
                if sl is None: continue
                with Dataset(mp) as probe: same = probe["observation_data/M10"].shape == lat.shape
                if not same: continue
                D = read_dn(mp, ["M07", "M08", "M10", "M12", "M13"], sl); la, lo = lat[sl], lon[sl]
                b = C.grid_bounds(g); inside = (la >= b[0]) & (la <= b[2]) & (lo >= b[1]) & (lo <= b[3])
                hot = mod_hot(D, inside); idx, ins = cell_index(la[inside], lo[inside], g)
                accumulate(acc, (rg, sat), m_cov=(idx[ins], np.ones(int(ins.sum()))))
                if hot.any():
                    hi, hn = cell_index(la[hot & inside], lo[hot & inside], g); accumulate(acc, (rg, sat), m_hot=(hi[hn], np.ones(int(hn.sum()))))
                stats["mod"] += 1
        except Exception as ex: print(f"  [warn] mod {mp.split('/')[-1]}: {ex}", flush=True)
    # ---- IMG (I04 - I05 hot check; I05 for the cloud edge)
    ip = row.get("img_path"); gp = geo_path(ip, "IMG") if ip and os.path.isfile(ip) else None
    if gp:
        try:
            with Dataset(gp) as g_:
                lat = np.ma.filled(g_["geolocation_data/latitude"][:], np.nan); lon = np.ma.filled(g_["geolocation_data/longitude"][:], np.nan)
            for rg in regions:
                g = grids[rg]; sl = rect(lat, lon, C.grid_bounds(g), 60)
                if sl is None: continue
                D = read_dn(ip, ["I04", "I05"], sl); la, lo = lat[sl], lon[sl]
                b = C.grid_bounds(g); inside = (la >= b[0]) & (la <= b[2]) & (lo >= b[1]) & (lo <= b[3])
                ex, ex4, i05 = img_hot(D); idx, ins = cell_index(la[inside], lo[inside], g); okb = np.isfinite(i05[inside]) & ins
                accumulate(acc, (rg, sat), i_cov=(idx[ins], np.ones(int(ins.sum()))), i05_n=(idx[okb], np.ones(int(okb.sum()))), i05_sum=(idx[okb], i05[inside][okb].astype(float)))
                accumulate_max(acc, (rg, sat), "i_exc", idx[ins], ex[inside][ins].astype(float)); accumulate_max(acc, (rg, sat), "i04_exc", idx[ins], ex4[inside][ins].astype(float))
                stats["img"] += 1
        except Exception as ex: print(f"  [warn] img {ip.split('/')[-1]}: {ex}", flush=True)
    return stats


def finish(a, g):
    """accumulators -> mask layers for one region-night-satellite"""
    shp = (g["nrow"], g["ncol"]); R = lambda k: a[k].reshape(shp)
    cn = R("cloud_n"); frac = np.where(cn > 0, R("cloudy_n") / np.maximum(cn, 1), np.nan).astype(np.float32)
    prob = np.where(cn > 0, R("prob_n") / np.maximum(cn, 1), np.nan).astype(np.float32)
    if (cn > 0).any() and (cn == 0).any():                         # categorical mask: nearest pixel within CLOUD_FILL_CELLS fills an empty cell (no blending)
        dist, (ri, ci) = ndimage.distance_transform_edt(cn == 0, return_indices=True); fill = (cn == 0) & (dist <= C.CLOUD_FILL_CELLS)
        frac = np.where(fill, frac[ri, ci], frac); prob = np.where(fill, prob[ri, ci], prob); cn = np.where(fill, 1.0, cn)
    cloudy = (cn > 0) & (frac >= C.CLOUDY_CELL_FRAC); unknown = cn == 0
    ring = ndimage.binary_dilation(cloudy, structure=np.ones((3, 3)), iterations=C.CLOUD_WIDEN_CELLS) & ~cloudy
    i05 = np.where(R("i05_n") > 0, R("i05_sum") / np.maximum(R("i05_n"), 1), np.nan).astype(np.float32)
    near = ndimage.binary_dilation(cloudy, structure=np.ones((3, 3)), iterations=C.IMG_EDGE_CELLS)
    clear = (cn > 0) & (frac == 0) & np.isfinite(i05)
    ref = local_bg(np.where(clear, i05, np.nan), 9) if clear.sum() > 50 else np.full(shp, np.nan, np.float32)
    edge = near & ~cloudy & ~ring & np.isfinite(i05) & np.isfinite(ref) & (i05 < ref - C.I05_COLD_K)
    cmask = cloudy | ring | edge | (unknown if C.CLOUD_UNKNOWN_IS_UNOBSERVED else np.zeros(shp, bool))
    mh = R("m_hot"); iex = np.where(np.isfinite(R("i_exc")) & (R("i_exc") > -1e30), R("i_exc"), np.nan).astype(np.float32); i4 = np.where(R("i04_exc") > -1e30, R("i04_exc"), np.nan).astype(np.float32)
    ih = (np.isfinite(iex) & (iex >= C.I_HOT_K)).astype(np.float32)
    return dict(i_exc=iex, i04_exc=i4, cloud_frac=frac, cloud_prob=prob, cloud_n=cn, cloudy=cloudy, ring=ring, edge_img=edge, cloud_unknown=unknown, cloud_mask=cmask, m_hot=mh, i_hot=ih,
                thermal=((mh > 0) | (ih > 0)), m_cov=R("m_cov"), i_cov=R("i_cov"), i05_bt=i05)


def night_job(args):
    night, regs, force = args; rows_out = []
    grids = {r[0]: C.grid_def(r[1], r[2]) for r in regs}
    todo = [r[0] for r in regs if force or not K.mask_path(r[0], night, "MERGED").exists()]
    if not todo: return night, 0
    gran = {}
    for rg in todo:                                                       # granule -> regions it overlaps (same lookup as Step 1)
        s, w, n, e = C.grid_bounds(grids[rg])
        for r in raw_dnb._granules(night, s, w, n, e): gran.setdefault((r["satellite"].upper(), r["key"]), (dict(r), []))[1].append(rg)
    n_pix = {rg: grids[rg]["nrow"] * grids[rg]["ncol"] for rg in todo}
    acc = {(rg, sat): {**{k: np.full(n_pix[rg], -np.inf) for k in ("i_exc", "i04_exc")}, **{k: np.zeros(n_pix[rg]) for k in ("cloud_n", "cloudy_n", "prob_n", "m_hot", "m_cov", "i_cov", "i05_sum", "i05_n")}} for rg in todo for sat in ("NOAA20", "NOAA21")}
    for (sat, key), (row, rgs) in gran.items(): process_granule(row, rgs, grids, acc)
    for rg in todo:
        g = grids[rg]; per = {}
        for sat in ("NOAA20", "NOAA21"):
            if acc[(rg, sat)]["cloud_n"].sum() + acc[(rg, sat)]["m_cov"].sum() + acc[(rg, sat)]["i_cov"].sum() == 0: continue
            per[sat] = finish(acc[(rg, sat)], g); K.write_layers(K.mask_path(rg, night, sat), g, {k: per[sat][k].astype("float32") for k in MASK_LAYERS})
        if not per: continue
        try: G = K.read_layers(K.grid_path(rg, night, "MERGED")); satl = G["sat"]
        except Exception: continue
        mg = {k: np.full((g["nrow"], g["ncol"]), np.nan, np.float32) for k in MASK_LAYERS}
        for sat, code in K.SATS.items():
            if sat not in per: continue
            sel = satl == code
            for k in MASK_LAYERS: mg[k][sel] = per[sat][k][sel].astype(np.float32)
        for k in ("m_hot", "i_hot", "thermal", "m_cov", "i_cov"): mg[k] = np.nansum([per[s][k].astype(np.float32) for s in per], axis=0)
        for k in ("i_exc", "i04_exc"): mg[k] = np.nanmax(np.stack([per[s][k].astype(np.float32) for s in per]), axis=0)
        mg["thermal"] = (mg["thermal"] > 0).astype(np.float32)
        for k in ("cloud_unknown", "cloud_mask", "cloudy", "ring", "edge_img"): mg[k] = np.where(np.isnan(mg[k]), 1.0 if (k in ("cloud_unknown",) or (k == "cloud_mask" and C.CLOUD_UNKNOWN_IS_UNOBSERVED)) else 0.0, mg[k]).astype(np.float32)
        K.write_layers(K.mask_path(rg, night, "MERGED"), g, mg)
        v = G["valid"] > 0; nv = max(int(v.sum()), 1)
        rows_out.append(dict(region=rg, night=night, sats="+".join(sorted(per)), cloudy=round(float(((mg["cloudy"] > 0) & v).sum()) / nv, 4), ring=round(float(((mg["ring"] > 0) & v).sum()) / nv, 4),
                             edge_img=round(float(((mg["edge_img"] > 0) & v).sum()) / nv, 4), cloud_unknown=round(float(((mg["cloud_unknown"] > 0) & v).sum()) / nv, 4),
                             cloud_mask=round(float(((mg["cloud_mask"] > 0) & v).sum()) / nv, 4), thermal_cells=int(((mg["thermal"] > 0) & v).sum()),
                             m_hot_cells=int(((mg["m_hot"] > 0) & v).sum()), i_hot_cells=int(((mg["i_hot"] > 0) & v).sum())))
    lp = C.WORK_DIR / "masks" / "_log" / f"{night}.json"; lp.parent.mkdir(parents=True, exist_ok=True)
    if rows_out:
        old = json.loads(lp.read_text()) if lp.exists() else []; lp.write_text(json.dumps([r for r in old if r["region"] not in {x["region"] for x in rows_out}] + rows_out))
    return night, len(rows_out)


def rethreshold():
    """Re-apply I_HOT_K (and THERMAL_EXCLUDE_CLOUD) to the stored per-cell excess WITHOUT re-reading any granule; rewrites i_hot / thermal / log."""
    n = 0; rows = {}
    for rg in sorted(p.name for p in (C.WORK_DIR / "masks").glob("*") if p.is_dir() and p.name != "_log"):
        gj = json.loads((K.grid_dir(rg) / "grid.json").read_text()); files = sorted((C.WORK_DIR / "masks" / rg).glob("*_*.tif"))
        nights = sorted({f.name[:10] for f in files})
        for night in nights:
            per = {}
            for sat in ("NOAA20", "NOAA21"):
                p = K.mask_path(rg, night, sat)
                if p.exists():
                    L = K.read_layers(p); ih = np.isfinite(L["i_exc"]) & (L["i_exc"] >= C.I_HOT_K)
                    if C.THERMAL_EXCLUDE_CLOUD: ih &= ~((L["cloud_mask"] > 0) & (L["cloud_unknown"] == 0))
                    L["i_hot"] = ih.astype("float32"); L["thermal"] = ((L["m_hot"] > 0) | ih).astype("float32"); K.write_layers(p, gj, {k: L[k] for k in MASK_LAYERS}); per[sat] = L
            pm = K.mask_path(rg, night, "MERGED")
            if not per or not pm.exists(): continue
            M = K.read_layers(pm); M["i_hot"] = np.nansum([per[s]["i_hot"] for s in per], axis=0).astype("float32"); M["thermal"] = (np.nansum([per[s]["thermal"] for s in per], axis=0) > 0).astype("float32")
            K.write_layers(pm, gj, {k: M[k] for k in MASK_LAYERS}); n += 1
    print(f"re-thresholded {n} region-nights (I_HOT_K={C.I_HOT_K}, exclude cloud={C.THERMAL_EXCLUDE_CLOUD})"); write_log()

def write_log():
    rows = []
    for rg in sorted(p.name for p in (C.WORK_DIR / "masks").glob("*") if p.is_dir() and p.name != "_log"):
        for pm in sorted((C.WORK_DIR / "masks" / rg).glob("*_MERGED.tif")):
            night = pm.name[:10]; M = K.read_layers(pm); G = K.read_layers(K.grid_path(rg, night, "MERGED")); v = G["valid"] > 0; nv = max(int(v.sum()), 1)
            rows.append(dict(region=rg, night=night, sats="+".join(s for s in ("NOAA20", "NOAA21") if K.mask_path(rg, night, s).exists()),
                             cloudy=round(float(((M["cloudy"] > 0) & v).sum()) / nv, 4), ring=round(float(((M["ring"] > 0) & v).sum()) / nv, 4), edge_img=round(float(((M["edge_img"] > 0) & v).sum()) / nv, 4),
                             cloud_unknown=round(float(((M["cloud_unknown"] > 0) & v).sum()) / nv, 4), cloud_mask=round(float(((M["cloud_mask"] > 0) & v).sum()) / nv, 4),
                             thermal_cells=int(((M["thermal"] > 0) & v).sum()), m_hot_cells=int(((M["m_hot"] > 0) & v).sum()), i_hot_cells=int(((M["i_hot"] > 0) & v).sum())))
    with open(C.WORK_DIR / "masks" / "masks_log.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print("log ->", C.WORK_DIR / "masks" / "masks_log.csv", f"({len(rows)} region-nights)")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--rethreshold", action="store_true", help="re-apply the thermal threshold to stored excess values (no granule reading)"); ap.add_argument("--nights"); ap.add_argument("--regions"); ap.add_argument("--workers", type=int, default=4); ap.add_argument("--force", action="store_true")
    a = ap.parse_args(); regs = C.monitored_regions()
    if a.rethreshold: return rethreshold()
    if a.regions: want = set(a.regions.split(",")); regs = [r for r in regs if r[0] in want]
    nights = a.nights.split(",") if a.nights else sorted(raw_dnb._manifest())
    nights = [n for n in nights if all(K.grid_path(r[0], n, "MERGED").exists() for r in regs[:1])]      # only nights that have a Step-1 grid
    print(f"{len(regs)} regions x {len(nights)} nights")
    with Pool(a.workers) as p:
        for i, (n, k) in enumerate(p.imap_unordered(night_job, [(n, regs, a.force) for n in nights]), 1): print(f"  night {n}: {k} region rows ({i}/{len(nights)})", flush=True)
    rows = [r for f in sorted((C.WORK_DIR / "masks" / "_log").glob("*.json")) for r in json.loads(f.read_text())]
    if rows:
        with open(C.WORK_DIR / "masks" / "masks_log.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(sorted(rows, key=lambda r: (r["region"], r["night"])))
        print("log ->", C.WORK_DIR / "masks" / "masks_log.csv", f"({len(rows)} region-nights)")

if __name__ == "__main__":
    main()
