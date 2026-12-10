"""Build the ``gazetteer`` schema in the news database: the world place list behind the validation drawer's place search.

    python -m validation_backend.gazetteer_load /path/to/kb.sqlite [/path/to/geonames_allCountries.zip]
                                                                          (from backend/, env NEWS_PG_* set)

Sources (all attributions are stored in ``gazetteer.meta``):
  * the MAVEN knowledge base (kb.sqlite): GeoNames (CC BY 4.0), Natural Earth (public domain), Wikidata (CC0) -- every
    country, region, settlement, site (airport, port, base, dam ...) and geographic feature that has coordinates;
  * optionally the full GeoNames dump: every populated place (villages, hamlets, neighbourhoods, localities), locality / area and
    landmark (shrines, mosques, hospitals, schools, stations, bridges ...) the knowledge base does not already have;
  * the places the news pipeline has mapped (gdelt.filtered_ecv2_prod_metrics.geo_dim, grains loc and adm1; the live metrics
    schema, which only holds the places of its rolling window, so a re-run keeps fewer GDELT places than the retired
    gdelt.metrics.geo_dim snapshot did): villages and areas that only ever appear in the news. A GDELT place that the knowledge base already has (same name and country, within 0.15 degrees) is skipped.

The load is atomic: new tables are built beside the old ones and swapped in one transaction. Safe to re-run.
"""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import sys
import time
import zipfile

import psycopg2

from .places import KIND_RANK, norm_place

CITY_CODES = {"PPLC", "PPLA", "PPLA2", "PPLG", "PPLS"}
MAX_ALIASES = 20


BIG_KINDS = ("country", "region", "city")


def key_row(norm: str, place_id: str, rank: int, kind: str, pop) -> tuple:
    """One search key. krank / pop / big are copied from the place so a prefix search can rank WITHOUT joining the places."""
    return (norm, place_id, rank, KIND_RANK.get(kind, 9), float(pop or 0), kind in BIG_KINDS)


def kind_of(cls: str, subtype: str | None) -> str:
    return {"LOC.COUNTRY": "country", "LOC.ADMIN1": "region", "LOC.ADMIN2": "district", "LOC.SITE": "site",
            "LOC.FEATURE": "feature", "LOC.SEA_AREA": "area"}.get(cls) or ("city" if (subtype or "") in CITY_CODES else "place")


def display_of(name: str, admin1: str | None, country: str | None, kind: str) -> str:
    parts = [name]
    if admin1 and admin1 != name and kind not in ("country", "region"):
        parts.append(admin1)
    if country and country != name and country not in parts:
        parts.append(country)
    return ", ".join(parts)


def load_kb(path: str):
    kb = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    kb.row_factory = sqlite3.Row
    ents = {r["id"]: r for r in kb.execute("SELECT * FROM entity WHERE cls LIKE 'LOC.%'")}
    country_name, fips_to_iso = {}, {}
    for r in ents.values():
        if r["cls"] == "LOC.COUNTRY":
            country_name[r["iso2"]] = r["name"]
            try:
                fips = json.loads(r["ext"] or "{}").get("fips")
            except ValueError:
                fips = None
            if fips:
                fips_to_iso[fips] = r["iso2"]
    admin1_name = {r["id"]: r["name"] for r in ents.values() if r["cls"] == "LOC.ADMIN1"}
    places, keys = {}, []
    for r in ents.values():
        if r["lat"] is None or r["lon"] is None:
            continue
        kind = kind_of(r["cls"], r["subtype"])
        a1 = admin1_name.get(r["parent_id"]) if r["parent_id"] else None
        country = country_name.get(r["iso2"])
        disp = display_of(r["name"], a1, country, kind)
        places[r["id"]] = (f"kb:{r['id']}", r["name"], disp, norm_place(disp), kind, r["subtype"], r["iso2"], country, a1,
                           float(r["lat"]), float(r["lon"]), r["popularity"], r["source"] or "kb")
    by_alias = {}
    for a in kb.execute("SELECT entity_id, raw, norm, kind FROM alias"):
        if a["entity_id"] in places:
            by_alias.setdefault(a["entity_id"], []).append(a)
    for eid, p in places.items():
        seen = {norm_place(p[1])}
        keys.append(key_row(norm_place(p[1]), p[0], 0, p[4], p[11]))
        for a in sorted(by_alias.get(eid, []), key=lambda a: (a["kind"] != "name", len(a["raw"] or a["norm"] or "")))[:MAX_ALIASES]:
            k = norm_place(a["raw"] or a["norm"])
            if len(k) >= 2 and k not in seen:
                seen.add(k)
                keys.append(key_row(k, p[0], 1, p[4], p[11]))
    return places, keys, fips_to_iso, {eid[3:] for eid in places if eid.startswith("gn:")}, admin1_name, country_name


