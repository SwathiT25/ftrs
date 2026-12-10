"""New and old lights: compare two nights over a region and say what is a persistent bright spot, what is new, what is lost, and how much area got brighter, dimmer, new or lost.

A port of the JPSS project's `dnb_spike_change.py`, on the nightly GeoTIFFs. A night is both satellites merged (the brighter of the two in each cell). Rules:
  threshold    max(3 nW, median of all lit cells of both nights + 6 x 1.4826 x MAD)
  peak         a cell equal to the maximum of its 5 x 5 neighbourhood and at or above the threshold (a flat top counts once); the 5 strongest per night
  match        strongest "after" peak first, to the nearest unmatched "before" peak within 2 cells
  statuses     MAIN_SPIKE (the strongest before-peak persists), SPIKE, NEW_SPIKE, LOST_SPIKE, NOT_COMPARED (too little observed), and NEW_HIGH
  NEW_HIGH     both nights observed, after at or above the threshold, up by at least 10 nW and at least doubled
  change area  km2 of new (<1 -> >=3 nW), lost (>=3 -> <1), brightening (both lit, x1.5), dimming (both lit, /1.5) and stable light, over cells both nights observed
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

import numpy as np

from ..infrastructure import nas_paths, repository
from . import best_product

KM_DEG = 111.32
BRIGHTER, DIMMER = 1.5, 1 / 1.5
MATCH_PX = 2
TOP_N = 5
MIN_USABLE = 0.20          # a night is usable over the region when this share of cells was seen
MIN_COMMON = 0.15          # the two nights must share at least this much seen area
MIN_GAP_DAYS = 3
MAX_SPAN_DEG = 3.0         # the region is read in full: keep it a region, not a country
LIT_NW, NEW_NW = 1.0, 3.0
MIN_DELTA, RISE = 10.0, 1.0


class TooBig(ValueError):
    pass


def _read_night(day: date, bounds: tuple[float, float, float, float]) -> tuple[Optional[np.ndarray], Any]:
    """The night over the box: the brighter of the satellites in each cell, negatives as no data. Returns (array, window transform) or (None, None) when the box misses the raster."""
    import rasterio
    from rasterio.windows import Window, from_bounds

    rows = repository.get_night(day)
    out: Optional[np.ndarray] = None
    tr = None
    for r in rows:
        with rasterio.open(nas_paths.resolve(r["tif"])) as src:
            w, s, e, n = bounds
            b = src.bounds
            if e < b.left or w > b.right or n < b.bottom or s > b.top:
                continue
            win = from_bounds(max(w, b.left), max(s, b.bottom), min(e, b.right), min(n, b.top), transform=src.transform)
            win = Window(int(np.floor(win.col_off)), int(np.floor(win.row_off)), max(1, int(np.ceil(win.width))), max(1, int(np.ceil(win.height)))).intersection(Window(0, 0, src.width, src.height))
            a = src.read(1, window=win, masked=False).astype("float64")
            a[a < 0] = np.nan
            if out is None:
                out, tr = a, src.window_transform(win)
            elif a.shape == out.shape:
                out = np.fmax(out, a)
    return out, tr


def _peaks(a: np.ndarray, thr: float, top: int = TOP_N) -> list[tuple[int, int, float]]:
    from scipy.ndimage import label, maximum_filter

    filled = np.where(np.isfinite(a), a, -np.inf)
    cand = (filled == maximum_filter(filled, size=5, mode="nearest")) & (filled >= thr)
    lab, n = label(cand, structure=np.ones((3, 3)))
    out = []
    for i in range(1, n + 1):
        ys, xs = np.nonzero(lab == i)
        k = int(np.argmax(filled[ys, xs]))
        out.append((int(ys[k]), int(xs[k]), float(filled[ys[k], xs[k]])))
    out.sort(key=lambda p: -p[2])
    return out[:top]


def _match(after: list, before: list) -> dict[int, int]:
    used: set[int] = set()
    pairs: dict[int, int] = {}
    for ai, (ay, ax, _v) in enumerate(after):
        best, bd = None, 99
        for bi, (by, bx, _w) in enumerate(before):
            if bi in used:
                continue
            d = max(abs(ay - by), abs(ax - bx))
            if d <= MATCH_PX and d < bd:
                best, bd = bi, d
        if best is not None:
            used.add(best); pairs[ai] = best
    return pairs


def _win(a: np.ndarray, y: int, x: int) -> np.ndarray:
    return a[max(0, y - MATCH_PX): y + MATCH_PX + 1, max(0, x - MATCH_PX): x + MATCH_PX + 1]


def _share(w: np.ndarray) -> float:
    return float(np.isfinite(w).mean()) if w.size else 0.0


def choose_pair(candidates: list[date], arrays: dict[date, np.ndarray]) -> Optional[tuple[date, date]]:
    """Among nights usable over the region and at least 3 days apart, the pair that was seen together over the most area (a bigger gap breaks a tie)."""
    usable = [d for d in sorted(candidates) if _share(arrays[d]) >= MIN_USABLE]
    best, key = None, (-1.0, -1)
    for i, d1 in enumerate(usable):
        for d2 in usable[i + 1:]:
            gap = (d2 - d1).days
            if gap < MIN_GAP_DAYS:
                continue
            common = float((np.isfinite(arrays[d1]) & np.isfinite(arrays[d2])).mean())
            if common >= MIN_COMMON and (common, gap) > key:
                best, key = (d1, d2), (common, gap)
    return best


def spikes(region: dict[str, Any], before: Optional[date] = None, after: Optional[date] = None, nights: Optional[list[date]] = None) -> dict[str, Any]:
    """Compare two nights over a region (a dict with `name` and a Polygon `geometry`). With no dates given, the best pair among `nights` (default: every registered night) is chosen."""
    from shapely.geometry import shape

    w, s, e, n = shape(region["geometry"]).bounds
    if (e - w) > MAX_SPAN_DEG or (n - s) > MAX_SPAN_DEG:
        raise TooBig(f"The region is wider than {MAX_SPAN_DEG:g} degrees; spikes are found over a region, draw a smaller one.")
    bounds = (w, s, e, n)
    if before is None or after is None:
        days = nights or [date.fromisoformat(d["date"]) for d in _dates() if d["state"] == "accepted"]
        arrays: dict[date, np.ndarray] = {}
        for d in days:
            a, _ = _read_night(d, bounds)
            if a is not None:
                arrays[d] = a
        pair = choose_pair(list(arrays), arrays)
        if not pair:
            return {"region": region.get("name"), "status": "no_pair", "note": "No two nights, at least 3 days apart, were both seen over this region well enough to compare.", "features": {"type": "FeatureCollection", "features": []}}
        before, after = pair
    a_b, tr = _read_night(before, bounds)
    a_a, _ = _read_night(after, bounds)
    if a_b is None or a_a is None or a_b.shape != a_a.shape:
        return {"region": region.get("name"), "status": "no_data", "note": "The region is outside the night-light raster.", "features": {"type": "FeatureCollection", "features": []}}

    both = np.concatenate([a_b[np.isfinite(a_b)], a_a[np.isfinite(a_a)]])
    if both.size == 0:
        return {"region": region.get("name"), "status": "no_data", "note": "Neither night has any light over the region.", "features": {"type": "FeatureCollection", "features": []}}
    med = float(np.median(both))
    mad = float(np.median(np.abs(both - med)))
    thr = max(3.0, med + 6 * 1.4826 * mad)
    pb, pa = _peaks(a_b, thr), _peaks(a_a, thr)
    pairs = _match(pa, pb)
    matched_b = set(pairs.values())

    feats: list[dict[str, Any]] = []

    def xy(y: int, x: int) -> tuple[float, float]:
        lon, lat = tr * (x + 0.5, y + 0.5)
        return round(float(lon), 5), round(float(lat), 5)

    def add(status: str, change: str, y: int, x: int, rb: Optional[int], ra: Optional[int], vb: Optional[float], va: Optional[float], note: str = "") -> None:
        lon, lat = xy(y, x)
        ratio = (va / vb) if (vb and va is not None and vb > 0) else None
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": {
            "region": region.get("name"), "status": status, "change": change, "rank_bef": rb, "rank_aft": ra, "rad_bef": None if vb is None else round(vb, 3), "rad_aft": None if va is None else round(va, 3),
            "delta": None if (vb is None or va is None) else round(va - vb, 3), "ratio": None if ratio is None else round(ratio, 3), "lat": lat, "lon": lon,
            "date_bef": before.isoformat(), "date_aft": after.isoformat(), "note": note, "_y": y, "_x": x}})

    def tag(ratio: Optional[float]) -> str:
        return "SAME" if ratio is None else "BRIGHTER" if ratio >= BRIGHTER else "DIMMER" if ratio <= DIMMER else "SAME"

    for ai, (ay, ax, av) in enumerate(pa):
        if ai in pairs:
            by, bx, bv = pb[pairs[ai]]
            add("MAIN_SPIKE" if pairs[ai] == 0 else "SPIKE", tag(av / bv if bv > 0 else None), ay, ax, pairs[ai] + 1, ai + 1, bv, av, "present on both nights")
            continue
        w_b = _win(a_b, ay, ax)
        if _share(w_b) >= 0.5:
            mx = float(np.nanmax(w_b)) if np.isfinite(w_b).any() else 0.0
            if mx >= thr:
                add("SPIKE", tag(av / mx if mx > 0 else None), ay, ax, None, ai + 1, mx, av, "was just below the top of the first night")
            else:
                add("NEW_SPIKE", "NEW", ay, ax, None, ai + 1, mx, av, "not there on the first night")
        else:
            add("NOT_COMPARED", "NO_DATA", ay, ax, None, ai + 1, None, av, "the first night was not seen here")
    for bi, (by, bx, bv) in enumerate(pb):
        if bi in matched_b:
            continue
        w_a = _win(a_a, by, bx)
        if _share(w_a) >= 0.5:
            mx = float(np.nanmax(w_a)) if np.isfinite(w_a).any() else 0.0
            if mx >= thr:
                add("MAIN_SPIKE" if bi == 0 else "SPIKE", tag(mx / bv if bv > 0 else None), by, bx, bi + 1, None, bv, mx, "still there, below the top of the second night")
            else:
                add("LOST_SPIKE", "LOST", by, bx, bi + 1, None, bv, mx, "gone on the second night")
        else:
            add("NOT_COMPARED", "NO_DATA", by, bx, bi + 1, None, bv, None, "the second night was not seen here")

    def qualifies(vb: Optional[float], va: Optional[float]) -> bool:
        return vb is not None and va is not None and va >= thr and (va - vb) >= MIN_DELTA and va >= (1 + RISE) * vb

    for f in feats:
        p = f["properties"]
        if p["status"] in ("MAIN_SPIKE", "SPIKE", "NEW_SPIKE") and qualifies(p["rad_bef"], p["rad_aft"]):
            p["status"], p["change"], p["note"] = "NEW_HIGH", "NEW_HIGH", "much brighter than on the first night"
    # extra new-highs: local maxima of the difference over cells both nights saw
    from scipy.ndimage import label, maximum_filter

    both_seen = np.isfinite(a_b) & np.isfinite(a_a)
    diff = np.where(both_seen, a_a - a_b, -np.inf)
    ok = both_seen & (a_a >= thr) & (diff >= MIN_DELTA) & (a_a >= (1 + RISE) * np.where(both_seen, a_b, np.inf))
    cand = ok & (diff == maximum_filter(diff, size=5, mode="nearest"))
    lab, cnt = label(cand, structure=np.ones((3, 3)))
    extra = []
    for i in range(1, cnt + 1):
        ys, xs = np.nonzero(lab == i)
        k = int(np.argmax(diff[ys, xs]))
        extra.append((int(ys[k]), int(xs[k]), float(diff[ys[k], xs[k]])))
    extra.sort(key=lambda t: -t[2])
    taken = [(f["properties"]["_y"], f["properties"]["_x"]) for f in feats]
    for y, x, _d in extra[:TOP_N]:
        if any(max(abs(y - ty), abs(x - tx)) <= MATCH_PX for ty, tx in taken):
            continue
        add("NEW_HIGH", "NEW_HIGH", y, x, None, None, float(a_b[y, x]), float(a_a[y, x]), "much brighter than on the first night")
    for f in feats:
        f["properties"].pop("_y", None); f["properties"].pop("_x", None)

    # change area over cells both nights saw
    lat0 = (s + n) / 2
    px_km2 = abs(tr.a) * KM_DEG * np.cos(np.radians(lat0)) * abs(tr.e) * KM_DEG
    bb, aa = a_b[both_seen], a_a[both_seen]
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = aa / bb
    lit_b, lit_a = bb >= LIT_NW, aa >= LIT_NW
    area = {"new_lights": int(((bb < LIT_NW) & (aa >= NEW_NW)).sum()), "lost_lights": int(((bb >= NEW_NW) & (aa < LIT_NW)).sum()), "brightening": int((lit_b & lit_a & (ratio >= BRIGHTER)).sum()),
            "dimming": int((lit_b & lit_a & (ratio <= DIMMER)).sum()), "stable": int((lit_b & lit_a & (ratio > DIMMER) & (ratio < BRIGHTER)).sum())}
    change_area = {k: round(v * float(px_km2), 3) for k, v in area.items()}
    change_area.update(compared_km2=round(int(both_seen.sum()) * float(px_km2), 3), box_km2=round(a_b.size * float(px_km2), 3))
    counts: dict[str, int] = {}
    for f in feats:
        counts[f["properties"]["status"]] = counts.get(f["properties"]["status"], 0) + 1
    return {"region": region.get("name"), "status": "ok", "before": before.isoformat(), "after": after.isoformat(), "threshold_nw": round(thr, 3), "counts": counts, "change_area_km2": change_area,
            "overlap_share": round(float(both_seen.mean()), 3), "features": {"type": "FeatureCollection", "features": feats}}


def _dates() -> list[dict[str, Any]]:
    from . import dates

    return dates()
