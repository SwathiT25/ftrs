# Spatial Database Compatibility & Gap Analysis: PostGIS vs. ShaktiGIS

> **Target Audience:** ShaktiGIS Core Development & Engineering Team  
> **Document Purpose:** Engineering Gap Analysis & Feature Specification for PostGIS Behavioral Parity  
> **Target Systems:** ShaktiDB 18.4.1.0 / ShaktiGIS v0.2.0 (Rust `pgrx` spatial extension) vs. PostGIS 3.5+  

---

## 1. Executive Summary

This specification document outlines the architectural, functional, and syntactic gaps identified between standard **PostgreSQL / PostGIS** (the industry-standard spatial database engine) and **ShaktiDB / ShaktiGIS v0.2.0**.

The goal of this analysis is to provide the ShaktiGIS engineering team with a concrete backlog of missing capabilities, function overloads, type definitions, and indexing operators required to achieve true drop-in compatibility for enterprise GIS workloads (OGC compliance, GIS client integrations including QGIS, GDAL/OGR, GeoPandas, GeoServer, and custom spatial backends).

### Summary Gap Priority Matrix

| Category | Missing Capability / Gap | PostGIS Equivalent | Severity / Priority |
| :--- | :--- | :--- | :---: |
| **Raster Operations** | World-coordinate point sampling in `ST_Value` & `ST_SetValue` | `ST_Value(rast, geom)` / `ST_SetValue(rast, geom, val)` | **P0 - Critical** |
| **Data Definition (DDL)** | PostgreSQL column type modifiers (typmods) on `geometry` | `GEOMETRY(GeometryType, SRID)` | **P0 - Critical** |
| **Spatial Indexing** | GiST index K-Nearest Neighbor (KNN) distance operator | `<->` (bounding-box distance sorting) | **P1 - High** |
| **Geodesic Calculations**| Native `geography` type and typecasting (`geom::geography`) | `geography` type, `ST_Distance(geog, geog)` | **P1 - High** |
| **Ecosystem & Discovery** | Compatibility introspection and version discovery functions | `PostGIS_Version()`, `PostGIS_Full_Version()` | **P2 - Medium** |
| **Packaging & Migration**| Extension aliasing for legacy SQL scripts | `postgis.control` / `postgis_raster.control` aliases | **P2 - Medium** |

---

## 2. Gap 1: Point-in-Raster World Coordinate Sampling (`ST_Value` & `ST_SetValue`)

### 2.1 Technical Description of the Gap
In standard PostGIS Raster, `ST_Value` and `ST_SetValue` support sampling and modifying raster bands using world-coordinate spatial geometries (`Point`):

```sql
-- PostGIS Standard Overloads
ST_Value(rast raster, pt geometry, exclude_nodata boolean DEFAULT true) -> double precision
ST_Value(rast raster, band integer, pt geometry, exclude_nodata boolean DEFAULT true) -> double precision
ST_SetValue(rast raster, band integer, pt geometry, newvalue double precision) -> raster
ST_SetValue(rast raster, pt geometry, newvalue double precision) -> raster
```

PostGIS internally inspects the raster's georeference metadata (upper-left X/Y coordinates, pixel scale X/Y, and skew/rotation terms), inverts the affine geotransform matrix, converts the world coordinate `(X, Y)` to continuous grid coordinates, floors them to 1-based integer cell indices `(col, row)`, and extracts the pixel value.

In **ShaktiGIS v0.2.0** (`crates/shaktigis/src/raster.rs`, lines 1289–1295), only integer pixel coordinate overloads are implemented:
- `st_value(rast, band, x, y, exclude_nodata)`
- `st_value(rast, band, x, y)`
- `st_value(rast, x, y, exclude_nodata)`
- `st_value(rast, x, y)`

The geometry point overloads are explicitly deferred in the source comments:
```rust
// Only the integer-coordinate overloads are implemented -- the geometry-point
// overloads (ST_Value(rast, band, pt, ...)/ST_SetValue(rast, geom, newvalue))
// are deliberately not attempted here: they need the raster's geotransform
// (scale/skew/upper-left) inverted to map a world-space point back to a
// pixel coordinate...
```

Executing `SELECT ST_Value(rast, ST_SetSRID(ST_MakePoint(X, Y), 4326)) FROM rasters;` in ShaktiDB fails with:
```
ERROR: function st_value(raster, geometry) does not exist
```

