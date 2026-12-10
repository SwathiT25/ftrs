"""Lightweight geography index for the News engine.

The Trending UI does not render a map.  This module therefore provides country
names, country AOIs, and geometry handling for derived analytics while keeping
optional boundary datasets out of the News dashboard image.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd
import pycountry
import shapely
from shapely.geometry import shape

from . import news_config as C
from . import news_geoscore as GS

COUNTRIES_FILE = C.GEO_DIR / "natural-earth-countries.geojson"
ADMIN1_FILE = C.GEO_DIR / "natural-earth-admin1.geojson"


@dataclass(frozen=True)
class Country:
    iso2: str
    name: str


@dataclass(frozen=True)
class Admin1:
    code: str
    name: str
    country_iso: str


@dataclass(frozen=True)
class AOI:
    aoi_id: str
    kind: str
    key: str
    name: str
    mode: str
    iso2: Optional[str] = None
    geom: object = None
    min_precision: str = "country"
    adhoc: bool = False


class GeoIndex:
    def __init__(self):
        self._countries = {
            c.alpha_2.upper(): Country(c.alpha_2.upper(), c.name)
            for c in pycountry.countries
        }

    def country(self, iso2: str):
        if not iso2:
            return None
        return self._countries.get(str(iso2).upper())

    def admin1_of(self, iso2: str) -> list[Admin1]:
        return []

    def iso_to_fips(self, iso2: str) -> Optional[str]:
        # GDELT / OpenSearch speak FIPS 10-4 country codes (see news_geoscore for the full table)
        iso2 = (iso2 or '').upper()
        if self.country(iso2) is not None:
            return GS.to_fips(iso2)
        return None

    def article_location(self, doc: dict) -> dict:
        """Convert normalized article fields into the article_geo row contract (country scored from every GDELT hint, see news_geoscore)."""
        r = GS.score_article(doc)
        action = str(doc.get('action_country_fips') or '').upper()
        primary = r['primary'] if r['primary'] and self.country(r['primary']) else None
        mentions = [m for m in r['mentions'] if self.country(m)]
        located = primary is not None
        place = r['place']
        return {
            'ev_country_iso': primary,
            'ev_adm1_code': None,
            'ev_place': place if isinstance(place, str) else None,
            'ev_lat': r['lat'] if located else None,
            'ev_lon': r['lon'] if located else None,
            'ev_precision': ('coordinates' if (located and r['lat'] is not None) else ('country' if located else None)),
            'geo_source': 'gdelt_v2' if located else None,
            'geo_inconsistent': bool(located and r['action_iso'] and r['action_iso'] != primary),
            'geo_snapped': False,
            'loc_status': 'located' if located else 'unlocated',
            'country_code_unmapped': bool(action and r['action_iso'] is None),
            'mention_countries_iso': mentions,
            'geo_scores': GS.scores_text(r['scores']),
        }


def country_aoi(geo: GeoIndex, iso2: str, mode: str = "event") -> AOI:
    iso2 = iso2.upper()
    c = geo.country(iso2)
    if c is None:
        raise ValueError(f"unknown country: {iso2}")
    name = c.name if mode == "event" else f"{c.name} mentions"
    return AOI(f"country:{iso2}:{mode}", "country", iso2, name, mode, iso2=iso2)


def admin1_aoi(geo: GeoIndex, code: str) -> AOI:
    code = code.upper()
    return AOI(f"adm1:{code}:event", "adm1", code, code, "event")


def aoi_mask(aoi: AOI, frame: pd.DataFrame) -> pd.Series:
    if aoi.kind == "country":
        col = "ev_country_iso" if aoi.mode != "mentioned" else "mention_countries_iso"
        if col == "mention_countries_iso" and col in frame:
            return frame[col].map(lambda x: aoi.iso2 in (x or []))
        return frame[col].eq(aoi.iso2) if col in frame else pd.Series(False, index=frame.index)
    if aoi.kind == "adm1":
        return frame["ev_adm1_code"].eq(aoi.key) if "ev_adm1_code" in frame else pd.Series(False, index=frame.index)
    if aoi.geom is None:
        return pd.Series(False, index=frame.index)
    west, south, east, north = aoi.geom.bounds
    return (frame["ev_lon"].between(west, east) & frame["ev_lat"].between(south, north))


def aoi_from_request(geo: GeoIndex, spec: dict) -> AOI:
    kind = spec.get("kind")
    if kind == "country":
        iso2 = str(spec.get("iso2", "")).upper()
        return country_aoi(geo, iso2, str(spec.get("mode", "event")))
    if kind in ("box", "polygon", "radius"):
        raise ValueError("Custom geometry is unavailable without the offline geography dataset")
    raise ValueError(f"unsupported AOI kind: {kind}")


# Kept as a namespace for callers that use shapely geometry operations.
shapely = shapely