def load_gdelt(conn, kb_places, fips_to_iso):
    index = {}
    for p in kb_places.values():
        index.setdefault((norm_place(p[1]), p[6]), []).append((p[9], p[10]))
    out, keys, skipped = {}, [], 0
    with conn.cursor() as cur:
        cur.execute("SELECT grain, geo_key, name, full_name, country_code, country_name, adm1_name, lat, lon, n_events "
                    "FROM filtered_ecv2_prod_metrics.geo_dim WHERE grain IN ('loc', 'adm1') AND lat IS NOT NULL AND lon IS NOT NULL AND name IS NOT NULL")
        for grain, key, name, full, cc, cname, a1, lat, lon, n in cur:
            iso = fips_to_iso.get(cc)
            nk = norm_place(name)
            if len(nk) < 2:
                continue
            if any(abs(la - lat) < 0.15 and abs(lo - lon) < 0.15 for la, lo in index.get((nk, iso), [])):
                skipped += 1
                continue
            kind = "region" if grain == "adm1" else "place"
            disp = full or display_of(name, a1, cname, kind)
            pid = f"gdelt:{grain}:{key}"
            if pid in out:
                continue
            out[pid] = (pid, name, disp, norm_place(disp), kind, None, iso, cname, a1, float(lat), float(lon), float(n or 0), "gdelt")
            keys.append(key_row(nk, pid, 0, kind, n))
    return out, keys, skipped


# Landmarks worth finding when a news event is placed "at the mosque / hospital / bridge / station ...": GeoNames spot (S) codes
# kept from the full dump, with the word shown next to the suggestion. Farms, houses, post offices and the like stay out.
LANDMARKS = {
    "SHRN": "shrine", "MSQE": "mosque", "TMPL": "temple", "CH": "church", "MSTY": "monastery", "PGDA": "pagoda",
    "HSP": "hospital", "HSPC": "clinic", "UNIV": "university", "SCH": "school", "SCHC": "college", "LIBR": "library",
    "RSTN": "railway station", "STNB": "bus station", "STNR": "radio station", "STNM": "metro station", "STNC": "customs station",
    "BDG": "bridge", "BRDG": "bridge", "STDM": "stadium", "PRN": "prison", "PSTB": "border post", "MUS": "museum",
    "FRT": "fort", "CSTL": "castle", "EMBY": "embassy", "MN": "mine", "PS": "power station", "PP": "police post",
    "CTRM": "court", "ADMF": "administrative building", "TOWR": "tower", "MNMT": "monument", "RUIN": "ruins", "CMP": "camp",
    "RECG": "golf course", "SQR": "square", "HTL": "hotel", "AIRP": "airport", "AIRF": "airfield", "MALL": "shopping mall",
    "MKT": "market", "CLG": "college", "PLAZ": "plaza", "TMB": "tomb",
}
GN_KEEP = {"P": None, "L": {"LCTY", "AREA", "RGN"}, "S": set(LANDMARKS)}   # feature classes kept from the full dump (and codes)


COUNTRY_CODES = {"PCLI", "PCLD", "PCLS", "PCLF", "PCL", "TERR"}
ALIAS_CAP = {"country": 120, "region": 80, "city": 80, "site": 25, "place": 15}


def alias_keys(pid, kind, pop, norms_seen, p):
    """Search keys from a GeoNames row's alternate names (all languages and scripts) for a place that is already loaded."""
    keys = []
    for alt in [p[1], p[2]] + p[3].split(","):
        k = norm_place(alt)
        if len(k) >= 2 and k not in norms_seen:
            norms_seen.add(k)
            keys.append(key_row(k, pid, 1, kind, pop))
            if len(keys) >= ALIAS_CAP.get(kind, 10):
                break
    return keys


