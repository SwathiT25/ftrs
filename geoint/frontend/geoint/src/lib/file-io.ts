import { parseProject, type GeoIntProject, useAppStore } from "@geoint/core";
import { unzip } from "fflate";
import type { FeatureCollection } from "geojson";
import i18next from "i18next";
import { combine, parseDbf, parseShp } from "shpjs";
import {
  DELIMITER_CANDIDATES,
  NO_VALID_COORDINATES_MESSAGE,
  detectCoordinateFields,
  detectDelimitedTextDelimiter,
  parseDelimitedTextFields,
  parseDelimitedTextLayer,
} from "./delimited-text";
import type { DuckDbVectorFile } from "./duckdb-vector-loader";
import { type DuckDbVectorLoadOptions } from "./duckdb-vector-guard";
import type { GeotaggedPhotoResult } from "./geotagged-photos";
import { isPhotoDropFileName } from "./geotagged-photos";
import { projectedGeoJsonCrs } from "./crs-utils";
import { cornersInRange, cornersToBounds, imageCornersToMap } from "./georeference";
import { parseGpxLayer } from "./gpx";
import {
  parseKmlGroundOverlays,
  parseKmlModels,
  parseKmlText,
  type KmlGroundOverlay,
  type KmlModel,
} from "./kml";
import {
  findArchiveEntry,
  findArchiveEntryKey,
  imageMimeFromName,
  normalizeArchivePath,
} from "./kml-overlays";
import {
  isWorldFileEligibleImageExtension,
  parseWorldFile,
  WORLD_FILE_IMAGE_EXTENSIONS,
  WORLD_FILE_SIDECAR_EXTENSIONS,
  worldFileExtensionCandidates,
} from "./world-file";
import {
  findWorldFileInGrantedFolder,
  grantWorldFileFolderAccess,
  hasGrantedWorldFileFolder,
  isWorldFileFolderAccessSupported,
} from "./world-file-folder-access";
import {
  isMeshFileName,
  isPointCloudFileName,
  isRasterSourceFileName,
  isTileContainerFileName,
  isThreeDimensionalFileName,
} from "./geospatial-formats";

function browserSafeFileName(path: string): string {
  return path.split(/[/\\]/).pop() || "project.geoint.json";
}

export interface FileDialogFilter {
  name: string;
  extensions: string[];
}

interface PickLocalPathOptions {
  accept?: string;
  directory?: boolean;
  filters?: FileDialogFilter[];
}

interface PickSavePathOptions {
  browserTypes?: BrowserFilePickerType[];
  defaultName: string;
  filters?: FileDialogFilter[];
}

interface LocalDataFileOptions {
  filters: FileDialogFilter[];
  accept: string;
  readBinary?: boolean;
  readText?: boolean;
}

interface BrowserFilePickerType {
  description: string;
  accept: Record<string, string[]>;
}

interface BrowserOpenFileHandle {
  name: string;
  getFile: () => Promise<File>;
}

interface BrowserWritableFileStream {
  write: (data: string | Blob) => Promise<void>;
  close: () => Promise<void>;
}

interface BrowserSaveFileHandle {
  name: string;
  createWritable: () => Promise<BrowserWritableFileStream>;
}

interface BrowserFilePickerWindow extends Window {
  showOpenFilePicker?: (options: {
    multiple?: boolean;
    types?: BrowserFilePickerType[];
    excludeAcceptAllOption?: boolean;
  }) => Promise<BrowserOpenFileHandle[]>;
  showSaveFilePicker?: (options: {
    suggestedName?: string;
    types?: BrowserFilePickerType[];
    excludeAcceptAllOption?: boolean;
  }) => Promise<BrowserSaveFileHandle>;
}

const GEOINT_PROJECT_FILE_TYPES: BrowserFilePickerType[] = [
  {
    description: "GeoInt Project",
    accept: {
      "application/json": [".geoint", ".json"],
    },
  },
];

interface SaveTextFileOptions {
  defaultName: string;
  filters: FileDialogFilter[];
  browserTypes: BrowserFilePickerType[];
  mimeType: string;
}

interface SaveBinaryFileOptions extends SaveTextFileOptions {}

const SHAPEFILE_SIDECAR_EXTENSIONS = ["dbf", "shx", "prj", "cpg"];
// SYNC: RESTORABLE_VECTOR_EXTENSIONS in src-tauri/src/lib.rs must list the same
// extensions, or a format added here would be rejected by the Rust restore
// guard on every project reopen (the bug this PR fixes). Grep "SYNC:" to find
// the partner list.
const VECTOR_FILE_DIALOG_EXTENSIONS = [
  "geojson",
  "json",
  "gpkg",
  "geoparquet",
  "parquet",
  "fgb",
  "flatgeobuf",
  "csv",
  "tsv",
  "kml",
  "kmz",
  "gml",
  "gpx",
  "dxf",
  "tab",
  "shp",
  "zip",
];

const RESTORABLE_VECTOR_PATH = new RegExp(`\\.(${VECTOR_FILE_DIALOG_EXTENSIONS.join("|")})$`, "i");

/**
 * Whether a path ends in a recognized vector extension. Used as a whitelist
 * guard before re-reading a project's `sourcePath` off disk, so a crafted path
 * pointing at a non-vector file is rejected.
 *
 * @param path - The path to check.
 * @returns True when the extension is a loadable vector format.
 */
export function isRestorableVectorPath(path: string): boolean {
  return RESTORABLE_VECTOR_PATH.test(path);
}

/**
 * Whether a file name is a geospatial format the Browser panel's Files tree can
 * add with one click — vectors and GeoTIFF/COG rasters. Deliberately stricter
 * than the lenient drop-path filter (which accepts anything explicitly dropped).
 * MBTiles are excluded for now: vector MBTiles need source-layer selection, so
 * they go through the Add Data dialog rather than a one-click tree add.
 *
 * @param name - The file name (or path) to test.
 * @returns True when the extension is a one-click-loadable geospatial format.
 */
export function isLoadableFilePath(name: string): boolean {
  return isRestorableVectorPath(name) || isRasterFileName(name);
}

// Built at call time so the filter-group label shown in the native file dialog
// is translated (a module-level constant would freeze the English string).
function vectorFileDialogFilters(): FileDialogFilter[] {
  return [
    {
      name: i18next.t("toolbar.item.vectorDataFilter"),
      extensions: VECTOR_FILE_DIALOG_EXTENSIONS,
    },
  ];
}

export interface LoadedVectorLayer {
  data: FeatureCollection;
  name?: string;
  path: string;
}

/**
 * A georeferenced image overlay produced by a KML/KMZ `<GroundOverlay>`. Unlike
 * {@link LoadedVectorLayer} it carries no `FeatureCollection`; the caller turns
 * it into an `image`-type store layer via `addImageOverlayLayer`. The `kind`
 * tag distinguishes it from a vector layer in a mixed load result.
 */
export interface LoadedImageOverlay {
  kind: "image-overlay";
  name: string;
  path: string;
  /** Image data URL (from a KMZ archive) or an absolute URL (from a KML). */
  url: string;
  /** Four `[lng, lat]` corners: top-left, top-right, bottom-right, bottom-left. */
  coordinates: [number, number][];
  /** Overlay extent as `[west, south, east, north]` in WGS84 degrees. */
  bounds: [number, number, number, number];
  /** Overlay opacity in [0, 1]. */
  opacity: number;
  /**
   * Epoch-ms time bounds when the overlay is a `<TimeSpan>`/`<TimeStamp>` frame
   * in a time-animated sequence. Set (with `groupId`/`visible`) by
   * {@link sequenceTimeOverlays}; the Time Slider animates these frames.
   */
  timeSpan?: { begin: number | null; end: number | null };
  /** Shared group id linking the frames of one animation. */
  groupId?: string;
  /** Initial visibility: only the first frame of a sequence starts visible. */
  visible?: boolean;
}

/**
 * A 3D model produced by a KML/KMZ `<Model>` (a COLLADA `.dae` converted to a
 * self-contained GLB). The caller turns it into a deck.gl scenegraph layer. The
 * `kind` tag distinguishes it from a vector layer in a mixed load result.
 */
export interface LoadedModel {
  kind: "model";
  name: string;
  path: string;
  /** GLB model as a `data:` URL (textures embedded), renderable as glTF. */
  url: string;
  /** Model location in WGS84 degrees and meters. */
  longitude: number;
  latitude: number;
  altitude: number;
  /** `<Orientation>` heading/tilt/roll in degrees. */
  heading: number;
  tilt: number;
  roll: number;
  /** `<Scale>` factors along the model's x/y/z axes. */
  scale: { x: number; y: number; z: number };
  /**
   * The model's extent in meters (max distance from its anchored origin to any
   * bounding-box corner), used to frame it on load. `0` when unknown.
   */
  radiusMeters: number;
  /** Model-space vertical bounds after COLLADA unit/up-axis handling. */
  verticalMinMeters: number;
  verticalMaxMeters: number;
}

/**
 * A single result from a vector-file load: a vector layer, an image overlay, or
 * a 3D model. A KMZ/KML file can yield a mix (placemarks plus ground overlays
 * plus models), mirroring how a GPX file yields several vector layers.
 */
export type LoadedLayer = LoadedVectorLayer | LoadedImageOverlay | LoadedModel;

/** Narrow a {@link LoadedLayer} to its image-overlay variant. */
export function isLoadedImageOverlay(layer: LoadedLayer): layer is LoadedImageOverlay {
  return "kind" in layer && layer.kind === "image-overlay";
}

/** Narrow a {@link LoadedLayer} to its 3D-model variant. */
export function isLoadedModel(layer: LoadedLayer): layer is LoadedModel {
  return "kind" in layer && layer.kind === "model";
}

/** Narrow a {@link LoadedLayer} to its vector variant. */
export function isLoadedVectorLayer(layer: LoadedLayer): layer is LoadedVectorLayer {
  return !("kind" in layer);
}

// Auxiliary files that accompany Shapefiles (spatial indexes, metadata, etc.)
// but are never standalone vector layers. Skipping them keeps a single such
// file from aborting an otherwise valid drag-and-drop import.
const NON_VECTOR_SIDECAR_EXTENSIONS = [
  ...SHAPEFILE_SIDECAR_EXTENSIONS,
  "sbn",
  "sbx",
  "qix",
  "qpj",
  "cst",
  "aih",
  "ain",
  "atx",
  "fbn",
  "fbx",
  "ixs",
  "mxs",
  ...WORLD_FILE_SIDECAR_EXTENSIONS,
];

