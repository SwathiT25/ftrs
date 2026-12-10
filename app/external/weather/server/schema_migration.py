import psycopg2
from pathlib import Path
from server.db_manager import DatabaseManager

def run_migration():
    cfg_p = Path(__file__).resolve().parent.parent / "config" / "weather_config.json"
    db_mgr = DatabaseManager(str(cfg_p))
    conn = db_mgr.get_connection()
    conn.autocommit = True
    cur = conn.cursor()

    # 1. Native ShaktiGIS Extension
    cur.execute("CREATE EXTENSION IF NOT EXISTS shaktigis;")

    # 2. weather_rasters table
    cur.execute("""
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
    """)

    # 3. weather_isobars table
    cur.execute("""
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
    """)

    # 4. weather_forecasts table
    cur.execute("""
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
    CREATE INDEX IF NOT EXISTS idx_weather_forecasts_lookup ON weather_forecasts (model, profile, valid_time);
    """)

    # List tables
    cur.execute("""
        SELECT table_name FROM information_schema.tables 
        WHERE table_schema = 'public' 
        ORDER BY table_name;
    """)
    tables = [r[0] for r in cur.fetchall()]
    print("[PostGIS Schema] Provisioned tables:", tables)

    cur.close()
    conn.close()
    return tables

if __name__ == "__main__":
    run_migration()