def stream_geonames(zip_path, skip_ids, admin1_name, country_name, kb_index=None):
    """Yield (place row | None, [key rows]).

    * a populated place / locality / area the knowledge base does not have -> (its row, its keys);
    * a country, region, city or site the knowledge base already has -> (None, extra keys): its alternate names in every
      script (the knowledge base only keeps Latin ones), so "पटना" or "北京" finds the place."""
    kb_index = kb_index or {}
    z = zipfile.ZipFile(zip_path)
    member = next(n for n in z.namelist() if n.endswith("allCountries.txt"))
    with z.open(member) as f:
        for line in f:
            p = line.decode("utf-8", "replace").rstrip("\n").split("\t")
            if len(p) < 15:
                continue
            pid = None
            if p[0] in skip_ids:
                pid = f"kb:gn:{p[0]}"
            elif p[6] == "A" and p[7] in COUNTRY_CODES and p[8]:
                pid = f"kb:country:{p[8]}"
            elif p[6] == "A" and p[7] == "ADM1" and p[8] and p[10]:
                pid = f"kb:adm1:{p[8]}.{p[10]}"
            if pid is not None:
                info = kb_index.get(pid)
                if info and p[3]:
                    keys = alias_keys(pid, info[0], info[1], {norm_place(p[1])}, p)
                    if keys:
                        yield None, keys
                continue
            if p[6] not in GN_KEEP:
                continue
            if GN_KEEP[p[6]] is not None and p[7] not in GN_KEEP[p[6]]:
                continue
            name, lat, lon = p[1].strip(), p[4], p[5]
            if not name or not lat or not lon:
                continue
            iso = p[8] or None
            kind = ("city" if p[7] in CITY_CODES else "place") if p[6] == "P" else ("site" if p[6] == "S" else "area")
            detail = LANDMARKS.get(p[7], p[7]) if p[6] == "S" else p[7]
            a1 = admin1_name.get(f"adm1:{iso}.{p[10]}") if iso and p[10] else None
            country = country_name.get(iso)
            disp = display_of(name, a1, country, kind)
            pid = f"gn:{p[0]}"
            try:
                pop = float(p[14] or 0)
            except ValueError:
                pop = 0.0
            row = (f"kb:{pid}", name, disp, norm_place(disp), kind, detail, iso, country, a1, float(lat), float(lon), pop, "geonames")
            seen = {norm_place(name)}
            keys = [key_row(norm_place(name), row[0], 0, kind, pop)]
            for alt in [p[2]] + p[3].split(",")[:6]:
                k = norm_place(alt)
                if len(k) >= 2 and k not in seen:
                    seen.add(k)
                    keys.append(key_row(k, row[0], 1, kind, pop))
            yield row, keys


