"""Rebuild an isolated, resumable quality-filtered release for the map and graphs."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import shutil
import sys
from pathlib import Path

import numpy as np
import polars as pl

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "service"))
sys.path.insert(0, str(PROJECT_ROOT))

from jpss_live.adaptive import adaptive_imap
from jpss_live.config import load_config
from jpss_live.observation_quality import QUALITY_VERSION, REJECTION_FLAGS
from jpss_live.preprocess import run_preprocess
from jpss_live.storage import output_root
from jpss_live.table import run_table
from jpss_live.quality_layers import build_quality_layers
from tools.build_daily_dnb_overlays import write_daily_output, OVERLAY_RESOLUTION_DEG


def release_root(config):
    return Path(config.get("quality_display_root") or output_root(config) / "data/quality_v2")


def build_clean_overlay(cfg, night, paths, root, manifest):
    west, south, east, north = cfg["region_bbox"]
    width = math.ceil((east-west)/OVERLAY_RESOLUTION_DEG)
    height = math.ceil((north-south)/OVERLAY_RESOLUTION_DEG)
    frame = pl.scan_parquet([str(path) for path in paths]).select("lon", "lat", "rad_nW", "satellite").collect()
    if not frame.height:
        return None
    satellites = sorted(frame["satellite"].unique().to_list())
    lon, lat, values = frame["lon"].to_numpy(), frame["lat"].to_numpy(), frame["rad_nW"].to_numpy()
    rows, cols = np.floor((north-lat)/OVERLAY_RESOLUTION_DEG).astype(int), np.floor((lon-west)/OVERLAY_RESOLUTION_DEG).astype(int)
    valid = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width) & np.isfinite(values) & (values > 0)
    ids, values = (rows[valid]*width+cols[valid]), values[valid]
    if not values.size:
        return None
    order = np.lexsort((values, ids))
    ids, values = ids[order], values[order]
    starts = np.r_[0, np.flatnonzero(np.diff(ids))+1]
    ends = np.r_[starts[1:], ids.size]
    count = ends-starts
    medians = (values[starts+(count-1)//2]+values[starts+count//2])/2
    mosaic = np.zeros((height, width), dtype=np.float32)
    hits = np.zeros((height, width), dtype=np.uint16)
    mosaic.flat[ids[starts]] = medians*1e-9
    hits.flat[ids[starts]] = np.minimum(count,65535)
    quality = {"quality_filtered": True, "quality_version": QUALITY_VERSION,
               "projection_version": QUALITY_VERSION,
               "high_min_nW": float(cfg.get("intensity_classes",{}).get("average_max_nW",30.0)),
               "source_granule_count": sum(r["accepted"] > 0 for r in manifest["quality_records"] if night == "range" or r["night_id"] == night),
               "cloud_clear_confidence": cfg["clear_confidence_required"], "moon_illum_units": "fraction",
               "source_native_cells": frame.height, "quality_report": "quality_report.json",
               "quality_rejections": {name: sum(r.get("rejected_by_reason",{}).get(name,0) for r in manifest["quality_records"] if night == "range" or r["night_id"] == night) for name in REJECTION_FLAGS}}
    result = write_daily_output(root, night, (west,south,east,north), mosaic, hits, [], cfg["region_bbox"], satellites, quality_metadata=quality)
    if night == "range":
        folder = root / "daily/range"
        for filename in ("night_light_basemap.png", "original_dnb_range.png", "original_dnb_range.tif", "night_light_basemap.json"):
            shutil.copy2(folder/filename, root/filename)
        shutil.copy2(folder/"night_light_basemap.json", root/"original_dnb_range.json")
    return result


def _build_night(arguments):
    cfg, night, signature = arguments
    cached = Path(cfg["nas_output_root"])/f"preprocess_{night}.json"
    result = json.loads(cached.read_text()) if cached.is_file() else None
    if not result or result.get("build_signature") != signature:
        print(f"QUALITY PREPROCESS {night}", flush=True)
        result = run_preprocess(PROJECT_ROOT, dict(cfg,preprocess_night_ids=[night]), progress=lambda text: print(f"{night}: {text}",flush=True))
        result["build_signature"] = signature
        cached.write_text(json.dumps(result,indent=2,default=str))
    else:
        print(f"QUALITY PREPROCESS {night}: reuse completed corrected night", flush=True)
    return result


def build_quality_release(config=None, progress=print):
    source = config or load_config(PROJECT_ROOT/"service/config/config.yaml")
    target = release_root(source)
    cfg = dict(source, nas_output_root=str(target), clear_confidence_required="confident_clear")
    cfg["region_bbox"] = source.get("supporting_reference_bbox") or source["region_bbox"]
    cfg["cloud_match_max_km"] = 2.0
    target.mkdir(parents=True, exist_ok=True)
    (target/"manifests").mkdir(exist_ok=True)
    shutil.copy2(output_root(source)/"manifests/pairing_manifest.csv", target/"manifests/pairing_manifest.csv")
    with (target/"manifests/pairing_manifest.csv").open() as f:
        pairs = [row for row in csv.DictReader(f) if row["match_status"]=="paired" and row["cloud_mask_match_status"]=="matched_exact"]
    nights = sorted({row["night_id"] for row in pairs})
    code = b"".join((PROJECT_ROOT/"service/jpss_live"/name).read_bytes() for name in ("preprocess.py","observation_quality.py"))
    signature = hashlib.sha256(code+json.dumps(cfg,sort_keys=True).encode()+(target/"manifests/pairing_manifest.csv").read_bytes()).hexdigest()
    combined = {"status":"COMPLETE", "quality_version":QUALITY_VERSION,"moon_illum_units":"fraction", "nights":[],"quality_records":[],"rejection_flags":REJECTION_FLAGS}
    for result in adaptive_imap(_build_night, [(cfg,night,signature) for night in nights], log=print):
        combined["nights"].extend(result["nights"])
        combined["quality_records"].extend(result["quality_records"])
        progress(f"Completed corrected night: {result['nights'][0]['night_id']}")
    (target/"data/processed/preprocess_manifest.json").write_text(json.dumps(combined,indent=2))
    progress("Building corrected intensity tables")
    run_table(PROJECT_ROOT,cfg,progress=progress)
    overlays = target/"data/overlays"
    overlays.mkdir(parents=True,exist_ok=True)
    reports = {"quality_version":QUALITY_VERSION,"status":"COMPLETE", "available_dates":[],
               "rejection_flags":REJECTION_FLAGS,"granules":combined["quality_records"], "excluded_dates":[]}
    for night in nights:
        paths = list((target/"data/tables/intensity").glob(f"night_id={night}/satellite=*/part-*.parquet"))
        metadata = build_clean_overlay(cfg,night,paths,overlays,combined)
        if metadata: reports["available_dates"].append(night)
        else: reports["excluded_dates"].append(night)
        progress(f"QUALITY IMAGE {night}: {'ready' if metadata else 'no accepted observations'}")
    build_clean_overlay(cfg,"range",[target/"data/tables/range_composite.parquet"],overlays,combined)
    build_quality_layers(source, reports, progress=progress)
    # This marker is published last; the app must never fall back to raw
    # radiance if this release is incomplete.
    temporary = target/"quality_report.json.tmp"
    temporary.write_text(json.dumps(reports,indent=2))
    temporary.replace(target/"quality_report.json")
    progress(f"QUALITY RELEASE COMPLETE: {target}; {len(reports['available_dates'])} valid dates")
    # Publish candidates separately; accepted tables and trends never read them.
    from jpss_live.light_candidates import build_candidates
    build_candidates(source)
    from jpss_live.cloud_confidence import build_cloud_classes
    build_cloud_classes(source)
    from jpss_live.qa_fractions import build_qa_fractions
    build_qa_fractions(source, reports)
    return reports


if __name__ == "__main__":
    build_quality_release()
