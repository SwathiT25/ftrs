/** S2 level of a cell token (hex, trailing zeros trimmed): the lowest set bit (the sentinel) of the 64-bit id sits at 2 * (30 - level). */
export function s2TokenLevel(token) {
  if (typeof token !== 'string' || !/^[0-9a-f]{1,16}$/i.test(token)) return null
  const id = BigInt(`0x${token.padEnd(16, '0')}`)
  if (id === 0n) return null
  let low = 0
  while (((id >> BigInt(low)) & 1n) === 0n) low += 1
  const level = 30 - low / 2
  return Number.isInteger(level) && level >= 0 && level <= 30 ? level : null
}

/** The map zoom whose grid is the cell's level (the map's levels equal the zoom from 5 up); 10 when unknown or coarser. */
export function zoomForLevel(level) {
  return Number.isInteger(level) && level >= 5 && level <= 15 ? level : 10
}

/** The cell (`{token, poly: [[lat, lon], ...]}`) whose polygon holds the point, or null. Cells are small and convex, so a
 * plain ray cast does; longitudes are compared on the point's side of the antimeridian. */
export function cellContaining(cells, lat, lon) {
  const near = v => { let d = v - lon; while (d > 180) d -= 360; while (d < -180) d += 360; return lon + d }
  for (const cell of cells || []) {
    const poly = cell?.poly
    if (!Array.isArray(poly) || poly.length < 3) continue
    let inside = false
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const yi = poly[i][0], xi = near(poly[i][1]), yj = poly[j][0], xj = near(poly[j][1])
      if ((yi > lat) !== (yj > lat) && lon < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside
    }
    if (inside) return cell
  }
  return null
}
