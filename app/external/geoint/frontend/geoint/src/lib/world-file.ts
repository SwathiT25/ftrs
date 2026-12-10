/**
 * World-file (`.pgw`/`.jgw`/`.gfw`/`.bpw`/`.wld`) sidecar georeferencing,
 * matching the convention QGIS and GDAL use for a plain image with no
 * embedded georeferencing of its own: a small text file, dropped alongside
 * the image, encoding a six-parameter affine transform from pixel space to
 * map coordinates.
 *
 * Pure and DOM-free (no image decoding here) so it can be unit tested under
 * `node --test`, mirroring `prj-sidecar.ts`. The caller (`file-io.ts`) reads
 * the image's pixel dimensions and turns the result into a map overlay.
 */

import type { Affine } from "./georeference";

/**
 * Format-specific world-file extensions QGIS/GDAL recognize (lowercased, no
 * dot), keyed by the paired image extension. The format-agnostic `.wld` is
 * always checked too, via {@link worldFileExtensionCandidates}.
 *
 * GeoTIFF is deliberately excluded: it is expected to carry its own embedded
 * georeferencing (or a `.tfw`, which GDAL reads directly) and is handled by
 * the native GeoTIFF/COG raster path instead of this image-overlay path.
 */
const WORLD_FILE_EXTENSIONS_BY_IMAGE: Record<string, string[]> = {
  png: ["pgw", "pnw"],
  jpg: ["jgw", "jpw", "jpegw"],
  jpeg: ["jgw", "jpw", "jpegw"],
  gif: ["gfw", "giw"],
  bmp: ["bpw", "bmw"],
};

/** Whether `extension` (lowercased, no dot) is an image format this module
 * can pair with a world file. */
export function isWorldFileEligibleImageExtension(extension: string): boolean {
  return extension.toLowerCase() in WORLD_FILE_EXTENSIONS_BY_IMAGE;
}

/** Every image extension this module can pair with a world file (for a file
 * picker's extension filter). */
export const WORLD_FILE_IMAGE_EXTENSIONS: readonly string[] = Object.keys(
  WORLD_FILE_EXTENSIONS_BY_IMAGE,
);

/**
 * Sidecar extensions (lowercased, no dot) that could georeference an image of
 * `imageExtension`: the format-specific ones first, then the generic `.wld`.
 */
export function worldFileExtensionCandidates(imageExtension: string): string[] {
  const specific = WORLD_FILE_EXTENSIONS_BY_IMAGE[imageExtension.toLowerCase()] ?? [];
  return [...specific, "wld"];
}

/** Every sidecar extension this module recognizes, across all image formats
 * (for excluding a lone world file from the generic vector-file loader). */
export const WORLD_FILE_SIDECAR_EXTENSIONS: readonly string[] = [
  ...new Set(Object.values(WORLD_FILE_EXTENSIONS_BY_IMAGE).flat().concat("wld")),
];

/**
 * Parse a world file's six numbers into an {@link Affine} usable with
 * `imageCornersToMap` (`georeference.ts`).
 *
 * A world file's standard line order is `A, D, B, E, C, F`, where
 * `X = A·px + B·py + C` and `Y = D·px + E·py + F`. Crucially, `(C, F)` is the
 * map coordinate of the *center* of pixel `(0, 0)`, not its top-left corner —
 * `imageCornersToMap` expects a corner-based transform (pixel `(0, 0)` is the
 * image's top-left corner), so the translation is shifted by half a pixel
 * (`C - 0.5·A - 0.5·B`, `F - 0.5·D - 0.5·E`). This is the same correction GDAL
 * applies when it derives a geotransform from a world file; skipping it would
 * put every corner off by half a pixel (most visible on a rotated image).
 *
 * Returns null when the text isn't exactly six finite numbers, or the linear
 * part is (near-)singular — a genuinely degenerate transform.
 */
export function parseWorldFile(text: string): Affine | null {
  const values = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
    .map(Number);
  if (values.length !== 6 || !values.every(Number.isFinite)) return null;
  const [a, d, b, e, c, f] = values;
  // Determinant of the 2x2 linear part [[a, b], [d, e]]; near-zero means the
  // transform collapses the image to a line or point.
  if (Math.abs(a * e - b * d) < 1e-15) return null;
  return { a, b, c: c - 0.5 * a - 0.5 * b, d, e, f: f - 0.5 * d - 0.5 * e };
}