### 2.2 Why It Is Needed
1. **Interactive Spatial Feature Inspection:** Any spatial web application, dashboard, or analytical pipeline that allows users to query continuous raster grids (e.g., Digital Elevation Models, multispectral satellite bands, radar imagery, thermal rasters) at a clicked location relies on `ST_Value(raster, point)`.
2. **Spatial Joins (Vector-on-Raster):** Joining a vector point layer (e.g., GPS tracking logs, facilities, sensors, cities) against an in-database raster grid to extract attribute values is a cornerstone SQL operation:
   ```sql
   SELECT p.id, p.name, ST_Value(r.rast, 1, p.geom) AS elevation
   FROM points_layer p
   JOIN elevation_raster r ON ST_Intersects(p.geom, ST_ConvexHull(r.rast));
   ```
3. **Client Abstraction:** Requiring client software to manually download the raster header, compute coordinate transformations, and pass `(col, row)` breaks spatial SQL portability and leaks spatial math into application logic.

### 2.3 Required Implementation in ShaktiGIS
The ShaktiGIS engine already provides the necessary raster metadata accessors:
- `ST_UpperLeftX(rast)`
- `ST_UpperLeftY(rast)`
- `ST_ScaleX(rast)`
- `ST_ScaleY(rast)`
- `ST_SkewX(rast)`
- `ST_SkewY(rast)`
- `ST_SRID(rast)`

#### Recommended Crate Modification (`crates/shaktigis/src/raster.rs`):
Implement affine matrix inversion:
Given world point $(X, Y)$, raster origin $(ulx, uly)$, pixel sizes $(scalex, scaley)$, and skew factors $(skewx, skewy)$:
$$\Delta X = X - ulx, \quad \Delta Y = Y - uly$$
$$det = scalex \cdot scaley - skewx \cdot skewy$$
$$col_{float} = \frac{\Delta X \cdot scaley - \Delta Y \cdot skewx}{det}$$
$$row_{float} = \frac{\Delta Y \cdot scalex - \Delta X \cdot skewy}{det}$$

1. In 1-based indexing, $col = \lfloor col_{float} \rfloor + 1$ and $row = \lfloor row_{float} \rfloor + 1$.
2. Check boundary conditions: if $col < 1$ or $row < 1$ or $col > width$ or $row > height$, return `NULL` with a `NOTICE` (matching PostGIS oracle behavior).
3. Check SRID: if $pt.srid \neq rast.srid$ and neither is $0$, either reproject the point internally via PROJ or raise a mismatch error matching PostGIS.
4. Delegate to existing `st_value_impl(&rast, band, col, row, exclude_nodata)`.

---

## 3. Gap 2: PostgreSQL Typmod Support for `geometry` Columns

### 3.1 Technical Description of the Gap
In standard PostGIS, spatial tables are declared with column-level type modifiers (typmods) specifying the geometry subtype and the Spatial Reference Identifier (SRID):

```sql
-- Standard PostGIS DDL with Typmods
CREATE TABLE administrative_zones (
    id SERIAL PRIMARY KEY,
    name VARCHAR(128) NOT NULL,
    geom GEOMETRY(MultiPolygon, 4326) NOT NULL
);

CREATE TABLE pipeline_network (
    id SERIAL PRIMARY KEY,
    geom GEOMETRY(LineString, 3857) NOT NULL
);

CREATE TABLE monitoring_stations (
    id SERIAL PRIMARY KEY,
    geom GEOMETRY(Point, 4326) NOT NULL
);
```

In **ShaktiGIS v0.2.0** (`crates/shaktigis/src/topology_impl.rs`, lines 17–23), the `geometry` type has **no PostgreSQL typmod handler**:
```rust
// PostGIS's own node.geom/edge_data.geom/face.mbr columns are typmod-constrained
// (geometry(Point,0), geometry(LineString,0), geometry(Polygon,0)) -- ShaktiGIS's
// geometry type has no typmod support at all yet (confirmed: Stage 1 built it as a single
// undifferentiated type, and nothing since has added PostgreSQL typmod parsing),
// so these columns are plain geometry here...
```

Executing DDL with typmods against ShaktiDB raises a fatal syntax/type error:
```
ERROR: type modifier is not allowed for type "geometry"
```

### 3.2 Why It Is Needed
1. **Third-Party ORM & Framework Generation:** Major data frameworks and ORMs generate typmod-constrained DDL by default:
   - **GeoPandas:** `gdf.to_postgis("table_name", engine)` generates `GEOMETRY(Type, SRID)`.
   - **QGIS:** When exporting layers to PostGIS, QGIS generates `GEOMETRY(Subtype, SRID)`.
   - **GDAL / OGR (`ogr2ogr`):** Automatically creates tables with typmod constraints.
   - **GeoAlchemy2 / SQLAlchemy / Django GIS:** Define columns via `Column(Geometry('POINT', srid=4326))`, emitting typmods.
