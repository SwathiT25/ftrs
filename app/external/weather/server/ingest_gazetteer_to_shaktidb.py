import csv
import io
import time
from pathlib import Path
import duckdb
import psycopg2

from server.db_manager import DatabaseManager

DUCKDB_PATH = Path("/data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/data/gazetteer/gazetteer.duckdb")
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "weather_config.json"


def main():
    t0 = time.time()
    print(f"Connecting to DuckDB: {DUCKDB_PATH}")
    dcon = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    total = dcon.execute("SELECT COUNT(*) FROM gazetteer").fetchone()[0]
    print(f"Total places in DuckDB: {total:,}")

    db = DatabaseManager(str(CONFIG_PATH))
    pg = db.get_connection()
    pg.autocommit = True
    cur = pg.cursor()

    print("Creating gazetteer table in shaktidb_weather...")
    cur.execute("DROP TABLE IF EXISTS gazetteer;")
    cur.execute("""
        CREATE TABLE gazetteer (
            geonameid BIGINT PRIMARY KEY,
            name TEXT NOT NULL,
            norm_name TEXT,
            country_code VARCHAR(4),
            feature_code VARCHAR(16),
            latitude DOUBLE PRECISION NOT NULL,
            longitude DOUBLE PRECISION NOT NULL,
            population BIGINT DEFAULT 0,
            geom GEOMETRY
        );
    """)

    print("Streaming rows from DuckDB to ShaktiDB via COPY...")
    res = dcon.execute("""
        SELECT geonameid,
               COALESCE(name, ''),
               COALESCE(norm_name, ''),
               COALESCE(country_code, ''),
               COALESCE(feature_code, ''),
               latitude,
               longitude,
               COALESCE(population, 0)
        FROM gazetteer
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
    """)

    batch_size = 250_000
    loaded = 0
    while True:
        rows = res.fetchmany(batch_size)
        if not rows:
            break
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerows(rows)
        buf.seek(0)
        cur.copy_expert(
            "COPY gazetteer (geonameid, name, norm_name, country_code, feature_code, latitude, longitude, population) FROM STDIN WITH (FORMAT csv)",
            buf,
        )
        loaded += len(rows)
        print(f"  Copied {loaded:,}/{total:,} places ({time.time() - t0:.1f}s)...")

    dcon.close()

    print("Populating ShaktiGIS Point geometries...")
    cur.execute("UPDATE gazetteer SET geom = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326);")
    print(f"  Geometries populated ({time.time() - t0:.1f}s).")

    print("Building GiST spatial index & norm_name search index...")
    cur.execute("CREATE INDEX idx_gazetteer_geom ON gazetteer USING GIST (geom);")
    cur.execute("CREATE INDEX idx_gazetteer_norm_name ON gazetteer (norm_name text_pattern_ops);")
    cur.execute("ANALYZE gazetteer;")

    cur.execute("SELECT COUNT(*) FROM gazetteer;")
    final_cnt = cur.fetchone()[0]
    cur.close()
    pg.close()
    print(f"SUCCESS: Ingested {final_cnt:,} gazetteer places into shaktidb_weather in {time.time() - t0:.1f}s!")


if __name__ == "__main__":
    main()
