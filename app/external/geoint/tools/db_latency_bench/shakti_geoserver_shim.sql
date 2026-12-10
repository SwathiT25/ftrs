-- Compatibility shim so GeoServer's PostGIS data store can talk to ShaktiGIS 0.2.0 (which has no PostGIS_Lib_Version(), geometry_columns, ST_GeomFromText(text,int)...).
-- Pure SQL, additive: it only ADDS objects, nothing ShaktiGIS ships is changed. Apply with: psql -U shakti -d bench -f shakti_geoserver_shim.sql
CREATE OR REPLACE FUNCTION postgis_lib_version() RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT '3.4.0'::text $$;
CREATE OR REPLACE FUNCTION postgis_version() RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT '3.4 USE_GEOS=0'::text $$;
CREATE OR REPLACE FUNCTION st_geomfromtext(wkt text, srid integer) RETURNS geometry LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT ('SRID=' || srid::text || ';' || wkt)::geometry $$;
CREATE OR REPLACE FUNCTION st_geomfromtext(wkt text) RETURNS geometry LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT wkt::geometry $$;
CREATE TABLE IF NOT EXISTS spatial_ref_sys (srid integer PRIMARY KEY, auth_name varchar(256), auth_srid integer, srtext varchar(2048), proj4text varchar(2048));
INSERT INTO spatial_ref_sys VALUES (4326, 'EPSG', 4326, 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]', '+proj=longlat +datum=WGS84 +no_defs') ON CONFLICT DO NOTHING;
CREATE OR REPLACE VIEW geometry_columns AS
  SELECT ''::varchar(256) AS f_table_catalog, 'public'::name AS f_table_schema, 'change_features'::name AS f_table_name, 'geom'::name AS f_geometry_column, 2 AS coord_dimension, 4326 AS srid, 'GEOMETRY'::varchar(30) AS type
  UNION ALL SELECT '', 'public', 'places', 'geom', 2, 4326, 'GEOMETRY'
  UNION ALL SELECT '', 'public', 'imagery_tiles', 'geom', 2, 4326, 'GEOMETRY';
-- found by running GeoServer (WFS read, WMS render): the functions its PostGIS dialect emits for reading and drawing geometries
CREATE OR REPLACE FUNCTION st_asewkb(geom geometry) RETURNS bytea LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT st_asbinary(geom) $$;
CREATE OR REPLACE FUNCTION st_hasarc(geom geometry) RETURNS boolean LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT false $$;
CREATE OR REPLACE FUNCTION st_force2d(geom geometry) RETURNS geometry LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT geom $$;
CREATE OR REPLACE FUNCTION st_simplify(geom geometry, tolerance double precision, preserve_collapsed boolean) RETURNS geometry LANGUAGE sql IMMUTABLE STRICT AS $$ SELECT st_simplify(geom, tolerance) $$;
