#!/usr/bin/env python3
"""Step 0: Asian country (ADM0) + state/province (ADM1) polygons from Natural Earth 10m, and per-tile zone rasters.

Outputs (WORK_DIR):
  boundaries/asia_adm0.gpkg, asia_adm1.gpkg      polygons with integer ids
  zones/<tile>.tif                               2-band uint16 raster on each tile grid: band1 = adm0 id, band2 = adm1 id (0 = outside Asia)
  zones/index.json                               tiles that touch Asia
Russia is kept only east of 60 E (Asian part, approximate Urals line). Natural Earth 'CONTINENT' == Asia is used for the rest.
"""
import argparse, json, urllib.request, zipfile
import geopandas as gpd, numpy as np, rasterio
from rasterio.features import rasterize
from shapely.geometry import box
import config as C, common as K

NE = "https://naturalearth.s3.amazonaws.com/10m_cultural/ne_10m_{}.zip"
URAL_LON = 60.0

def fetch(name):
    d = C.WORK_DIR / "boundaries" / "raw"; d.mkdir(parents=True, exist_ok=True)
    shp = d / f"ne_10m_{name}.shp"
    if not shp.exists():
        print("downloading", name)
        req = urllib.request.Request(NE.format(name), headers={"User-Agent": "Mozilla/5.0"})
        z = d / f"{name}.zip"; z.write_bytes(urllib.request.urlopen(req, timeout=180).read())
        zipfile.ZipFile(z).extractall(d)
    return gpd.read_file(shp)

def build():
    a0 = fetch("admin_0_countries"); a1 = fetch("admin_1_states_provinces")
    a0.columns = [c.lower() for c in a0.columns]; a1.columns = [c.lower() for c in a1.columns]
    asia = a0[(a0["continent"] == "Asia") | (a0["adm0_a3"] == "RUS")].copy()
    ural = box(URAL_LON, -90, 180, 90)
    asia["geometry"] = asia.geometry.buffer(0)
    r = asia["adm0_a3"] == "RUS"
    asia.loc[r, "geometry"] = asia.loc[r, "geometry"].intersection(ural)
    asia.loc[r, "admin"] = "Russia (Asian part, E of 60E)"
    asia = asia[~asia.geometry.is_empty].sort_values("admin").reset_index(drop=True)
    asia["id"] = np.arange(1, len(asia) + 1)
    adm0 = asia[["id", "admin", "adm0_a3", "geometry"]].rename(columns={"admin": "name", "adm0_a3": "iso3"})

    codes = set(asia["adm0_a3"])
    s1 = a1[a1["adm0_a3"].isin(codes)].copy(); s1["geometry"] = s1.geometry.buffer(0)
    rus = s1["adm0_a3"] == "RUS"
    keep = ~rus | (s1.geometry.representative_point().x >= URAL_LON)
    s1 = s1[keep].copy(); rus = s1["adm0_a3"] == "RUS"
    s1.loc[rus, "geometry"] = s1.loc[rus, "geometry"].intersection(ural)
    s1 = s1[~s1.geometry.is_empty].copy()
    id0 = dict(zip(asia["adm0_a3"], asia["id"]))
    s1["adm0_id"] = s1["adm0_a3"].map(id0)
    s1["country"] = s1["adm0_a3"].map(dict(zip(asia["adm0_a3"], asia["admin"])))
    s1["name"] = s1["name"].fillna(s1.get("name_en"))
    s1 = s1.sort_values(["country", "name"]).reset_index(drop=True); s1["id"] = np.arange(1, len(s1) + 1)
    adm1 = s1[["id", "name", "country", "adm0_id", "adm0_a3", "geometry"]].rename(columns={"adm0_a3": "iso3"})
    d = C.WORK_DIR / "boundaries"; d.mkdir(parents=True, exist_ok=True)
    adm0.to_file(d / "asia_adm0.gpkg", driver="GPKG"); adm1.to_file(d / "asia_adm1.gpkg", driver="GPKG")
    print(f"ADM0 countries: {len(adm0)}   ADM1 regions: {len(adm1)}")
    return adm0, adm1

def rasterize_tile(args):
    tile, g0, g1 = args
    out = K.zones_path(tile)
    if out.exists(): return tile, True
    tr = K.tile_transform(tile); shape = (C.TILE_PX, C.TILE_PX)
    if not g0: return tile, False
    z0 = rasterize(g0, out_shape=shape, transform=tr, fill=0, dtype="uint16")
    z1 = rasterize(g1, out_shape=shape, transform=tr, fill=0, dtype="uint16") if g1 else np.zeros(shape, "uint16")
    if not z0.any(): return tile, False
    out.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out, "w", **K.tile_profile(2, "uint16", nodata=0)) as dst:
        dst.write(z0, 1); dst.write(z1, 2); dst.set_band_description(1, "adm0_id"); dst.set_band_description(2, "adm1_id")
        dst.transform = tr
    return tile, True

def main():
    ap = K.common_args(argparse.ArgumentParser()); args = ap.parse_args()
    adm0, adm1 = build()
    raw = K.scan_raw(); tiles = sorted({t for y in raw.values() for t in y})
    tiles = K.sel_tiles(args, tiles)
    jobs = []
    for t in tiles:
        b = box(*K.tile_bounds(t))
        i0 = adm0.sindex.query(b, predicate="intersects"); i1 = adm1.sindex.query(b, predicate="intersects")
        jobs.append((t, [(adm0.geometry.iloc[i], int(adm0["id"].iloc[i])) for i in i0],
                        [(adm1.geometry.iloc[i], int(adm1["id"].iloc[i])) for i in i1]))
    res = K.run_pool(rasterize_tile, jobs, args.workers, "zones")
    asia_tiles = sorted(t for t, ok in res if ok)
    (C.WORK_DIR / "zones").mkdir(parents=True, exist_ok=True)
    idx_path = C.WORK_DIR / "zones" / "index.json"
    old = set(json.loads(idx_path.read_text())["tiles"]) if idx_path.exists() else set()
    idx_path.write_text(json.dumps({"tiles": sorted(old | set(asia_tiles))}))
    print(f"{len(asia_tiles)} of {len(tiles)} tiles touch Asia")

if __name__ == "__main__":
    main()