/** GeoTIFF/COG extensions handled by the map drag and drop raster path. */
const RASTER_DROP_EXTENSIONS = ["tif", "tiff"];

/** Whether a filename looks like a raster the map can load (GeoTIFF/COG). */
export function isRasterFileName(name: string): boolean {
  return RASTER_DROP_EXTENSIONS.includes(fileExtension(name));
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

export function isHttpUrl(path: string): boolean {
  try {
    const url = new URL(path);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

function fileExtension(path: string): string {
  const name = browserSafeFileName(path).toLowerCase();
  if (name.endsWith(".geoparquet")) return "geoparquet";
  return name.split(".").pop() ?? "";
}

function pathWithoutExtension(path: string): string {
  return path.replace(/\.[^.\\/]+$/, "");
}

function isGeoIntProjectFile(path: string): boolean {
  const name = browserSafeFileName(path).toLowerCase();
  return name.endsWith(".geoint") || name.endsWith(".geoint.json");
}

function isVectorFileName(path: string): boolean {
  if (isGeoIntProjectFile(path)) return false;
  if (browserSafeFileName(path).toLowerCase().endsWith(".shp.xml")) return false;
  // Rasters and multidimensional containers use the raster/GDAL path, not
  // the DuckDB vector loader.
  if (isRasterSourceFileName(path)) return false;
  // Point clouds and meshes have specialised readers; sending them to ST_Read
  // produces a misleading "no geometry" error.
  if (
    isPointCloudFileName(path) ||
    isMeshFileName(path) ||
    isTileContainerFileName(path) ||
    isThreeDimensionalFileName(path)
  ) return false;
  return !NON_VECTOR_SIDECAR_EXTENSIONS.includes(fileExtension(path));
}

function assertFeatureCollection(value: unknown): FeatureCollection {
  if (
    value &&
    typeof value === "object" &&
    (value as { type?: unknown }).type === "FeatureCollection" &&
    Array.isArray((value as { features?: unknown }).features)
  ) {
    return value as FeatureCollection;
  }
  throw new Error("The selected file did not produce a GeoJSON FeatureCollection.");
}

// DuckDB-wasm (pthreads build) can hand back a Uint8Array backed by a
// SharedArrayBuffer, which `Blob`'s BlobPart type rejects. Copy into a plain
// ArrayBuffer so the binary save path type-checks and stays portable.
function toArrayBuffer(data: Uint8Array): ArrayBuffer {
  const buffer = new ArrayBuffer(data.byteLength);
  new Uint8Array(buffer).set(data);
  return buffer;
}

function mergeFeatureCollections(collections: FeatureCollection[]): FeatureCollection {
  return {
    type: "FeatureCollection",
    features: collections.flatMap((collection) => collection.features),
  };
}

function normalizeShapefileResult(value: unknown): FeatureCollection {
  if (Array.isArray(value)) {
    return mergeFeatureCollections(value.map(assertFeatureCollection));
  }
  return assertFeatureCollection(value);
}

async function parseGeoJsonText(text: string): Promise<FeatureCollection> {
  const fc = assertFeatureCollection(JSON.parse(text));
  // A projected GeoJSON declares a non-WGS84 CRS via a legacy top-level `crs`
  // member and carries raw projected coordinates MapLibre cannot render. When
  // one is present, reproject to WGS84 (the heavy DuckDB loader is pulled in
  // only then). A blank/WGS84 member takes the cheap path below and never loads
  // DuckDB, keeping the common case light.
  const sourceCrs = projectedGeoJsonCrs(fc);
  if (sourceCrs) {
    const { reprojectFeatureCollectionToWgs84 } = await import("./duckdb-vector-loader");
    return reprojectFeatureCollectionToWgs84(fc, sourceCrs);
  }
  // Drop the deprecated `crs` member (RFC 7946 mandates WGS84) so it does not
  // linger on an already-WGS84 collection.
  const { crs: _deprecatedCrs, ...stripped } = fc as FeatureCollection & { crs?: unknown };
  return stripped as FeatureCollection;
}

function parseGpxText(text: string): FeatureCollection {
  const result = parseGpxLayer(text);
  return mergeFeatureCollections([result.waypoints, result.tracks, result.routes]);
}

function parseGpxTextLayers(text: string, path: string): LoadedVectorLayer[] {
  const result = parseGpxLayer(text);
  const baseName = pathWithoutExtension(browserSafeFileName(path)) || "GPX";
  return [
    { data: result.waypoints, label: "Waypoints" },
    { data: result.tracks, label: "Tracks" },
    { data: result.routes, label: "Routes" },
  ]
    .filter((layer) => layer.data.features.length > 0)
    .map((layer) => ({
      data: layer.data,
      name: `${baseName} ${layer.label}`,
      path,
    }));
}

/** Delimited text formats the drag-and-drop / open path loads as points. */
const DELIMITED_TEXT_DROP_EXTENSIONS = ["csv", "tsv"];

/** Whether a filename looks like a delimited text table (CSV/TSV). */
function isDelimitedTextFileName(path: string): boolean {
  return DELIMITED_TEXT_DROP_EXTENSIONS.includes(fileExtension(path));
}

/**
 * Parses dropped/opened delimited text into a point FeatureCollection by
 * auto-detecting the delimiter and the longitude/latitude columns.
 *
 * Returns `null` when no longitude/latitude columns can be identified, so the
 * caller can fall back to the DuckDB path and still load spatial CSV variants
 * (e.g. a CSV with a WKT geometry column). Throws a helpful error (pointing at
 * the Add Data dialog) when the file is empty or the auto-detected columns hold
 * no usable WGS84 coordinates (e.g. a CSV whose `x`/`y` columns are projected).
 */
function parseDelimitedTextFile(text: string, path: string): FeatureCollection | null {
  const name = browserSafeFileName(path);
  const pickColumns = `Use Add Data → Delimited Text to choose the coordinate columns for ${name}.`;
  const delimiter = detectDelimitedTextDelimiter(text);
  // Detect the coordinate columns from the header slice only;
  // parseDelimitedTextLayer re-reads the header internally, so parsing the
  // whole file here just to recover the column names would double the work.
  const headerLine = text.replace(/^\uFEFF/, "").split(/\r?\n/, 1)[0] ?? "";
  if (!headerLine.trim()) {
    throw new Error(`${name} appears to be empty. ${pickColumns}`);
  }
  const fields = parseDelimitedTextFields(headerLine, delimiter);
  const coordinateFields = detectCoordinateFields(fields);
  if (!coordinateFields) return null;
  try {
    return parseDelimitedTextLayer(text, {
      delimiter,
      longitudeField: coordinateFields.longitudeField,
      latitudeField: coordinateFields.latitudeField,
    }).data;
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    // Only the "no valid coordinates" failure points to the wrong columns
    // (e.g. the auto-detected columns are actually projected x/y); append the
    // column-picker hint just for that case. Other errors (e.g. a header with
    // no data rows) are already self-explanatory, so surface them unchanged.
    const isCoordinateError = detail === NO_VALID_COORDINATES_MESSAGE;
    throw new Error(isCoordinateError ? `${detail} ${pickColumns}` : detail);
  }
}

/** ESRI shape type for MultiPatch (3D surfaces), read from a `.shp` header. */
const SHAPEFILE_MULTIPATCH_TYPE = 31;

/**
 * True for the metadata entries macOS Finder adds to a zip: the `__MACOSX/`
 * resource-fork tree and AppleDouble `._<name>` files that shadow every real
 * entry (an AppleDouble `._x.shp` otherwise looks like the shapefile).
 */
function isMacOsMetadataEntry(entryName: string): boolean {
  const baseName = entryName.slice(entryName.lastIndexOf("/") + 1);
  return entryName.startsWith("__MACOSX/") || baseName.startsWith("._");
}

/** The ESRI shape type from a `.shp` header (byte 32, little-endian), or -1. */
export function shapefileShapeType(shp: Uint8Array): number {
  if (shp.byteLength < 36) return -1;
  return new DataView(shp.buffer, shp.byteOffset, shp.byteLength).getInt32(32, true);
}

/** A zipped shapefile unzipped once: the DuckDB file, its raw sidecar bytes
 *  (keyed by lowercase extension), and whether it is a 3D MultiPatch. */
export interface UnzippedShapefile {
  file: DuckDbVectorFile;
  /** Sidecar bytes keyed by lowercase extension (`dbf`, `prj`, `cpg`, ...). */
  sidecar: Record<string, Uint8Array>;
  isMultiPatch: boolean;
}

/**
 * Unzip a shapefile archive **once** into a {@link DuckDbVectorFile} (the `.shp`
 * plus its sidecars, registered under one flat base name) and the raw sidecar
 * bytes, skipping macOS `__MACOSX` / AppleDouble entries. Returns null when the
 * archive has no `.shp` (a corrupt archive rejects, so the caller does not
 * silently fall through to a mis-parse).
 *
 * The `isMultiPatch` flag marks 3D MultiPatch (shape type 31) shapefiles: shpjs
 * mis-reads those as points, so they must be loaded through DuckDB, which
 * decodes the TIN surfaces (issue #1121).
 */
export async function readShapefileZipForDuckDb(
  data: ArrayBuffer | Uint8Array,
): Promise<UnzippedShapefile | null> {
  const entries = await unzipArchive(data);
  const shpEntry = Object.keys(entries).find(
    (name) => /\.shp$/i.test(name) && !isMacOsMetadataEntry(name),
  );
  if (!shpEntry) return null;
  const baseName = browserSafeFileName(shpEntry) || "layer.shp";
  const stem = baseName.replace(/\.shp$/i, "");
  const entryBase = shpEntry.replace(/\.[^./]+$/, "");
  const shpBytes = entries[shpEntry];
  const siblingFiles: DuckDbVectorFile[] = [];
  const sidecar: Record<string, Uint8Array> = {};
  for (const [entry, bytes] of Object.entries(entries)) {
    if (entry === shpEntry || isMacOsMetadataEntry(entry)) continue;
    // Same base path (any extension): the shapefile's sidecars (.dbf, .shx, ...).
    if (entry.replace(/\.[^./]+$/, "") !== entryBase) continue;
    const extension = entry.slice(entry.lastIndexOf(".") + 1).toLowerCase();
    siblingFiles.push({
      name: `${stem}.${extension}`,
      extension,
      data: toDuckDbVectorData(bytes),
    });
    sidecar[extension] = bytes;
  }
  return {
    file: {
      name: baseName,
      extension: "shp",
      data: toDuckDbVectorData(shpBytes),
      siblingFiles,
    },
    sidecar,
    isMultiPatch: shapefileShapeType(shpBytes) === SHAPEFILE_MULTIPATCH_TYPE,
  };
}

/**
 * Parse an already-unzipped shapefile with shpjs's low-level parsers, so the
 * archive is not unzipped a second time (shpjs's `shp(zip)` re-inflates every
 * entry). The `.prj` drives reprojection to WGS84 and the `.cpg` the DBF
 * encoding, mirroring `shp(zip)`. Requires the `.dbf`; without it the caller
 * falls back to DuckDB.
 */
function parseShapefileComponents({ file, sidecar }: UnzippedShapefile): FeatureCollection {
  if (!sidecar.dbf) {
    throw new Error("Shapefile archive is missing its .dbf sidecar.");
  }
  const decoder = new TextDecoder();
  const prj = sidecar.prj ? decoder.decode(sidecar.prj) : undefined;
  const cpg = sidecar.cpg ? decoder.decode(sidecar.cpg).trim() : undefined;
  const geometries = parseShp(toArrayBuffer(file.data), prj);
  const attributes = parseDbf(toArrayBuffer(sidecar.dbf), cpg);
  return normalizeShapefileResult(combine([geometries, attributes]));
}

/**
 * Load a zipped shapefile. Unzips once, then reads a 3D MultiPatch shapefile
 * through DuckDB (shpjs mis-parses its surfaces as points; DuckDB decodes the
 * TIN as a MultiPolygon, issue #1121) or parses an ordinary shapefile from the
 * already-extracted buffers, retrying through DuckDB if shpjs cannot read it. A
 * corrupt archive or one without a `.shp` throws, since GeoInt reads only
 * shapefile `.zip`s.
 */
async function loadShapefileZip(
  data: ArrayBuffer | Uint8Array,
  options?: DuckDbVectorLoadOptions,
): Promise<FeatureCollection> {
  const unzipped = await readShapefileZipForDuckDb(data);
  if (!unzipped) {
    throw new Error("The zip archive does not contain a .shp file.");
  }
  if (unzipped.isMultiPatch) {
    return loadDuckDbVector(unzipped.file, options);
  }
  try {
    return parseShapefileComponents(unzipped);
  } catch {
    // shpjs could not read it; retry through DuckDB with the registered
    // components (a raw `.zip` is not a GDAL dataset, so the `.shp` and its
    // sidecars must be registered individually).
    return loadDuckDbVector(unzipped.file, options);
  }
}

function unzipArchive(data: ArrayBuffer | Uint8Array): Promise<Record<string, Uint8Array>> {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(data);
  return new Promise<Record<string, Uint8Array>>((resolve, reject) => {
    unzip(bytes, (error, entries) => {
      if (error) {
        reject(error);
        return;
      }
      resolve(entries);
    });
  });
}

function toDuckDbVectorData(data: Uint8Array): Uint8Array<ArrayBuffer> {
  return new Uint8Array(data);
}

function readKmlEntries(entries: Record<string, Uint8Array>): DuckDbVectorFile[] {
  const kmlEntries = Object.entries(entries)
    .filter(([entryName]) => entryName.toLowerCase().endsWith(".kml"))
    .sort(([leftName], [rightName]) => {
      if (browserSafeFileName(leftName).toLowerCase() === "doc.kml") return -1;
      if (browserSafeFileName(rightName).toLowerCase() === "doc.kml") return 1;
      return leftName.localeCompare(rightName);
    });

  if (!kmlEntries.length) {
    throw new Error("The KMZ archive did not contain a KML file.");
  }

  return kmlEntries.map(([entryName, data], index) => {
    const entryBaseName = browserSafeFileName(entryName) || `document-${index + 1}.kml`;
    return {
      name: kmlEntries.length === 1 ? entryBaseName : `${index + 1}-${entryBaseName}`,
      extension: "kml",
      data: toDuckDbVectorData(data),
    };
  });
}

async function readKmzKmlFiles(data: ArrayBuffer | Uint8Array): Promise<DuckDbVectorFile[]> {
  return readKmlEntries(await unzipArchive(data));
}

/**
 * Encode raw image bytes as a `data:` URL. Uses a `Blob` + `FileReader` (rather
 * than `btoa`) so a large overlay image cannot overflow the argument stack.
 */
export function bytesToDataUrl(bytes: Uint8Array, mime: string): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error ?? new Error("Could not read overlay image."));
    reader.readAsDataURL(new Blob([bytes as BlobPart], { type: mime }));
  });
}

