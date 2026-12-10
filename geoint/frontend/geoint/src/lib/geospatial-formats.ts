/**
 * Format classification shared by Add Data, drag/drop, and SQL safeguards.
 *
 * Extensions are only a routing hint. The backend still asks GDAL/rasterio or
 * DuckDB Spatial to open the dataset, because driver availability depends on
 * how those libraries were built. In particular, a NetCDF/HDF file can be a
 * multidimensional raster container rather than a vector dataset and must
 * never be sent to ST_Read as a vector.
 */

export type GeospatialFormatKind =
  | "vector"
  | "raster"
  | "multidimensional"
  | "point-cloud"
  | "mesh"
  | "tile-container"
  | "three-dimensional"
  | "project-or-style"
  | "unknown";

const RASTER_EXTENSIONS = new Set([
  "tif",
  "tiff",
  "cog",
  "jpg",
  "jpeg",
  "png",
  "gif",
  "bmp",
  "webp",
  "avif",
  "heif",
  "heic",
  "exr",
  "jxl",
  "jp2",
  "j2k",
  "j2c",
  "jpc",
  "img",
  "hdr",
  "dat",
  "raw",
  "bil",
  "bip",
  "bsq",
  "asc",
  "adf",
  "grd",
  "sdat",
  "hgt",
  "dem",
  "dt0",
  "dt1",
  "dt2",
  "vrt",
  "grb",
  "grib",
  "grb2",
  "grib2",
  "fits",
  "fit",
  "fts",
  "bag",
  "ecw",
  "sid",
  "ntf",
  "nitf",
  "pix",
  "kap",
  "bsb",
  "ers",
  "kea",
  "rst",
  "rdc",
  "map",
  "nat",
  "dim",
  "til",
  "bt",
  "gtx",
  "gxf",
  "mem",
  "gen",
  "thf",
]);

const MULTIDIMENSIONAL_EXTENSIONS = new Set([
  "nc",
  "nc4",
  "cdf",
  "hdf",
  "h4",
  "h5",
  "hdf5",
  "he5",
  "zarr",
]);

const POINT_CLOUD_EXTENSIONS = new Set([
  "las",
  "laz",
  "copc.laz",
  "ept",
  "vpc",
  "vpz",
]);
const MESH_EXTENSIONS = new Set(["2dm", "xmdf", "mesh", "slf", "ser"]);
const TILE_CONTAINER_EXTENSIONS = new Set(["pmtiles", "mbtiles", "mvt"]);
const THREE_DIMENSIONAL_EXTENSIONS = new Set([
  "3tz",
  "b3dm",
  "i3dm",
  "cmpt",
  "gltf",
  "glb",
]);
const PROJECT_OR_STYLE_EXTENSIONS = new Set([
  "qgz",
  "qgs",
  "qlr",
  "qml",
  "sld",
  "qpt",
]);

// These formats are intentionally sent to the backend detector. Their suffix
// does not identify the provider: ZIP may be a Shapefile or raster archive,
// XML may be GML or a satellite manifest, and SAFE is a product directory.
const BACKEND_AUTO_DETECTION_EXTENSIONS = new Set([
  "zip",
  "xml",
  "safe",
  "mbtiles",
]);

/** Return the meaningful lower-case extension, preserving `.copc.laz`. */
export function geospatialExtension(name: string): string {
  const leaf = name.split(/[\\/]/).pop()?.toLowerCase() ?? "";
  if (leaf.endsWith(".copc.laz")) return "copc.laz";
  if (leaf.endsWith(".geoparquet")) return "geoparquet";
  return leaf.split(".").pop() ?? "";
}

/** Classify a filename for reader routing. */
export function classifyGeospatialFile(name: string): GeospatialFormatKind {
  const extension = geospatialExtension(name);
  if (MULTIDIMENSIONAL_EXTENSIONS.has(extension)) return "multidimensional";
  if (POINT_CLOUD_EXTENSIONS.has(extension)) return "point-cloud";
  if (MESH_EXTENSIONS.has(extension)) return "mesh";
  if (TILE_CONTAINER_EXTENSIONS.has(extension)) return "tile-container";
  if (THREE_DIMENSIONAL_EXTENSIONS.has(extension)) return "three-dimensional";
  if (PROJECT_OR_STYLE_EXTENSIONS.has(extension)) return "project-or-style";
  if (RASTER_EXTENSIONS.has(extension)) return "raster";
  return "unknown";
}

/** Formats which must use a raster/GDAL path instead of DuckDB ST_Read. */
export function isRasterSourceFileName(name: string): boolean {
  const kind = classifyGeospatialFile(name);
  return kind === "raster" || kind === "multidimensional";
}

export function isMultidimensionalFileName(name: string): boolean {
  return classifyGeospatialFile(name) === "multidimensional";
}

/** Formats whose actual reader must be selected from file signatures/providers. */
export function needsBackendAutoDetection(name: string): boolean {
  return BACKEND_AUTO_DETECTION_EXTENSIONS.has(geospatialExtension(name));
}

export function isPointCloudFileName(name: string): boolean {
  return classifyGeospatialFile(name) === "point-cloud";
}

export function isMeshFileName(name: string): boolean {
  return classifyGeospatialFile(name) === "mesh";
}

export function isTileContainerFileName(name: string): boolean {
  return classifyGeospatialFile(name) === "tile-container";
}

export function isThreeDimensionalFileName(name: string): boolean {
  return classifyGeospatialFile(name) === "three-dimensional";
}

/** Extensions routed to the raster quick-add endpoint. */
export const RASTER_QUICK_ADD_EXTENSIONS = Object.freeze(
  [...RASTER_EXTENSIONS, ...MULTIDIMENSIONAL_EXTENSIONS].sort(),
);
