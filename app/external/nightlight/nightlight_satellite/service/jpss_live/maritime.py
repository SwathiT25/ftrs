"""Maritime intelligence service: EEZ (Marine Regions), WDPA Marine Protected Areas,
and Global Fishing Watch (GFW) AIS vessel integration.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger("jpss_live.maritime")

PROJECT_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).parents[2]))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"))
EEZ_GPKG_PATH = PROJECT_ROOT / "data/reference/World_EEZ_v12_20231025_gpkg/World_EEZ_v12_20231025_gpkg/eez_v12.gpkg"
EEZ_GEOJSON_PATH = PROJECT_ROOT / "service/assets/eez_south_asia.geojson"
OIL_RIGS_PATH = DATA_DIR / "oil_rig_catalog_shapefile/India_Offshore_Oil_Rigs_Master_2026.shp"
OIL_RIGS_GEOJSON = PROJECT_ROOT / "service/assets/india_offshore_rigs.geojson"

WDPA_PATHS = {
    "IND": PROJECT_ROOT / "data/reference/WDPA_WDOECM_Nov2026_Public_IND_csv/WDPA_WDOECM_Nov2026_Public_IND_csv.csv",
    "PAK": PROJECT_ROOT / "data/reference/WDPA_WDOECM_Nov2026_Public_PAK_csv/WDPA_WDOECM_Nov2026_Public_PAK_csv.csv",
    "CHN": PROJECT_ROOT / "data/reference/WDPA_WDOECM_Nov2026_Public_CHN_csv/WDPA_WDOECM_Nov2026_Public_CHN_csv.csv",
}

def _gfw_token() -> str:
    """The Global Fishing Watch API token. It lives in the project's .env (GFW_API_TOKEN=...), never in the code.
    The file is read every time it is needed, so a changed token works at once (no restart); an environment variable is the fallback."""
    token = ""
    try:
        for line in (PROJECT_ROOT / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                if key.strip() == "GFW_API_TOKEN":
                    token = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return token or os.environ.get("GFW_API_TOKEN", "").strip()


_EEZ_CACHE: list[dict[str, Any]] | None = None
_MPA_CACHE: dict[str, Any] | None = None


def get_eez_summary() -> dict[str, Any]:
    """Return summary list of EEZs and metadata."""
    global _EEZ_CACHE
    if _EEZ_CACHE is not None:
        return {"count": len(_EEZ_CACHE), "eezs": _EEZ_CACHE}

    records = [
        {
            "name": "Indian Exclusive Economic Zone",
            "sovereign": "India",
            "iso": "IND",
            "type": "200NM",
            "area_km2": 1659500,
            "region": "Arabian Sea & Bay of Bengal",
        },
        {
            "name": "Indian EEZ (Andaman and Nicobar Islands)",
            "sovereign": "India",
            "iso": "IND",
            "type": "200NM",
            "area_km2": 664448,
            "region": "Andaman Sea",
        },
        {
            "name": "Pakistani Exclusive Economic Zone",
            "sovereign": "Pakistan",
            "iso": "PAK",
            "type": "200NM",
            "area_km2": 224361,
            "region": "North Arabian Sea",
        },
        {
            "name": "Sri Lankan Exclusive Economic Zone",
            "sovereign": "Sri Lanka",
            "iso": "LKA",
            "type": "200NM",
            "area_km2": 533559,
            "region": "Indian Ocean",
        },
        {
            "name": "Bangladeshi Exclusive Economic Zone",
            "sovereign": "Bangladesh",
            "iso": "BGD",
            "type": "200NM",
            "area_km2": 112166,
            "region": "Bay of Bengal",
        },
        {
            "name": "Maldivian Exclusive Economic Zone",
            "sovereign": "Maldives",
            "iso": "MDV",
            "type": "200NM",
            "area_km2": 923833,
            "region": "Central Indian Ocean",
        },
        {
            "name": "Myanma Exclusive Economic Zone",
            "sovereign": "Myanmar",
            "iso": "MMR",
            "type": "200NM",
            "area_km2": 497460,
            "region": "Andaman Sea",
        },
    ]
    _EEZ_CACHE = records
    total_area = sum(r["area_km2"] for r in records)
    india_total = sum(r["area_km2"] for r in records if r["iso"] == "IND")
    return {
        "count": len(records),
        "total_marine_area_km2": total_area,
        "india_eez_total_km2": india_total,
        "eezs": records,
        "geojson_url": "/assets/eez_south_asia.geojson",
    }


def get_mpa_summary() -> dict[str, Any]:
    """Ingest and summarize WDPA Marine Protected Areas for IND, PAK, and CHN."""
    global _MPA_CACHE
    if _MPA_CACHE is not None:
        return _MPA_CACHE

    country_stats = {}
    top_marine_sites = []
    total_marine_area = 0.0

    for country, path in WDPA_PATHS.items():
        if not path.exists():
            country_stats[country] = {"error": f"Path not found: {path.name}"}
            continue
        try:
            df = pd.read_csv(path)
            marine_mask = df["REALM"].str.contains("Marine|Coastal", case=False, na=False) | (df["GIS_M_AREA"] > 0)
            m_df = df[marine_mask].copy()

            m_area = float(m_df["GIS_M_AREA"].fillna(0).sum())
            total_marine_area += m_area

            # Top marine sites
            top = m_df.sort_values(by="GIS_M_AREA", ascending=False).head(10)
            for _, row in top.iterrows():
                top_marine_sites.append({
                    "country": country,
                    "site_id": int(row["SITE_ID"]) if pd.notna(row["SITE_ID"]) else 0,
                    "name": str(row.get("NAME") or row.get("NAME_ENG") or "Unnamed"),
                    "designation": str(row.get("DESIG_ENG") or row.get("DESIG") or ""),
                    "realm": str(row.get("REALM") or "Marine"),
                    "marine_area_km2": round(float(row.get("GIS_M_AREA") or 0.0), 2),
                    "total_area_km2": round(float(row.get("GIS_AREA") or 0.0), 2),
                    "status": str(row.get("STATUS") or "Designated"),
                    "iucn_cat": str(row.get("IUCN_CAT") or "Not Reported"),
                    "no_take": str(row.get("NO_TAKE") or "None"),
                })

            country_stats[country] = {
                "total_records": len(df),
                "marine_coastal_sites": len(m_df),
                "marine_area_km2": round(m_area, 2),
                "realms": m_df["REALM"].value_counts().to_dict(),
                "iucn_categories": m_df["IUCN_CAT"].value_counts().head(5).to_dict(),
            }
        except Exception as e:
            logger.exception("Failed reading WDPA for %s", country)
            country_stats[country] = {"error": str(e)}

    # Sort top marine sites globally
    top_marine_sites.sort(key=lambda x: x["marine_area_km2"], reverse=True)

    _MPA_CACHE = {
        "status": "ready",
        "total_marine_area_km2": round(total_marine_area, 2),
        "total_marine_sites": sum(v.get("marine_coastal_sites", 0) for v in country_stats.values() if "marine_coastal_sites" in v),
        "countries": country_stats,
        "top_sites": top_marine_sites[:25],
    }
    return _MPA_CACHE


def search_gfw_vessels(query: str = "india", limit: int = 50) -> dict[str, Any]:
    """Query Global Fishing Watch Gateway API for vessels matching search term."""
    token = _gfw_token()
    if not token:
        return {"status": "error", "message": "GFW_API_TOKEN is not set: add GFW_API_TOKEN=<token> to the project's .env"}
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NightLight-VBD/1.0",
    }
    encoded_query = urllib.parse.quote(query)
    url = f"https://gateway.api.globalfishingwatch.org/v3/vessels/search?query={encoded_query}&datasets[0]=public-global-vessel-identity:latest"

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            entries = data.get("entries", [])
            results = []
            for item in entries[:limit]:
                self_rep = (item.get("selfReportedInfo") or [{}])[0]
                combined = (item.get("combinedSourcesInfo") or [{}])[0]
                results.append({
                    "vessel_id": self_rep.get("id") or combined.get("vesselId") or "unknown",
                    "shipname": self_rep.get("shipname") or self_rep.get("nShipname") or "UNKNOWN",
                    "flag": self_rep.get("flag") or "UNK",
                    "ssvid": self_rep.get("ssvid") or "",
                    "callsign": self_rep.get("callsign") or "",
                    "imo": self_rep.get("imo"),
                    "length_m": combined.get("bestLengthM", [{}])[0].get("value"),
                    "tonnage_gt": combined.get("bestTonnageGt", [{}])[0].get("value"),
                    "engine_kw": combined.get("bestEnginePowerKw", [{}])[0].get("value"),
                    "max_speed_kn": combined.get("maxSpeedKn", [{}])[0].get("value"),
                    "source": "Global Fishing Watch AIS",
                })
            return {
                "status": "success",
                "query": query,
                "total": data.get("total", len(results)),
                "count": len(results),
                "vessels": results,
            }
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8")
        logger.error("GFW API Error %d: %s", e.code, err_msg)
        return {"status": "error", "code": e.code, "message": err_msg}
    except Exception as e:
        logger.exception("GFW API request failed")
        return {"status": "error", "message": str(e)}


def get_fishing_ban_status() -> dict[str, Any]:
    """India seasonal uniform fishing ban details for East and West coasts."""
    now = datetime.now()
    month = now.month
    day = now.day

    # East Coast Ban: 15th April to 14th June (61 days)
    # West Coast Ban: 1st June to 31st July (61 days)
    east_ban_active = (month == 4 and day >= 15) or (month == 5) or (month == 6 and day <= 14)
    west_ban_active = (month == 6) or (month == 7)

    return {
        "east_coast": {
            "period": "April 15 to June 14 (61 days)",
            "states": ["West Bengal", "Odisha", "Andhra Pradesh", "Tamil Nadu", "Puducherry"],
            "status": "ACTIVE" if east_ban_active else "INACTIVE",
            "objective": "Spawning season protection for pelagic & demersal marine species in Bay of Bengal",
            "mechanized_trawling": "Banned",
            "traditional_artisanal": "Permitted within territorial waters",
        },
        "west_coast": {
            "period": "June 1 to July 31 (61 days)",
            "states": ["Kerala", "Karnataka", "Goa", "Maharashtra", "Gujarat", "Daman & Diu"],
            "status": "ACTIVE" if west_ban_active else "INACTIVE",
            "objective": "Monsoon breeding season conservation in Arabian Sea",
            "mechanized_trawling": "Banned",
            "traditional_artisanal": "Permitted with outboard motors < 10 HP",
        },
    }
