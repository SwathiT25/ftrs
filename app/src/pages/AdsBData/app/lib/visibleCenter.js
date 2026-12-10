// Horizontal shift (px) to apply to a map target so it lands in the centre of the part of the
// map not covered by the right-hand overlay. Clamped to 60% of the map width (narrow screens).
export function visibleCenterOffset(mapWidth, overlay) {
  const w = Number(mapWidth), o = Number(overlay);
  if (!Number.isFinite(w) || w <= 0 || !Number.isFinite(o) || o <= 0) return 0;
  return Math.min(o, w * 0.6) / 2;
}
