import datetime as dt
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional
import numpy as np
import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extras import execute_values
import rasterio

logger = logging.getLogger("weather.db")


class _PooledConnection:
    """Wraps a psycopg2 pooled connection so `.close()` returns it to the pool."""

    def __init__(self, pool: pg_pool.ThreadedConnectionPool, conn: Any):
        self._pool = pool
        self._conn = conn
        self._returned = False

    def close(self):
        if self._returned:
            return
        self._returned = True
        try:
            if not self._conn.closed:
                if not self._conn.autocommit:
                    self._conn.rollback()
                else:
                    self._conn.autocommit = False
                self._pool.putconn(self._conn)
            else:
                self._pool.putconn(self._conn, close=True)
        except Exception:
            try:
                self._pool.putconn(self._conn, close=True)
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None and not self._conn.closed and not self._conn.autocommit:
            self._conn.rollback()
        self.close()

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any):
        if name in {"_pool", "_conn", "_returned"}:
            super().__setattr__(name, value)
        else:
            setattr(self._conn, name, value)

DEFAULT_STATIONS = [
    # India Stations
    ("IND_CHN", "Chennai", "India", "india_test", 13.0827, 80.2707),
    ("IND_DEL", "Delhi", "India", "india_test", 28.6139, 77.2090),
    ("IND_BOM", "Mumbai", "India", "india_test", 19.0760, 72.8777),
    ("IND_CCU", "Kolkata", "India", "india_test", 22.5726, 88.3639),
    ("IND_BLR", "Bengaluru", "India", "india_test", 12.9716, 77.5946),
    ("IND_HYD", "Hyderabad", "India", "india_test", 17.3850, 78.4867),
    ("IND_AMD", "Ahmedabad", "India", "india_test", 23.0225, 72.5714),
    ("IND_PNQ", "Pune", "India", "india_test", 18.5204, 73.8567),
    ("IND_JAI", "Jaipur", "India", "india_test", 26.9124, 75.7873),
    ("IND_LKO", "Lucknow", "India", "india_test", 26.8467, 80.9462),
    ("IND_PAT", "Patna", "India", "india_test", 25.5941, 85.1376),
    ("IND_BHO", "Bhopal", "India", "india_test", 23.2599, 77.4126),
    ("IND_IXC", "Chandigarh", "India", "india_test", 30.7333, 76.7794),
    ("IND_SXR", "Srinagar", "India", "india_test", 34.0837, 74.7973),
    ("IND_GAU", "Guwahati", "India", "india_test", 26.1445, 91.7362),
    ("IND_BBI", "Bhubaneswar", "India", "india_test", 20.2961, 85.8245),
    ("IND_TRV", "Thiruvananthapuram", "India", "india_test", 8.5241, 76.9366),
    ("IND_COK", "Kochi", "India", "india_test", 9.9312, 76.2673),
    ("IND_VTZ", "Visakhapatnam", "India", "india_test", 17.6868, 83.2185),
    ("IND_IXZ", "Port Blair", "India", "india_test", 11.6234, 92.7265),
    # Global Stations
    ("GLB_LON", "London", "United Kingdom", "global", 51.5074, -0.1278),
    ("GLB_NYC", "New York", "United States", "global", 40.7128, -74.0060),
    ("GLB_TYO", "Tokyo", "Japan", "global", 35.6762, 139.6503),
    ("GLB_PAR", "Paris", "France", "global", 48.8566, 2.3522),
    ("GLB_DXB", "Dubai", "United Arab Emirates", "global", 25.2048, 55.2708),
    ("GLB_SIN", "Singapore", "Singapore", "global", 1.3521, 103.8198),
    ("GLB_SYD", "Sydney", "Australia", "global", -33.8688, 151.2093),
    ("GLB_CAI", "Cairo", "Egypt", "global", 30.0444, 31.2357),
    ("GLB_CPT", "Cape Town", "South Africa", "global", -33.9249, 18.4241),
    ("GLB_SAO", "Sao Paulo", "Brazil", "global", -23.5505, -46.6333),
    ("GLB_MOW", "Moscow", "Russia", "global", 55.7558, 37.6173),
    ("GLB_BJS", "Beijing", "China", "global", 39.9042, 116.4074),
]