def copy_rows(cur, table, columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    for r in rows:
        w.writerow(["\\N" if v is None else v for v in r])
    buf.seek(0)
    cur.copy_expert(f"COPY {table} ({columns}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)


PLACE_COLS = "place_id, name, display, search_text, kind, detail, iso2, country, admin1, lat, lon, popularity, source"
KEY_COLS = "norm, place_id, rank, krank, pop, big"


def main(kb_path: str, geonames_zip: str | None = None) -> int:
    t0 = time.time()
    kb_places, kb_keys, fips_to_iso, gn_ids, admin1_name, country_name = load_kb(kb_path)
    print(f"knowledge base: {len(kb_places):,} places with coordinates, {len(kb_keys):,} search keys, {len(fips_to_iso)} FIPS codes", flush=True)
    dsn = dict(host=os.environ["NEWS_PG_HOST"], port=int(os.environ.get("NEWS_PG_PORT", "5432")), user=os.environ["NEWS_PG_USER"],
               password=os.environ["NEWS_PG_PASSWORD"])
    with psycopg2.connect(dbname="gdelt", **dsn) as g:
        gd_places, gd_keys, skipped = load_gdelt(g, kb_places, fips_to_iso)
    print(f"news pipeline places: {len(gd_places):,} added, {skipped:,} already in the knowledge base", flush=True)
    n_places = n_keys = 0
    with psycopg2.connect(dbname=os.environ["NEWS_PG_DBNAME"], **dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS gazetteer")
            cur.execute("DROP TABLE IF EXISTS gazetteer.places_new, gazetteer.place_names_new")
            cur.execute("""CREATE TABLE gazetteer.places_new (
                place_id text PRIMARY KEY, name text NOT NULL, display text NOT NULL, search_text text NOT NULL,
                kind text NOT NULL, detail text, iso2 text, country text, admin1 text,
                lat double precision NOT NULL, lon double precision NOT NULL, popularity real, source text NOT NULL)""")
            cur.execute("""CREATE TABLE gazetteer.place_names_new (
                norm text NOT NULL, place_id text NOT NULL, rank smallint NOT NULL, krank smallint NOT NULL,
                pop real NOT NULL, big boolean NOT NULL)""")
            places, keys = list(kb_places.values()) + list(gd_places.values()), kb_keys + gd_keys
            copy_rows(cur, "gazetteer.places_new", PLACE_COLS, places)
            copy_rows(cur, "gazetteer.place_names_new", KEY_COLS, keys)
            n_places, n_keys = len(places), len(keys)
            del places, keys
            if geonames_zip:
                batch_p, batch_k = [], []
                kb_index = {p[0]: (p[4], p[11]) for p in kb_places.values()}
                for row, ks in stream_geonames(geonames_zip, gn_ids, admin1_name, country_name, kb_index):
                    if row is not None:
                        batch_p.append(row)
                    batch_k += ks
                    if len(batch_p) >= 150_000 or len(batch_k) >= 400_000:
                        copy_rows(cur, "gazetteer.places_new", PLACE_COLS, batch_p)
                        copy_rows(cur, "gazetteer.place_names_new", KEY_COLS, batch_k)
                        n_places, n_keys = n_places + len(batch_p), n_keys + len(batch_k)
                        print(f"  GeoNames: {n_places:,} places so far ({time.time() - t0:.0f}s)", flush=True)
                        batch_p, batch_k = [], []
                if batch_p or batch_k:
                    copy_rows(cur, "gazetteer.places_new", PLACE_COLS, batch_p)
                    copy_rows(cur, "gazetteer.place_names_new", KEY_COLS, batch_k)
                    n_places, n_keys = n_places + len(batch_p), n_keys + len(batch_k)
            print(f"rows loaded ({time.time() - t0:.0f}s); building indexes ...", flush=True)
            cur.execute("CREATE INDEX gz_names_norm_idx_new ON gazetteer.place_names_new (norm text_pattern_ops)")
            cur.execute("CREATE INDEX gz_names_big_idx_new ON gazetteer.place_names_new (norm text_pattern_ops) WHERE big")
            cur.execute("CREATE INDEX gz_names_place_idx_new ON gazetteer.place_names_new (place_id)")
            cur.execute("CREATE INDEX gz_places_geo_idx_new ON gazetteer.places_new (lat, lon)")
            cur.execute("CREATE INDEX gz_places_kind_idx_new ON gazetteer.places_new (kind)")
            # swap: the old tables (and their indexes) go, the new ones take the final names -- one transaction, so searches
            # never see a half-built gazetteer
            cur.execute("DROP TABLE IF EXISTS gazetteer.place_names, gazetteer.places CASCADE")
            cur.execute("ALTER TABLE gazetteer.places_new RENAME TO places")
            cur.execute("ALTER TABLE gazetteer.place_names_new RENAME TO place_names")
            for old in ("gz_names_norm_idx", "gz_names_big_idx", "gz_names_place_idx", "gz_places_geo_idx", "gz_places_kind_idx"):
                cur.execute(f"ALTER INDEX gazetteer.{old}_new RENAME TO {old}")
            cur.execute("CREATE TABLE IF NOT EXISTS gazetteer.meta (k text PRIMARY KEY, v text)")
            meta = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "places": str(n_places), "search_keys": str(n_keys),
                    "sources": "GeoNames (CC BY 4.0, geonames.org); Natural Earth (public domain); Wikidata (CC0); news pipeline places (GDELT)",
                    "loader": "backend/validation_backend/gazetteer_load.py"}
            for k, v in meta.items():
                cur.execute("INSERT INTO gazetteer.meta (k, v) VALUES (%s, %s) ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v", (k, v))
            cur.execute("ANALYZE gazetteer.places")
            cur.execute("ANALYZE gazetteer.place_names")
    print(f"done in {time.time() - t0:.0f}s: {n_places:,} places, {n_keys:,} search keys", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
