// Severity tier -> colour, shared by every S2 Grid panel that renders a tier ("red"/"yellow"/
// "green") as a swatch: the map (dots/cells), the left panel (event-list dots, legend swatches),
// the metrics panel (severity tiles), and the metrics charts. Previously duplicated
// independently in each of those files -- centralised here so the four copies can't drift.
//
// The colour a tier maps to never depends on which severity formula produced that tier label
// (?color_mode=goldstein|weighted, see s2grid_backend/service.py's SEV_EXPR_BY_MODE) -- only the
// backend decides *which* label an event gets; this module only ever maps a label to a hex.
// Hexes match the standalone UI's --green/--yellow/--red exactly (style.css), validated there
// for CVD-safe contrast against the map's dark surface.
export const TIER_COLOR = {
  green: '#2ea86a',
  yellow: '#e3b23c',
  red: '#e0483c',
}

// Last-resort cuts for a view whose /meta has not landed (or an old backend that sends none): the same defaults
// the backend uses for the weighted score, so a missing meta never invents a second calibration.
export const FALLBACK_TIERS = { yellow: 0.34, red: 0.67 }