function imageOverlayLayer(
  overlay: KmlGroundOverlay,
  url: string,
  path: string,
): LoadedImageOverlay {
  return {
    kind: "image-overlay",
    // Strip the file extension for the fallback name (e.g. "tour.kmz" ->
    // "tour overlay"), matching how the vector layers are named.
    name: overlay.name?.trim() || `${pathWithoutExtension(fileBaseName(path))} overlay`,
    path,
    url,
    coordinates: overlay.coordinates,
    bounds: overlay.bounds,
    opacity: overlay.opacity,
    ...(overlay.time ? { timeSpan: overlay.time } : {}),
  };
}

/**
 * Turn the time-tagged overlays in a set into an animation: sort them by start
 * time, fill an open `<TimeStamp>`/`<TimeSpan>` end with the next frame's start
 * (a step function), give them a shared group id, and leave only the first
 * frame visible so the others do not all stack at once before the Time Slider
 * is opened.
 *
 * Only overlays with a numeric start (`timeSpan.begin`) are treated as frames,
 * matching what the Time Slider can animate; an overlay with an open-start span
 * (or a lone time-tagged overlay that is not part of a sequence) has its
 * transient `timeSpan` dropped so it stays a normal static overlay the slider
 * never hides.
 *
 * @param overlays - The resolved overlays for one file, mutated in place.
 * @returns The same array, for chaining.
 */
function sequenceTimeOverlays(overlays: LoadedImageOverlay[]): LoadedImageOverlay[] {
  const frames = overlays
    .filter(
      (
        overlay,
      ): overlay is LoadedImageOverlay & {
        timeSpan: { begin: number; end: number | null };
      } => typeof overlay.timeSpan?.begin === "number",
    )
    .sort((a, b) => a.timeSpan.begin - b.timeSpan.begin);

  // An animation needs at least two frames with distinct start times. A lone
  // time-tagged overlay, or several sharing one time (e.g. a single inherited
  // Folder `<TimeSpan>`), is not a sequence; strip every transient timeSpan so
  // the Time Slider treats these overlays as ordinary static layers.
  const distinctBegins = new Set(frames.map((frame) => frame.timeSpan.begin));
  if (distinctBegins.size < 2) {
    for (const overlay of overlays) delete overlay.timeSpan;
    return overlays;
  }

  const inSequence = new Set<LoadedImageOverlay>(frames);
  const groupId = crypto.randomUUID();
  frames.forEach((frame, index) => {
    frame.groupId = groupId;
    frame.visible = index === 0;
    // A frame with an open end runs until the next frame begins (or stays open
    // for the last frame), so an instant-tagged sequence steps cleanly.
    if (frame.timeSpan.end === null) {
      const next = frames[index + 1]?.timeSpan.begin;
      if (typeof next === "number") frame.timeSpan.end = next;
    }
  });
  // Any time-tagged overlay left out of the sequence (e.g. an open-start span)
  // should not be animated, so drop its timeSpan too.
  for (const overlay of overlays) {
    if (!inSequence.has(overlay)) delete overlay.timeSpan;
  }
  return overlays;
}

// A ground-overlay image is inlined as a base64 `data:` URL on the layer and
// persisted in the project file (and every collaboration snapshot) at ~4/3 its
// byte size, so cap it like the Raster Georeferencer does to avoid bloating
// projects and memory.
const MAX_OVERLAY_IMAGE_BYTES = 8 * 1024 * 1024;

// A `<GroundOverlay>` together with the archive directory of the KML that
// declared it, so a relative `href` can be resolved against that directory
// first.
interface KmzOverlay {
  overlay: KmlGroundOverlay;
  baseDir: string;
}

// The directory prefix (with trailing slash) of an archive entry name, or "".
function archiveDirname(entryName: string): string {
  const slash = entryName.lastIndexOf("/");
  return slash >= 0 ? entryName.slice(0, slash + 1) : "";
}

// Resolve every GroundOverlay in the archive's KML documents to an image layer,
// pulling each overlay's image bytes out of the archive (or using an absolute
// URL directly). Overlays whose image is missing, oversized, or in a format
// browsers cannot render are skipped with a warning.
async function groundOverlaysFromKmz(
  entries: Record<string, Uint8Array>,
  kmlDocs: { name: string; text: string }[],
  path: string,
): Promise<LoadedImageOverlay[]> {
  // Prefilter (case-insensitively, matching kml.ts's tolerant element matching)
  // so a KML with no overlay is not DOM-parsed a second time.
  const parsed: KmzOverlay[] = kmlDocs
    .filter((doc) => /groundoverlay/i.test(doc.text))
    .flatMap((doc) =>
      parseKmlGroundOverlays(doc.text).map((overlay) => ({
        overlay,
        baseDir: archiveDirname(doc.name),
      })),
    )
    .sort((a, b) => a.overlay.drawOrder - b.overlay.drawOrder);

  const overlays: LoadedImageOverlay[] = [];
  for (const { overlay, baseDir } of parsed) {
    // Applies to every href type (archive-embedded or absolute URL): browsers
    // cannot decode TIFF for a MapLibre image source.
    if (isUnrenderableOverlayImage(overlay.href)) {
      warnUnrenderableOverlay(overlay.href);
      continue;
    }
    if (isHttpUrl(overlay.href)) {
      overlays.push(imageOverlayLayer(overlay, overlay.href.trim(), path));
      continue;
    }
    // Try the href relative to its KML's directory first (a KMZ nesting
    // `folder/doc.kml` referencing `images/x.png` means `folder/images/x.png`),
    // then fall back to the global archive lookup.
    const data =
      findArchiveEntry(entries, baseDir + overlay.href) ?? findArchiveEntry(entries, overlay.href);
    if (!data) {
      console.warn(
        `Skipping a KML ground overlay: its image "${overlay.href}" was not found in the KMZ archive.`,
      );
      continue;
    }
    if (data.length > MAX_OVERLAY_IMAGE_BYTES) {
      console.warn(
        `Skipping a KML ground overlay: its image "${overlay.href}" is ${Math.round(data.length / (1024 * 1024))} MB, over the ${Math.round(MAX_OVERLAY_IMAGE_BYTES / (1024 * 1024))} MB inline limit.`,
      );
      continue;
    }
    const url = await bytesToDataUrl(data, imageMimeFromName(overlay.href));
    overlays.push(imageOverlayLayer(overlay, url, path));
  }
  return sequenceTimeOverlays(overlays);
}