2. **Data Integrity & Relational Constraint Enforcement:** Without typmods, an application could accidentally insert a `Point` into a `Polygon` layer or an EPSG:3857 coordinate into an EPSG:4326 column.
3. **OGC Catalog Registration (`geometry_columns`):** The OGC `geometry_columns` view in PostgreSQL inspects `pg_attribute.atttypmod` to determine a column's geometry type and SRID. Without typmods, automated GIS catalog discovery reports `GEOMETRY` with SRID `0`.

### 3.3 Required Implementation in ShaktiGIS
PostgreSQL custom data types support typmods by registering two C-level procedures in `pgrx`:
1. `geometry_typmod_in(cstring[]) -> integer`:
   - Parses the input modifier tokens (e.g. `['Point', '4326']` or `['MultiPolygon']`).
   - Bit-packs the geometry type mask (e.g., 8 bits for Point, LineString, Polygon, etc.) and the 24-bit SRID integer into a single 32-bit signed integer.
2. `geometry_typmod_out(integer) -> cstring`:
   - Unpacks the 32-bit integer and returns the formatted type modifier string: `(Point, 4326)`.
3. Add a check during tuple insertion/coercion:
   - If a typmod is defined on the column, verify that `geom.geometry_type() == target_type` and `geom.srid == target_srid`. If mismatched, raise `ERROR: Geometry type does not match column type` / `ERROR: Geometry SRID does not match column SRID`.

---

## 4. Gap 3: Geodesic Spheroidal Distance & `geography` Type Support

### 4.1 Technical Description of the Gap
PostGIS provides two distinct spatial representations:
1. `geometry`: Planar Cartesian coordinates in Euclidean space.
2. `geography`: Geodetic spherical/ellipsoidal coordinates on the WGS 84 ellipsoid (EPSG:4326).

PostGIS enables seamless type casting:
```sql
SELECT ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(lon, lat), 4326)::geography) / 1000.0 AS dist_km
FROM spatial_points;
```

In **ShaktiGIS v0.2.0**:
- There is **no `geography` type** in the system catalog.
- Running `geom::geography` raises:
  ```
  ERROR: type "geography" does not exist
  ```
- ShaktiGIS implements `ST_DistanceSphere` and `ST_DistanceSpheroid` in `crates/shaktigis/src/functions/crs.rs`, but standard SQL queries written for PostGIS rely on the `geography` type or explicit casts.

### 4.2 Why It Is Needed
1. **Latitude Distortion on Global Datasets:** Standard Cartesian planar distance (`ST_Distance`) on GPS coordinates (degrees) produces invalid metric distances due to meridian convergence as latitude increases ($1^\circ$ longitude at the equator $\approx 111$ km; at $60^\circ$ latitude $\approx 55.5$ km).
2. **Enterprise Query Compatibility:** Thousands of existing GIS backend systems, geospatial queries, and analytics scripts use `ST_Distance(g1::geography, g2::geography)` or `ST_DWithin(g1::geography, g2::geography, radius_in_meters)` to calculate physical distances directly in meters.
3. **ORM Support:** Libraries like GeoAlchemy2 map Python spatial objects directly to `geography(Point, 4326)` for mobile, GPS, and logistics applications.

### 4.3 Required Implementation in ShaktiGIS
#### Option A: Dedicated `geography` Type (Full Parity)
- Define `struct Geography(pub geo_types::Geometry<f64>, pub i32)` in `pgrx` constrained to EPSG:4326.
- Implement bidirectional casts: `geometry::geography` and `geography::geometry`.
- Implement `ST_Distance`, `ST_DWithin`, `ST_Area`, `ST_Length` overloads accepting `geography`.

#### Option B: Domain / Cast Function Aliasing (Immediate Bridge)
- In the SQL install script (`shaktigis--*.sql`), create a domain or pseudo-type:
  ```sql
  CREATE DOMAIN geography AS geometry;
  ```
- Overload `st_distance(geography, geography)`:
  ```sql
  CREATE OR REPLACE FUNCTION st_distance(geog1 geography, geog2 geography, use_spheroid boolean DEFAULT true)
  RETURNS double precision AS $$
  BEGIN
      IF use_spheroid THEN
          RETURN st_distancespheroid(geog1::geometry, geog2::geometry);
      ELSE
          RETURN st_distancesphere(geog1::geometry, geog2::geometry);
      END IF;
  END;
  $$ LANGUAGE plpgsql IMMUTABLE;
  ```

