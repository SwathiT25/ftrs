"""Latency benchmark of the GeoInt data on four serving stacks (identical data and identical requests):

  duck_asis   DuckDB, the real GeoInt database as it is today (WKT text, no spatial index, Python/shapely builds the GeoJSON)
  duck_spatial DuckDB + spatial extension: GEOMETRY columns + R-tree indexes (the "optimised DuckDB")
  shakti      ShaktiDB 18.4.1.0 + ShaktiGIS 0.2.0 over TCP (psycopg)
  postgis     PostgreSQL 18 + PostGIS (reference engine for the ShaktiGIS numbers) over TCP
  gs_shakti   GeoServer 2.26 (WFS / WMS) in front of ShaktiDB+ShaktiGIS (needs shakti_geoserver_shim.sql)
  gs_postgis  GeoServer 2.26 in front of PostGIS (reference)

Phases: check (do the engines agree?), single (one client, latency per workload), conc (N parallel clients, mixed workload), write (single-row commits), explain (query plans).
Run inside the benchmark container (see run_all.sh). Every result is a JSON file; report.py turns them into the tables of the document."""
from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time
from typing import Any, Callable

from common import run_series, save_results, summarize

OUT = os.environ.get("BENCH_OUT", "/b/results")
SAMPLES = os.environ.get("BENCH_SAMPLES", "/b/samples.json")
LIMIT = 5000                                    # a map view never needs more than this many polygons at once (same cap in every engine)
# Every address and password comes from the environment (BENCH_*): this harness is a throwaway benchmark, not part of the product, and nothing here is a real credential.
PG_HOST = {"shakti": (os.environ["BENCH_SHAKTI_HOST"], "shakti"), "postgis": (os.environ["BENCH_POSTGIS_HOST"], "postgres")}
GS_URL = os.environ["BENCH_GEOSERVER_URL"]
GS_AUTH = (os.environ.get("BENCH_GS_USER", "admin"), os.environ["BENCH_GS_PASSWORD"])
PG_PASSWORD = os.environ["BENCH_PG_PASSWORD"]


def env_wkt(b: list[float]) -> str:
    x0, y0, x1, y1 = b
    return f"SRID=4326;POLYGON(({x0} {y0},{x1} {y0},{x1} {y1},{x0} {y1},{x0} {y0}))"


def fc(features: list[str]) -> str:
    return '{"type":"FeatureCollection","features":[' + ",".join(features) + "]}"


def feature(cls: Any, area: Any, geom_json: str) -> str:
    return '{"type":"Feature","properties":{"feature_class":%s,"changed_area_sqm":%s},"geometry":%s}' % (json.dumps(cls or "change"), float(area or 0), geom_json)


# ------------------------------------------------------------------------------------------------------------------------------ engines
class Engine:
    name = "?"
    supports: set[str] = set()

    def close(self) -> None: ...
    def thread_local(self) -> "Engine":              # a per-thread handle (own cursor / connection / HTTP session)
        return self


class DuckBase(Engine):
    def __init__(self, path: str) -> None:
        import duckdb
        self.root = duckdb.connect(path)
        self.root.execute("INSTALL spatial; LOAD spatial;")
        self.cur = self.root.cursor()
        self.path = path

    def thread_local(self) -> "Engine":
        clone = object.__new__(type(self))
        clone.__dict__.update(self.__dict__)
        clone.cur = self.root.cursor()
        return clone

    def q(self, sql: str, params: list[Any] | None = None) -> list[tuple]:
        return self.cur.execute(sql, params or []).fetchall()

    def close(self) -> None:
        self.root.close()