// Browsers cannot decode TIFF into an <img>/canvas/createImageBitmap, which is
// what a MapLibre image source paints from, so a TIFF overlay would fail to
// render with no feedback. Detected from the href extension.
function isUnrenderableOverlayImage(href: string): boolean {
  return imageMimeFromName(href) === "image/tiff";
}

function warnUnrenderableOverlay(href: string): void {
  console.warn(`Skipping a KML ground overlay: browsers cannot render the TIFF image "${href}".`);
}

// Order overlays by KML `<drawOrder>` ascending. Layers added later render on
// top (higher store index sits above), so emitting the lowest drawOrder first
// makes the highest drawOrder end up on top, matching Google Earth's stacking.
function sortByDrawOrder(overlays: KmlGroundOverlay[]): KmlGroundOverlay[] {
  return [...overlays].sort((a, b) => a.drawOrder - b.drawOrder);
}

// GroundOverlays in a standalone (non-archived) KML can only be resolved when
// their href is an absolute URL; a relative path needs the sibling image files
// a browser load does not have.
function groundOverlaysFromKml(text: string, path: string): LoadedImageOverlay[] {
  // Cheap prefilter so a KML with no overlays is not DOM-parsed a second time
  // (its placemarks are already parsed by the vector loader). Matched
  // case-insensitively, like kml.ts's element matching, so non-conformant
  // casing is not dropped.
  if (!/groundoverlay/i.test(text)) return [];
  const overlays: LoadedImageOverlay[] = [];
  for (const overlay of sortByDrawOrder(parseKmlGroundOverlays(text))) {
    if (!isHttpUrl(overlay.href)) {
      console.warn(
        `Skipping a KML ground overlay: its image "${overlay.href}" is a relative path, which a standalone KML (unlike a KMZ) cannot resolve. Only absolute URLs are supported.`,
      );
      continue;
    }
    if (isUnrenderableOverlayImage(overlay.href)) {
      warnUnrenderableOverlay(overlay.href);
      continue;
    }
    overlays.push(imageOverlayLayer(overlay, overlay.href.trim(), path));
  }
  return sequenceTimeOverlays(overlays);
}

// A KML `<Model>` GLB is inlined as a base64 `data:` URL on the layer (textures
// embedded) and persisted in the project file at ~4/3 its byte size, so cap it
// to avoid bloating projects and memory.
const MAX_MODEL_GLB_BYTES = 24 * 1024 * 1024;

// Cap the raw `.dae` source too, so an enormous mesh is rejected up front rather
// than after the expensive parse/normal-compute/export. COLLADA is verbose XML,
// so the source limit is more generous than the GLB output limit.
const MAX_DAE_SOURCE_BYTES = 64 * 1024 * 1024;

// The display name for a model layer. An unnamed `<Model>` falls back to a
// path-derived name; when a file has several such models the 1-based `index`
// disambiguates them so they are not all named identically. This resolves the
// name once here at load time; `kmlModelDisplayName` (kml-model.ts) is the
// downstream reader whose own fallback is only a defensive/test-time path.
function kmlModelName(model: KmlModel, path: string, index: number, total: number): string {
  const named = model.name?.trim();
  if (named) return named;
  const base = `${pathWithoutExtension(fileBaseName(path))} model`;
  return total > 1 ? `${base} ${index + 1}` : base;
}

function kmlModelLayer(
  model: KmlModel,
  converted: {
    url: string;
    radiusMeters: number;
    verticalMinMeters: number;
    verticalMaxMeters: number;
  },
  path: string,
  index: number,
  total: number,
): LoadedModel {
  return {
    kind: "model",
    name: kmlModelName(model, path, index, total),
    path,
    url: converted.url,
    longitude: model.longitude,
    latitude: model.latitude,
    altitude: model.altitude,
    heading: model.heading,
    tilt: model.tilt,
    roll: model.roll,
    scale: model.scale,
    radiusMeters: converted.radiusMeters,
    verticalMinMeters: converted.verticalMinMeters,
    verticalMaxMeters: converted.verticalMaxMeters,
  };
}

// Convert a COLLADA `.dae` (as text) to a self-contained GLB data URL, resolving
// any textures the DAE references. `resolveTexture` maps a raw texture path to a
// blob URL of an archive entry (for a KMZ); the created blob URLs are revoked
// once the GLTF exporter has embedded the pixels. Returns null on failure so one
// bad model does not abort the rest of the load.
async function daeToGlbDataUrl(
  daeText: string,
  href: string,
  resolveTexture?: (path: string) => Uint8Array | undefined,
  basePath = "",
): Promise<{
  url: string;
  radiusMeters: number;
  verticalMinMeters: number;
  verticalMaxMeters: number;
} | null> {
  const blobUrls: string[] = [];
  const modifier = resolveTexture
    ? (url: string): string | undefined => {
        const bytes = resolveTexture(url);
        if (!bytes) return undefined;
        const blob = URL.createObjectURL(
          new Blob([bytes as BlobPart], { type: imageMimeFromName(url) }),
        );
        blobUrls.push(blob);
        return blob;
      }
    : undefined;
  try {
    const { convertDaeToGlb } = await import("./collada-to-glb");
    const { glb, radiusMeters, verticalMinMeters, verticalMaxMeters } = await convertDaeToGlb(
      daeText,
      modifier,
      basePath,
    );
    if (glb.length > MAX_MODEL_GLB_BYTES) {
      console.warn(
        `Skipping a KML model: "${href}" converts to ${Math.round(glb.length / (1024 * 1024))} MB, over the ${Math.round(MAX_MODEL_GLB_BYTES / (1024 * 1024))} MB inline limit.`,
      );
      return null;
    }
    const url = await bytesToDataUrl(glb, "model/gltf-binary");
    return { url, radiusMeters, verticalMinMeters, verticalMaxMeters };
  } catch (error) {
    console.warn(`Could not convert the KML model "${href}" to glTF.`, error);
    return null;
  } finally {
    for (const url of blobUrls) URL.revokeObjectURL(url);
  }
}

// Resolve the `<Model>` 3D models in an archive's KML documents. Each model's
// `.dae` is read from the archive (relative to its KML's directory) or fetched
// from an absolute URL, converted to a self-contained GLB, and returned as an
// image-free model descriptor. Models that cannot be resolved are skipped.
async function modelsFromKmz(
  entries: Record<string, Uint8Array>,
  kmlDocs: { name: string; text: string }[],
  path: string,
): Promise<LoadedModel[]> {
  const parsed = kmlDocs
    // `(?:\w+:)?` so a namespace-prefixed `<kml:Model>` (valid but rare) isn't
    // filtered out before `parseKmlModels` (which matches by localName) runs.
    .filter((doc) => /<(?:\w+:)?model[\s/>]/i.test(doc.text))
    .flatMap((doc) =>
      parseKmlModels(doc.text).map((model) => ({
        model,
        baseDir: archiveDirname(doc.name),
      })),
    );

  const models: LoadedModel[] = [];
  const total = parsed.length;
  for (const [index, { model, baseDir }] of parsed.entries()) {
    if (isHttpUrl(model.href)) {
      const converted = await fetchDaeAsGlbDataUrl(model.href);
      if (converted) models.push(kmlModelLayer(model, converted, path, index, total));
      continue;
    }
    const daeKey =
      findArchiveEntryKey(entries, baseDir + model.href) ??
      findArchiveEntryKey(entries, model.href);
    if (daeKey === undefined) {
      console.warn(
        `Skipping a KML model: its mesh "${model.href}" was not found in the KMZ archive.`,
      );
      continue;
    }
    const data = entries[daeKey];
    if (data.length > MAX_DAE_SOURCE_BYTES) {
      console.warn(
        `Skipping a KML model: its mesh "${model.href}" is ${Math.round(data.length / (1024 * 1024))} MB, over the ${Math.round(MAX_DAE_SOURCE_BYTES / (1024 * 1024))} MB limit.`,
      );
      continue;
    }
    // Resolve textures relative to where the `.dae` was actually found (its
    // matched key), not the guessed `baseDir + href` — the basename fallback in
    // findArchiveEntryKey can match a differently-nested entry. Fall back to a
    // bare basename for textures stored elsewhere in the archive.
    const daeDir = archiveDirname(normalizeArchivePath(daeKey));
    const resolveTexture = (texturePath: string): Uint8Array | undefined => {
      const bytes =
        findArchiveEntry(entries, daeDir + texturePath) ?? findArchiveEntry(entries, texturePath);
      // Cap a single packaged texture (same limit as ground-overlay images) so
      // an oversized bundled image can't blow up the decode/GPU upload before
      // the GLB-size cap ever measures the result; skip it (untextured) instead.
      if (bytes && bytes.length > MAX_OVERLAY_IMAGE_BYTES) {
        console.warn(
          `Skipping a KML model texture "${texturePath}": ${Math.round(bytes.length / (1024 * 1024))} MB, over the ${Math.round(MAX_OVERLAY_IMAGE_BYTES / (1024 * 1024))} MB limit.`,
        );
        return undefined;
      }
      return bytes;
    };
    const converted = await daeToGlbDataUrl(
      new TextDecoder("utf-8").decode(data),
      model.href,
      resolveTexture,
    );
    if (converted) models.push(kmlModelLayer(model, converted, path, index, total));
  }
  return models;
}

