#!/usr/bin/env python3
"""DNB light-spike change detection for the monitored regions  ->  one shapefile (+ GeoJSON/summary for the UI).

For every monitored region (20 km radius box, same box as the UI) the script takes ONE night "before" and ONE night
"after" from the nightly DNB radiance rasters (NOAA-20 + NOAA-21 combined by per-pixel maximum, exactly like the timeline),
finds the light SPIKES (local radiance peaks) on both nights and compares them:

  NEW_HIGH      NEW HIGH INTENSITY: the after night is high there (>= spike threshold) and clearly higher than before
                (>= +--min-delta nW and >= +--rise). Found by comparing the two images pixel by pixel, only where both nights
                observed; spikes that already existed and got that much brighter are upgraded to NEW_HIGH.
  MAIN_SPIKE    the strongest spike of the "before" night, tracked into the "after" night (its intensity is recorded)
  SPIKE         any other spike that exists on both nights
  NEW_SPIKE     a fainter new spike (present after, before night observed that spot without a spike, but rise below NEW_HIGH)
  LOST_SPIKE    present before, gone after (the after night DID observe that spot)
  NOT_COMPARED  a spike on one night at a spot the other night did not observe (cloud / swath gap): no verdict possible

The nightly rasters are cloud/quality filtered and swath limited (a good night observes only ~20-50% of a 40 km box), so by
default each region uses the pair of clear nights, >= 3 days apart, that observes the largest common area.

A spike = a pixel that is the maximum of its 5x5 neighbourhood AND brighter than
    max(--min-nw, background median + --k * robust sigma)   (the background is measured in the box on both nights),
so dark rural regions (solar farms, geothermal plants) and bright cities are both handled. Spikes on the two nights
are the same site if their peak pixels are within --match-px pixels (~0.9 km at the default 2).

Outputs (default outputs/change/):
    dnb_spikes.shp/.shx/.dbf/.prj/.cpg   one point shapefile, EPSG:4326  (+ dnb_spikes_shapefile.zip)
    dnb_spikes.geojson                    same points, loaded by the UI map overlay
    dnb_spikes_summary.json               per-region before/after dates, threshold, a one-line note and "change_area":
                                          km2 of new lights / lost lights / brightening / dimming / stable lit between the
                                          two nights, over the area both nights observed (shown as the tiles on the Change page)

Usage:
    PYTHONPATH=service python3 tools/dnb_spike_change.py                       # per region: best clear before/after pair
    PYTHONPATH=service python3 tools/dnb_spike_change.py --before 2026-11-01 --after 2026-11-12
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))

import geopandas as gpd  # noqa: E402
import rasterio  # noqa: E402
from rasterio.enums import Resampling  # noqa: E402
from rasterio.windows import Window  # noqa: E402
from scipy import ndimage  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from jpss_live import aoi_timeline as A  # noqa: E402

RADIUS_KM = 20.0           # same fixed radius as the UI region box
PEAK_WINDOW = 5            # a spike is the max of its 5 x 5 pixel neighbourhood
BRIGHTER, DIMMER = 1.5, 1 / 1.5


def load_regions(app_js: Path) -> list[tuple[str, float, float]]:
    """Read the monitored regions from the UI so the script and the map always agree."""
    src = app_js.read_text(encoding="utf-8")
    block = src[src.index("const AOI_REGIONS = ["):]
    block = block[: block.index("].map(")]
    return [(m[1], float(m[2]), float(m[3])) for m in re.finditer(r'\["([^"]+)",\s*([\d.\-]+),\s*([\d.\-]+)\]', block)]


def region_box(lat: float, lon: float) -> tuple[float, float, float, float]:
    d_lat = RADIUS_KM / 111.32
    d_lon = RADIUS_KM / (111.32 * math.cos(math.radians(lat)))
    return lon - d_lon, lat - d_lat, lon + d_lon, lat + d_lat      # west, south, east, north


def find_peaks(a: np.ndarray, thr: float, max_n: int) -> list[tuple[int, int, float]]:
    """Local radiance maxima >= thr, strongest first: [(row, col, nW)]."""
    f = np.where(np.isfinite(a), a, -np.inf)
    mx = ndimage.maximum_filter(f, size=PEAK_WINDOW, mode="constant", cval=-np.inf)
    lab, n = ndimage.label((f == mx) & (f >= thr), structure=np.ones((3, 3)))
    peaks = []
    for i in range(1, n + 1):
        rr, cc = np.nonzero(lab == i)
        peaks.append((int(rr[0]), int(cc[0]), float(f[rr[0], cc[0]])))     # a flat-topped peak counts once
    peaks.sort(key=lambda p: -p[2])
    return peaks[:max_n]


def robust_threshold(arrays: list[np.ndarray], min_nw: float, k: float) -> float:
    v = np.concatenate([x[np.isfinite(x)] for x in arrays])
    if v.size == 0:
        return min_nw
    med = float(np.median(v))
    sigma = 1.4826 * float(np.median(np.abs(v - med)))
    return max(min_nw, med + k * sigma)


def match(bef: list, aft: list, max_px: int) -> dict[int, int]:
    """Greedy nearest-peak matching, strongest 'after' spike first. Returns {after_idx: before_idx}."""
    taken, out = set(), {}
    for ai, (ar, ac, _) in enumerate(aft):
        best, best_d = None, None
        for bi, (br, bc, _) in enumerate(bef):
            if bi in taken:
                continue
            d = max(abs(ar - br), abs(ac - bc))
            if d <= max_px and (best_d is None or d < best_d):
                best, best_d = bi, d
        if best is not None:
            taken.add(best); out[ai] = best
    return out


def fmt(v) -> str:
    return "n/a" if v is None or (isinstance(v, float) and not math.isfinite(v)) else f"{v:.1f}"


def window_stats(a: np.ndarray, r: int, c: int, half: int) -> tuple[float, float | None]:
    """(share of the (2*half+1)^2 window around a pixel that this night observed, brightest value observed there)."""
    w = a[max(r - half, 0): r + half + 1, max(c - half, 0): c + half + 1]
    ok = np.isfinite(w)
    return float(ok.mean()), (float(w[ok].max()) if ok.any() else None)


def choose_pair(data: dict, share: dict, args):
    """Best (before, after, overlap): both nights usable, >= min_gap_days apart, observing as much of the SAME area as possible."""
    usable = [d for d in data if share[d] >= args.min_valid]
    best = None
    for i, d0 in enumerate(usable):
        for d1 in usable[i + 1:]:
            gap = (datetime.fromisoformat(d1) - datetime.fromisoformat(d0)).days
            if gap < args.min_gap_days:
                continue
            overlap = float((np.isfinite(data[d0]) & np.isfinite(data[d1])).mean())
            if best is None or (overlap, gap) > (best[2], best[3]):
                best = (d0, d1, overlap, gap)
    return best


def change_areas(b: np.ndarray, a: np.ndarray, cell_km2: float, args) -> dict:
    """Area (km2) of each kind of change between the two nights, ONLY over pixels both nights observed.
        new lights   : dark before (< lit) and clearly lit after (>= new level)
        lost lights  : clearly lit before (>= new level) and dark after (< lit)
        brightening  : lit on both nights and after >= 1.5 x before
        dimming      : lit on both nights and after <= before / 1.5
        stable lit   : lit on both nights, within +-50 %
    Pixels in between (e.g. 1-3 nW on one night) are left unclassified so threshold flicker is not counted as change."""
    both = np.isfinite(a) & np.isfinite(b)
    bb, aa = b[both], a[both]
    lit_b, lit_a = bb >= args.lit_nw, aa >= args.lit_nw
    both_lit = lit_b & lit_a
    ratio = np.where(both_lit, aa / np.maximum(bb, 1e-9), np.nan)
    masks = {
        "new_lights_km2": (bb < args.lit_nw) & (aa >= args.new_nw),
        "lost_lights_km2": (bb >= args.new_nw) & (aa < args.lit_nw),
        "brightening_km2": both_lit & (ratio >= BRIGHTER),
        "dimming_km2": both_lit & (ratio <= DIMMER),
        "stable_km2": both_lit & (ratio > DIMMER) & (ratio < BRIGHTER),
    }
    out = {k: round(float(m.sum()) * cell_km2, 1) for k, m in masks.items()}
    out["compared_km2"] = round(float(both.sum()) * cell_km2, 1)       # area observed on BOTH nights
    out["box_km2"] = round(float(b.size) * cell_km2, 1)                 # whole 40 x 40 km box
    out["lit_nw"], out["new_nw"] = args.lit_nw, args.new_nw
    return out


def process_region(name, lat, lon, nights, args):
    w, s, e, n = region_box(lat, lon)
    with rasterio.open(nights[0][1][0]) as ref:
        win = ref.window(w, s, e, n).round_offsets().round_lengths()
        win = Window(max(int(win.col_off), 0), max(int(win.row_off), 0), int(win.width), int(win.height))
        tr = ref.window_transform(win)
        res_x, res_y = ref.res
    cell_km2 = (res_x * 111.32 * math.cos(math.radians(lat))) * (res_y * 111.32)      # area of one pixel at this latitude
    shape = (int(win.height), int(win.width))
    data, share = {}, {}
    for date, tifs in nights:
        a = A._read(tifs, win, shape, Resampling.nearest)
        a = np.where(np.isfinite(a) & (a >= 0), a, np.nan)
        data[date], share[date] = a, float(np.isfinite(a).mean())
    usable = [d for d in data if share[d] >= args.min_valid]
    summary = {"region": name, "lat": lat, "lon": lon, "usable_nights": len(usable)}
    if args.before and args.after:
        before, after = args.before, args.after
        if before not in data or after not in data:
            summary.update(note=f"Chosen night not available ({before} / {after})"); return [], summary
        for d in (before, after):
            if share[d] < args.min_valid:
                summary.update(note=f"{d} is mostly cloud/not observed here ({share[d]:.0%} of the box)"); return [], summary
        overlap = float((np.isfinite(data[before]) & np.isfinite(data[after])).mean())
    else:
        best = choose_pair(data, share, args)
        if best is None:
            summary.update(note=f"Fewer than 2 clear nights {args.min_gap_days}+ days apart - cannot compare before/after"); return [], summary
        before, after, overlap, _ = best
    if before >= after:
        summary.update(note="'before' must be earlier than 'after'"); return [], summary
    if overlap < args.min_overlap:
        summary.update(before=before, after=after, overlap=round(overlap, 2),
                       note=f"The clear nights observe different parts of the box (only {overlap:.0%} in common) - no reliable comparison"); return [], summary
    b, a = data[before], data[after]
    thr = robust_threshold([b, a], args.min_nw, args.k)
    pb, pa = find_peaks(b, thr, args.max_spikes), find_peaks(a, thr, args.max_spikes)
    pairs = match(pb, pa, args.match_px)
    summary.update(before=before, after=after, overlap=round(overlap, 2), valid_before=round(share[before], 2),
                   valid_after=round(share[after], 2), threshold_nw=round(thr, 2), spikes_before=len(pb), spikes_after=len(pa))
    half = args.match_px
    summary["change_area"] = change_areas(b, a, cell_km2, args)

    def feature(r, c, status, change, rank_b, rank_a, rb, ra, note):
        x, y = tr * (c + 0.5, r + 0.5)
        delta = None if rb is None or ra is None else ra - rb
        ratio = None if not rb or ra is None else ra / rb
        return {"region": name, "status": status, "change": change, "rank_bef": rank_b, "rank_aft": rank_a,
                "rad_bef": rb, "rad_aft": ra, "delta": delta, "ratio": ratio, "lat": round(y, 5), "lon": round(x, 5),
                "date_bef": before, "date_aft": after, "note": note, "geometry": Point(x, y)}

    feats, matched_before = [], set()
    for ai, (r, c, ra) in enumerate(pa):
        if ai in pairs:
            bi = pairs[ai]; matched_before.add(bi)
            rb = pb[bi][2]
            ratio = ra / rb if rb else float("inf")
            change = "BRIGHTER" if ratio >= BRIGHTER else "DIMMER" if ratio <= DIMMER else "SAME"
            main = bi == 0
            note = f"{'Main spike' if main else 'Spike'} {fmt(rb)} nW -> {fmt(ra)} nW ({(ratio - 1) * 100:+.0f}%, {change.lower()})"
            feats.append(feature(r, c, "MAIN_SPIKE" if main else "SPIKE", change, bi + 1, ai + 1, rb, ra, note))
        else:
            seen, rb = window_stats(b, r, c, half)
            if seen >= 0.5 and rb is not None and rb >= thr:   # was already a spike before (just below the top-N cut) -> persisting
                ratio = ra / rb
                change = "BRIGHTER" if ratio >= BRIGHTER else "DIMMER" if ratio <= DIMMER else "SAME"
                feats.append(feature(r, c, "SPIKE", change, None, ai + 1, rb, ra,
                                     f"Spike {fmt(rb)} nW -> {fmt(ra)} nW ({(ratio - 1) * 100:+.0f}%, {change.lower()})"))
            elif seen >= 0.5:      # the before night DID observe this spot and it was not a spike then -> genuinely new
                feats.append(feature(r, c, "NEW_SPIKE", "NEW", None, ai + 1, rb, ra,
                                     f"Another spike came: {fmt(ra)} nW (before: {fmt(rb)} nW)"))
            else:                  # the before night did not observe this spot (cloud / swath gap) -> cannot say it is new
                feats.append(feature(r, c, "NOT_COMPARED", "NO_DATA", None, ai + 1, None, ra,
                                     f"Spike {fmt(ra)} nW after; the before night did not observe this spot"))
    for bi, (r, c, rb) in enumerate(pb):
        if bi in matched_before:
            continue
        seen, ra = window_stats(a, r, c, half)
        if seen >= 0.5 and ra is not None and ra >= thr:       # still a spike after (just below the top-N cut) -> not lost
            ratio = ra / rb
            change = "BRIGHTER" if ratio >= BRIGHTER else "DIMMER" if ratio <= DIMMER else "SAME"
            feats.append(feature(r, c, "MAIN_SPIKE" if bi == 0 else "SPIKE", change, bi + 1, None, rb, ra,
                                 f"{'Main spike' if bi == 0 else 'Spike'} {fmt(rb)} nW -> {fmt(ra)} nW ({(ratio - 1) * 100:+.0f}%, {change.lower()})"))
        elif seen >= 0.5:
            tag = "Main spike gone" if bi == 0 else "Spike gone"
            feats.append(feature(r, c, "LOST_SPIKE", "LOST", bi + 1, None, rb, ra, f"{tag}: was {fmt(rb)} nW, now {fmt(ra)} nW"))
        else:
            tag = "Main spike" if bi == 0 else "Spike"
            feats.append(feature(r, c, "NOT_COMPARED", "NO_DATA", bi + 1, None, rb, None,
                                 f"{tag} {fmt(rb)} nW before; the after night did not observe this spot"))
    # --- NEW HIGH INTENSITY: compare the two images pixel by pixel (only where BOTH nights observed) --------------------
    # a place is "new high intensity" if the after night is high there (>= spike threshold) and clearly higher than before:
    # after - before >= --min-delta nW AND after >= (1 + --rise) * before. Nothing is called new where a night did not look.
    def rising(rb, ra):
        return rb is not None and ra is not None and ra >= thr and ra - rb >= args.min_delta and ra >= (1 + args.rise) * rb

    for f in feats:                                     # spikes that were already found and got clearly brighter
        if f["status"] in ("MAIN_SPIKE", "SPIKE", "NEW_SPIKE") and rising(f["rad_bef"], f["rad_aft"]):
            was_main = f["rank_bef"] == 1
            f["status"] = "NEW_HIGH"
            f["note"] = (f"NEW HIGH intensity: {fmt(f['rad_bef'])} -> {fmt(f['rad_aft'])} nW (+{f['rad_aft'] - f['rad_bef']:.1f} nW)"
                         + (" - this is the main spike" if was_main else ""))
    both = np.isfinite(a) & np.isfinite(b)
    diff = np.where(both, a - b, -np.inf)
    cand = both & (a >= thr) & (diff >= args.min_delta) & (a >= (1 + args.rise) * np.where(both, b, np.inf))
    if cand.any():
        dmax = ndimage.maximum_filter(np.where(cand, diff, -np.inf), size=PEAK_WINDOW, mode="constant", cval=-np.inf)
        lab, nl = ndimage.label(cand & (diff == dmax), structure=np.ones((3, 3)))
        extra = []
        for k in range(1, nl + 1):
            rr, cc = np.nonzero(lab == k)
            extra.append((float(diff[rr[0], cc[0]]), int(rr[0]), int(cc[0])))
        for d, r, c in sorted(extra, reverse=True)[: args.max_spikes]:
            near = any(abs(r - int(round((f["lat"] - tr.f) / tr.e - 0.5))) <= half
                       and abs(c - int(round((f["lon"] - tr.c) / tr.a - 0.5))) <= half for f in feats)
            if near:
                continue
            rb, ra = float(b[r, c]), float(a[r, c])
            feats.append(feature(r, c, "NEW_HIGH", "NEW", None, None, rb, ra,
                                 f"NEW HIGH intensity: {fmt(rb)} -> {fmt(ra)} nW (+{ra - rb:.1f} nW)"))
    kinds = ("NEW_HIGH", "MAIN_SPIKE", "SPIKE", "NEW_SPIKE", "LOST_SPIKE", "NOT_COMPARED")
    counts = {k: sum(1 for f in feats if f["status"] == k) for k in kinds}
    summary["counts"] = counts
    if not feats:
        summary["note"] = f"No spike above {thr:.1f} nW on either night"
    else:
        new_high = sorted((f for f in feats if f["status"] == "NEW_HIGH"), key=lambda f: -(f["delta"] or 0))
        main = next((f for f in feats if f["status"] == "MAIN_SPIKE"), None)
        main_new = next((f for f in new_high if f["rank_bef"] == 1), None)
        main_lost = next((f for f in feats if f["status"] == "LOST_SPIKE" and f["rank_bef"] == 1), None)
        main_unseen = next((f for f in feats if f["status"] == "NOT_COMPARED" and f["rank_bef"] == 1), None)
        parts = []
        if new_high:
            top = new_high[0]
            parts.append(f"NEW high intensity at {len(new_high)} place{'s' if len(new_high) > 1 else ''} (biggest rise {fmt(top['rad_bef'])} -> {fmt(top['rad_aft'])} nW)")
        else:
            parts.append("no new high intensity")
        if main:
            parts.append(f"main spike {fmt(main['rad_bef'])} -> {fmt(main['rad_aft'])} nW")
        elif main_new:
            parts.append(f"main spike got brighter ({fmt(main_new['rad_bef'])} -> {fmt(main_new['rad_aft'])} nW)")
        elif main_lost:
            parts.append(f"main spike ({fmt(main_lost['rad_bef'])} nW) gone")
        elif main_unseen:
            parts.append(f"main spike ({fmt(main_unseen['rad_bef'])} nW) not observed after")
        other_lost = counts["LOST_SPIKE"] - (1 if main_lost else 0)
        if other_lost > 0:
            parts.append(f"{other_lost} gone")
        if counts["NOT_COMPARED"] - (1 if main_unseen else 0) > 0:
            parts.append(f"{counts['NOT_COMPARED'] - (1 if main_unseen else 0)} not comparable (cloud/swath gap)")
        summary["note"] = "; ".join(parts)
    return feats, summary


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", help="YYYY-MM-DD night used as 'before' for every region (default: best clear pair per region)")
    ap.add_argument("--after", help="YYYY-MM-DD night used as 'after' (default: best clear pair per region)")
    ap.add_argument("--min-valid", type=float, default=0.20, help="a night is usable for a region if >= this share of the box has accepted pixels (default 0.20, same as the timeline)")
    ap.add_argument("--min-gap-days", type=int, default=3, help="default pair: before and after at least N days apart (default 3)")
    ap.add_argument("--min-overlap", type=float, default=0.15, help="before/after must observe at least this share of the box in common (default 0.15)")
    ap.add_argument("--min-nw", type=float, default=3.0, help="absolute minimum spike radiance in nW (default 3)")
    ap.add_argument("--k", type=float, default=6.0, help="spike must exceed background median + k*robust sigma (default 6)")
    ap.add_argument("--max-spikes", type=int, default=5, help="strongest N spikes kept per night and region (default 5)")
    ap.add_argument("--min-delta", type=float, default=10.0, help="NEW HIGH needs an increase of at least this many nW (default 10)")
    ap.add_argument("--rise", type=float, default=1.0, help="NEW HIGH needs after >= (1 + rise) x before (default 1.0 = at least doubled)")
    ap.add_argument("--lit-nw", type=float, default=1.0, help="a pixel counts as lit from this radiance (default 1 nW; the sensor noise floor is ~0.8 nW)")
    ap.add_argument("--new-nw", type=float, default=3.0, help="a NEW / LOST light must reach / drop from at least this level (default 3 nW)")
    ap.add_argument("--match-px", type=int, default=2, help="peaks within N pixels on both nights are the same site (default 2)")
    ap.add_argument("--out", type=Path, default=ROOT / "outputs/change")
    ap.add_argument("--app-js", type=Path, default=ROOT / "frontend/app.js")
    args = ap.parse_args()
    if bool(args.before) != bool(args.after):
        ap.error("give both --before and --after, or neither")

    nights = A._nights()
    if len(nights) < 2:
        sys.exit("Need at least two nightly rasters in outputs/nightly")
    regions = load_regions(args.app_js)
    print(f"{len(regions)} regions, {len(nights)} nights ({nights[0][0]} .. {nights[-1][0]}), min {args.min_nw} nW, k={args.k}")
    all_feats, summaries = [], {}
    for name, lat, lon in regions:
        feats, summ = process_region(name, lat, lon, nights, args)
        all_feats += feats; summaries[name] = summ
        c = summ.get("counts", {})
        print(f"  {name:14s} {summ.get('before', '-'):>10s} -> {summ.get('after', '-'):>10s}  thr {summ.get('threshold_nw', '-')!s:>6}  "
              f"main {c.get('MAIN_SPIKE', 0)} same {c.get('SPIKE', 0)} NEW {c.get('NEW_SPIKE', 0)} lost {c.get('LOST_SPIKE', 0)}  | {summ.get('note', '')}")

    args.out.mkdir(parents=True, exist_ok=True)
    cols = ["region", "status", "change", "rank_bef", "rank_aft", "rad_bef", "rad_aft", "delta", "ratio", "lat", "lon", "date_bef", "date_aft", "note"]
    for stale in args.out.glob("dnb_spikes.*"):
        stale.unlink()
    if all_feats:
        gdf = gpd.GeoDataFrame([{k: f[k] for k in cols} for f in all_feats], geometry=[f["geometry"] for f in all_feats], crs="EPSG:4326")
        for c in ("rad_bef", "rad_aft", "delta", "ratio"):
            gdf[c] = gdf[c].astype(float).round(3)
        gdf.to_file(args.out / "dnb_spikes.shp", driver="ESRI Shapefile", engine="pyogrio", encoding="utf-8")
    with zipfile.ZipFile(args.out / "dnb_spikes_shapefile.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for part in sorted(args.out.glob("dnb_spikes.*")):
            z.write(part, part.name)

    def clean(v):
        return None if isinstance(v, float) and not math.isfinite(v) else (round(v, 3) if isinstance(v, float) else v)
    geo = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [f["lon"], f["lat"]]},
         "properties": {k: clean(f[k]) for k in cols}} for f in all_feats]}
    (args.out / "dnb_spikes.geojson").write_text(json.dumps(geo, ensure_ascii=False), encoding="utf-8")
    (args.out / "dnb_spikes_summary.json").write_text(json.dumps(
        {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "radius_km": RADIUS_KM,
         "min_nw": args.min_nw, "k": args.k, "min_valid": args.min_valid, "regions": summaries}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nwrote {len(all_feats)} spike points -> {args.out}/dnb_spikes.shp (+ .zip, .geojson, summary.json)")


if __name__ == "__main__":
    main()
