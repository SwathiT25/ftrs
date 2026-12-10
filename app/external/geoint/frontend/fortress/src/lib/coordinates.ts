/** Parse a single coordinate token in DD, DDM, or DMS format. Returns decimal degrees or throws. */
function _parseSingleCoord(token: string): number {
  const t = token.trim()
    .replace(/º/g, "°")
    .replace(/′/g, "'")
    .replace(/″/g, '"')
    .replace(/\u2019/g, "'");  // right single quote

  // Plain decimal — fast path
  const plain = Number(t.replace(/°\s*[NSEWnsew]?\s*$/, "").trim());
  if (Number.isFinite(plain) && !/[°'"'NSEW]/i.test(t.replace(/[0-9.\-+eE]/g, ""))) {
    return plain;
  }

  // DMS: 40° 42' 46.5" N   or   DDM: 40° 42.767' N   or   bare degrees: 40° N
  const dmsRe = /^([+-]?\d+(?:\.\d+)?)\s*°\s*(?:(\d+(?:\.\d+)?)\s*['′]\s*(?:(\d+(?:\.\d+)?)\s*["″]\s*)?)?([NSEWnsew])?$/;
  const m = dmsRe.exec(t);
  if (!m) {
    // Last attempt: plain decimal with optional hemisphere suffix  e.g. "40.7127 N"
    const simpleRe = /^([+-]?\d+(?:\.\d+)?)\s*([NSEWnsew])$/;
    const sm = simpleRe.exec(t);
    if (sm) {
      const deg = parseFloat(sm[1]);
      const hem = sm[2].toUpperCase();
      return (hem === "S" || hem === "W") ? -Math.abs(deg) : Math.abs(deg);
    }
    throw new Error(`Cannot parse coordinate "${token}"`);
  }

  const deg = parseFloat(m[1]);
  const min = parseFloat(m[2] ?? "0");
  const sec = parseFloat(m[3] ?? "0");
  const hem = (m[4] ?? "").toUpperCase();

  // DDM validation: fractional minutes must not coexist with seconds
  if (min !== Math.floor(min) && sec !== 0) {
    throw new Error(`Use DDM (decimal minutes) OR DMS (deg/min/sec), not both in "${token}"`);
  }
  if (min >= 60 || sec >= 60) throw new Error(`Minutes/seconds must be < 60 in "${token}"`);
  if (hem && !["N", "S", "E", "W"].includes(hem)) throw new Error(`Unknown hemisphere "${hem}"`);

  const sign = (deg < 0 || hem === "S" || hem === "W") ? -1 : 1;
  return sign * (Math.abs(deg) + min / 60 + sec / 3600);
}

/**
 * Parse a coordinate pair in **any** of the three standard formats and return Decimal Degrees.
 *
 * Accepted formats:
 *   - DD   `34.65, 78.59`  or  `34.65 78.59`
 *   - DMS  `34° 38′ 46″ N, 78° 35′ 24″ E`
 *   - DDM  `34° 38.767′ N, 78° 35.4′ E`
 *
 * Mixed formats in the same pair are supported (e.g. DD lat + DMS lon).
 * Separators: comma, semicolon, or whitespace.
 * Always returns `{ lat, lon }` in decimal degrees, or `{ error: string }`.
 */
export function parseCoordinatesFull(text: string): { lat: number; lon: number } | { error: string } {
  const raw = text.trim()
    .replace(/º/g, "°")
    .replace(/′/g, "'")
    .replace(/″/g, '"');

  // Split on comma/semicolon OR on whitespace that is not inside a DMS token.
  // Strategy: split on top-level commas/semicolons first; if that gives 2 parts use them,
  // else split on the first whitespace not preceded by °/'/"
  let parts: string[] = raw.split(/[,;]/).map((p) => p.trim()).filter(Boolean);
  if (parts.length !== 2) {
    // Try splitting on whitespace between two numeric/DMS blobs
    // A DMS token may contain internal spaces (e.g. "40° 42' 46\" N"), so we
    // split on the boundary between a hemisphere letter / digit and the next digit.
    const wsMatch = raw.match(
      /^(.+?[NSns])\s+(.+)$|^(.+?[EWew])\s+(.+)$|^([\d.+\-]+)\s+([\d.+\-].*)$/
    );
    if (wsMatch) {
      parts = [wsMatch[1] ?? wsMatch[3] ?? wsMatch[5], wsMatch[2] ?? wsMatch[4] ?? wsMatch[6]].filter(Boolean);
    }
  }
  if (parts.length !== 2) return { error: "Enter latitude and longitude separated by a comma, e.g. 34.65, 78.59" };

  try {
    const lat = _parseSingleCoord(parts[0]);
    const lon = _parseSingleCoord(parts[1]);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return { error: "Coordinates must be finite numbers" };
    if (lat < -90 || lat > 90) return { error: "Latitude must be between -90 and 90 (latitude comes first)" };
    if (lon < -180 || lon > 180) return { error: "Longitude must be between -180 and 180" };
    return { lat, lon };
  } catch (e) {
    return { error: (e as Error).message ?? "Invalid coordinates" };
  }
}

/** "34.65, 78.59" (also "34.65 78.59" or "34.65;78.59") -> [lat, lon], or an explanation of what is wrong.
 * @deprecated Use `parseCoordinatesFull` which also accepts DMS and DDM formats.
 */
export function parseCoordinates(text: string): { lat: number; lon: number } | { error: string } {
  return parseCoordinatesFull(text);
}


export interface CoordinateLine { line: number; name: string; lat: number; lon: number; radius_m: number; error?: undefined }
export interface CoordinateLineError { line: number; error: string; text: string }

/**
 * One scan target per line: `Name, lat, lon` or `Name, lat, lon, radius_m` (a bare `lat, lon` is named "Point N").
 * Separators: comma, semicolon or tab. Blank lines are skipped.
 * Lat/lon may be in any format: DD, DDM, or DMS (e.g. `34° 38′ 46″ N`).
 */
export function parseCoordinateLines(text: string): { rows: CoordinateLine[]; errors: CoordinateLineError[] } {
  const rows: CoordinateLine[] = [];
  const errors: CoordinateLineError[] = [];
  const names = new Set<string>();

  // A DMS/DDM token may contain internal spaces, so we cannot blindly split on whitespace.
  // Strategy: split each line on semicolons and tabs first; then on commas that are NOT
  // inside a DMS expression (i.e. commas not surrounded by digit-like chars on both sides).
  const splitLine = (raw: string): string[] => {
    // Split on semicolons/tabs first
    if (/[;\t]/.test(raw)) return raw.split(/[;\t]+/).map((p) => p.trim()).filter(Boolean);
    // Split on commas
    return raw.split(/,/).map((p) => p.trim()).filter(Boolean);
  };

  const isCoordToken = (str: string) => {
    const s = str.trim();
    if (Number.isFinite(Number(s))) return true;
    return /^[+-]?\d/.test(s) && (/[°'"′″]|(?:\s*[NSEWnsew]$)/i.test(s) || Number.isFinite(Number(s.split(/\s+/)[0])));
  };

  text.split(/\r?\n/).forEach((raw, index) => {
    const line = index + 1;
    const trimmed = raw.trim();
    if (!trimmed) return;
    const fail = (error: string) => errors.push({ line, error, text: trimmed });

    let parts = splitLine(trimmed);
    const allNumbers = (items: string[]) => items.length > 0 && items.every((p) => p !== "" && Number.isFinite(Number(p)));
    if (parts.length === 1 && allNumbers(parts[0].split(/\s+/))) {
      parts = parts[0].split(/\s+/);
    }

    // Detect if first part is a name (not a coordinate token)
    let name = "";
    let coordParts = parts;
    if (parts.length > 0 && !isCoordToken(parts[0])) {
      name = parts[0];
      coordParts = parts.slice(1);
    }

    // coordParts might be ["34.5 78.2"] or ["34.5 78.2 1500"]
    if (coordParts.length === 1 && allNumbers(coordParts[0].split(/\s+/))) {
      coordParts = coordParts[0].split(/\s+/);
    }

    if (coordParts.length < 2 || coordParts.length > 3) {
      return fail("Use: name, latitude, longitude (optional: radius in metres)");
    }

    const point = parseCoordinatesFull(`${coordParts[0]}, ${coordParts[1]}`);
    if ("error" in point) return fail(point.error);

    const radius = coordParts.length === 3 ? Number(coordParts[2]) : 3000;
    if (!Number.isFinite(radius) || radius < 100 || radius > 100000) return fail("Radius must be between 100 and 100000 metres");
    if (!name) name = `Point ${rows.length + 1}`;
    if (name.length < 2) return fail("The name needs at least 2 characters");
    const key = name.toLowerCase();
    if (names.has(key)) return fail(`"${name}" appears twice`);
    names.add(key);
    rows.push({ line, name, lat: point.lat, lon: point.lon, radius_m: radius });
  });
  return { rows, errors };
}