class DuckAsIs(DuckBase):
    """The real GeoInt database, queried the way GeoInt's code does it: persisted WKT, shapely in Python, no spatial index. Where GeoInt has no such query today (viewport, point), the
    natural DuckDB way over the WKT column is used (parse the WKT of every row, no index)."""
    name = "duck_asis"
    supports = {"w1", "w2", "w3", "w3b", "w4", "w5a", "w5b", "w5c", "w6", "w7"}

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.cur.execute("""CREATE OR REPLACE VIEW v_cf AS
            SELECT 'fortress' src, f.change_run_id run_key, r.location_id, f.feature_index, f.feature_class, f.area_sq_m, f.geometry_wkt FROM monitoring_change_features f JOIN monitoring_change_runs r USING (change_run_id)
            UNION ALL SELECT 'legacy', change_id, location_id, feature_index, feature_class, area_sq_m, geometry_wkt FROM main.change_features WHERE geometry_wkt IS NOT NULL""")

    def w1(self, run: list[str]) -> tuple[int, int]:       # the code of api._db_change_geojson
        from shapely import wkt as shapely_wkt
        from shapely.geometry import mapping
        key, src = run
        if src == "fortress":
            rows = self.q("SELECT feature_index, feature_class, area_sq_m, geometry_wkt, properties_json FROM monitoring_change_features WHERE change_run_id = ? ORDER BY feature_index, feature_id", [key])
        else:
            rows = self.q("SELECT feature_index, feature_class, area_sq_m, geometry_wkt, properties_json FROM main.change_features WHERE change_id = ? ORDER BY feature_index, feature_id", [key])
        feats = []
        for index, cls, area, wkt, props in rows:
            if not wkt:
                continue
            properties: dict[str, Any] = {}
            if props:
                try:
                    parsed = json.loads(str(props))
                    if isinstance(parsed, dict):
                        properties.update(parsed)
                except (TypeError, ValueError):
                    pass
            properties.setdefault("feature_class", cls or "change")
            properties.setdefault("changed_area_sqm", float(area or 0))
            feats.append({"type": "Feature", "id": f"{key}:{int(index)}", "properties": properties, "geometry": mapping(shapely_wkt.loads(str(wkt)))})
        body = json.dumps({"type": "FeatureCollection", "name": key, "features": feats})
        return len(body), len(feats)

    def w2(self, b: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT feature_class, area_sq_m, ST_AsGeoJSON(g) FROM (SELECT feature_class, area_sq_m, ST_GeomFromText(geometry_wkt) g FROM v_cf) WHERE ST_Intersects(g, ST_MakeEnvelope(?,?,?,?)) LIMIT ?", [*b, LIMIT])
        body = fc([feature(c, a, g) for c, a, g in rows])
        return len(body), len(rows)

    def w3(self, p: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT l.location_id, l.location_name FROM monitoring_location_aois a JOIN monitoring_locations l USING (location_id) WHERE a.active AND ST_Contains(ST_GeomFromGeoJSON(json_extract_string(a.aoi_geojson, '$.geometry')), ST_Point(?, ?))", p)
        return len(json.dumps(rows)), len(rows)

    def w3b(self, p: list[float]) -> tuple[int, int]:
        rows = self.q("""SELECT location_id, location_name, d FROM (SELECT l.location_id, l.location_name, ST_Distance(ST_GeomFromGeoJSON(json_extract_string(a.aoi_geojson, '$.geometry')), ST_Point(?, ?)) d
                         FROM monitoring_location_aois a JOIN monitoring_locations l USING (location_id) WHERE a.active) WHERE d < 0.25 ORDER BY d LIMIT 10""", p)
        return len(json.dumps(rows, default=str)), len(rows)

    def w4(self, b: list[float]) -> tuple[int, int]:
        x0, y0, x1, y1 = b
        rows = self.q("""SELECT count(*), count(DISTINCT imagery_run_id) FROM (SELECT imagery_run_id,
              x / power(2, z) * 360.0 - 180.0 w, (x + 1) / power(2, z) * 360.0 - 180.0 e,
              degrees(atan(sinh(pi() * (1 - 2 * (y + 1) / power(2, z))))) s, degrees(atan(sinh(pi() * (1 - 2 * y / power(2, z))))) n FROM monitoring_imagery_tiles)
              WHERE w <= ? AND e >= ? AND s <= ? AND n >= ?""", [x1, x0, y1, y0])
        return 32, int(rows[0][0])

    def w5a(self, _: Any = None) -> tuple[int, int]:
        rows = self.q("SELECT location_id, count(*), sum(area_sq_m) FROM v_cf GROUP BY 1 ORDER BY 3 DESC LIMIT 20")
        return len(json.dumps(rows, default=str)), len(rows)

    def w5b(self, cutoff: str) -> tuple[int, int]:
        rows = self.q("""SELECT l.location_name, sum(cr.changed_area_sq_m) a, count(*) n FROM monitoring_change_runs cr JOIN monitoring_locations l USING (location_id)
                         WHERE cr.after_date >= CAST(? AS DATE) GROUP BY 1 ORDER BY 2 DESC LIMIT 20""", [cutoff])
        return len(json.dumps(rows, default=str)), len(rows)

    def w5c(self, ids: list[int]) -> tuple[int, int]:
        rows = self.q("""SELECT a.location_id, count(*) FROM (SELECT location_id, ST_GeomFromGeoJSON(json_extract_string(aoi_geojson, '$.geometry')) g FROM monitoring_location_aois WHERE active AND location_id = ANY(?)) a
                         JOIN (SELECT ST_GeomFromText(geometry_wkt) g FROM v_cf) f ON ST_Intersects(a.g, f.g) GROUP BY 1""", [ids])
        return len(json.dumps(rows)), len(rows)

    def w6(self, loc: int) -> tuple[int, int]:
        rows = self.q("""SELECT si.item_id, si.status, si.started_at_utc, ir.acquisition_date, ir.status, cr.changed_area_sq_m, cr.changed_feature_count FROM monitoring_scan_items si
                         LEFT JOIN monitoring_imagery_runs ir ON ir.imagery_run_id = si.imagery_run_id LEFT JOIN monitoring_change_runs cr ON cr.change_run_id = si.change_run_id
                         WHERE si.location_id = ? ORDER BY si.started_at_utc DESC LIMIT 50""", [loc])
        return len(json.dumps(rows, default=str)), len(rows)

    def w7(self, i: int) -> tuple[int, int]:
        self.cur.execute("INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, email_to, email_sent, email_error, is_read, created_at) "
                         "VALUES (?, ?, 1, 'info', 'bench', '', '', false, NULL, false, now())", [f"bench-{os.getpid()}-{threading.get_ident()}-{i}-{time.time_ns()}", f"bench-run-{time.time_ns()}-{threading.get_ident()}-{i}"])
        return 1, 1


class DuckSpatial(DuckBase):
    name = "duck_spatial"
    supports = {"w1", "w2", "w3", "w3b", "w4", "w5a", "w5b", "w5c", "w6", "w7"}

    def w1(self, run: list[str]) -> tuple[int, int]:
        rows = self.q("SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE run_key = ? AND src = ? ORDER BY feature_index, id", run)
        body = fc([feature(c, a, g) for c, a, g in rows])
        return len(body), len(rows)

    def w2(self, b: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?)) LIMIT ?", [*b, LIMIT])
        body = fc([feature(c, a, g) for c, a, g in rows])
        return len(body), len(rows)

    def w3(self, p: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT location_id, location_name FROM places WHERE ST_Contains(geom, ST_Point(?, ?))", p)
        return len(json.dumps(rows)), len(rows)

    def w3b(self, p: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT location_id, location_name, ST_Distance(geom, ST_Point(?, ?)) d FROM places WHERE ST_DWithin(geom, ST_Point(?, ?), 0.25) ORDER BY d LIMIT 10", [*p, *p])
        return len(json.dumps(rows, default=str)), len(rows)

    def w4(self, b: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT count(*), count(DISTINCT imagery_run_id) FROM imagery_tiles WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?))", b)
        return 32, int(rows[0][0])

    def w5a(self, _: Any = None) -> tuple[int, int]:
        rows = self.q("SELECT location_id, count(*), sum(area_sq_m) FROM change_features GROUP BY 1 ORDER BY 3 DESC LIMIT 20")
        return len(json.dumps(rows, default=str)), len(rows)

    def w5b(self, cutoff: str) -> tuple[int, int]:
        rows = self.q("SELECT p.location_name, sum(cr.changed_area_sq_m) a, count(*) n FROM change_runs cr JOIN places p USING (location_id) WHERE cr.after_date >= CAST(? AS DATE) GROUP BY 1 ORDER BY 2 DESC LIMIT 20", [cutoff])
        return len(json.dumps(rows, default=str)), len(rows)

    def w5c(self, ids: list[int]) -> tuple[int, int]:
        rows = self.q("SELECT p.location_id, count(*) FROM places p JOIN change_features f ON ST_Intersects(p.geom, f.geom) WHERE p.location_id = ANY(?) GROUP BY 1", [ids])
        return len(json.dumps(rows)), len(rows)

    def w6(self, loc: int) -> tuple[int, int]:
        rows = self.q("""SELECT si.item_id, si.status, si.started_at_utc, ir.acquisition_date, ir.status, cr.changed_area_sq_m, cr.changed_feature_count FROM scan_items si
                         LEFT JOIN imagery_runs ir ON ir.imagery_run_id = si.imagery_run_id LEFT JOIN change_runs cr ON cr.change_run_id = si.change_run_id
                         WHERE si.location_id = ? ORDER BY si.started_at_utc DESC LIMIT 50""", [loc])
        return len(json.dumps(rows, default=str)), len(rows)

    def w7(self, i: int) -> tuple[int, int]:
        self.cur.execute("INSERT INTO alerts VALUES (?, 'bench', 1, 'info', false, now())", [f"bench-{os.getpid()}-{threading.get_ident()}-{i}-{time.time_ns()}"])
        return 1, 1


class PG(Engine):
    supports = {"w1", "w2", "w3", "w3b", "w4", "w5a", "w5b", "w5c", "w6", "w7"}

    def __init__(self, name: str) -> None:
        import psycopg
        self.name = name
        host, user = PG_HOST[name]
        self.dsn = dict(host=host, user=user, password=PG_PASSWORD, dbname=os.environ.get("BENCH_DB", "bench"), autocommit=True, prepare_threshold=None)   # never prepare: every call is planned with its own values
        self.conn = psycopg.connect(**self.dsn)

    def thread_local(self) -> "Engine":
        clone = PG.__new__(PG)
        clone.__dict__.update(self.__dict__)
        import psycopg
        clone.conn = psycopg.connect(**self.dsn)
        return clone

    def q(self, sql: str, params: list[Any] | None = None) -> list[tuple]:
        return self.conn.execute(sql, params or []).fetchall()

    def close(self) -> None:
        self.conn.close()

    def w1(self, run: list[str]) -> tuple[int, int]:
        rows = self.q("SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE run_key = %s AND src = %s ORDER BY feature_index, id", run)
        body = fc([feature(c, a, g) for c, a, g in rows])
        return len(body), len(rows)

    def w2(self, b: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE geom && %(e)s::geometry AND ST_Intersects(geom, %(e)s::geometry) LIMIT %(l)s", {"e": env_wkt(b), "l": LIMIT})
        body = fc([feature(c, a, g) for c, a, g in rows])
        return len(body), len(rows)

    def w3(self, p: list[float]) -> tuple[int, int]:
        pt = f"SRID=4326;POINT({p[0]} {p[1]})"
        rows = self.q("SELECT location_id, location_name FROM places WHERE geom && %(p)s::geometry AND ST_Contains(geom, %(p)s::geometry)", {"p": pt})
        return len(json.dumps(rows)), len(rows)

    def w3b(self, p: list[float]) -> tuple[int, int]:
        pt = f"SRID=4326;POINT({p[0]} {p[1]})"
        rows = self.q("SELECT location_id, location_name, ST_Distance(geom, %(p)s::geometry) d FROM places WHERE ST_DWithin(geom, %(p)s::geometry, 0.25) ORDER BY d LIMIT 10", {"p": pt})
        return len(json.dumps(rows, default=str)), len(rows)

    def w4(self, b: list[float]) -> tuple[int, int]:
        rows = self.q("SELECT count(*), count(DISTINCT imagery_run_id) FROM imagery_tiles WHERE geom && %(e)s::geometry AND ST_Intersects(geom, %(e)s::geometry)", {"e": env_wkt(b)})
        return 32, int(rows[0][0])

    def w5a(self, _: Any = None) -> tuple[int, int]:
        rows = self.q("SELECT location_id, count(*), sum(area_sq_m) FROM change_features GROUP BY 1 ORDER BY 3 DESC LIMIT 20")
        return len(json.dumps(rows, default=str)), len(rows)

    def w5b(self, cutoff: str) -> tuple[int, int]:
        rows = self.q("SELECT p.location_name, sum(cr.changed_area_sq_m) a, count(*) n FROM change_runs cr JOIN places p USING (location_id) WHERE cr.after_date >= %s::date GROUP BY 1 ORDER BY 2 DESC LIMIT 20", [cutoff])
        return len(json.dumps(rows, default=str)), len(rows)

    def w5c(self, ids: list[int]) -> tuple[int, int]:
        rows = self.q("SELECT p.location_id, count(*) FROM places p JOIN change_features f ON f.geom && p.geom AND ST_Intersects(p.geom, f.geom) WHERE p.location_id = ANY(%s) GROUP BY 1", [ids])
        return len(json.dumps(rows)), len(rows)

    def w6(self, loc: int) -> tuple[int, int]:
        rows = self.q("""SELECT si.item_id, si.status, si.started_at_utc, ir.acquisition_date, ir.status, cr.changed_area_sq_m, cr.changed_feature_count FROM scan_items si
                         LEFT JOIN imagery_runs ir ON ir.imagery_run_id = si.imagery_run_id LEFT JOIN change_runs cr ON cr.change_run_id = si.change_run_id
                         WHERE si.location_id = %s ORDER BY si.started_at_utc DESC LIMIT 50""", [loc])
        return len(json.dumps(rows, default=str)), len(rows)

    def w7(self, i: int) -> tuple[int, int]:
        self.conn.execute("INSERT INTO alerts VALUES (%s, 'bench', 1, 'info', false, now())", [f"bench-{os.getpid()}-{threading.get_ident()}-{i}-{time.time_ns()}"])
        return 1, 1


class GeoServer(Engine):
    supports = {"w1", "w2", "w3", "w4", "wms"}

    def __init__(self, name: str) -> None:
        import requests
        self.name = name
        self.ws = "bench" if name == "gs_shakti" else "benchpg"
        self.s = requests.Session()
        self.s.auth = GS_AUTH
        self.s.mount("http://", requests.adapters.HTTPAdapter(pool_connections=64, pool_maxsize=64))

    def thread_local(self) -> "Engine":
        import requests
        clone = GeoServer.__new__(GeoServer)
        clone.__dict__.update(self.__dict__)
        clone.s = requests.Session()
        clone.s.auth = GS_AUTH
        return clone

    def wfs(self, layer: str, **extra: str) -> Any:
        params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": f"{self.ws}:{layer}", **extra}
        r = self.s.get(f"{GS_URL}/{self.ws}/ows", params=params, timeout=120)
        r.raise_for_status()
        return r

    def w1(self, run: list[str]) -> tuple[int, int]:
        r = self.wfs("change_features", outputFormat="application/json", cql_filter=f"run_key='{run[0]}' AND src='{run[1]}'", sortBy="feature_index")
        return len(r.content), len(r.json()["features"])

    def w2(self, b: list[float]) -> tuple[int, int]:
        r = self.wfs("change_features", outputFormat="application/json", bbox=f"{b[1]},{b[0]},{b[3]},{b[2]},urn:ogc:def:crs:EPSG::4326", count=str(LIMIT))
        return len(r.content), len(r.json()["features"])

    def w3(self, p: list[float]) -> tuple[int, int]:           # a click on the map: WMS GetFeatureInfo on the places layer (101 x 101 px window, 0.02 deg wide, point in the middle)
        h = 0.01
        r = self.s.get(f"{GS_URL}/{self.ws}/wms", params={"service": "WMS", "version": "1.1.1", "request": "GetFeatureInfo", "layers": f"{self.ws}:places", "query_layers": f"{self.ws}:places",
                       "styles": "", "bbox": f"{p[0]-h},{p[1]-h},{p[0]+h},{p[1]+h}", "width": "101", "height": "101", "srs": "EPSG:4326", "x": "50", "y": "50", "info_format": "application/json", "feature_count": "10"}, timeout=120)
        r.raise_for_status()
        return len(r.content), len(r.json().get("features", []))

    def w4(self, b: list[float]) -> tuple[int, int]:
        r = self.wfs("imagery_tiles", resultType="hits", bbox=f"{b[1]},{b[0]},{b[3]},{b[2]},urn:ogc:def:crs:EPSG::4326")
        import re
        m = re.search(r'numberMatched="(\d+)"', r.text)
        return len(r.content), int(m.group(1)) if m else 0

    def wms(self, b: list[float]) -> tuple[int, int]:           # the picture of the viewport, drawn on the server (what GeoServer is for)
        r = self.s.get(f"{GS_URL}/{self.ws}/wms", params={"service": "WMS", "version": "1.1.1", "request": "GetMap", "layers": f"{self.ws}:change_features", "styles": "",
                       "bbox": f"{b[0]},{b[1]},{b[2]},{b[3]}", "width": "768", "height": "512", "srs": "EPSG:4326", "format": "image/png"}, timeout=120)
        r.raise_for_status()
        if "image/png" not in r.headers.get("content-type", ""):
            raise RuntimeError(r.text[:160])
        return len(r.content), 1


def make_engine(name: str) -> Engine:
    if name == "duck_asis":
        return DuckAsIs(os.environ.get("DUCK_ASIS", "/b/geoint_asis.duckdb"))
    if name == "duck_spatial":
        return DuckSpatial(os.environ.get("DUCK_SPATIAL", "/b/duck_spatial.duckdb"))
    if name in PG_HOST:
        return PG(name)
    return GeoServer(name)


# ------------------------------------------------------------------------------------------------------------------------------ workloads
def workloads(s: dict[str, Any]) -> dict[str, tuple[str, list[Any]]]:
    """name -> (engine method, request items). The order is the order of the report."""
    vp = s["viewports"]
    small, med, large = (vp[k] for k in sorted(vp, key=lambda k: float(k.split("_")[1].split("deg")[0])))
    return {
        "W1 review layer: small run (1-5 polygons)": ("w1", s["runs_small"]),
        "W1 review layer: medium run (6-50)": ("w1", s["runs_medium"]),
        "W1 review layer: large run (>50)": ("w1", s["runs_large"]),
        "W2 map view: ~4 km window": ("w2", small),
        "W2 map view: ~40 km window": ("w2", med),
        "W2 map view: ~400 km window": ("w2", large),
        "W3 click: which place contains this point": ("w3", s["points_on_places"] + s["points_random"]),
        "W3b nearest places within 0.25 deg": ("w3b", s["points_on_places"]),
        "W4 which picture tiles cover this window (~40 km)": ("w4", med),
        "W5a changed area per place (aggregate, all polygons)": ("w5a", [None] * 30),
        "W5b top places by changed area, last 90 days": ("w5b", [s["cutoff_date"]] * 60),
        "W5c spatial join: polygons inside 5 places": ("w5c", s["place_sets"]),
        "W6 scan history of a place (3-table join)": ("w6", s["places"]),
        "WMS server-side map picture (768x512 PNG, ~40 km)": ("wms", med),
    }


def check_phase(eng: Engine, s: dict[str, Any]) -> dict[str, Any]:
    """Answers that must be identical in every engine: counts of polygons in windows, containing places, per-run polygon counts and area sums."""
    out: dict[str, Any] = {}
    vp = s["viewports"]
    med = vp[[k for k in vp if k.startswith("medium")][0]][:40]
    if isinstance(eng, (PG, DuckSpatial)):
        for i, b in enumerate(med):
            if isinstance(eng, PG):
                n = eng.q("SELECT count(*) FROM change_features WHERE geom && %(e)s::geometry AND ST_Intersects(geom, %(e)s::geometry)", {"e": env_wkt(b)})[0][0]
            else:
                n = eng.q("SELECT count(*) FROM change_features WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?))", b)[0][0]
            out[f"win{i}"] = int(n)
        for i, p in enumerate(s["points_on_places"][:40]):
            if isinstance(eng, PG):
                ids = eng.q("SELECT location_id FROM places WHERE ST_Contains(geom, %s::geometry) ORDER BY 1", [f"SRID=4326;POINT({p[0]} {p[1]})"])
            else:
                ids = eng.q("SELECT location_id FROM places WHERE ST_Contains(geom, ST_Point(?, ?)) ORDER BY 1", p)
            out[f"pip{i}"] = [r[0] for r in ids]
        for i, run in enumerate((s["runs_medium"] + s["runs_large"])[:30]):
            ph = "%s" if isinstance(eng, PG) else "?"
            n, a = eng.q(f"SELECT count(*), round(sum(area_sq_m)) FROM change_features WHERE run_key = {ph}", [run[0]])[0]
            out[f"run{i}"] = [int(n), float(a)]
    elif isinstance(eng, DuckAsIs):
        for i, b in enumerate(med):
            out[f"win{i}"] = int(eng.q("SELECT count(*) FROM (SELECT ST_GeomFromText(geometry_wkt) g FROM v_cf) WHERE ST_Intersects(g, ST_MakeEnvelope(?,?,?,?))", b)[0][0])
        for i, p in enumerate(s["points_on_places"][:40]):
            ids = eng.q("SELECT l.location_id FROM monitoring_location_aois a JOIN monitoring_locations l USING (location_id) WHERE a.active AND ST_Contains(ST_GeomFromGeoJSON(json_extract_string(a.aoi_geojson,'$.geometry')), ST_Point(?, ?)) ORDER BY 1", p)
            out[f"pip{i}"] = [r[0] for r in ids]
        for i, run in enumerate((s["runs_medium"] + s["runs_large"])[:30]):
            n, a = eng.q("SELECT count(*), round(sum(area_sq_m)) FROM v_cf WHERE run_key = ?", [run[0]])[0]
            out[f"run{i}"] = [int(n), float(a)]
    elif isinstance(eng, GeoServer):
        import re
        for i, b in enumerate(med):
            r = eng.wfs("change_features", resultType="hits", bbox=f"{b[1]},{b[0]},{b[3]},{b[2]},urn:ogc:def:crs:EPSG::4326")
            out[f"win{i}"] = int(re.search(r'numberMatched="(\d+)"', r.text).group(1))
        for i, run in enumerate((s["runs_medium"] + s["runs_large"])[:30]):
            r = eng.wfs("change_features", outputFormat="application/json", cql_filter=f"run_key='{run[0]}'")
            feats = r.json()["features"]
            out[f"run{i}"] = [len(feats), float(round(sum(f["properties"]["area_sq_m"] for f in feats)))]
    return out


def single_phase(eng: Engine, s: dict[str, Any], reps: int) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for label, (method, items) in workloads(s).items():
        if method not in eng.supports:
            res[label] = {"unsupported": True}
            continue
        fn: Callable[[Any], tuple[int, int]] = getattr(eng, method)
        res[label] = run_series(fn, items * reps)
        print(f"{eng.name:13s} {label:55s} p50={res[label]['p50']:9.2f} ms  p95={res[label]['p95']:9.2f}  errors={res[label]['errors']}", flush=True)
    return res


def mixed_requests(s: dict[str, Any], mix: str, rnd: random.Random, eng: Engine) -> list[tuple[str, Any]]:
    vp = s["viewports"]
    small = vp[[k for k in vp if k.startswith("small")][0]]
    med = vp[[k for k in vp if k.startswith("medium")][0]]
    runs = s["runs_small"] + s["runs_medium"] + s["runs_large"]
    pts = s["points_on_places"] + s["points_random"]
    if mix == "gis":                      # what the map screen asks the data layer: the review layer of a run, the polygons of the window, the place under a click
        table = [("w1", runs, 50), ("w2", small + med, 30), ("w3", pts, 20)]
    else:                                 # the whole application (adds the relational screens)
        table = [("w1", runs, 35), ("w2", small + med, 20), ("w3", pts, 15), ("w6", s["places"], 20), ("w5b", [s["cutoff_date"]], 10)]
    table = [t for t in table if t[0] in eng.supports]
    total = sum(w for _, _, w in table)
    out = []
    for _ in range(20000):
        x = rnd.uniform(0, total)
        for m, items, w in table:
            if x < w:
                out.append((m, rnd.choice(items)))
                break
            x -= w
    return out


def conc_phase(eng: Engine, s: dict[str, Any], mix: str, clients: list[int], seconds: float) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for n in clients:
        lat: list[float] = []
        errs = [0, ""]
        lock = threading.Lock()
        stop = time.perf_counter() + seconds
        handles = [eng.thread_local() for _ in range(n)]

        def worker(h: Engine, seed: int) -> None:
            reqs = mixed_requests(s, mix, random.Random(seed), eng)
            mine: list[float] = []
            i = 0
            while time.perf_counter() < stop:
                m, item = reqs[i % len(reqs)]
                i += 1
                t = time.perf_counter()
                try:
                    getattr(h, m)(item)
                    mine.append((time.perf_counter() - t) * 1000)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errs[0] += 1
                        errs[1] = errs[1] or f"{type(exc).__name__}: {str(exc)[:160]}"
            with lock:
                lat.extend(mine)

        t0 = time.perf_counter()
        threads = [threading.Thread(target=worker, args=(h, 1000 + k)) for k, h in enumerate(handles)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        wall = time.perf_counter() - t0
        for h in handles:
            if h is not eng and hasattr(h, "close") and not isinstance(h, DuckBase):
                try:
                    h.close()
                except Exception:  # noqa: BLE001
                    pass
        r = summarize(lat)
        r.update({"clients": n, "seconds": round(wall, 2), "throughput_rps": round(len(lat) / wall, 1), "errors": errs[0], "first_error": errs[1]})
        res[str(n)] = r
        print(f"{eng.name:13s} mix={mix:5s} clients={n:3d} rps={r['throughput_rps']:8.1f} p50={r['p50']:8.1f} p95={r['p95']:8.1f} p99={r['p99']:8.1f} err={errs[0]}", flush=True)
    return res


def users_phase(eng: Engine, s: dict[str, Any], mix: str, users: list[int], seconds: float, think: float, pool: int) -> dict[str, Any]:
    """Real people, not a hammer: N virtual users, each asks for something, reads it for ~``think`` seconds (exponential), asks again. This is the load a team of N analysts
    puts on the data layer (offered load is about N / think requests per second). PostgreSQL-family engines are reached through a pool of ``pool`` connections shared by all
    the users (a real application never opens a connection per user: max_connections is 100); the wait for a free connection is part of the latency a user feels. DuckDB is
    embedded: one cursor per user, in one process, as GeoInt uses it. GeoServer: one HTTP session per user."""
    import queue

    res: dict[str, Any] = {}
    shared = mixed_requests(s, mix, random.Random(4242), eng)
    for n in users:
        lat: list[float] = []
        waits: list[float] = []
        errs = [0, ""]
        lock = threading.Lock()
        pooled = isinstance(eng, PG)
        free: "queue.Queue[Engine]" = queue.Queue()
        if pooled:
            for _ in range(min(pool, n)):
                free.put(eng.thread_local())
            handles: list[Any] = [None] * n
        else:
            handles = [eng.thread_local() for _ in range(n)]
        started = threading.Event()
        stop_at = [0.0]

        def user(k: int) -> None:
            rnd = random.Random(9000 + k)
            i = rnd.randrange(len(shared))
            mine: list[float] = []
            wait_ms: list[float] = []
            started.wait()
            time.sleep(rnd.uniform(0, think))                  # people do not all click in the same instant
            while time.perf_counter() < stop_at[0]:
                m, item = shared[i % len(shared)]
                i += 1
                t = time.perf_counter()
                try:
                    if pooled:
                        h = free.get()
                        wait_ms.append((time.perf_counter() - t) * 1000)
                        try:
                            getattr(h, m)(item)
                        finally:
                            free.put(h)
                    else:
                        getattr(handles[k], m)(item)
                    mine.append((time.perf_counter() - t) * 1000)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errs[0] += 1
                        errs[1] = errs[1] or f"{type(exc).__name__}: {str(exc)[:160]}"
                time.sleep(rnd.expovariate(1.0 / think))
            with lock:
                lat.extend(mine)
                waits.extend(wait_ms)

        threads = [threading.Thread(target=user, args=(k,), daemon=True) for k in range(n)]
        [t.start() for t in threads]
        t0 = time.perf_counter()
        stop_at[0] = t0 + seconds
        started.set()
        [t.join() for t in threads]
        wall = time.perf_counter() - t0
        for h in list(free.queue):
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
        r = summarize(lat)
        r.update({"users": n, "seconds": round(wall, 1), "throughput_rps": round(len(lat) / wall, 1), "offered_rps": round(n / think, 1), "errors": errs[0], "first_error": errs[1],
                  "pool": min(pool, n) if pooled else None, "pool_wait_p95_ms": round(summarize(waits)["p95"], 1) if waits else None,
                  "slo_ok": bool(lat) and errs[0] == 0 and r["p95"] <= 500.0})
        res[str(n)] = r
        print(f"{eng.name:13s} mix={mix:5s} users={n:4d} offered={n / think:6.1f}/s done={r['throughput_rps']:6.1f}/s p50={r['p50']:8.1f} p95={r['p95']:8.1f} p99={r['p99']:8.1f} err={errs[0]} slo={r['slo_ok']}", flush=True)
    return res


def write_phase(eng: Engine, writers: list[int], per_writer: int) -> dict[str, Any]:
    res: dict[str, Any] = {}
    for n in writers:
        handles = [eng.thread_local() for _ in range(n)]
        lat: list[float] = []
        errs = [0, ""]
        lock = threading.Lock()

        def worker(h: Engine) -> None:
            mine = []
            for i in range(per_writer):
                t = time.perf_counter()
                try:
                    h.w7(i)
                    mine.append((time.perf_counter() - t) * 1000)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errs[0] += 1
                        errs[1] = errs[1] or f"{type(exc).__name__}: {str(exc)[:160]}"
            with lock:
                lat.extend(mine)

        t0 = time.perf_counter()
        ts = [threading.Thread(target=worker, args=(h,)) for h in handles]
        [t.start() for t in ts]
        [t.join() for t in ts]
        wall = time.perf_counter() - t0
        r = summarize(lat)
        r.update({"writers": n, "commits_per_s": round(len(lat) / wall, 1), "errors": errs[0], "first_error": errs[1]})
        res[str(n)] = r
        print(f"{eng.name:13s} writers={n:3d} commits/s={r['commits_per_s']:8.1f} p50={r['p50']:7.2f} p95={r['p95']:7.2f} err={errs[0]}", flush=True)
    return res


def explain_phase(eng: Engine, s: dict[str, Any]) -> dict[str, str]:
    vp = s["viewports"]
    b = vp[[k for k in vp if k.startswith("medium")][0]][0]
    p = s["points_on_places"][0]
    run = s["runs_medium"][0]
    out: dict[str, str] = {}
    if isinstance(eng, PG):
        qs = {"W1 run lookup": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE run_key = %s ORDER BY feature_index, id", [run[0]]),
              "W2 window": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE geom && %(e)s::geometry AND ST_Intersects(geom, %(e)s::geometry) LIMIT 5000", {"e": env_wkt(b)}),
              "W2 window, ST_Intersects only": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM change_features WHERE ST_Intersects(geom, %(e)s::geometry)", {"e": env_wkt(b)}),
              "W3 point in place": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT location_id FROM places WHERE geom && %(p)s::geometry AND ST_Contains(geom, %(p)s::geometry)", {"p": f"SRID=4326;POINT({p[0]} {p[1]})"}),
              "W3b nearest": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT location_id FROM places WHERE ST_DWithin(geom, %(p)s::geometry, 0.25)", {"p": f"SRID=4326;POINT({p[0]} {p[1]})"}),
              "W4 tiles": ("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) SELECT count(*) FROM imagery_tiles WHERE geom && %(e)s::geometry AND ST_Intersects(geom, %(e)s::geometry)", {"e": env_wkt(b)})}
        for k, (sql, prm) in qs.items():
            out[k] = "\n".join(r[0] for r in eng.q(sql, prm))
    elif isinstance(eng, DuckSpatial):
        qs = {"W1 run lookup": ("EXPLAIN ANALYZE SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE run_key = ? ORDER BY feature_index, id", [run[0]]),
              "W2 window": ("EXPLAIN ANALYZE SELECT feature_class, area_sq_m, ST_AsGeoJSON(geom) FROM change_features WHERE ST_Intersects(geom, ST_MakeEnvelope(?,?,?,?)) LIMIT 5000", b),
              "W3 point in place": ("EXPLAIN ANALYZE SELECT location_id FROM places WHERE ST_Contains(geom, ST_Point(?, ?))", p)}
        for k, (sql, prm) in qs.items():
            out[k] = "\n".join(str(r[1]) for r in eng.q(sql, prm))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("engine")
    ap.add_argument("phase", choices=["check", "single", "conc", "users", "write", "explain"])
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--clients", default="1,4,16,64")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--mix", default="gis")
    ap.add_argument("--tag", default="")
    ap.add_argument("--users", default="50,100,200,400")
    ap.add_argument("--think", type=float, default=3.0)
    ap.add_argument("--pool", type=int, default=32)
    a = ap.parse_args()
    s = json.loads(open(SAMPLES).read())
    os.makedirs(OUT, exist_ok=True)
    eng = make_engine(a.engine)
    t = time.perf_counter()
    if a.phase == "check":
        data = check_phase(eng, s)
    elif a.phase == "single":
        data = single_phase(eng, s, a.reps)
    elif a.phase == "conc":
        data = conc_phase(eng, s, a.mix, [int(x) for x in a.clients.split(",")], a.seconds)
    elif a.phase == "users":
        data = users_phase(eng, s, a.mix, [int(x) for x in a.users.split(",")], a.seconds, a.think, a.pool)
    elif a.phase == "write":
        data = write_phase(eng, [1, 4, 16], 150)
    else:
        data = explain_phase(eng, s)
    name = f"{a.engine}__{a.phase}{('_' + a.mix) if a.phase in ('conc', 'users') else ''}{a.tag}.json"
    save_results(os.path.join(OUT, name), {"engine": a.engine, "phase": a.phase, "mix": a.mix, "wall_s": round(time.perf_counter() - t, 1), "data": data})
    eng.close()


if __name__ == "__main__":
    main()
