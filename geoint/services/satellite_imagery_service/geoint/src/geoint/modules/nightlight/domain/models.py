"""What the night-light engine knows: one night (per satellite) delivered by the ingestion container, and the numbers measured inside one place. Pure, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

SATELLITES = ("noaa20", "noaa21", "snpp")


class BadNight(ValueError):
    pass


@dataclass(frozen=True)
class SatelliteProduct:
    satellite: str
    tif: str                      # path relative to the night-light root, never absolute
    granules: int = 0
    valid_cells: int = 0
    mean_radiance: float = 0.0
    qa: Optional[str] = None


@dataclass(frozen=True)
class Night:
    day: date
    version: str
    products: tuple[SatelliteProduct, ...]
    display_png: Optional[str] = None
    cloud_png: Optional[str] = None
    quality_png: Optional[str] = None


@dataclass(frozen=True)
class ZonalStat:
    observed_cells: int           # cells inside the place that carry usable light (>= the noise floor)
    total_cells: int              # all cells inside the place (lit or not, seen or not)
    mean: Optional[float] = None
    median: Optional[float] = None
    p90: Optional[float] = None
    maximum: Optional[float] = None
    total: Optional[float] = None  # "sum of lights"
    low: int = 0
    average: int = 0
    high: int = 0

    @property
    def observed_percent(self) -> float:
        return round(100.0 * self.observed_cells / self.total_cells, 2) if self.total_cells else 0.0


def safe_relative(path: Any, what: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    if not text or text.startswith("/") or ".." in text.split("/") or "\x00" in text:
        raise BadNight(f"{what} must be a plain path under the night-light folder")
    return text


def parse_night(unit: dict) -> Night:
    """Validate one delivered unit. The owner never trusts the sender: every field is checked, every path must stay under the night-light root.

    unit = {"key": "nl:<date>:<version>", "payload": {"date", "version", "satellites": [{"satellite","tif",...}], "display_png", "cloud_png", "quality_png"}}
    """
    try:
        p = unit["payload"]
        day = date.fromisoformat(str(p["date"])[:10])
        version = str(p["version"]).strip()
        sats = p["satellites"]
    except (KeyError, TypeError, ValueError) as exc:
        raise BadNight(f"malformed night unit: {exc}") from exc
    if not version or len(version) > 40 or not version.replace("-", "").replace("_", "").isalnum():
        raise BadNight("version must be a short plain token")
    if unit.get("key") != f"nl:{day.isoformat()}:{version}":
        raise BadNight("unit key does not match the date and version")
    if not isinstance(sats, list) or not sats:
        raise BadNight("a night needs at least one satellite product")
    seen: set[str] = set()
    products: list[SatelliteProduct] = []
    for s in sats:
        try:
            sat = str(s["satellite"]).strip().lower()
            if sat not in SATELLITES:
                raise BadNight(f"unknown satellite {sat!r}")
            if sat in seen:
                raise BadNight(f"satellite {sat} listed twice")
            seen.add(sat)
            tif = safe_relative(s["tif"], "tif")
            if not tif.lower().endswith((".tif", ".tiff")):
                raise BadNight("tif must be a GeoTIFF")
            valid = int(s.get("valid_cells") or 0)
            mean = float(s.get("mean_radiance_nw") if s.get("mean_radiance_nw") is not None else (s.get("mean_radiance") or 0.0))
            granules = int(s.get("granules") or 0)
            if valid < 0 or granules < 0 or mean < 0 or mean != mean:
                raise BadNight("counts and radiance must be zero or more")
            qa = safe_relative(s["qa"], "qa") if s.get("qa") else None
            products.append(SatelliteProduct(sat, tif, granules, valid, mean, qa))
        except (KeyError, TypeError, ValueError) as exc:
            raise BadNight(f"malformed satellite product: {exc}") from exc
    pngs = {}
    for name in ("display_png", "cloud_png", "quality_png"):
        pngs[name] = safe_relative(p[name], name) if p.get(name) else None
        if pngs[name] and not pngs[name].lower().endswith(".png"):
            raise BadNight(f"{name} must be a PNG")
    return Night(day, version, tuple(products), **pngs)