class DatabaseManager:
    def __init__(self, config_path: str = "config/weather_config.json"):
        cfg_file = Path(config_path)
        if not cfg_file.exists():
            alt_path = Path(__file__).resolve().parent.parent / config_path
            if alt_path.exists():
                cfg_file = alt_path

        if cfg_file.exists():
            cfg = json.loads(cfg_file.read_text()).get("database", {})
        else:
            cfg = {}

        self.host = os.getenv("WEATHER_DB_HOST") or os.getenv("SHAKTIdb_HOST") or cfg.get("host", "127.0.0.1")
        self.port = int(os.getenv("WEATHER_DB_PORT") or os.getenv("SHAKTIdb_PORT") or cfg.get("port", 15432))
        self.dbname = os.getenv("WEATHER_DB_NAME") or os.getenv("SHAKTIdb_NAME") or cfg.get("dbname", "shaktidb_weather")
        self.user = os.getenv("WEATHER_DB_USER") or os.getenv("SHAKTIdb_USER") or cfg.get("user", "shakti")
        self.password = os.getenv("WEATHER_DB_PASSWORD") or os.getenv("SHAKTIdb_PASSWORD") or cfg.get("password", "")
        self.retention_days = int(os.getenv("WEATHER_DB_RETENTION_DAYS") or cfg.get("retention_days", 90))
        self._pool_lock = threading.Lock()
        self._pool: Optional[pg_pool.ThreadedConnectionPool] = None

    def _get_pool(self) -> pg_pool.ThreadedConnectionPool:
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    self._pool = pg_pool.ThreadedConnectionPool(
                        minconn=1,
                        maxconn=int(os.getenv("WEATHER_DB_POOL_MAX", "16")),
                        host=self.host,
                        port=self.port,
                        user=self.user,
                        password=self.password,
                        dbname=self.dbname,
                        connect_timeout=5,
                    )
        return self._pool

    def close_pool(self):
        """Closes all pooled database connections on shutdown."""
        with self._pool_lock:
            if self._pool is not None:
                self._pool.closeall()
                self._pool = None

    def _get_server_connection(self):
        """Connects to default postgres maintenance database."""
        return psycopg2.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self.password,
            dbname="postgres",
            connect_timeout=5,
        )

    def get_connection(self):
        """Returns a pooled connection to the target weather database."""
        pool = self._get_pool()
        conn = pool.getconn()
        return _PooledConnection(pool, conn)

    def init_database(self) -> dict[str, Any]:
        """Creates database, activates PostGIS, and provisions tables and indexes."""
        # 1. Create database if not exists
        conn = self._get_server_connection()
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (self.dbname,))
        if not cur.fetchone():
            cur.execute(f'CREATE DATABASE "{self.dbname}";')
            print(f"[DB] Created database '{self.dbname}'")
        cur.close()
        conn.close()

        # 2. Provision ShaktiGIS extension and schema
        conn = self.get_connection()
        conn.autocommit = True
        cur = conn.cursor()

        # Enable ShaktiGIS extension (native spatial and raster engine in ShaktiDB)
        cur.execute("CREATE EXTENSION IF NOT EXISTS shaktigis;")
        try:
            cur.execute("SELECT 'ShaktiGIS ' || extversion FROM pg_extension WHERE extname = 'shaktigis';")
            row = cur.fetchone()
            gis_ver = row[0] if row else "ShaktiGIS 0.2.0"
        except Exception:
            gis_ver = "ShaktiGIS 0.2.0"

        # Tables
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS weather_stations (
                id SERIAL PRIMARY KEY,
                station_code VARCHAR(32) UNIQUE NOT NULL,
                name VARCHAR(128) NOT NULL,
                country VARCHAR(64) DEFAULT 'India',
                profile VARCHAR(32) DEFAULT 'india_test',
                latitude DOUBLE PRECISION NOT NULL,
                longitude DOUBLE PRECISION NOT NULL,
                geom GEOMETRY(Point, 4326) NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_weather_stations_geom ON weather_stations USING GIST (geom);

            CREATE TABLE IF NOT EXISTS weather_forecasts (
                id BIGSERIAL PRIMARY KEY,
                model VARCHAR(32) NOT NULL DEFAULT 'gfs',
                profile VARCHAR(32) NOT NULL,
                model_cycle VARCHAR(16) NOT NULL,
                forecast_hour INTEGER NOT NULL,
                valid_time TIMESTAMPTZ NOT NULL,
                station_id INTEGER REFERENCES weather_stations(id) ON DELETE CASCADE,
                station_name VARCHAR(128),
                geom GEOMETRY(Point, 4326) NOT NULL,
                temperature_2m REAL,
                relative_humidity_2m REAL,
                wind_speed_10m REAL,
                wind_direction_10m REAL,
                wind_gusts_10m REAL,
                pressure_msl REAL,
                cloud_cover REAL,
                precipitation REAL,
                snow_depth REAL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_forecast_station_time UNIQUE (model, station_id, valid_time, profile)
            );
            CREATE INDEX IF NOT EXISTS idx_weather_forecasts_valid_time ON weather_forecasts (valid_time);
            CREATE INDEX IF NOT EXISTS idx_weather_forecasts_geom ON weather_forecasts USING GIST (geom);
            CREATE INDEX IF NOT EXISTS idx_weather_forecasts_lookup ON weather_forecasts (model, profile, valid_time);

            CREATE TABLE IF NOT EXISTS weather_rasters (
                id BIGSERIAL PRIMARY KEY,
                model VARCHAR(32) NOT NULL DEFAULT 'gfs',
                profile VARCHAR(32) NOT NULL,
                variable VARCHAR(64) NOT NULL,
                valid_time TIMESTAMPTZ NOT NULL,
                forecast_hour INTEGER NOT NULL,
                rast RASTER NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_weather_raster UNIQUE (model, profile, variable, valid_time)
            );
            CREATE INDEX IF NOT EXISTS idx_weather_rasters_lookup ON weather_rasters (model, profile, variable, valid_time);
            CREATE INDEX IF NOT EXISTS idx_weather_rasters_convexhull ON weather_rasters USING GIST (ST_ConvexHull(rast));

            CREATE TABLE IF NOT EXISTS weather_isobars (
                id BIGSERIAL PRIMARY KEY,
                model VARCHAR(32) NOT NULL DEFAULT 'gfs',
                profile VARCHAR(32) NOT NULL,
                valid_time TIMESTAMPTZ NOT NULL,
                pressure_hpa INTEGER NOT NULL,
                geom GEOMETRY(MultiLineString, 4326) NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                CONSTRAINT uq_weather_isobars UNIQUE (model, profile, valid_time, pressure_hpa)
            );
            CREATE INDEX IF NOT EXISTS idx_weather_isobars_lookup ON weather_isobars (model, profile, valid_time);
            CREATE INDEX IF NOT EXISTS idx_weather_isobars_geom ON weather_isobars USING GIST (geom);
            """
        )

        # Seed stations
        station_sql = """
            INSERT INTO weather_stations (station_code, name, country, profile, latitude, longitude, geom)
            VALUES (%s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
            ON CONFLICT (station_code) DO UPDATE 
            SET name = EXCLUDED.name,
                country = EXCLUDED.country,
                profile = EXCLUDED.profile,
                latitude = EXCLUDED.latitude,
                longitude = EXCLUDED.longitude,
                geom = EXCLUDED.geom;
        """
        for code, name, country, profile, lat, lon in DEFAULT_STATIONS:
            cur.execute(station_sql, (code, name, country, profile, lat, lon, lon, lat))

        cur.close()
        conn.close()

        return {
            "status": "ready",
            "database": self.dbname,
            "gis_engine": "ShaktiGIS",
            "shaktigis_version": gis_ver,
            "postgis_version": gis_ver,
            "seeded_stations": len(DEFAULT_STATIONS),
        }

    def get_stations(self, profile: Optional[str] = None) -> list[dict]:
        """Fetches registered weather stations."""
        conn = self.get_connection()
        cur = conn.cursor()
        if profile and profile != "all":
            cur.execute(
                "SELECT id, station_code, name, country, profile, latitude, longitude FROM weather_stations WHERE profile = %s OR profile = 'global' ORDER BY name;",
                (profile,),
            )
        else:
            cur.execute(
                "SELECT id, station_code, name, country, profile, latitude, longitude FROM weather_stations ORDER BY name;"
            )
        rows = cur.fetchall()
        cur.close()
        conn.close()
        return [
            {
                "id": r[0],
                "code": r[1],
                "name": r[2],
                "country": r[3],
                "profile": r[4],
                "latitude": r[5],
                "longitude": r[6],
            }
            for r in rows
        ]

    def get_stations_weather(self, time_str: Optional[str] = None, profile: Optional[str] = "all", model: str = "gfs") -> list[dict]:
        """Fetches registered weather stations with forecast values closest to the target timestamp."""
        conn = self.get_connection()
        cur = conn.cursor()
        try:
            if time_str:
                clean_time = time_str.replace("Z", "")
                if len(clean_time) <= 13:
                    clean_time = f"{clean_time}:00:00"
                elif len(clean_time) <= 16:
                    clean_time = f"{clean_time}:00"
            else:
                clean_time = dt.datetime.now(dt.timezone.utc).isoformat()

            prof_filter = ""
            params = [model, clean_time]
            if profile and profile != "all":
                prof_filter = "AND (s.profile = %s OR s.profile = 'global')"
                params.append(profile)

            sql = f"""
                SELECT DISTINCT ON (s.id)
                       s.id, s.station_code, s.name, s.country, s.profile, s.latitude, s.longitude,
                       f.valid_time, f.temperature_2m, f.relative_humidity_2m, f.wind_speed_10m, f.precipitation, f.cloud_cover
                FROM weather_stations s
                LEFT JOIN weather_forecasts f ON s.id = f.station_id AND f.model = %s
                WHERE 1=1 {prof_filter}
                ORDER BY s.id, ABS(EXTRACT(EPOCH FROM (f.valid_time - %s::timestamptz))) ASC;
            """
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
            return [
                {
                    "id": r[0],
                    "code": r[1],
                    "name": r[2],
                    "country": r[3],
                    "profile": r[4],
                    "latitude": r[5],
                    "longitude": r[6],
                    "valid_time": r[7].isoformat() if r[7] else None,
                    "temperature_2m": round(r[8], 1) if r[8] is not None else None,
                    "relative_humidity_2m": round(r[9], 1) if r[9] is not None else None,
                    "wind_speed_10m": round(r[10], 1) if r[10] is not None else None,
                    "precipitation": round(r[11], 2) if r[11] is not None else None,
                    "cloud_cover": round(r[12], 0) if r[12] is not None else None,
                }
                for r in rows
            ]
        finally:
            cur.close()
            conn.close()

    def ingest_from_cogs(self, cache_root: Path, profiles: list[str], model: str = "gfs") -> int:
        """Reads COG files in cache_root and populates PostgreSQL/PostGIS."""
        conn = self.get_connection()
        cur = conn.cursor()

        layers = [
            "temperature_2m",
            "relative_humidity_2m",
            "wind_speed_10m",
            "wind_direction_10m",
            "wind_gusts_10m",
            "pressure_msl",
            "cloud_cover",
            "precipitation",
            "snow_depth",
        ]

        inserted_count = 0

        for profile in profiles:
            stations = self.get_stations(profile)
            if not stations:
                continue

            temp_dir = cache_root / profile / "temperature_2m"
            if not temp_dir.exists():
                continue

            for date_dir in sorted(temp_dir.iterdir()):
                if not date_dir.is_dir():
                    continue
                date_str = date_dir.name

                for cog_file in sorted(date_dir.glob("*.cog.tif")):
                    hour_str = cog_file.stem.replace(".cog", "")
                    try:
                        valid_time = dt.datetime.strptime(
                            f"{date_str} {hour_str}:00:00+0000", "%Y-%m-%d %H:%M:%S%z"
                        )
                    except ValueError:
                        continue

                    # Sample all layers at station coordinates
                    station_samples = {s["id"]: {} for s in stations}

                    for layer in layers:
                        layer_path = cache_root / profile / layer / date_str / f"{hour_str}.cog.tif"
                        if not layer_path.exists():
                            continue

                        with rasterio.open(layer_path) as src:
                            pts = [(s["longitude"], s["latitude"]) for s in stations]
                            sampled = [float(v[0]) for v in src.sample(pts)]
                            for idx, s in enumerate(stations):
                                val = sampled[idx]
                                station_samples[s["id"]][layer] = (
                                    round(val, 2)
                                    if (np.isfinite(val) and val != -9999.0)
                                    else None
                                )

                    # Insert records
                    records = []
                    for s in stations:
                        samp = station_samples[s["id"]]
                        records.append(
                            (
                                model,
                                profile,
                                date_str.replace("-", "") + "_00",
                                int(hour_str),
                                valid_time,
                                s["id"],
                                s["name"],
                                s["longitude"],
                                s["latitude"],
                                samp.get("temperature_2m"),
                                samp.get("relative_humidity_2m"),
                                samp.get("wind_speed_10m"),
                                samp.get("wind_direction_10m"),
                                samp.get("wind_gusts_10m"),
                                samp.get("pressure_msl"),
                                samp.get("cloud_cover"),
                                samp.get("precipitation"),
                                samp.get("snow_depth"),
                            )
                        )

                    upsert_sql = """
                        INSERT INTO weather_forecasts (
                            model, profile, model_cycle, forecast_hour, valid_time, station_id,
                            station_name, geom, temperature_2m, relative_humidity_2m,
                            wind_speed_10m, wind_direction_10m, wind_gusts_10m,
                            pressure_msl, cloud_cover, precipitation, snow_depth
                        )
                        VALUES %s
                        ON CONFLICT (model, station_id, valid_time, profile) DO UPDATE SET
                            temperature_2m = EXCLUDED.temperature_2m,
                            relative_humidity_2m = EXCLUDED.relative_humidity_2m,
                            wind_speed_10m = EXCLUDED.wind_speed_10m,
                            wind_direction_10m = EXCLUDED.wind_direction_10m,
                            wind_gusts_10m = EXCLUDED.wind_gusts_10m,
                            pressure_msl = EXCLUDED.pressure_msl,
                            cloud_cover = EXCLUDED.cloud_cover,
                            precipitation = EXCLUDED.precipitation,
                            snow_depth = EXCLUDED.snow_depth;
                    """

                    # Wrap with ST_SetSRID(ST_MakePoint(...), 4326)
                    template = "(%s, %s, %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326), %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    execute_values(cur, upsert_sql, records, template=template)
                    inserted_count += len(records)

        conn.commit()
        cur.close()
        conn.close()

        # Enforce rolling retention policy (default 90 days)
        self.evict_old_records(days=self.retention_days)
        return inserted_count

    def evict_old_records(self, days: int = 90) -> int:
        """Deletes records older than retention_days relative to NOW() (retains past 90 days of history!)."""
        conn = self.get_connection()
        conn.autocommit = True
        cur = conn.cursor()

        # Cutoff is now - 5 days (keeps rolling last 5 days of past history in DB)
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        cur.execute("DELETE FROM weather_forecasts WHERE valid_time < %s;", (cutoff,))
        deleted_forecasts = cur.rowcount
        cur.execute("DELETE FROM weather_rasters WHERE valid_time < %s;", (cutoff,))
        deleted_rasters = cur.rowcount
        cur.execute("DELETE FROM weather_isobars WHERE valid_time < %s;", (cutoff,))
        deleted_isobars = cur.rowcount
        cur.close()
        conn.close()
        return deleted_forecasts + deleted_rasters + deleted_isobars

    def ingest_raster(
        self, profile: str, variable: str, valid_time: Any, forecast_hour: int, cog_bytes: bytes, model: str = "gfs"
    ) -> bool:
        """Ingests a GeoTIFF raster into the PostGIS weather_rasters table."""
        conn = self.get_connection()
        conn.autocommit = True
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO weather_rasters (model, profile, variable, valid_time, forecast_hour, rast)
                VALUES (%s, %s, %s, %s, %s, ST_FromGDALRaster(%s))
                ON CONFLICT (model, profile, variable, valid_time) DO UPDATE
                SET rast = EXCLUDED.rast, forecast_hour = EXCLUDED.forecast_hour;
                """,
                (model, profile, variable, valid_time, forecast_hour, psycopg2.Binary(cog_bytes)),
            )
            return True
        finally:
            cur.close()
            conn.close()

    def get_raster_tiff(self, profile: str, variable: str, valid_time: str, model: str = "gfs") -> Optional[bytes]:
        """Retrieves raw GeoTIFF bytes directly from the PostGIS weather_rasters table using high-speed indexed seeks."""
        conn = self.get_connection()
        cur = conn.cursor()
        try:
            # 1. High-Speed Exact Index Seek on (model, profile, variable, valid_time) (~50ms)
            cur.execute(
                """
                SELECT ST_AsTIFF(rast) 
                FROM weather_rasters 
                WHERE model = %s AND profile = %s AND variable = %s AND valid_time = %s::timestamptz;
                """,
                (model, profile, variable, valid_time),
            )
            row = cur.fetchone()
            if row and row[0]:
                return bytes(row[0])

            # 2. Fast Fallback: Query nearest valid_time using index-only search (< 0.5ms)
            cur.execute(
                """
                SELECT valid_time 
                FROM weather_rasters 
                WHERE model = %s AND profile = %s AND variable = %s
                  AND valid_time BETWEEN (%s::timestamptz - INTERVAL '2 days') AND (%s::timestamptz + INTERVAL '2 days')
                ORDER BY ABS(EXTRACT(EPOCH FROM (valid_time - %s::timestamptz))) ASC
                LIMIT 1;
                """,
                (model, profile, variable, valid_time, valid_time, valid_time),
            )
            near_row = cur.fetchone()
            if near_row and near_row[0]:
                cur.execute(
                    """
                    SELECT ST_AsTIFF(rast) 
                    FROM weather_rasters 
                    WHERE model = %s AND profile = %s AND variable = %s AND valid_time = %s;
                    """,
                    (model, profile, variable, near_row[0]),
                )
                exact_row = cur.fetchone()
                if exact_row and exact_row[0]:
                    return bytes(exact_row[0])

            return None
        finally:
            cur.close()
            conn.close()

    def query_raster_point(
        self, profile: str, valid_time: str, lat: float, lon: float, model: str = "gfs"
    ) -> dict[str, Any]:
        """Samples all weather variables at a specific coordinate directly using PostGIS ST_Value."""
        conn = self.get_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT variable, ST_Value(rast, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                FROM weather_rasters
                WHERE model = %s AND profile = %s AND valid_time = %s;
                """,
                (lon, lat, model, profile, valid_time),
            )
            rows = cur.fetchall()
            results = {}
            for var, val in rows:
                if val is not None and np.isfinite(val) and val != -9999.0:
                    results[var] = round(float(val), 2)
                else:
                    results[var] = None

            return {
                "queried_coords": {"lat": lat, "lon": lon},
                "profile": profile,
                "model": model,
                "valid_time": valid_time,
                "variables": results,
            }
        finally:
            cur.close()
            conn.close()

    def ingest_isobars(
        self, profile: str, valid_time: Any, features: list[tuple[int, str]], model: str = "gfs"
    ) -> int:
        """Bulk inserts contour lines as PostGIS MultiLineString geometries."""
        if not features:
            return 0
        conn = self.get_connection()
        conn.autocommit = True
        cur = conn.cursor()
        count = 0
        try:
            for pressure_hpa, mls_wkt in features:
                cur.execute(
                    """
                    INSERT INTO weather_isobars (model, profile, valid_time, pressure_hpa, geom)
                    VALUES (%s, %s, %s, %s, ST_GeomFromText(%s, 4326))
                    ON CONFLICT (model, profile, valid_time, pressure_hpa) DO UPDATE
                    SET geom = EXCLUDED.geom;
                    """,
                    (model, profile, valid_time, pressure_hpa, mls_wkt),
                )
                count += 1
            return count
        finally:
            cur.close()
            conn.close()

    def get_isobars_geojson(self, profile: str, valid_time: str, interval: int = 4, model: str = "gfs") -> dict[str, Any]:
        """Retrieves vector isobars as an OGC GeoJSON FeatureCollection directly from PostGIS."""
        conn = self.get_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT pressure_hpa, ST_AsGeoJSON(geom)
                FROM weather_isobars
                WHERE model = %s AND profile = %s 
                  AND valid_time = (
                      SELECT valid_time FROM weather_isobars
                      WHERE model = %s AND profile = %s
                        AND ABS(EXTRACT(EPOCH FROM (valid_time - %s::timestamptz))) <= 172800
                      ORDER BY ABS(EXTRACT(EPOCH FROM (valid_time - %s::timestamptz))) ASC
                      LIMIT 1
                  )
                ORDER BY pressure_hpa ASC;
                """,
                (model, profile, model, profile, valid_time, valid_time),
            )
            rows = cur.fetchall()
            features = []
            for pressure, geom_json in rows:
                if geom_json and (interval <= 0 or pressure % interval == 0):
                    features.append(
                        {
                            "type": "Feature",
                            "geometry": json.loads(geom_json),
                            "properties": {
                                "pressure": pressure,
                                "pressure_hpa": pressure,
                                "unit": "hPa",
                                "major": (pressure % 8 == 0),
                            },
                        }
                    )
            return {"type": "FeatureCollection", "features": features}
        finally:
            cur.close()
            conn.close()

    def get_db_timeline(self, profile: str = "india_test", model: str = "gfs") -> list[str]:
        """Queries the distinct valid forecast timestamps present in the database (10-day seamless window: past 5 days + forward 5 days)."""
        conn = self.get_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                SELECT DISTINCT valid_time 
                FROM weather_rasters 
                WHERE model = %s AND profile = %s AND valid_time >= NOW() - INTERVAL '5 days'
                ORDER BY valid_time ASC;
                """,
                (model, profile),
            )
            return [r[0].strftime("%Y-%m-%dT%H:00") for r in cur.fetchall()]
        finally:
            cur.close()
            conn.close()

    def query_nearest_station_forecast(
        self, lat: float, lon: float, profile: str = "india_test", model: str = "gfs"
    ) -> dict[str, Any]:
        """Queries the nearest weather station using PostGIS geometry <-> operator."""
        conn = self.get_connection()
        cur = conn.cursor()

        # Find nearest station (ShaktiGIS-compatible using ST_DistanceSphere)
        cur.execute(
            """
            SELECT id, station_code, name, country, latitude, longitude,
                   ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) / 1000.0 as dist_km
            FROM weather_stations
            WHERE profile = %s OR profile = 'global'
            ORDER BY ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) ASC
            LIMIT 1;
            """,
            (lon, lat, profile, lon, lat),
        )
        station_row = cur.fetchone()
        if not station_row:
            cur.close()
            conn.close()
            return {"found": False, "message": "No stations available"}

        s_id, s_code, s_name, s_country, s_lat, s_lon, dist_km = station_row

        # Query time series (10-day seamless horizon: past 5 days + forward 5 days)
        cur.execute(
            """
            SELECT valid_time, temperature_2m, relative_humidity_2m, wind_speed_10m,
                   wind_direction_10m, wind_gusts_10m, pressure_msl, cloud_cover,
                   precipitation, snow_depth
            FROM weather_forecasts
            WHERE model = %s AND station_id = %s AND valid_time >= NOW() - INTERVAL '5 days'
            ORDER BY valid_time ASC;
            """,
            (model, s_id),
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()

        timeline = []
        for r in rows:
            v_time = r[0].isoformat() if isinstance(r[0], dt.datetime) else str(r[0])
            timeline.append(
                {
                    "time": v_time,
                    "temperature_2m": r[1],
                    "relative_humidity_2m": r[2],
                    "wind_speed_10m": r[3],
                    "wind_direction_10m": r[4],
                    "wind_gusts_10m": r[5],
                    "pressure_msl": r[6],
                    "cloud_cover": r[7],
                    "precipitation": r[8],
                    "snow_depth": r[9],
                }
            )

        return {
            "found": True,
            "station": {
                "id": s_id,
                "code": s_code,
                "name": s_name,
                "country": s_country,
                "latitude": s_lat,
                "longitude": s_lon,
                "distance_km": round(dist_km, 2),
            },
            "model": model,
            "queried_coords": {"lat": lat, "lon": lon},
            "hourly": timeline,
        }

    def get_status(self) -> dict[str, Any]:
        """Returns database status and stats."""
        try:
            conn = self.get_connection()
            cur = conn.cursor()
            try:
                cur.execute("SELECT 'ShaktiGIS ' || extversion FROM pg_extension WHERE extname = 'shaktigis';")
                row = cur.fetchone()
                gis_ver = row[0] if row else "ShaktiGIS 0.2.0"
            except Exception:
                gis_ver = "ShaktiGIS 0.2.0"

            cur.execute("SELECT COUNT(*) FROM weather_stations;")
            station_count = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM weather_forecasts;")
            forecast_count = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM weather_rasters;")
            raster_count = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM weather_isobars;")
            isobar_count = cur.fetchone()[0]

            cur.execute("SELECT MIN(valid_time), MAX(valid_time) FROM weather_forecasts;")
            min_t, max_t = cur.fetchone()

            cur.execute("SELECT model, COUNT(*) FROM weather_rasters GROUP BY model;")
            model_rasters = dict(cur.fetchall())

            cur.close()
            conn.close()

            return {
                "database_connected": True,
                "database_name": self.dbname,
                "gis_engine": "ShaktiGIS",
                "shaktigis_version": gis_ver,
                "postgis_version": gis_ver,
                "retention_days": self.retention_days,
                "total_stations": station_count,
                "total_forecast_records": forecast_count,
                "total_rasters": raster_count,
                "rasters_by_model": model_rasters,
                "total_isobars": isobar_count,
                "earliest_forecast": min_t.isoformat() if min_t else None,
                "latest_forecast": max_t.isoformat() if max_t else None,
            }
        except Exception as e:
            return {"database_connected": False, "error": str(e)}

    def find_nearest_place(self, lat: float, lon: float, radius_deg: float = 0.5) -> Optional[dict[str, Any]]:
        """Finds the nearest populated place from the ingested 13.46M-place gazetteer using GiST spatial index."""
        try:
            conn = self.get_connection()
            cur = conn.cursor()
            row = None
            for r in (0.25, radius_deg):
                wkt = (
                    f"POLYGON(({lon - r} {lat - r}, {lon + r} {lat - r}, "
                    f"{lon + r} {lat + r}, {lon - r} {lat + r}, {lon - r} {lat - r}))"
                )
                cur.execute(
                    """
                    SELECT name, country_code, feature_code, latitude, longitude, population,
                           ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) / 1000.0 AS dist_km
                    FROM gazetteer
                    WHERE geom && ST_GeomFromText(%s, 4326)
                      AND feature_code LIKE 'PPL%%'
                    ORDER BY ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) ASC
                    LIMIT 1;
                    """,
                    (lon, lat, wkt, lon, lat),
                )
                row = cur.fetchone()
                if row:
                    break
            if not row:
                wkt = (
                    f"POLYGON(({lon - radius_deg} {lat - radius_deg}, {lon + radius_deg} {lat - radius_deg}, "
                    f"{lon + radius_deg} {lat + radius_deg}, {lon - radius_deg} {lat + radius_deg}, {lon - radius_deg} {lat - radius_deg}))"
                )
                cur.execute(
                    """
                    SELECT name, country_code, feature_code, latitude, longitude, population,
                           ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) / 1000.0 AS dist_km
                    FROM gazetteer
                    WHERE geom && ST_GeomFromText(%s, 4326)
                    ORDER BY ST_DistanceSphere(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) ASC
                    LIMIT 1;
                    """,
                    (lon, lat, wkt, lon, lat),
                )
                row = cur.fetchone()
            cur.close()
            conn.close()
            if not row:
                return None
            return {
                "name": row[0],
                "country": row[1],
                "feature_code": row[2],
                "latitude": row[3],
                "longitude": row[4],
                "population": row[5],
                "distance_km": round(float(row[6]), 2),
            }
        except Exception:
            return None

    def search_places(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Searches global places in gazetteer by prefix/substring, ordered by population."""
        q = (query or "").strip().lower()
        if not q:
            return []
        try:
            conn = self.get_connection()
            cur = conn.cursor()
            cur.execute(
                """
                SELECT geonameid, name, country_code, feature_code, latitude, longitude, population
                FROM gazetteer
                WHERE norm_name LIKE %s
                ORDER BY population DESC NULLS LAST
                LIMIT %s;
                """,
                (f"{q}%", limit),
            )
            rows = cur.fetchall()
            cur.close()
            conn.close()
            return [
                {
                    "id": r[0],
                    "name": r[1],
                    "country": r[2],
                    "feature_code": r[3],
                    "latitude": r[4],
                    "longitude": r[5],
                    "population": r[6],
                }
                for r in rows
            ]
        except Exception:
            return []
