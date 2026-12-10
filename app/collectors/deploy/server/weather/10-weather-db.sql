-- Fresh volume only (docker-entrypoint-initdb.d). What Ravi's code expects of ShaktiDB, done once here:
-- the database, PostGIS + raster installed before his "CREATE EXTENSION shaktigis" (no CASCADE there), and the GeoTIFF
-- driver that PostGIS ships disabled (without it every raster insert fails and his worker leaks a pooled connection).
CREATE DATABASE shaktidb_weather;
\c shaktidb_weather
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_raster;
ALTER DATABASE shaktidb_weather SET postgis.gdal_enabled_drivers = 'GTiff';