// Fetch an absolute-URL `.dae`, convert it to a GLB data URL. Textures resolve
// against the mesh's URL directory (best effort; a CORS-blocked fetch is
// skipped). Returns null on any failure.
async function fetchDaeAsGlbDataUrl(href: string): Promise<{
  url: string;
  radiusMeters: number;
  verticalMinMeters: number;
  verticalMaxMeters: number;
} | null> {
  try {
    // Bound the fetch so an unresponsive host can't hang the whole KML/KMZ load
    // (models are resolved sequentially), mirroring the texture-load timeout.
    const response = await fetch(href, { signal: AbortSignal.timeout(15000) });
    if (!response.ok) {
      console.warn(`Skipping a KML model: fetching "${href}" returned ${response.status}.`);
      return null;
    }
    // Best-effort size guard before buffering the whole body (mirrors the
    // Content-Length pre-check in `openRecentProjectFile`). A chunked response
    // with no Content-Length still falls through to the post-read check below.
    const contentLength = response.headers.get("content-length");
    if (contentLength !== null && Number(contentLength) > MAX_DAE_SOURCE_BYTES) {
      console.warn(
        `Skipping a KML model: "${href}" is ${Math.round(Number(contentLength) / (1024 * 1024))} MB, over the ${Math.round(MAX_DAE_SOURCE_BYTES / (1024 * 1024))} MB limit.`,
      );
      return null;
    }
    const daeText = await response.text();
    // Measure real byte size (not UTF-16 code units) so the cap matches the
    // archive path's `Uint8Array.length` check.
    const daeBytes = new Blob([daeText]).size;
    if (daeBytes > MAX_DAE_SOURCE_BYTES) {
      console.warn(
        `Skipping a KML model: "${href}" is ${Math.round(daeBytes / (1024 * 1024))} MB, over the ${Math.round(MAX_DAE_SOURCE_BYTES / (1024 * 1024))} MB limit.`,
      );
      return null;
    }
    const basePath = href.slice(0, href.lastIndexOf("/") + 1);
    return await daeToGlbDataUrl(daeText, href, undefined, basePath);
  } catch (error) {
    console.warn(`Skipping a KML model: could not fetch "${href}".`, error);
    return null;
  }
}

// Models in a standalone (non-archived) KML can only be resolved when the mesh
// href is an absolute URL; a relative path needs the archive's packaged files.
async function modelsFromKml(text: string, path: string): Promise<LoadedModel[]> {
  // `(?:\w+:)?` so a namespace-prefixed `<kml:Model>` isn't skipped before
  // `parseKmlModels` (which matches by localName) runs.
  if (!/<(?:\w+:)?model[\s/>]/i.test(text)) return [];
  const parsed = parseKmlModels(text);
  const models: LoadedModel[] = [];
  for (const [index, model] of parsed.entries()) {
    if (!isHttpUrl(model.href)) {
      console.warn(
        `Skipping a KML model: its mesh "${model.href}" is a relative path, which a standalone KML (unlike a KMZ) cannot resolve. Only absolute URLs are supported.`,
      );
      continue;
    }
    const converted = await fetchDaeAsGlbDataUrl(model.href);
    if (converted) models.push(kmlModelLayer(model, converted, path, index, parsed.length));
  }
  return models;
}

// Merge the vector placemarks from every KML in an archive, tolerating entries
// with no readable vector content (returning an empty collection) so an
// overlay-only archive still loads its overlays. Declining an oversized entry
// drops just that entry, matching `parseKmz`; the cancellation only propagates
// (skipping the whole archive) when every entry was declined and nothing else
// loaded.
async function kmzVectorFeatures(
  kmlFiles: DuckDbVectorFile[],
  options?: DuckDbVectorLoadOptions,
): Promise<FeatureCollection> {
  let cancellation: unknown;
  const settled = await Promise.all(
    kmlFiles.map((file) =>
      loadKmlFile(file, options).then(
        (collection): FeatureCollection | null => collection,
        (error): null => {
          if (isVectorLoadCancelled(error)) {
            cancellation = error;
            return null;
          }
          console.warn(
            "Could not read vector features from a KML entry in the KMZ archive.",
            error,
          );
          return null;
        },
      ),
    ),
  );
  const collections = settled.filter(
    (collection): collection is FeatureCollection => collection !== null,
  );
  if (collections.length === 0 && cancellation) throw cancellation;
  return mergeFeatureCollections(collections);
}

/**
 * Load a KMZ archive into its layers: the merged vector placemarks (when any)
 * plus every resolvable `<GroundOverlay>` as an image overlay. Throws only when
 * the archive yields neither, so a placemark-only, overlay-only, or mixed KMZ
 * all load correctly.
 */
async function loadKmzLayers(
  data: ArrayBuffer | Uint8Array,
  path: string,
  options?: DuckDbVectorLoadOptions,
): Promise<LoadedLayer[]> {
  const entries = await unzipArchive(data);
  const kmlFiles = readKmlEntries(entries);

  // Decode the KML text up front, keeping each entry's full archive name so an
  // overlay href can resolve relative to its KML's directory. Reading from
  // `entries` (not the copies in `kmlFiles`) also avoids the DuckDB-WASM
  // fallback transferring/detaching a KML buffer before overlays are parsed.
  const kmlDocs = Object.entries(entries)
    .filter(([name]) => name.toLowerCase().endsWith(".kml"))
    .map(([name, bytes]) => ({
      name,
      text: new TextDecoder("utf-8").decode(bytes),
    }));

  // Ground overlays are drawn under vector placemarks (as in Google Earth), so
  // they are added first: a later store index renders on top. 3D models render
  // in the deck.gl overlay (always above MapLibre layers), so their array order
  // does not affect stacking.
  const layers: LoadedLayer[] = [
    ...(await groundOverlaysFromKmz(entries, kmlDocs, path)),
    // Skip the expensive COLLADA→GLB conversion when the caller only wants
    // vector features (e.g. re-reading a referenced local layer on reopen).
    ...(options?.skipModels ? [] : await modelsFromKmz(entries, kmlDocs, path)),
  ];

  // Declining the oversized-vector prompt must not throw away the archive's
  // ground overlays, so catch the cancellation and keep them; it is only
  // re-thrown at the end when nothing else loaded (so the caller still skips a
  // purely-declined file rather than surfacing a generic error).
  let cancellation: unknown;
  try {
    const features = await kmzVectorFeatures(kmlFiles, options);
    if (features.features.length > 0) layers.push({ data: features, path });
  } catch (error) {
    if (!isVectorLoadCancelled(error)) throw error;
    cancellation = error;
  }

  if (layers.length === 0) {
    if (cancellation) throw cancellation;
    throw new Error(
      "The KMZ archive did not contain readable placemarks, ground overlays, or 3D models.",
    );
  }
  return layers;
}

async function parseKmz(
  data: ArrayBuffer | Uint8Array,
  options?: DuckDbVectorLoadOptions,
): Promise<FeatureCollection> {
  const kmlFiles = await readKmzKmlFiles(data);
  // Load each KML independently so declining one large KML inside a multi-KML
  // archive drops just that layer instead of failing the whole KMZ (Promise.all
  // is fail-fast). Real load errors still reject and abort the archive.
  let cancellation: unknown;
  const settled = await Promise.all(
    kmlFiles.map((file) =>
      loadKmlFile(file, options).then(
        (collection): FeatureCollection | null => collection,
        (error): null => {
          if (!isVectorLoadCancelled(error)) throw error;
          cancellation = error;
          return null;
        },
      ),
    ),
  );
  const collections = settled.filter(
    (collection): collection is FeatureCollection => collection !== null,
  );
  // Every KML was declined: propagate the cancellation so the caller skips the
  // whole archive rather than adding an empty layer.
  if (collections.length === 0 && cancellation) throw cancellation;
  return mergeFeatureCollections(collections);
}

async function loadDuckDbVector(file: DuckDbVectorFile, options?: DuckDbVectorLoadOptions) {
  const { loadDuckDbVectorFile } = await import("./duckdb-vector-loader");
  return loadDuckDbVectorFile(file, options);
}

/**
 * Load one KML entry, preferring the styled in-house reader so embedded
 * symbology survives, and falling back to DuckDB/GDAL for KML the reader does
 * not cover (so geometry still loads, without the styling). Cancellation from
 * the DuckDB fallback is allowed to propagate.
 */
async function loadKmlFile(
  file: DuckDbVectorFile,
  options?: DuckDbVectorLoadOptions,
): Promise<FeatureCollection> {
  try {
    return parseKmlText(new TextDecoder("utf-8").decode(file.data));
  } catch {
    return loadDuckDbVector(file, options);
  }
}

/**
 * Whether an error is the {@link VectorLoadCancelledError} thrown when the user
 * declines a large-file load. Matched by `name` rather than `instanceof` so the
 * heavy `duckdb-vector-loader` module (and its DuckDB-WASM imports) stays a
 * lazy dynamic import instead of being pulled into this module's chunk.
 */
function isVectorLoadCancelled(error: unknown): boolean {
  return error instanceof Error && error.name === "VectorLoadCancelledError";
}

async function fileToDuckDbVectorFile(file: File): Promise<DuckDbVectorFile> {
  return {
    name: file.name,
    extension: fileExtension(file.name),
    data: new Uint8Array(await file.arrayBuffer()),
  };
}

async function loadBrowserVectorFile(
  file: File,
  siblingFiles: DuckDbVectorFile[] = [],
  options?: DuckDbVectorLoadOptions,
): Promise<LoadedVectorLayer> {
  const extension = fileExtension(file.name);
  if (extension === "geojson" || extension === "json") {
    try {
      return {
        data: await parseGeoJsonText(await file.text()),
        path: file.name,
      };
    } catch {
      // Some GDAL-backed vector formats use .json but are not GeoJSON
      // FeatureCollections. Let DuckDB Spatial try them before failing.
    }
  }

  if (extension === "zip") {
    return {
      data: await loadShapefileZip(await file.arrayBuffer(), options),
      path: file.name,
    };
  }

  if (extension === "kmz") {
    return {
      data: await parseKmz(await file.arrayBuffer(), options),
      path: file.name,
    };
  }

  if (extension === "kml") {
    try {
      return {
        data: parseKmlText(await file.text()),
        path: file.name,
      };
    } catch {
      // The styled reader does not cover this KML; let DuckDB Spatial try it.
    }
  }

  if (extension === "gpx") {
    return {
      data: parseGpxText(await file.text()),
      path: file.name,
    };
  }

  if (isDelimitedTextFileName(file.name)) {
    const points = parseDelimitedTextFile(await file.text(), file.name);
    // No lon/lat columns: fall through to DuckDB so spatial CSV variants
    // (e.g. a WKT geometry column) still load.
    if (points) {
      return { data: points, path: file.name };
    }
  }

  return {
    data: await loadDuckDbVector(
      {
        name: file.name,
        extension,
        data: new Uint8Array(await file.arrayBuffer()),
        siblingFiles,
      },
      options,
    ),
    path: file.name,
  };
}

