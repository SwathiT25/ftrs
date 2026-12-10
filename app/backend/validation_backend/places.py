"""Place search for the validation drawer's "correct place" field: a typeahead over a world gazetteer plus a
nearest-place check for hand-typed coordinates.

The gazetteer is the ``gazetteer`` schema of the news database (loaded by ``gazetteer_load.py``): GeoNames, Natural
Earth and Wikidata places from the MAVEN knowledge base, plus every place the news pipeline has mapped (GDELT), so a
village that only ever appeared in the news is searchable too. Names are matched by PREFIX on normalised keys (lower
case, accents and punctuation removed) over the place's own name and its alternate names.

Nothing here writes. ``search`` and ``nearest`` are synchronous (the handlers call them through ``asyncio.to_thread``).
"""

from __future__ import annotations

import math
import re
import unicodedata

from . import store

MAX_QUERY_CHARS = 80
MAX_LIMIT = 15
KIND_RANK = {"country": 1, "region": 2, "city": 3, "place": 4, "site": 5, "district": 6, "feature": 7, "area": 8}
COLUMNS = "p.place_id, p.name, p.display, p.kind, p.detail, p.iso2, p.country, p.admin1, p.lat, p.lon"


def _is_latin(ch: str) -> bool:
    o = ord(ch)
    return o < 0x250 or 0x1E00 <= o <= 0x1EFF or 0x0370 <= o <= 0x03FF or 0x0400 <= o <= 0x04FF   # Latin, Greek, Cyrillic


def norm_place(text: str | None) -> str:
    """Search key: lower case, accents and punctuation removed, spaces collapsed ('São Tomé' -> 'sao tome').

    Accents are only stripped from Latin / Greek / Cyrillic letters. In other scripts (Devanagari, Arabic, Thai, CJK ...)
    the combining vowel signs are part of the word and are kept, so a place can be typed in its own script."""
    s = unicodedata.normalize("NFKD", text or "").lower()
    out, base = [], ""
    for ch in s:
        if unicodedata.combining(ch) and base and _is_latin(base):
            continue                                        # an accent on a Latin-type letter
        if ch.isalnum() or ch == "_" or ch.isspace() or unicodedata.category(ch).startswith("M"):
            out.append(ch)
        else:
            out.append(" ")                                 # punctuation and symbols separate words
        if not unicodedata.category(ch).startswith("M"):
            base = ch
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def parse_query(q: str) -> tuple[str, list[str]]:
    """'Patna, Bihar' -> ('patna', ['bihar']): the first part is matched as the start of a name, the rest must appear in
    the place's full description (state, country ...)."""
    parts = [norm_place(p) for p in str(q or "")[:MAX_QUERY_CHARS].split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return "", []
    return parts[0], parts[1:]


def _row(r: dict) -> dict:
    return {"id": r["place_id"], "name": r["name"], "display": r["display"], "kind": r["kind"], "detail": r["detail"],
            "iso2": r["iso2"], "country": r["country"], "admin1": r["admin1"],
            "lat": round(float(r["lat"]), 5), "lon": round(float(r["lon"]), 5)}


def _order_sql(near, iso2):
    near_sql = ""
    args: list = [(iso2 or "").upper()]
    if near is not None:                                  # the closer one first when everything else ties
        near_sql = "((p.lat - %s) * (p.lat - %s) + (p.lon - %s) * (p.lon - %s)), "
        args += [near[0], near[0], near[1], near[1]]
    return "ORDER BY c.exact DESC, (p.iso2 = %s) DESC NULLS LAST, c.krank, c.pop DESC, " + near_sql + "p.display", args


def _fetch(sql, args):
    with store.connection() as conn:
        with conn.cursor(cursor_factory=store.psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, args)
            return cur.fetchall()


def search(q: str, *, kind: str = "any", limit: int = 8, iso2: str = "", near: tuple[float, float] | None = None) -> list[dict]:
    """Up to ``limit`` places whose name (or alternate name) starts with the query, best first: exact name, then bigger
    kinds (country, region, city ...), then population; places in ``iso2`` first, then closer to ``near`` on ties.
    ``kind`` 'country' restricts to countries (the Country field).

    Staged so that a broad prefix ("san") stays fast: stage 1 looks only at exact names and at the well-known places
    (countries, regions, cities); only if that does not fill the list does stage 2 scan every other place for the
    prefix. The search keys carry the place's kind rank and population, so ranking happens before any join."""
    head, rest = parse_query(q)
    limit = max(1, min(MAX_LIMIT, int(limit)))
    if len(head) < 2:
        return []
    like = _like_escape(head) + "%"
    only_countries = kind == "country"
    kfilter = " AND n.krank = 1" if only_countries else ""
    pool_a, pool_b, pool_c = (60, 300, 300) if not rest else (400, 3000, 3000)
    join_where, join_args = "", []
    if rest:
        join_where = "WHERE " + " AND ".join("p.search_text LIKE %s ESCAPE '\\'" for _ in rest) + " "
        join_args = ["%" + _like_escape(part) + "%" for part in rest]
    order, order_args = _order_sql(near, iso2)

    stage1 = ("WITH a AS (SELECT n.place_id, true AS exact, min(n.krank) AS krank, max(n.pop) AS pop FROM gazetteer.place_names n "
              f"WHERE n.norm = %s{kfilter} GROUP BY n.place_id ORDER BY min(n.krank), max(n.pop) DESC LIMIT %s), "
              "b AS (SELECT n.place_id, false AS exact, min(n.krank) AS krank, max(n.pop) AS pop FROM gazetteer.place_names n "
              f"WHERE n.norm LIKE %s ESCAPE '\\' AND n.big{kfilter} GROUP BY n.place_id ORDER BY min(n.krank), max(n.pop) DESC LIMIT %s), "
              "cand AS (SELECT * FROM a UNION ALL SELECT * FROM b WHERE place_id NOT IN (SELECT place_id FROM a)) "
              f"SELECT {COLUMNS}, c.exact FROM cand c JOIN gazetteer.places p ON p.place_id = c.place_id "
              f"{join_where}{order} LIMIT %s")
    rows = _fetch(stage1, [head, pool_a, like, pool_b, *join_args, *order_args, limit])
    if len(rows) < limit and len(head) >= 3 and not only_countries:
        have = [r["place_id"] for r in rows]
        stage2 = ("WITH cand AS (SELECT n.place_id, false AS exact, min(n.krank) AS krank, max(n.pop) AS pop FROM gazetteer.place_names n "
                  "WHERE n.norm LIKE %s ESCAPE '\\' AND NOT n.big AND n.place_id <> ALL(%s) "
                  "GROUP BY n.place_id ORDER BY min(n.krank), max(n.pop) DESC LIMIT %s) "
                  f"SELECT {COLUMNS}, c.exact FROM cand c JOIN gazetteer.places p ON p.place_id = c.place_id "
                  f"{join_where}{order} LIMIT %s")
        rows += _fetch(stage2, [like, have or [""], pool_c, *join_args, *order_args, limit - len(rows)])
    return _dedupe([_row(r) for r in rows])


def _dedupe(found: list[dict]) -> list[dict]:
    """The same place often appears twice (a city and its populated-place twin): keep the first of any two with the same
    description within about 10 km."""
    seen, out = set(), []
    for p in found:
        key = (p["display"].lower(), round(p["lat"], 1), round(p["lon"], 1))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(a))


