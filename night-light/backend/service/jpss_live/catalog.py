"""Runtime LAADS catalogue discovery for JPSS-1 and JPSS-2."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .auth import RuntimeToken, authorization_headers


LAADS_API = "https://ladsweb.modaps.eosdis.nasa.gov/api/v2"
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


class CatalogError(RuntimeError):
    pass


class NetworkUnavailableError(CatalogError):
    pass


class TokenExpiredError(CatalogError):
    pass


@dataclass
class CatalogClient:
    token: RuntimeToken
    base_url: str = LAADS_API
    timeout_seconds: int = 15

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = requests.get(
                f"{self.base_url.rstrip('/')}/{path.lstrip('/')}",
                params=params or {},
                headers=authorization_headers(self.token),
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            # Do not expose the URL query, headers, or token in the API error.
            raise NetworkUnavailableError(
                "NASA LAADS is unreachable from this machine; the Earthdata token was not validated"
            ) from exc
        if response.status_code == 401:
            raise TokenExpiredError("token expired or invalid")
        if response.status_code >= 400:
            raise CatalogError(f"LAADS HTTP {response.status_code} for {path}")
        try:
            return response.json()
        except ValueError as exc:
            raise CatalogError(f"LAADS returned non-JSON data for {path}") from exc


def _records(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("content", "items", "products", "results", "data", "entries"):
            if key in value:
                found = _records(value[key])
                if found:
                    return found
        return [value]
    return []


def _text(record: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _archive_sets(record: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("archiveSet", "archiveSets", "archive_set", "archive_set_id", "archiveSetId"):
        value = record.get(key)
        if isinstance(value, list):
            values.extend(str(item) for item in value)
        elif value is not None:
            values.append(str(value))
    return sorted(set(values))


def _product_name(record: dict[str, Any]) -> str:
    return _text(record, "shortName", "short_name", "product", "name", "productName")


def _normalise_product(record: dict[str, Any], satellite: str, role: str, standard: str, nrt: str) -> dict[str, Any] | None:
    name = _product_name(record)
    if name not in (standard, nrt):
        return None
    return {
        "satellite": satellite,
        "role": role,
        "short_name": name,
        "variant": "standard" if name == standard else "NRT",
        "version": _text(record, "version", "collection", "collectionVersion"),
        "archive_sets": _archive_sets(record),
        "product_id": _text(record, "id", "productId", "product_id", "shortName") or name,
        "raw_catalog_record": record,
    }


def discover_products(client: CatalogClient, satellites: list[str]) -> dict[str, Any]:
    catalogue = client.get_json("measurements/products", {"fields": "*", "formats": "json"})
    records = _records(catalogue)
    result: dict[str, Any] = {
        "queried_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": client.base_url,
        "satellites": {},
        "black_marble": {"status": "not_queried_in_phase_2"},
    }
    for satellite in satellites:
        roles: dict[str, list[dict[str, Any]]] = {}
        status = "COMPLETE"
        for role, names in PRODUCT_FAMILIES[satellite].items():
            found: list[dict[str, Any]] = []
            for record in records:
                normalised = _normalise_product(record, satellite, role, names[0], names[1])
                if normalised:
                    found.append(normalised)
            if not found:
                status = "INCOMPLETE"
            roles[role] = found
        result["satellites"][satellite] = {"status": status, "products": roles}
    return result


def write_products_verified(path: str | Path, payload: dict[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    safe_payload = json.loads(json.dumps(payload, default=str))
    destination.write_text(json.dumps(safe_payload, indent=2) + "\n", encoding="utf-8")