async function openVectorFileBrowser(options?: DuckDbVectorLoadOptions): Promise<{
  data: FeatureCollection;
  path: string;
} | null> {
  return new Promise((resolve, reject) => {
    const input = document.createElement("input");
    input.type = "file";
    input.onchange = async () => {
      try {
        const file = input.files?.[0];
        if (!file) {
          resolve(null);
          return;
        }

        resolve(await loadBrowserVectorFile(file, [], options));
      } catch (error) {
        reject(error);
      }
    };
    input.click();
  });
}

export function isAbsoluteLocalPath(path: string): boolean {
  // Match the raw path (not a trimmed copy): a whitespace-padded value would
  // pass a trimmed check but reach `readFile` unchanged and fail there, so
  // reject it up front instead. Accept POSIX paths and Windows drive-letter
  // paths only. UNC paths (\\server\share) are deliberately rejected: reading
  // one can make Windows auto-authenticate against a remote host (NTLM hash
  // capture), and a remote share is not a supported local data source.
  return path.startsWith("/") || /^[a-z]:[\\/]/i.test(path);
}

async function openProjectFileBrowser(): Promise<{
  project: GeoIntProject;
  path: string;
} | null> {
  const pickerWindow = window as BrowserFilePickerWindow;
  if (pickerWindow.showOpenFilePicker) {
    try {
      const [handle] = await pickerWindow.showOpenFilePicker({
        multiple: false,
        types: GEOINT_PROJECT_FILE_TYPES,
        excludeAcceptAllOption: false,
      });
      if (!handle) return null;
      const file = await handle.getFile();
      return {
        project: parseProject(await file.text()),
        path: handle.name || file.name,
      };
    } catch (error) {
      if (isAbortError(error)) return null;
      console.warn("Browser project file picker failed", error);
    }
  }

  const result = await openLocalDataFileWithFallback({
    filters: [{ name: "GeoInt Project", extensions: ["geoint", "json"] }],
    accept: ".geoint,.json,.geoint.json",
    readText: true,
  });
  if (!result?.text) return null;
  return {
    project: parseProject(result.text),
    path: result.path,
  };
}

/**
 * Whether saving a project in the current environment would silently fall back
 * to an anchor download under a fixed name — i.e. a browser (not Tauri) that
 * lacks the File System Access save picker (`window.showSaveFilePicker`).
 * Chromium browsers expose the picker and let the user name the file; Firefox
 * and Safari do not, so callers prompt for a file name themselves before saving.
 *
 * @returns True only in a browser without the save picker; false under Tauri
 *   (which uses the native save dialog) or when the picker is available.
 */
export function browserSaveFallsBackToDownload(): boolean {
  if (typeof window === "undefined") return false;
  return typeof (window as BrowserFilePickerWindow).showSaveFilePicker !== "function";
}

async function saveProjectFileBrowser(
  content: string,
  defaultName?: string,
): Promise<string | null> {
  const fileName = browserSafeFileName(defaultName ?? "project.geoint.json");
  const pickerWindow = window as BrowserFilePickerWindow;

  if (pickerWindow.showSaveFilePicker) {
    try {
      const handle = await pickerWindow.showSaveFilePicker({
        suggestedName: fileName,
        types: GEOINT_PROJECT_FILE_TYPES,
        excludeAcceptAllOption: false,
      });
      const writable = await handle.createWritable();
      await writable.write(content);
      await writable.close();
      return handle.name || fileName;
    } catch (error) {
      if (isAbortError(error)) return null;
      console.warn("Browser project save picker failed", error);
    }
  }

  const blob = new Blob([content], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return fileName;
}

async function saveTextFileBrowser(
  content: string,
  options: SaveTextFileOptions,
): Promise<string | null> {
  const fileName = browserSafeFileName(options.defaultName);
  const pickerWindow = window as BrowserFilePickerWindow;

  if (pickerWindow.showSaveFilePicker) {
    try {
      const handle = await pickerWindow.showSaveFilePicker({
        suggestedName: fileName,
        types: options.browserTypes,
        excludeAcceptAllOption: false,
      });
      const writable = await handle.createWritable();
      await writable.write(content);
      await writable.close();
      return handle.name || fileName;
    } catch (error) {
      if (isAbortError(error)) return null;
      console.warn("Browser file save picker failed", error);
    }
  }

  const blob = new Blob([content], { type: options.mimeType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return fileName;
}

async function saveBinaryFileBrowser(
  content: Uint8Array | Blob,
  options: SaveBinaryFileOptions,
): Promise<string | null> {
  const fileName = browserSafeFileName(options.defaultName);
  const pickerWindow = window as BrowserFilePickerWindow;
  // A Blob (e.g. a recorded video) is written straight through; only raw bytes
  // need wrapping, so large callers can avoid an extra full-size copy.
  // Note: a Blob's own .type is used as-is; options.mimeType applies only when
  // wrapping a Uint8Array, so pass a Blob that already carries the right type.
  const blob =
    content instanceof Blob
      ? content
      : new Blob([toArrayBuffer(content)], { type: options.mimeType });

  if (pickerWindow.showSaveFilePicker) {
    try {
      const handle = await pickerWindow.showSaveFilePicker({
        suggestedName: fileName,
        types: options.browserTypes,
        excludeAcceptAllOption: false,
      });
      const writable = await handle.createWritable();
      await writable.write(blob);
      await writable.close();
      return handle.name || fileName;
    } catch (error) {
      if (isAbortError(error)) return null;
      console.warn("Browser binary file save picker failed", error);
    }
  }

  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return fileName;
}

export async function openLocalDataFileWithFallback(options: LocalDataFileOptions): Promise<{
  data?: ArrayBuffer;
  path: string;
  text?: string;
} | null> {
  return new Promise((resolve, reject) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = options.accept;
    input.onchange = async () => {
      try {
        const file = input.files?.[0];
        if (!file) {
          resolve(null);
          return;
        }
        const data = options.readBinary ? await file.arrayBuffer() : undefined;
        const text = options.readText ? await file.text() : undefined;
        resolve({ data, path: file.name, text });
      } catch (error) {
        reject(error);
      }
    };
    // Resolve (rather than hang) when the dialog is dismissed without a pick;
    // `change` never fires on cancel, so without this the Promise never settles.
    input.addEventListener("cancel", () => resolve(null));
    input.click();
  });
}

export async function pickLocalPathWithFallback(
  _options: PickLocalPathOptions = {},
): Promise<string | null> {
  // Browsers cannot expose absolute filesystem paths, and Whitebox parameters
  // require a real path. Return null so callers surface the desktop-only
  // message rather than passing a non-resolvable bare file name.
  return null;
}

/**
 * Browsers cannot list or expose an absolute path for an arbitrary directory,
 * so there is no web equivalent of the native folder picker; this always
 * resolves to null (unsupported off-desktop).
 *
 * @returns null (unsupported in the web app).
 */
export async function pickLocalDirectory(): Promise<string | null> {
  return null;
}

export async function pickSavePathWithFallback(
  options: PickSavePathOptions,
): Promise<string | null> {
  const pickerWindow = window as BrowserFilePickerWindow;
  if (pickerWindow.showSaveFilePicker) {
    try {
      await pickerWindow.showSaveFilePicker({
        suggestedName: options.defaultName,
        types: options.browserTypes,
        excludeAcceptAllOption: false,
      });
    } catch (error) {
      if (isAbortError(error)) return null;
      console.warn("Browser save path picker failed", error);
    }
  }

  // The browser only exposes a leaf file name, never a real filesystem path,
  // so return null (matching pickLocalPathWithFallback) rather than handing a
  // non-resolvable name to a Whitebox path parameter.
  return null;
}

export async function openGeoJsonFile(): Promise<{
  data: FeatureCollection;
  path: string;
} | null> {
  console.warn("File dialog requires Tauri runtime");
  return null;
}

export async function openProjectFile(): Promise<{
  project: GeoIntProject;
  path: string;
} | null> {
  return openProjectFileBrowser();
}

/**
 * Thrown when a recent project is permanently gone (HTTP 404/410 or a local
 * file that no longer exists), signalling the caller that the entry can be
 * safely forgotten. Transient failures throw a plain `Error` instead so the
 * entry is preserved for a retry.
 */
export class RecentProjectGoneError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RecentProjectGoneError";
  }
}

// Refuse to buffer absurdly large responses into memory (25 MB).
const MAX_PROJECT_URL_BYTES = 25 * 1024 * 1024;