def nearest(lat: float, lon: float) -> dict | None:
    """The closest named place to a coordinate (a city, town, site or region; never a bare island/bay feature), with its
    distance in km, so hand-typed coordinates can be checked against a name. None when nothing is within ~220 km."""
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    for half in (0.25, 1.0, 2.0):
        lon_span = min(180.0, half / max(0.1, math.cos(math.radians(lat))))
        sql = (f"SELECT {COLUMNS} FROM gazetteer.places p "
               "WHERE p.lat BETWEEN %s AND %s AND p.lon BETWEEN %s AND %s AND p.kind IN ('city', 'place', 'site', 'region', 'country') "
               "ORDER BY (p.lat - %s) * (p.lat - %s) + ((p.lon - %s) * %s) * ((p.lon - %s) * %s) LIMIT 40")
        k = math.cos(math.radians(lat))
        args = [lat - half, lat + half, lon - lon_span, lon + lon_span, lat, lat, lon, k, lon, k]
        with store.connection() as conn:
            with conn.cursor(cursor_factory=store.psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, args)
                rows = cur.fetchall()
        if rows:
            dist = {r["place_id"]: haversine_km(lat, lon, float(r["lat"]), float(r["lon"])) for r in rows}
            best = min(rows, key=lambda r: dist[r["place_id"]])
            # a recognisable city nearly as close beats a hamlet ("near Patna", not "near Punai Chak")
            cities = [r for r in rows if r["kind"] in ("city", "region") and dist[r["place_id"]] <= max(15.0, dist[best["place_id"]] + 12.0)]
            if cities:
                best = min(cities, key=lambda r: dist[r["place_id"]])
            out = _row(best)
            out["distance_km"] = round(dist[best["place_id"]], 1)
            return out
    return None
