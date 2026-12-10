#!/usr/bin/env python3
"""Light-change ALERTS for the 20 monitored regions (20 km box), from the RAW DNB frames (no filtering before detection).

Method (raw first, relative, robust):
  1. Each night's raw frame (outputs/region_raw/*.npy, NOAA-20+21 per-cell max) is shrunk 3x3 to ~0.8 km cells (~ one VIIRS pixel).
  2. Per night the box BACKGROUND (25th percentile of the observed cells) is divided out:  rel = log10(radiance / background).
     Moonlight / haze / thin cloud lift the whole box together, so they cancel here instead of being filtered away.
  3. Per cell, the history of previous nights (causal, up to --hist nights, needs >= --min-hist) gives a median and a robust spread (MAD).
     SPIKE  = rel above the cell's own history by >= --k sigma AND >= --min-rise (log10) AND radiance >= --min-nw.
     Neighbouring cells (dilated by 1) are ONE event (radiance bleeds); the event is placed at its brightest cell.
  4. Events become ALERTS that are tracked night by night:
        INFO       first detection (shows an emoji)
        AVERAGE    a later night, footprint peak >= --esc-avg x first peak    (still rising)
        HIGH       a later night, footprint peak >= --esc-high x first peak
        RESOLVED   footprint peak <= --fade x first peak on 2 observed nights in a row  -> NOT shown, only written to the fade log
     Nights that did not observe the footprint (cloud / swath gap) do not count either way.
     No new alert inside an active alert's footprint, nor for --suppress-nights after it resolved (default 7: a guess, tune on the replay).
  5. REGION events: BLACKOUT (lit cells lost >= 75% of their usual light) / FLOOD (>= 3x), judged on cells that were lit in the history.
  6. CONTEXT (only for nights/regions that have an event): cloud share, moon illumination, view angle, overpass time UTC+IST are looked up
     afterwards and give the stated CAUSE and the CONFIDENCE. They never remove an alert.

Outputs (outputs/change/):
    region_changes.csv        the table: every alert / blackout / flood row
    region_alerts.json        alert registry (state, level, history per alert) + per-night replay counts, read by the API/UI
    region_fade_log.csv       quiet log: alerts that faded
Usage:
    PYTHONPATH=service ../common_venv/bin/python tools/region_change_alerts.py                       # all 20 regions, all nights
    PYTHONPATH=service ../common_venv/bin/python tools/region_change_alerts.py --regions Korla-1 --no-context   # quick test
    --build-missing  build region frames that are not cached yet (reads granules from the NAS)
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
sys.path.insert(0, str(ROOT / "tools"))
from jpss_live import raw_dnb  # noqa: E402
import region_night_quality as rq  # noqa: E402  (REGIONS, box(), region_night() for the context lookup)

OUT = ROOT / "outputs" / "change"
BLOCK = 3
CELL_DEG = raw_dnb.CELL * BLOCK
BG_PCT = 25


MOONLIT = {}           # region -> {date: details}: nights where the whole box is washed out by moonlight (not analysed, only flagged)
NIGHT_MOON = {}        # date -> {moon_illum, lunar_zenith_min}  (tools/build_night_moon.py)
THICK_MASK = False     # set by --thick-cloud-mask: drop thick-cloud cells (cloud class 0) before detection


def load_frames(name, lat, lon, dates, build):
    s, w, n, e = rq.box(lat, lon)
    frames = {}
    for d in dates:
        f = raw_dnb.CACHE / f"{raw_dnb._key((s, w, n, e), d)}.npy"
        if not f.is_file() and build:
            try:
                raw_dnb.raw_frame((s, w, n, e), d)
            except Exception as ex:
                print(f"  [warn] build {name} {d}: {ex}", flush=True)
        if THICK_MASK:
            g = raw_dnb.CACHE / f"{raw_dnb._key((s, w, n, e), d)}_nothick.npy"
            if g.is_file():
                frames[d] = np.load(g)     # radiance with thick-cloud pixels removed (NaN = not observed)
                continue
            print(f"  [warn] {name} {d}: no thick-cloud frame (run build_region_thick_cloud.py); night skipped", flush=True)
            continue
        if f.is_file():
            frames[d] = np.load(f)
    return frames, (s, w, n, e)


def shrink(g):
    """3x3 block mean, a cell is observed only if >= 4 of its 9 source cells are."""
    r, c = (g.shape[0] // BLOCK) * BLOCK, (g.shape[1] // BLOCK) * BLOCK
    b = g[:r, :c].reshape(r // BLOCK, BLOCK, c // BLOCK, BLOCK)
    cnt = np.isfinite(b).sum(axis=(1, 3))
    tot = np.nansum(np.where(np.isfinite(b), b, 0), axis=(1, 3))
    out = np.where(cnt >= 4, tot / np.maximum(cnt, 1), np.nan)
    return out.astype(np.float32)


def rel_of(v, a):
    ok = np.isfinite(v)
    if ok.sum() < a.min_cells:
        return None, None
    bg = max(float(np.nanpercentile(v[ok], BG_PCT)), 0.05)
    r = np.full(v.shape, np.nan, np.float32)
    r[ok] = np.log10(np.maximum(v[ok], 0.05) / bg)
    return r, bg


def km2(cells, lat):
    return cells * (CELL_DEG * 111.32) ** 2 * math.cos(math.radians(lat))


def cell_latlon(rc, box, shape):
    s, w, n, e = box
    r, c = rc
    return n - (r + 0.5) * CELL_DEG, w + (c + 0.5) * CELL_DEG


def run_region(name, lat, lon, dates, a):
    frames, box = load_frames(name, lat, lon, dates, a.build_missing)
    nights = [d for d in dates if d in frames]
    V, R, BG = {}, {}, {}
    for d in nights:
        v = shrink(frames[d])
        r, bg = rel_of(v, a)
        if r is None:
            continue
        V[d], R[d], BG[d] = v, r, bg
    obs_nights = [d for d in nights if d in R]
    # ---- fully moonlit nights: moon above the horizon at the overpass AND the box background >= --moon-wash x this region's dark-night background ----
    dark = [BG[x] for x in obs_nights if (NIGHT_MOON.get(x) or {}).get("lunar_zenith_min") is not None and NIGHT_MOON[x]["lunar_zenith_min"] >= 100]
    dark_bg = float(np.median(dark)) if len(dark) >= 3 else None
    moonlit = set()
    if dark_bg and not a.no_moon_flag:
        for x in obs_nights:
            nm = NIGHT_MOON.get(x) or {}
            if nm.get("lunar_zenith_min") is not None and nm["lunar_zenith_min"] < 90 and BG[x] >= a.moon_wash * dark_bg:
                moonlit.add(x)
                MOONLIT.setdefault(name, {})[x] = {"background_nw": round(BG[x], 2), "dark_baseline_nw": round(dark_bg, 2), "times_normal": round(BG[x] / dark_bg, 1),
                                                   "moon_illum_pct": nm.get("moon_illum"), "moon_elevation_deg": round(90 - nm["lunar_zenith_min"], 1)}
    rows, alerts, fades, replay = [], [], [], {d: {"new": 0, "escalated": 0, "faded": 0, "suppressed": 0} for d in obs_nights}
    active, resolved_at = [], []          # alerts being tracked / (footprint mask, night index when resolved)
    black_state = {"FLOOD": None, "BLACKOUT": None}
    shape = None
    for i, d in enumerate(obs_nights):
        v, r = V[d], R[d]
        shape = v.shape
        d0 = datetime.fromisoformat(d)
        if d in moonlit:
            continue                      # FULLY MOONLIT: not checked, only flagged (see MOONLIT / moonlit_nights.json)
        prev = [x for x in obs_nights[:i] if x not in moonlit and (d0 - datetime.fromisoformat(x)).days <= a.hist_days][-a.hist:]   # only recent nights: a baseline months old is a different season
        bgs = [BG[x] for x in prev if x in BG]
        if len(bgs) >= 3 and BG[d] > a.wash * float(np.median(bgs)):
            continue                      # moon / haze washed night: the whole box background is far above normal -> tonight tells nothing, do not track or alert
        # ---- track existing alerts on this night ----
        for al in active:
            fp = al["_fp"]
            ob = np.isfinite(v) & fp
            if ob.sum() < max(1, 0.5 * fp.sum()):
                continue                                      # footprint not observed tonight: no information
            pk = float(np.nanmax(v[ob]))
            # compare in BACKGROUND-NORMALISED units: a moonlit / hazy night lifts the whole box, which must not look like a brightening
            ratio = (pk / BG[d]) / al["first_rel"]
            al["history"].append({"date": d, "peak_nw": round(pk, 2), "x_first": round(ratio, 2)})
            al["_ratios"].append(ratio)
            rr = min(al["_ratios"][-2:]) if len(al["_ratios"]) >= 2 else 0.0     # escalate only when 2 observed nights in a row agree
            if rr >= a.esc_high and al["level"] != "HIGH":
                al["level"] = "HIGH"; al["state"] = "ESCALATED"; al["escalated_date"] = d; replay[d]["escalated"] += 1
            elif rr >= a.esc_avg and al["level"] == "INFO":
                al["level"] = "AVERAGE"; al["state"] = "ESCALATED"; al["escalated_date"] = d; replay[d]["escalated"] += 1
            if ratio <= a.fade:
                al["_low"] += 1
            else:
                al["_low"] = 0
            if al["_low"] >= 2:
                al["state"] = "RESOLVED"; al["resolved_date"] = d; al["_res_i"] = i; replay[d]["faded"] += 1
                fades.append({"region": name, "alert_id": al["id"], "first_date": al["first_date"], "resolved_date": d, "peak_first_nw": al["first_peak_nw"],
                              "peak_last_nw": round(pk, 2), "lat": al["lat"], "lon": al["lon"], "note": "faded: below %.0f%% of first peak on 2 nights" % (a.fade * 100)})
        still = []
        for al in active:
            (resolved_at if al["state"] == "RESOLVED" else still).append(al)
        active = still
        # ---- new spikes (needs history) ----
        hist = [R[x] for x in prev if x in R]
        if len(hist) >= a.min_hist:
            H = np.stack(hist)
            cnt = np.isfinite(H).sum(axis=0)
            med = np.nanmedian(H, axis=0)
            mad = np.nanmedian(np.abs(H - med), axis=0)
            sig = np.maximum(1.4826 * mad, a.min_sigma)
            z = (r - med) / sig
            okh = (cnt >= a.min_hist) & np.isfinite(r)
            spike = okh & (z >= a.k) & ((r - med) >= a.min_rise) & (v >= a.min_nw)
            blocked = np.zeros(spike.shape, bool)
            for al in active:
                blocked |= ndi.binary_dilation(al["_fp"], iterations=2)
            for al in resolved_at:
                if i - al["_res_i"] <= a.suppress_nights:
                    blocked |= ndi.binary_dilation(al["_fp"], iterations=2)
            lab, nlab = ndi.label(ndi.binary_dilation(spike, iterations=1))
            for k in range(1, nlab + 1):
                comp = lab == k
                cells = comp & spike
                n_cells = int(cells.sum())
                if n_cells == 0:
                    continue
                zmax = float(np.nanmax(np.where(cells, z, -np.inf)))
                if n_cells < a.min_cluster and zmax < a.single_z:
                    continue                                   # a lone cell must be really exceptional
                if (cells & blocked).any():
                    replay[d]["suppressed"] += 1
                    continue
                idx = np.unravel_index(np.nanargmax(np.where(cells, v, -np.inf)), v.shape)
                la, lo = cell_latlon(idx, box, v.shape)
                fp = ndi.binary_dilation(cells, iterations=2)
                base_nw = float(10 ** med[idx] * BG[d]) if np.isfinite(med[idx]) else None
                al = {"id": f"{name.replace(' ', '')}-{d}-{len(alerts)+1}", "region": name, "type": "SPIKE", "level": "INFO", "state": "DETECTED",
                      "first_date": d, "lat": round(la, 5), "lon": round(lo, 5), "first_peak_nw": round(float(v[idx]), 2),
                      "baseline_nw": round(base_nw, 2) if base_nw else None, "z": round(zmax, 1), "cells": n_cells, "footprint_km2": round(km2(int(fp.sum()), lat), 2),
                      "history": [{"date": d, "peak_nw": round(float(v[idx]), 2), "x_first": 1.0}], "escalated_date": None, "resolved_date": None, "_fp": fp, "_low": 0,
                      "first_rel": float(v[idx]) / BG[d], "_ratios": []}
                alerts.append(al); active.append(al); replay[d]["new"] += 1
        # ---- region-level blackout / flood on cells that were lit in the history ----
        if len(hist) >= a.min_hist:
            Hv = np.stack([V[x] for x in prev if x in V])
            base_v = np.nanmedian(Hv, axis=0)
            lit = np.isfinite(base_v) & (base_v >= a.lit_nw)
            seen = lit & np.isfinite(v)
            if lit.sum() >= 5 and seen.sum() >= 0.5 * lit.sum():
                ratio = float(np.nansum(v[seen]) / np.nansum(base_v[seen]))
                kind = "BLACKOUT" if ratio <= a.black else ("FLOOD" if ratio >= a.flood else None)
                for kk in black_state:
                    if kk != kind:
                        black_state[kk] = None
                if kind:
                    first = black_state[kind] is None
                    if first:
                        black_state[kind] = d
                    rows.append({"date": d, "region": name, "type": kind, "level": "AVERAGE", "state": "NEW" if first else "CONTINUING", "alert_id": f"{name.replace(' ', '')}-{kind}-{black_state[kind]}",
                                 "lat": round(lat, 5), "lon": round(lon, 5), "peak_nw": None, "baseline_nw": None, "ratio": round(ratio, 2), "footprint_km2": None,
                                 "lit_cells": int(seen.sum())})
            else:
                black_state["BLACKOUT"] = black_state["FLOOD"] = None
    for al in alerts:
        al.pop("_fp", None); al.pop("_low", None); al.pop("_res_i", None); al.pop("first_rel", None); al.pop("_ratios", None)
    return alerts, fades, rows, replay, len(obs_nights)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regions", default="")
    ap.add_argument("--dates", default="", help="default: every night that has a raw layer (outputs/pngs_raw/*.json)")
    ap.add_argument("--hist", type=int, default=12)
    ap.add_argument("--hist-days", type=int, default=30, help="baseline uses only nights within this many days before")
    ap.add_argument("--min-hist", type=int, default=5)
    ap.add_argument("--min-cells", type=int, default=800, help="observed cells (0.8 km) needed in the box for a night to count")
    ap.add_argument("--k", type=float, default=4.0)
    ap.add_argument("--min-rise", type=float, default=0.30, help="log10 above the cell's history (0.30 = 2x)")
    ap.add_argument("--min-sigma", type=float, default=0.12)
    ap.add_argument("--min-nw", type=float, default=3.0)
    ap.add_argument("--min-cluster", type=int, default=2)
    ap.add_argument("--single-z", type=float, default=7.0)
    ap.add_argument("--esc-avg", type=float, default=1.5)
    ap.add_argument("--esc-high", type=float, default=3.0)
    ap.add_argument("--fade", type=float, default=0.5)
    ap.add_argument("--suppress-nights", type=int, default=7)
    ap.add_argument("--wash", type=float, default=3.0, help="a night whose box background is > this x the recent median is treated as unobserved")
    ap.add_argument("--lit-nw", type=float, default=5.0)
    ap.add_argument("--black", type=float, default=0.25)
    ap.add_argument("--flood", type=float, default=3.0)
    ap.add_argument("--thick-cloud-mask", action="store_true", help="detect only outside thick cloud (cloud class 0); needs tools/build_region_thick_cloud.py first")
    ap.add_argument("--moon-wash", type=float, default=3.0, help="a night is FULLY MOONLIT (flagged, not analysed) when the moon is up and the box background is >= this x the region's dark-night background")
    ap.add_argument("--no-moon-flag", action="store_true", help="do not flag / skip fully moonlit nights")
    ap.add_argument("--no-context", action="store_true", help="skip the cloud/moon/overpass lookup (reads granules from the NAS)")
    ap.add_argument("--build-missing", action="store_true")
    a = ap.parse_args()
    global THICK_MASK
    THICK_MASK = a.thick_cloud_mask
    nm_path = OUT / "night_moon.json"
    if nm_path.is_file():
        NIGHT_MOON.update(json.loads(nm_path.read_text()))
    else:
        print("[warn] outputs/change/night_moon.json missing - run tools/build_night_moon.py; moonlit nights will not be flagged", flush=True)
    dates = [d for d in a.dates.split(",") if d] or sorted(p.stem for p in (ROOT / "outputs/pngs_raw").glob("*.json"))
    regs = [r for r in rq.REGIONS if not a.regions or r[0] in a.regions.split(",")]
    OUT.mkdir(parents=True, exist_ok=True)
    all_alerts, all_fades, all_rows, replay_tot, obs_counts = [], [], [], {}, {}
    for name, lat, lon in regs:
        al, fa, rows, rep, nobs = run_region(name, lat, lon, dates, a)
        obs_counts[name] = nobs
        all_alerts += al; all_fades += fa; all_rows += rows
        for d, c in rep.items():
            t = replay_tot.setdefault(d, {"new": 0, "escalated": 0, "faded": 0, "suppressed": 0})
            for k, v in c.items():
                t[k] += v
        print(f"{name:14s} nights {nobs:2d}  alerts {len(al):2d}  (INFO {sum(x['level']=='INFO' for x in al)}, AVG {sum(x['level']=='AVERAGE' for x in al)}, HIGH {sum(x['level']=='HIGH' for x in al)})  faded {len(fa)}  region events {len(rows)}", flush=True)
    # ---- context (cause + confidence + overpass time) only where something happened ----
    ctx_path = OUT / "context_cache.json"
    ctx = json.loads(ctx_path.read_text()) if ctx_path.is_file() else {}
    def context(region, d):
        key = f"{region}|{d}"
        if key not in ctx and not a.no_context:
            lat, lon = next((la, lo) for n, la, lo in rq.REGIONS if n == region)
            try:
                ctx[key] = rq.region_night(region, lat, lon, d)
            except Exception as ex:
                ctx[key] = {"state": "ERR", "err": str(ex)}
        return ctx.get(key)
    def explain(c):
        if not c or c.get("state") in (None, "ERR", "NO_DATA"):
            return "unknown (no context)", "LOW"
        causes = []
        if (c.get("cloud_share") or 0) > 0.5 and (c.get("cloud_cover") or 0) >= 0.5:
            causes.append("cloud (%d%% of box)" % round(100 * c["cloud_share"]))
        if (c.get("moon_share") or 0) > 0.5:
            causes.append("moonlight (%d%% illum.)" % round(c.get("moon_illum_pct") or 0))
        if (c.get("view_share") or 0) > 0.5:
            causes.append("swath edge (view>60 deg)")
        if (c.get("day_share") or 0) > 0.5:
            causes.append("daylight/twilight")
        if causes:
            return "possible: " + ", ".join(causes), "LOW"
        if (c.get("cloud_cover") or 0) < 0.5:
            return "cloud status unknown (no cloud mask for this night)", "MEDIUM" if (c.get("granules") or 0) >= 2 else "LOW"
        return "no obvious artefact (clear, low moon)", ("HIGH" if (c.get("usable_share") or 0) >= 0.5 else "MEDIUM")
    table = []
    for al in all_alerts:
        c = context(al["region"], al["first_date"])
        cause, conf = explain(c)
        al["cause"], al["confidence"] = cause, conf
        al["first_seen_utc"] = (c or {}).get("first_utc"); al["first_seen_ist"] = (c or {}).get("first_ist")
        table.append({"date": al["first_date"], "region": al["region"], "type": "SPIKE", "level": al["level"], "state": al["state"], "alert_id": al["id"], "lat": al["lat"], "lon": al["lon"],
                      "peak_nw": al["first_peak_nw"], "baseline_nw": al["baseline_nw"], "ratio": round(al["first_peak_nw"] / al["baseline_nw"], 1) if al["baseline_nw"] else None,
                      "footprint_km2": al["footprint_km2"], "lit_cells": al["cells"], "later_peaks": " ".join(str(h["peak_nw"]) for h in al["history"][1:]), "first_utc": al["first_seen_utc"],
                      "first_ist": al["first_seen_ist"], "cause": cause, "confidence": conf})
    for r in all_rows:
        c = context(r["region"], r["date"])
        r["cause"], r["confidence"] = explain(c)
        r["first_utc"] = (c or {}).get("first_utc"); r["first_ist"] = (c or {}).get("first_ist")
        table.append(r)
    ctx_path.write_text(json.dumps(ctx))
    table.sort(key=lambda r: (r["date"], r["region"]))
    keys = ["date", "region", "type", "level", "state", "alert_id", "lat", "lon", "peak_nw", "baseline_nw", "ratio", "footprint_km2", "lit_cells", "later_peaks", "first_utc", "first_ist", "cause", "confidence"]
    with open(OUT / "region_changes.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, keys, extrasaction="ignore"); w.writeheader(); w.writerows(table)
    with open(OUT / "region_fade_log.csv", "w", newline="") as fh:
        fk = ["region", "alert_id", "first_date", "resolved_date", "peak_first_nw", "peak_last_nw", "lat", "lon", "note"]
        w = csv.DictWriter(fh, fk); w.writeheader(); w.writerows(all_fades)
    reg = {"generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "params": {k: v for k, v in vars(a).items()}, "alerts": all_alerts,
           "region_events": all_rows, "fades": all_fades, "replay_per_night": dict(sorted(replay_tot.items())), "observed_nights": obs_counts, "moonlit_nights": MOONLIT}
    (OUT / "region_alerts.json").write_text(json.dumps(reg, indent=1, default=str))
    (OUT / "moonlit_nights.json").write_text(json.dumps({"rule": "moon above the horizon at the overpass and box background >= %.1f x the region's dark-night background" % a.moon_wash, "regions": MOONLIT}, indent=1))
    print("fully moonlit region-nights flagged (not analysed): %d" % sum(len(v) for v in MOONLIT.values()), flush=True)
    print("\nreplay: new alerts / escalations / fades / suppressed per night (all regions)")
    for d, c in sorted(replay_tot.items()):
        print(d, c)
    print(f"\n{len(all_alerts)} alerts, {len(all_rows)} region events, {len(all_fades)} faded -> {OUT}/region_changes.csv")


if __name__ == "__main__":
    main()