export async function openRecentProjectFile(
  path: string,
  signal?: AbortSignal,
): Promise<{
  project: GeoIntProject;
  path: string;
}> {
  if (isHttpUrl(path)) {
    const response = await fetch(path, {
      headers: { Accept: "application/json, text/plain;q=0.9, */*;q=0.8" },
      signal,
    });
    if (!response.ok) {
      const message = `Could not load project URL: HTTP ${response.status} ${response.statusText}`;
      if (response.status === 404 || response.status === 410) {
        throw new RecentProjectGoneError(message);
      }
      throw new Error(message);
    }

    // Only a present Content-Length lets us guard up front. `Number(null)` is
    // 0, which would silently pass for chunked/CDN responses that omit it.
    const contentLength = response.headers.get("content-length");
    if (contentLength !== null && Number(contentLength) > MAX_PROJECT_URL_BYTES) {
      throw new Error("Project file is too large to load (over 25 MB).");
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (/\bhtml\b/i.test(contentType)) {
      throw new Error(
        `Unexpected content type "${contentType}" - the URL does not appear to be a project file.`,
      );
    }

    return { project: parseProject(await response.text()), path };
  }

  throw new Error("Recent local projects can only be reopened in GeoInt Desktop.");
}

export async function saveProjectFile(
  content: string,
  defaultName?: string,
): Promise<string | null> {
  return saveProjectFileBrowser(content, defaultName);
}

/**
 * Save a project directly to an already-known local path without prompting.
 * The browser never has a writable filesystem path, so this always falls back
 * to the save dialog.
 */
export async function saveProjectFileToPath(content: string, path: string): Promise<string | null> {
  return saveProjectFile(content, path);
}

/**
 * Write text directly to a known local path without prompting. Unsupported in
 * the web app — the browser has no writable filesystem path — so callers must
 * fall back to a save dialog instead; the Python Editor's in-place Save uses
 * this and falls back to a save dialog otherwise.
 */
export async function writeTextFileToPath(_path: string, _content: string): Promise<void> {
  throw new Error("Saving directly to a local path requires GeoInt Desktop.");
}

export async function saveTextFileWithFallback(
  content: string,
  options: SaveTextFileOptions,
): Promise<string | null> {
  return saveTextFileBrowser(content, options);
}

export async function saveBinaryFileWithFallback(
  content: Uint8Array | Blob,
  options: SaveBinaryFileOptions,
): Promise<string | null> {
  return saveBinaryFileBrowser(content, options);
}

/** Browser fallback: pick a local GeoJSON file when not running in Tauri */
export function openGeoJsonFileBrowser(): Promise<{
  data: FeatureCollection;
  path: string;
} | null> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".geojson,.json";
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) {
        resolve(null);
        return;
      }
      const text = await file.text();
      resolve({
        data: await parseGeoJsonText(text),
        path: file.name,
      });
    };
    input.click();
  });
}

export async function openGeoJsonFileWithFallback(): Promise<{
  data: FeatureCollection;
  path: string;
} | null> {
  return openGeoJsonFileBrowser();
}

export async function openVectorFileWithFallback(options?: DuckDbVectorLoadOptions): Promise<{
  data: FeatureCollection;
  path: string;
} | null> {
  return openVectorFileBrowser(options);
}

export async function loadDroppedVectorFiles(
  droppedFiles: FileList | File[],
  options?: DuckDbVectorLoadOptions,
): Promise<LoadedLayer[]> {
  const droppedFileArray = Array.from(droppedFiles);
  const files = droppedFileArray.filter((file) => isVectorFileName(file.name));
  if (!files.length) return [];

  const filesByBaseName = new Map<string, File[]>();
  for (const file of droppedFileArray) {
    const baseName = pathWithoutExtension(file.name).toLowerCase();
    filesByBaseName.set(baseName, [...(filesByBaseName.get(baseName) ?? []), file]);
  }

  const layers: LoadedLayer[] = [];
  for (const file of files) {
    const extension = fileExtension(file.name);
    if (SHAPEFILE_SIDECAR_EXTENSIONS.includes(extension)) continue;

    if (extension === "gpx") {
      layers.push(...parseGpxTextLayers(await file.text(), file.name));
      continue;
    }

    if (extension === "kmz") {
      try {
        layers.push(...(await loadKmzLayers(await file.arrayBuffer(), file.name, options)));
      } catch (error) {
        if (isVectorLoadCancelled(error)) continue;
        throw error;
      }
      continue;
    }

    if (extension === "kml") {
      // Load the vector placemarks and the ground overlays independently so an
      // overlay-only KML still adds its overlays even when it has no readable
      // placemarks (which makes the vector load throw).
      const text = await file.text();
      const overlays = groundOverlaysFromKml(text, file.name);
      const models = options?.skipModels ? [] : await modelsFromKml(text, file.name);
      // Overlays go under the placemarks (added first), matching the KMZ path.
      layers.push(...overlays, ...models);
      try {
        // Only add a vector layer when it actually has features: the DuckDB
        // fallback for an overlay-only KML can return an empty collection, and
        // an empty vector layer alongside the overlay is just clutter.
        const vector = await loadBrowserVectorFile(file, [], options);
        if (vector.data.features.length > 0) layers.push(vector);
      } catch (error) {
        // Declining the oversized-vector prompt, or a genuine parse failure,
        // still leaves any ground overlays/models already added above (a real
        // non-cancellation failure with nothing to salvage is rethrown).
        // Cancellation is not surfaced; other failures are logged so they are
        // not fully invisible.
        if (!isVectorLoadCancelled(error)) {
          if (!overlays.length && !models.length) throw error;
          console.warn(
            `Loaded ground overlays/models from "${file.name}" but could not read its vector placemarks.`,
            error,
          );
        }
      }
      continue;
    }

    const siblingFiles =
      extension === "shp"
        ? await Promise.all(
            (filesByBaseName.get(pathWithoutExtension(file.name).toLowerCase()) ?? [])
              .filter((candidate) =>
                SHAPEFILE_SIDECAR_EXTENSIONS.includes(fileExtension(candidate.name)),
              )
              .map(fileToDuckDbVectorFile),
          )
        : [];
    try {
      layers.push(await loadBrowserVectorFile(file, siblingFiles, options));
    } catch (error) {
      // The user declined this oversized file: skip it without abandoning the
      // rest of the dropped batch.
      if (isVectorLoadCancelled(error)) continue;
      throw error;
    }
  }

  return layers;
}

export interface DroppedRaster {
  name: string;
  /**
   * The GeoTIFF/COG as a File. The raster control accepts a File directly and
   * manages its object URL, matching how the Add Raster panel loads local files.
   */
  source: File | string;
  /**
   * The absolute path the bytes were read from, when there is one (Tauri).
   * Recorded on the layer so a saved project can reload the raster; absent for
   * a browser drag-and-drop, which has no path.
   */
  path?: string;
}

function fileBaseName(path: string): string {
  return path.split(/[\\/]/).pop() || path;
}

/** Collect dropped browser File objects that are rasters the map can load. */
export function loadDroppedRasterFiles(droppedFiles: FileList | File[]): DroppedRaster[] {
  return Array.from(droppedFiles)
    .filter((file) => isRasterFileName(file.name))
    .map((file) => ({ name: file.name, source: file }));
}

/**
 * Open a combined "raster or image" picker for the Add Raster panel's browse
 * button: a `.tif`/`.tiff` pick passes through unchanged (the panel adds it as
 * a raster layer); a plain image (`.png`/`.jpg`/...) with a world-file sidecar
 * is instead added directly as a georeferenced `image` overlay — QGIS-style,
 * the same auto-detection the Raster Georeferencer's browse button uses —
 * and omitted from the returned list, since the raster panel can't render a
 * plain image at all.
 *
 * This picker's multi-select first pairs an image with a sidecar selected
 * alongside it,
 * same as dropping both together (see {@link loadDroppedWorldFileOverlays});
 * for anything still unpaired, it then offers to grant read access to that
 * image's folder (via {@link grantWorldFileFolderAccess}, Chromium-only) so a
 * single image pick can auto-find its `.pgw` on disk without selecting it too
 * — every pick through this panel is unambiguously meant to become a raster
 * layer (never an ordinary photo), so this is the one call site where that
 * prompt is always appropriate.
 *
 * An image with no resolvable world file either way is reported to the user
 * via `window.alert` (not just a console warning) — this picker cannot fall
 * back to manual GCP placement itself, unlike the Georeferencer dialog, so a
 * silent skip here would look like the pick just did nothing.
 *
 * @returns The raster picks the panel should still add itself, each with its
 * file and path.
 */
export async function pickRasterOrGeoreferencedImages(): Promise<
  { file: File | string; path: string }[]
> {
  const dialogExtensions = [...RASTER_DROP_EXTENSIONS, ...WORLD_FILE_IMAGE_EXTENSIONS];

  // A plain multi-select input. An image with no world file selected
  // alongside it falls back to a granted folder (see the doc comment above).
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = [...dialogExtensions, ...WORLD_FILE_SIDECAR_EXTENSIONS]
      .map((extension) => `.${extension}`)
      .join(",");
    input.onchange = () => {
      const files = input.files ? Array.from(input.files) : [];
      void (async () => {
        let { overlays, consumed, unresolvedImages } = await loadDroppedWorldFileOverlays(files);

        if (unresolvedImages.length > 0 && !hasGrantedWorldFileFolder() && isWorldFileFolderAccessSupported()) {
          const names = unresolvedImages.map((file) => file.name).join(", ");
          const wantsGrant = window.confirm(
            `${names} ${unresolvedImages.length === 1 ? "has" : "have"} no world file (.pgw) selected. ` +
              "Grant access to the folder it's in so GeoInt can find it automatically (this session only)?",
          );
          if (wantsGrant && (await grantWorldFileFolderAccess())) {
            const retry = await loadDroppedWorldFileOverlays(unresolvedImages);
            overlays = [...overlays, ...retry.overlays];
            consumed = new Set([...consumed, ...retry.consumed]);
            unresolvedImages = retry.unresolvedImages;
          }
        }

        for (const overlay of overlays) {
          useAppStore
            .getState()
            .addImageOverlayLayer(
              overlay.name,
              { url: overlay.url, coordinates: overlay.coordinates },
              { opacity: overlay.opacity, bounds: overlay.bounds },
            );
        }
        if (unresolvedImages.length > 0) {
          const names = unresolvedImages.map((file) => file.name).join(", ");
          window.alert(
            `Could not place ${names}: no matching .pgw/.wld world file was found. ` +
              "Select it alongside the image, or use the Raster Georeferencer to place it manually.",
          );
        }
        const rasterFiles = files.filter(
          (file) => !consumed.has(file) && !unresolvedImages.includes(file) && isRasterFileName(file.name),
        );
        resolve(rasterFiles.map((file) => ({ file, path: "" })));
      })();
    };
    input.addEventListener("cancel", () => resolve([]));
    input.click();
  });
}

/**
 * Open a multi-select image picker and read each pick into a browser `File`, so
 * the geotagged-photo importer reads EXIF and renders thumbnails the same way on
 * desktop (Tauri) and in the browser. Resolves to an empty array when the dialog
 * is cancelled.
 */
export async function pickImageFilesWithFallback(): Promise<File[]> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = "image/*";
    input.onchange = () => {
      resolve(input.files ? Array.from(input.files) : []);
    };
    // Resolve (rather than hang) when the dialog is dismissed without a pick.
    input.addEventListener("cancel", () => resolve([]));
    input.click();
  });
}