---

## 5. Gap 4: Spatial Index K-Nearest Neighbor (KNN) Distance Operator (`<->`)

### 5.1 Technical Description of the Gap
In PostGIS, the GiST index opclass (`gist_geometry_ops_2d`) defines the `<->` operator:
```sql
SELECT id, name, geom
FROM points_of_interest
ORDER BY geom <-> ST_SetSRID(ST_MakePoint(query_lon, query_lat), 4326)
LIMIT 10;
```
This operator enables PostgreSQL's query planner to perform **GiST index-assisted K-Nearest Neighbor (KNN) searches** using a priority queue (branch-and-bound) traversal of the bounding-box R-Tree.

In **ShaktiGIS v0.2.0**:
- `crates/shaktigis/src/gist.rs` defines the standard 2D GiST operators (`&&`, `~`, `@`, `~=`).
- The `<->` operator is **not implemented** in the GiST opclass.
- Using `ORDER BY geom <-> pt` raises:
  ```
  ERROR: operator does not exist: geometry <-> geometry
  ```

### 5.2 Why It Is Needed
1. **Algorithmic Performance:** Without index-assisted KNN, finding the nearest $k$ features requires calculating the distance across **every single row** in the table via a sequential scan ($O(N)$), followed by an expensive sort:
   ```sql
   -- Fallback without <-> (forces full table scan)
   SELECT * FROM large_layer ORDER BY ST_Distance(geom, pt) ASC LIMIT 1;
   ```
   On a table with 1,000,000 spatial records, a full table scan can take hundreds of milliseconds to seconds, whereas a GiST index KNN query with `<->` resolves in under **5 milliseconds** ($O(\log N)$).
2. **Spatial Location Services:** "Find nearest facility/station/point" is among the most frequent read queries in location-based services, dispatch routing, and spatial APIs.

### 5.3 Required Implementation in ShaktiGIS
In PostgreSQL's GiST indexing API, nearest-neighbor ordering is supported by implementing:
1. A distance function with strategy number 13 (PostGIS standard for `<->`).
2. A GiST distance support function (method 8 in PostgreSQL `amop` / `amproc` catalogs) returning `double precision` bounding-box distance between index keys and query geometries.
3. Wire the operator into `crates/shaktigis/src/gist.rs`:
   ```rust
   // Bounding box distance between two geometries or bounding boxes
   #[pg_extern(immutable, strict, parallel_safe)]
   fn geometry_distance_operator(a: Geometry, b: Geometry) -> f64 {
       // Return minimum Euclidean distance between bounding boxes
   }
   ```

---

## 6. Gap 5: Spatial Extension Metadata & Introspection Functions

### 6.1 Technical Description of the Gap
PostGIS provides standard introspection and metadata functions:
- `PostGIS_Version() -> text` (e.g. `'3.5.0'`)
- `PostGIS_Full_Version() -> text` (detailed build info with GEOS, PROJ, GDAL versions)
- `PostGIS_GEOS_Version() -> text`
- `PostGIS_PROJ_Version() -> text`
- `PostGIS_Raster_Lib_Version() -> text`
- `postgis_extensions_upgrade()`

In **ShaktiGIS v0.2.0**:
- None of these functions exist in the catalog.
- Calling `SELECT PostGIS_Version();` raises:
  ```
  ERROR: function postgis_version() does not exist
  ```

### 6.2 Why It Is Needed
1. **Third-Party GIS Client Handshake:** Desktop software and server tools (QGIS, GeoServer, ArcGIS Pro, MapServer, TileServer GL, GDAL OGR PostGIS driver) execute `SELECT PostGIS_Version();` or `SELECT PostGIS_Full_Version();` upon opening a connection. If this call errors out, the software often assumes the database is non-spatial and terminates the connection.
2. **Health Checks & CI/CD Pipelines:** Automated health monitoring, deployment verification scripts, and microservice preflight checks query `PostGIS_Version()` to assert database readiness.

### 6.3 Required Implementation in ShaktiGIS
Add compatibility alias functions in `crates/shaktigis/src/lib.rs`:

```rust
#[pg_extern(immutable, strict, parallel_safe, name = "postgis_version")]
fn postgis_version() -> &'static str {
    "3.5.0 (ShaktiGIS 0.2.0 Compatibility)"
}

#[pg_extern(immutable, strict, parallel_safe, name = "postgis_full_version")]
fn postgis_full_version() -> String {
    format!(
        "POSTGIS=\"3.5.0\" [EXTENSION] SHAKTIGIS=\"0.2.0\" PROJ=\"9.6.2\" GDAL=\"3.8.4\" POSTGRESQL=\"18.4\""
    )
}

#[pg_extern(immutable, strict, parallel_safe, name = "shaktigis_version")]
fn shaktigis_version() -> &'static str {
    "0.2.0"
}
```

---

## 7. Gap 6: Extension Aliasing for Drop-in Script Execution

### 7.1 Technical Description of the Gap
Existing spatial application deployment scripts, docker-entrypoint SQL files, and database backup dumps contain:
```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_raster;
```
In ShaktiDB, the extension is named `shaktigis`. Executing the above statements produces:
```
ERROR: extension "postgis" does not exist
ERROR: extension "postgis_raster" does not exist
```

### 7.2 Why It Is Needed
1. **Zero-Touch Backup & Restore:** Running `pg_restore` or loading a `.sql` dump exported from an existing PostgreSQL database into ShaktiDB fails during the extension provisioning phase.
2. **Automated Migration Frameworks:** Frameworks such as Liquibase, Flyway, and Alembic fail if migration scripts contain hardcoded `CREATE EXTENSION postgis`.

### 7.3 Required Implementation in ShaktiGIS
In ShaktiDB's extension directory (`$SHAREDIR/extension/`):
Provide alias extension control files:
- `postgis.control`:
  ```ini
  # postgis compatibility alias
  comment = 'PostGIS compatibility wrapper for ShaktiGIS'
  default_version = '3.5.0'
  relocatable = true
  requires = 'shaktigis'
  ```
- `postgis--3.5.0.sql`:
  A simple script that ensures `shaktigis` is loaded or creates a no-op shim.

---

## 8. Prioritized Implementation Roadmap for the ShaktiGIS Team

```
+-------------------------------------------------------------------------------------------------------+
| PHASE 1: IMMEDIATE UNBLOCKERS (P0)                                                                   |
| 1. Implement ST_Value(raster, geometry) and ST_SetValue(raster, geometry, val) in raster.rs         |
| 2. Implement geometry typmod handlers (typmod_in, typmod_out, tuple validation)                      |
|                                                                                                       |
| PHASE 2: SPATIAL QUERY PARITY (P1)                                                                   |
| 3. Add <-> KNN distance operator to GiST opclass in gist.rs                                          |
| 4. Implement geography type or domain alias with ST_DistanceSphere / ST_DistanceSpheroid binding      |
|                                                                                                       |
| PHASE 3: ECOSYSTEM & TOOL COMPATIBILITY (P2)                                                         |
| 5. Add PostGIS_Version() and PostGIS_Full_Version() compatibility shims                              |
| 6. Deploy postgis / postgis_raster extension control aliases                                         |
+-------------------------------------------------------------------------------------------------------+
```

### Verification Test Suite for the ShaktiGIS Team

When these features are implemented, they should be verified against an existing PostGIS instance:

```sql
-- Test 1: Geometry Typmods
CREATE TABLE test_typmod (
    id SERIAL PRIMARY KEY,
    pt GEOMETRY(Point, 4326),
    poly GEOMETRY(Polygon, 4326)
);

-- Test 2: Point-in-Raster Sampling
WITH test_grid AS (
    SELECT ST_SetValue(
        ST_AddBand(ST_MakeEmptyRaster(10, 10, 80.0, 13.0, 0.1, -0.1, 0, 0, 4326), '32BF', 0, -9999),
        1, 5, 5, 42.5
    ) AS rast
)
SELECT ST_Value(rast, 1, ST_SetSRID(ST_MakePoint(80.45, 12.55), 4326)) AS val
FROM test_grid;
-- Expected output: 42.5

-- Test 3: Geography Distance
SELECT ST_Distance(
    'SRID=4326;POINT(80.2707 13.0827)'::geography,
    'SRID=4326;POINT(77.5946 12.9716)'::geography
) / 1000.0 AS distance_km;
-- Expected output: ~290.4 km

-- Test 4: KNN GiST Sorting
EXPLAIN ANALYZE
SELECT id, geom
FROM test_typmod
ORDER BY pt <-> 'SRID=4326;POINT(80.0 13.0)'::geometry
LIMIT 1;
-- Expected output: "Index Scan using idx_... on test_typmod"

-- Test 5: Version Discovery
SELECT PostGIS_Version();
-- Expected output: Valid version string without error
```
