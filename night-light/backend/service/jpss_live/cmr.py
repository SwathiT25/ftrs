"""NASA CMR search used by the JPSS UI.

This follows the working Night-Light downloader: CMR is used to find LAADS
granules, while the Earthdata token is used only when a file is downloaded.
The catalogue search therefore does not perform a separate token-validation
request against the classic LAADS web host.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
import math
import re
import time

import requests


CMR_COLLECTIONS_URL = "https://cmr.earthdata.nasa.gov/search/collections.json"
CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
CMR_PROVIDER = "LAADS"

PRODUCT_FAMILIES = {
    "NOAA20": {
        "DNB": ("VJ102DNB", "VJ102DNB_NRT"),
        "GEO": ("VJ103DNB", "VJ103DNB_NRT"),
        "CLOUD": ("CLDMSK_L2_VIIRS_NOAA20", "CLDMSK_L2_VIIRS_NOAA20_NRT"),
    },
    "NOAA21": {
        "DNB": ("VJ202DNB", "VJ202DNB_NRT"),
        "GEO": ("VJ203DNB", "VJ203DNB_NRT"),
        "CLOUD": ("CLDMSK_L2_VIIRS_NOAA21", "CLDMSK_L2_VIIRS_NOAA21_NRT"),
    },
}

# Supporting products are deliberately kept separate from the core DNB/GEO/
# cloud-mask set.  They are discovered only when the user opts into the
# "download all supporting products" bundle in the UI.
SUPPORTING_PRODUCT_FAMILIES = (
    {
        "family": "black_marble",
        "label": "NASA Black Marble",
        "platform": "NOAA20",
        "provider": "LAADS",
        "cadence": {
            "VJ146A1": "daily",
            "VJ146A2": "daily",
            "VJ146A3": "monthly",
            "VJ146A4": "annual",
        },
    },
    {
        "family": "active_fire",
        "label": "NASA VIIRS active fire",
        "platform": "NOAA20",
        "provider": "LPCLOUD",
        "cadence": {"VJ114IMG": "daily"},
    },
    {
        "family": "active_fire",
        "label": "NASA VIIRS active fire",
        "platform": "NOAA21",
        "provider": "LPCLOUD",
        "cadence": {"VJ214IMG": "daily"},
    },
)


class CMRSearchError(RuntimeError):
    """A safe, credential-free CMR error for the API/UI."""


@dataclass
class CMRClient:
    timeout_seconds: int = 60

    def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                response = requests.get(
                    url,
                    params=params,
                    headers={"Client-Id": "nightlight-jpss-live"},
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                payload = response.json()
                break
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                last_error = exc
                if status not in {429, 500, 502, 503, 504} or attempt == 3:
                    raise CMRSearchError(f"NASA CMR search failed ({status})") from exc
                time.sleep(float(attempt))
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt == 3:
                    raise CMRSearchError("NASA CMR is unreachable; check internet access and try again") from exc
                time.sleep(float(attempt))
        else:
            raise CMRSearchError("NASA CMR is unreachable; check internet access and try again") from last_error
        if not isinstance(payload, dict):
            raise CMRSearchError("NASA CMR returned an unexpected response")
        return payload

    def collections(self, short_name: str, provider: str = CMR_PROVIDER) -> list[dict[str, Any]]:
        payload = self._get_json(
            CMR_COLLECTIONS_URL,
            {
                "short_name": short_name,
                "provider": provider,
                "page_size": 200,
            },
        )
        feed = payload.get("feed", {})
        entries = feed.get("entry", []) if isinstance(feed, dict) else []
        return [entry for entry in entries if isinstance(entry, dict)]

    def granules(
        self,
        short_name: str,
        start_utc: datetime,
        end_utc: datetime,
        bbox: list[float] | None,
        provider: str = CMR_PROVIDER,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "short_name": short_name,
            "provider": provider,
            "temporal": (
                f"{start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')},"
                f"{end_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            ),
            "page_size": 2000,
            "sort_key": "start_date",
        }
        if bbox is not None:
            west, south, east, north = bbox
            if east > 180:
                east = ((east + 180) % 360) - 180
            params["bounding_box"] = f"{west},{south},{east},{north}"
        # CMR caps one page at 2000 granules; keep paging so long windows are not
        # silently truncated.
        results: list[dict[str, Any]] = []
        for page_num in range(1, 51):
            payload = self._get_json(CMR_GRANULES_URL, {**params, "page_num": page_num})
            feed = payload.get("feed", {})
            entries = feed.get("entry", []) if isinstance(feed, dict) else []
            page = [entry for entry in entries if isinstance(entry, dict)]
            results.extend(page)
            if len(entries) < params["page_size"]:
                break
        return results


def _temporal_coverage(entry: dict[str, Any]) -> dict[str, str | None]:
    return {
        "start": entry.get("time_start"),
        "end": entry.get("time_end"),
    }


def discover_products_cmr(
    satellites: list[str],
    include_supporting: bool = False,
    client: CMRClient | None = None,
) -> dict[str, Any]:
    """Discover actual product names, versions and coverage from NASA CMR."""
    client = client or CMRClient()
    result: dict[str, Any] = {
        "queried_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
        "catalogue_source": "NASA CMR provider LAADS",
        "classic_laads_api_required": False,
        "satellites": {},
    }
    for satellite in satellites:
        roles: dict[str, list[dict[str, Any]]] = {}
        status = "COMPLETE"
        for role, candidates in PRODUCT_FAMILIES[satellite].items():
            found: list[dict[str, Any]] = []
            selected_variant = ""
            for candidate, variant in ((candidates[0], "standard"), (candidates[1], "NRT")):
                entries = client.collections(candidate, provider=CMR_PROVIDER)
                if not entries:
                    continue
                selected_variant = variant
                for entry in entries:
                    found.append(
                        {
                            "satellite": satellite,
                            "role": role,
                            "short_name": entry.get("short_name") or candidate,
                            "variant": variant,
                            "version": entry.get("version_id"),
                            "collection_id": entry.get("id"),
                            "temporal_coverage": _temporal_coverage(entry),
                            "provider": CMR_PROVIDER,
                        }
                    )
                break
            if not found:
                status = "INCOMPLETE"
            roles[role] = found
        result["satellites"][satellite] = {"status": status, "products": roles}
    if include_supporting:
        supporting: dict[str, dict[str, Any]] = {}
        for family_info in SUPPORTING_PRODUCT_FAMILIES:
            family = str(family_info["family"])
            platform = str(family_info["platform"])
            provider = str(family_info["provider"])
            family_key = f"{family}:{platform}"
            found: list[dict[str, Any]] = []
            for short_name, cadence in family_info["cadence"].items():
                entries = client.collections(short_name, provider=provider)
                for entry in entries:
                    found.append(
                        {
                            "family": family,
                            "label": family_info["label"],
                            "satellite": platform,
                            "provider": provider,
                            "short_name": entry.get("short_name") or short_name,
                            "cadence": cadence,
                            "version": entry.get("version_id"),
                            "collection_id": entry.get("id"),
                            "temporal_coverage": _temporal_coverage(entry),
                        }
                    )
            supporting[family_key] = {
                "family": family,
                "label": family_info["label"],
                "satellite": platform,
                "provider": provider,
                "status": "COMPLETE" if found else "UNAVAILABLE",
                "products": found,
            }
        result["supporting"] = supporting
        # These sources are not LAADS/CMR products and therefore cannot be
        # downloaded with the NASA Earthdata token used by this application.
        # Keeping them explicit in the plan prevents a misleading "all done"
        # status when the user selects the bundle.
        result["external_sources"] = [
            {
                "id": "viirs_nightfire",
                "label": "VIIRS Nightfire (VNF)",
                "status": "REQUIRES_EOG_ACCOUNT",
                "note": "EOG license/account and repository access are required.",
            },
            {
                "id": "viirs_boat_detection",
                "label": "VIIRS Boat Detection (VBD)",
                "status": "REQUIRES_EOG_ACCOUNT",
                "note": "EOG repository access is required; the NASA token is not sufficient.",
            },
            {
                "id": "ground_reference_layers",
                "label": "Industrial, district, port, land-cover and validation layers",
                "status": "NOT_IN_NASA_CMR",
                "note": "These are separate GIS/reference downloads and need a configured source URL or provider.",
            },
        ]
    else:
        result["supporting"] = {}
    return result


def granule_time(entry: dict[str, Any]) -> datetime | None:
    value = entry.get("time_start") or entry.get("time_end")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed


def granule_center_longitude(entry: dict[str, Any], fallback: float) -> tuple[float, str]:
    boxes = entry.get("boxes", [])
    if isinstance(boxes, list):
        for box in boxes:
            try:
                south, west, north, east = (float(value) for value in str(box).split())
            except (TypeError, ValueError):
                continue
            if west <= east:
                return (west + east) / 2.0, "CMR box"
            return ((west + east + 360.0) / 2.0 + 180.0) % 360.0 - 180.0, "CMR box"
    polygons = entry.get("polygons", [])
    if isinstance(polygons, list):
        for polygon in polygons:
            values = str(polygon[0] if isinstance(polygon, list) and polygon else polygon).split()
            try:
                longitudes = [float(values[index]) for index in range(1, len(values), 2)]
            except (TypeError, ValueError):
                continue
            if longitudes:
                # circular mean so polygons crossing the antimeridian do not average to ~0
                x = sum(math.cos(math.radians(v)) for v in longitudes)
                y = sum(math.sin(math.radians(v)) for v in longitudes)
                return math.degrees(math.atan2(y, x)), "CMR polygon"
    return fallback, "configured bbox fallback"


def normalise_laads_download_url(href: str, short_name: str) -> str:
    """Move legacy LAADS archive links to the current Earthdata file host."""
    parsed = urlparse(href)
    if parsed.hostname != "ladsweb.modaps.eosdis.nasa.gov" or not short_name:
        return href
    filename = parsed.path.rsplit("/", 1)[-1]
    if not filename:
        return href
    return f"https://data.laadsdaac.earthdatacloud.nasa.gov/prod-lads/{short_name}/{filename}"


def granule_data_links(entry: dict[str, Any], short_name: str = "") -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    seen: set[str] = set()
    for link in entry.get("links", []):
        if not isinstance(link, dict):
            continue
        relation = str(link.get("rel", ""))
        href = str(link.get("href", ""))
        if not href or not (relation.endswith("/data") or "data#" in relation):
            continue
        filename = urlparse(href).path.rsplit("/", 1)[-1]
        if not filename or filename in seen:
            continue
        # CMR also returns non-file related links such as granule query pages.
        # The working downloader keeps only dated archive filenames.
        if not re.search(r"\.A\d{7}\.", filename):
            continue
        if short_name and not filename.startswith(f"{short_name}."):
            continue
        href = normalise_laads_download_url(href, short_name)
        seen.add(filename)
        links.append({"filename": filename, "url": href})
    return links