/**
 * Build a georeferenced `image` overlay from raw image bytes and a world
 * file's text, QGIS/GDAL-style. Returns null when the world file doesn't
 * parse, the image is over the inline-size limit, or the resulting corners
 * fall outside world bounds (a malformed/mismatched world file) — the caller
 * treats null as "no usable pairing" and leaves the image for the normal
 * photo/vector pipeline.
 */
export async function buildWorldFileOverlay(
  name: string,
  imageBytes: Uint8Array,
  worldFileText: string,
  options?: { transparentBlackBorder?: boolean },
): Promise<LoadedImageOverlay | null> {
  const affine = parseWorldFile(worldFileText);
  if (!affine) return null;
  if (imageBytes.length > MAX_OVERLAY_IMAGE_BYTES) {
    console.warn(
      `Skipping "${name}": its world-file image is ${Math.round(imageBytes.length / (1024 * 1024))} MB, over the ${Math.round(MAX_OVERLAY_IMAGE_BYTES / (1024 * 1024))} MB inline limit.`,
    );
    return null;
  }
  const mime = imageMimeFromName(name);
  let displayBytes = imageBytes;
  if (options?.transparentBlackBorder) {
    displayBytes = await transparentBlackBorder(imageBytes, mime);
  }
  const bitmap = await createImageBitmap(new Blob([displayBytes as BlobPart], { type: mime }));
  const { width, height } = bitmap;
  bitmap.close();
  const corners = imageCornersToMap(affine, width, height);
  const coordinates: [number, number][] = [corners.tl, corners.tr, corners.br, corners.bl];
  if (!cornersInRange(coordinates)) {
    console.warn(`Skipping "${name}": its world file placed the image outside world bounds.`);
    return null;
  }
  return {
    kind: "image-overlay",
    name: pathWithoutExtension(fileBaseName(name)),
    path: name,
    url: await bytesToDataUrl(displayBytes, mime),
    coordinates,
    bounds: cornersToBounds(coordinates),
    opacity: 1,
  };
}

/**
 * Compatibility cleanup for older change-run PNGs. Before valid-pixel alpha
 * was persisted, uncovered grid cells were opaque black RGB pixels. Only
 * black components connected to the image edge are cleared, so legitimate
 * dark pixels inside the satellite scene are retained.
 */
async function transparentBlackBorder(imageBytes: Uint8Array, mime: string): Promise<Uint8Array> {
  try {
    const bitmap = await createImageBitmap(new Blob([imageBytes as BlobPart], { type: mime }));
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    const context = canvas.getContext("2d");
    if (!context) {
      bitmap.close();
      return imageBytes;
    }
    context.drawImage(bitmap, 0, 0);
    bitmap.close();
    const image = context.getImageData(0, 0, canvas.width, canvas.height);
    const { data, width, height } = image;
    const seen = new Uint8Array(width * height);
    const queue = new Uint32Array(width * height);
    let head = 0;
    let tail = 0;
    let changed = false;
    const isBlack = (pixel: number) => {
      const offset = pixel * 4;
      return data[offset + 3] > 0 && data[offset] <= 2 && data[offset + 1] <= 2 && data[offset + 2] <= 2;
    };
    const enqueue = (x: number, y: number) => {
      if (x < 0 || y < 0 || x >= width || y >= height) return;
      const pixel = y * width + x;
      if (seen[pixel] || !isBlack(pixel)) return;
      seen[pixel] = 1;
      queue[tail++] = pixel;
    };
    for (let x = 0; x < width; x += 1) {
      enqueue(x, 0);
      enqueue(x, height - 1);
    }
    for (let y = 1; y < height - 1; y += 1) {
      enqueue(0, y);
      enqueue(width - 1, y);
    }
    while (head < tail) {
      const pixel = queue[head++];
      const x = pixel % width;
      const y = Math.floor(pixel / width);
      data[pixel * 4 + 3] = 0;
      changed = true;
      enqueue(x - 1, y);
      enqueue(x + 1, y);
      enqueue(x, y - 1);
      enqueue(x, y + 1);
    }
    if (!changed) return imageBytes;
    context.putImageData(image, 0, 0);
    const output = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
    return output ? new Uint8Array(await output.arrayBuffer()) : imageBytes;
  } catch {
    return imageBytes;
  }
}

/**
 * Open a single-image "browse for an image to georeference" dialog — a plain
 * `<input type="file">`. Resolves to null when the dialog is cancelled or the
 * pick can't be read.
 */
export async function pickImageForGeoreferencing(): Promise<{
  path: string | null;
  name: string;
  bytes: Uint8Array;
} | null> {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = "image/*";
    input.onchange = () => {
      const file = input.files?.[0];
      if (!file) {
        resolve(null);
        return;
      }
      void file
        .arrayBuffer()
        .then((buffer) => resolve({ path: null, name: file.name, bytes: new Uint8Array(buffer) }));
    };
    input.addEventListener("cancel", () => resolve(null));
    input.click();
  });
}

/**
 * Find image files among dropped browser `File`s that have a matching
 * world-file sidecar (`.pgw`/`.wld`/...) in the same drop, and turn each pair
 * into a georeferenced image overlay — the same thing QGIS does when you drag
 * in a `.png`/`.jpg` next to its world file, without any manual ground-control
 * point placement.
 *
 * Must run before the geotagged-photo importer (`loadDroppedPhotoFiles`),
 * which otherwise claims every `.png`/`.jpg` by extension regardless of
 * whether it has a world-file sidecar. Returns the resolved overlays plus the
 * set of files it consumed (both the image and its world file), so the caller
 * can exclude them from the rest of the drop pipeline.
 *
 * An eligible image with no sidecar in `droppedFiles` is not given up on
 * immediately: it is also tried against whatever folder the user has granted
 * read access to via {@link grantWorldFileFolderAccess} (see
 * `world-file-folder-access.ts`), so a single dropped/picked image can be
 * auto-paired with a `.pgw` sitting next to it on disk without having to
 * select both every time. Anything still unresolved after that comes back in
 * `unresolvedImages`, so the caller can offer to grant folder access (if not
 * granted yet) or otherwise tell the user plainly why the image was skipped,
 * instead of it silently doing nothing.
 */
export async function loadDroppedWorldFileOverlays(
  droppedFiles: File[],
): Promise<{ overlays: LoadedImageOverlay[]; consumed: Set<File>; unresolvedImages: File[] }> {
  const byBaseName = new Map<string, File[]>();
  for (const file of droppedFiles) {
    const baseName = pathWithoutExtension(file.name).toLowerCase();
    byBaseName.set(baseName, [...(byBaseName.get(baseName) ?? []), file]);
  }

  const overlays: LoadedImageOverlay[] = [];
  const consumed = new Set<File>();
  const unresolvedImages: File[] = [];
  for (const file of droppedFiles) {
    const extension = fileExtension(file.name);
    if (!isWorldFileEligibleImageExtension(extension)) continue;
    const baseName = pathWithoutExtension(file.name).toLowerCase();
    const candidates = worldFileExtensionCandidates(extension);
    const sibling = (byBaseName.get(baseName) ?? []).find(
      (candidate) => candidate !== file && candidates.includes(fileExtension(candidate.name)),
    );
    try {
      const worldFileText = sibling
        ? await sibling.text()
        : await findWorldFileInGrantedFolder(pathWithoutExtension(file.name), candidates);
      if (!worldFileText) {
        unresolvedImages.push(file);
        continue;
      }
      const overlay = await buildWorldFileOverlay(
        file.name,
        new Uint8Array(await file.arrayBuffer()),
        worldFileText,
      );
      if (overlay) {
        overlays.push(overlay);
        consumed.add(file);
        if (sibling) consumed.add(sibling);
      } else {
        unresolvedImages.push(file);
      }
    } catch (error) {
      console.warn(`Could not georeference "${file.name}" from its world file.`, error);
      unresolvedImages.push(file);
    }
  }
  return { overlays, consumed, unresolvedImages };
}

/**
 * Parse dropped browser `File`s that look like geotagged photos into a point
 * layer. Returns null when the drop contained no auto-importable image (so the
 * caller can fall through to the vector/raster pipeline). TIFF is intentionally
 * excluded here and handled as a raster instead.
 */
export async function loadDroppedPhotoFiles(
  droppedFiles: FileList | File[],
): Promise<GeotaggedPhotoResult | null> {
  const photos = Array.from(droppedFiles).filter((file) => isPhotoDropFileName(file.name));
  if (!photos.length) return null;
  const { loadGeotaggedPhotos } = await import("./geotagged-photos");
  return loadGeotaggedPhotos(photos);
}

/** Split a CSV/TSV header line into trimmed column names. */
export function parseCsvHeaderLine(line: string): string[] {
  const header = line.replace(/^﻿/, "").replace(/[\r\n]+$/, "");
  if (!header) return [];
  // Reuse the project's quote-aware delimited-text parser for each candidate
  // delimiter and keep the one that yields the most columns. The candidate set
  // is shared with the drag-and-drop loader so both detect the same formats
  // (comma, tab, semicolon, pipe). Quoting is respected, so a quoted field
  // containing the delimiter (e.g. "city,state") neither skews detection nor
  // splits the header.
  let best: string[] = [];
  for (const delimiter of DELIMITER_CANDIDATES) {
    try {
      const fields = parseDelimitedTextFields(header, delimiter).filter(
        (name) => name.trim().length > 0,
      );
      if (fields.length > best.length) best = fields;
    } catch {
      // No header row for this delimiter; try the next candidate.
    }
  }
  return best.map((name) => name.trim()).filter((name) => name.length > 0);
}

/**
 * Read the header column names of a CSV from a browser File or a desktop path.
 * Reads only the first line so large CSVs are not loaded into memory.
 */
export async function readCsvHeaderColumns(source: File | string): Promise<string[]> {
  try {
    if (typeof source !== "string") {
      // Browser File: decode just the leading slice that holds the header.
      const text = await source.slice(0, 65536).text();
      return parseCsvHeaderLine(text.split(/\r?\n/, 1)[0] ?? "");
    }
    // Browsers cannot read an arbitrary local path directly.
    return [];
  } catch (error) {
    console.warn("Could not read CSV header", error);
    return [];
  }
}
