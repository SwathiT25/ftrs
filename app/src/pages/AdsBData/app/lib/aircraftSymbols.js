/**
 * Aircraft symbols for the ADS-B map: one silhouette per kind of aircraft so analysts can tell them apart at a glance.
 *
 * Colour is NOT decided here. The map keeps its existing red / amber / green logic (getFlightCategoryColor); a symbol
 * is just the shape that gets that colour. Every glyph is drawn in a 24x24 box, nose pointing up (heading 0), and is
 * rotated by the aircraft's heading by the renderers.
 */

export const SYMBOL_LABELS = {
  plane: 'Airliner / other',
  heli: 'Helicopter',
  fighter: 'Fighter / attack',
  transport: 'Military transport',
  tanker: 'Tanker',
  isr: 'ISR / AWACS',
  trainer: 'Trainer',
  uav: 'UAV / drone',
  bizjet: 'Business jet',
  light: 'Light aircraft',
};

// The original glyph, kept byte-for-byte so ordinary traffic looks exactly as before.
const PLANE = 'M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z';

const HELI_ROTOR = 'M2 10.4h20v1.2H2z M11.4 1h1.2v20h-1.2z';
const HELI_BODY = 'M12 6.6c2 0 3.4 1.7 3.4 3.8 0 1.6-.6 2.9-1.6 3.7V18h-3.6v-3.9c-1-.8-1.6-2.1-1.6-3.7 0-2.1 1.4-3.8 3.4-3.8z M11.3 17h1.4v5h-1.4z M9.6 21h4.8v1.1H9.6z';

export const SYMBOL_PATHS = {
  plane: PLANE,
  // body + tail, then the rotor cross (static form, used on the bulk canvas)
  heli: `${HELI_BODY} ${HELI_ROTOR}`,
  fighter: 'M12 1l1.7 7.2L22.5 16.8v1.9l-8.7-2.3L13.3 20.4l2.2 1.6v1.6L12 22.7l-3.5.9V22l2.2-1.6-.5-4-8.7 2.3v-1.9L10.3 8.2z',
  transport: 'M12 1.6c1 0 1.7.9 1.7 2.2V9l9 3.4v2.3l-9-1.5v4.5l2.4 1.9v2.2L12 21.1l-4.1 1v-2.2l2.4-1.9v-4.5l-9 1.5v-2.3l9-3.4V3.8c0-1.3.7-2.2 1.7-2.2z M4.6 11.7h2v2.6h-2z M17.4 11.7h2v2.6h-2z',
  tanker: 'M12 1.6c1 0 1.7.9 1.7 2.2V9l9 3.4v2.3l-9-1.5v4.5l2.4 1.9v2.2L12 21.1l-4.1 1v-2.2l2.4-1.9v-4.5l-9 1.5v-2.3l9-3.4V3.8c0-1.3.7-2.2 1.7-2.2z M11.4 21.6h1.2v2.2h-1.2z M4.2 14.6h1.6v2H4.2z M18.2 14.6h1.6v2h-1.6z',
  isr: `${PLANE} M12 7.3a2.6 2.6 0 1 0 0 5.2 2.6 2.6 0 0 0 0-5.2z`,
  trainer: 'M12 2c.8 0 1.2.7 1.2 1.7V9l6 3.5v1.7l-6-1.6v4.5l1.6 1.3V20l-2.8-.7-2.8.7v-1.6l1.6-1.3v-4.5l-6 1.6v-1.7L10.8 9V3.7c0-1 .4-1.7 1.2-1.7z',
  uav: 'M12 3.5c.5 0 .8.6.8 1.4V10l10.2 1.2v1.3L12.8 12.9V19l2.4 2v1.2L12 21.6l-3.2.6V21l2.4-2v-6.1L1 12.5v-1.3L11.2 10V4.9c0-.8.3-1.4.8-1.4z',
  bizjet: 'M12 2c.7 0 1.1.7 1.1 1.8v5.6l6.4 4.4v1.8l-6.4-2v3.2l2 1.8v1.4l-3.1-.8-3.1.8v-1.4l2-1.8v-3.2l-6.4 2v-1.8l6.4-4.4V3.8C10.9 2.7 11.3 2 12 2z',
  light: 'M12 3c.6 0 1 .6 1 1.4V9h9.5v2.2H13V17l2.2 1.6V21l-3.2-.8-3.2.8v-2.4L11 17v-5.8H1.5V9H11V4.4c0-.8.4-1.4 1-1.4z',
};

const HELI_TYPES = new Set([
  'R44', 'R22', 'R66', 'EC35', 'EC45', 'EC55', 'EC30', 'EC20', 'H135', 'H145', 'H160', 'H125', 'H225', 'AS50', 'AS55', 'AS32', 'AS65', 'AS35',
  'B06', 'B407', 'B412', 'B429', 'B212', 'B206', 'B505', 'UH1', 'UH60', 'H60', 'S70', 'S76', 'S92', 'S61', 'CH47', 'H47', 'CH53', 'H53', 'AH64', 'H64',
  'AH1', 'A109', 'A119', 'A139', 'A169', 'A189', 'AW139', 'AW169', 'AW189', 'AW101', 'EH10', 'MD50', 'MD52', 'MD60', 'BK17', 'BO05', 'MI8', 'MI17',
  'MI24', 'MI26', 'MI28', 'KA52', 'KA27', 'NH90', 'EC25', 'EC72', 'EC75', 'TIGR', 'LYNX', 'GAZL', 'H269', 'SH60', 'MH60', 'HH60', 'CH7A', 'OH58', 'UH72',
]);
const FIGHTER_TYPES = new Set(['F15', 'F16', 'F18', 'F22', 'F35', 'F35A', 'F35B', 'F35C', 'F117', 'EUFI', 'GRIF', 'RFAL', 'SU27', 'SU30', 'SU35', 'MIG29', 'MIG31', 'J10', 'M2000', 'TORNA', 'TOR', 'JF17', 'SB39', 'AMX', 'A10']);
const TANKER_TYPES = new Set(['KC46', 'KC135', 'K35R', 'KC10', 'MRTT', 'IL78']);
const ISR_TYPES = new Set(['P8', 'P3', 'E3TF', 'E8', 'E7', 'E737', 'RC135', 'U2', 'EP3', 'NIMROD']);
const TRANSPORT_TYPES = new Set(['A400', 'C17', 'C130', 'C30J', 'C27J', 'C5M', 'C5', 'IL76', 'AN12', 'AN26', 'AN72', 'AN124', 'AN32', 'C2', 'V22', 'C160', 'C30', 'CN35', 'Y20']);
const TRAINER_TYPES = new Set(['L39', 'AJET', 'PC21', 'PC7', 'PC9', 'TEX2', 'T45', 'T6', 'HAWK', 'L159', 'MB339', 'MB326', 'M339', 'T38', 'T28', 'SB05', 'TUCA', 'G115', 'ALPHAJET']);
const UAV_TYPES = new Set(['Q9', 'MQ9', 'MQ1', 'RQ4', 'TB2', 'HRON', 'HERM']);
const BIZ_TYPES = new Set(['GLF4', 'GLF5', 'GLF6', 'GLEX', 'G280', 'C56X', 'C680', 'C750', 'C25A', 'C25B', 'E55P', 'E50P', 'CL30', 'CL35', 'CL60', 'FA7X', 'FA8X', 'FA50', 'FA20', 'PC24', 'LJ45', 'LJ60', 'H25B', 'HDJT']);
const LIGHT_TYPES = new Set(['C172', 'C182', 'C206', 'C208', 'PA28', 'PA34', 'PA46', 'SR22', 'DA40', 'DA42', 'BE20', 'BE35', 'BE58', 'PC12', 'TBM8', 'TBM9']);

const s = (v) => String(v ?? '').toLowerCase();

/** Which symbol a flight gets. Uses only fields already on the flight; unknown aircraft keep the original glyph. */
export function symbolClassOf(flight) {
  if (!flight) return 'plane';
  const raw = flight.raw || {};
  const sub = s(raw.aircraft_subcategory || flight.aircraft_subcategory);
  const typ = s(raw.aircraft_type || flight.type);
  const cat = s(raw.aircraft_category || flight.aircraft_category);
  const model = s(raw.aircraft_model || flight.aircraft_model);
  const tc = String(raw.icao_type_code || flight.icao_type_code || raw.aircraft_code || '').trim().toUpperCase();

  if (sub.includes('helicopter') || sub.includes('rotor') || typ.includes('helicopter') || model.includes('helicopter') || HELI_TYPES.has(tc)) return 'heli';
  if (cat === 'uav' || typ === 'uav' || typ.includes('uav') || sub.includes('uav') || sub.includes('drone') || sub.includes('hale') || UAV_TYPES.has(tc)) return 'uav';
  if (sub.includes('fighter') || sub.includes('attack') || sub.includes('interceptor') || FIGHTER_TYPES.has(tc)) return 'fighter';
  if (sub.includes('tanker') || sub.includes('refuel') || TANKER_TYPES.has(tc)) return 'tanker';
  if (sub.includes('isr') || sub.includes('awacs') || sub.includes('reconnaissance') || sub.includes('surveillance') || sub.includes('patrol') || ISR_TYPES.has(tc)) return 'isr';
  if (sub.includes('transport') || sub.includes('airlift') || TRANSPORT_TYPES.has(tc)) return 'transport';
  if (sub.includes('trainer') || TRAINER_TYPES.has(tc)) return 'trainer';
  if (sub.includes('business') || BIZ_TYPES.has(tc)) return 'bizjet';
  if (sub.includes('piston') || sub.includes('general aviation') || sub.includes('light') || LIGHT_TYPES.has(tc)) return 'light';
  return 'plane';
}

const path2dCache = new Map();
/** Path2D for the bulk canvas renderer (cached per class). */
export function symbolPath2D(cls) {
  const key = SYMBOL_PATHS[cls] ? cls : 'plane';
  let p = path2dCache.get(key);
  if (!p) { p = new Path2D(SYMBOL_PATHS[key]); path2dCache.set(key, p); }
  return p;
}

let stylesAdded = false;
function ensureStyles() {
  if (stylesAdded || typeof document === 'undefined') return;
  stylesAdded = true;
  const st = document.createElement('style');
  st.textContent = '@keyframes ac-rotor-spin{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}';
  document.head.appendChild(st);
}

/**
 * Inline SVG for DOM markers, the legend and the photo fallback. A helicopter's rotor spins when `animate` is set
 * (only used for the individual DOM markers - the bulk canvas draws a static rotor).
 */
export function symbolSvg(cls, color, size, { animate = false, stroke = '' } = {}) {
  const key = SYMBOL_PATHS[cls] ? cls : 'plane';
  const st = stroke ? ` stroke="${stroke}" stroke-width="1"` : '';
  if (key === 'heli' && animate) {
    ensureStyles();
    return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${color}"${st}>`
      + `<path d="${HELI_BODY}"/><g style="transform-origin:12px 11px;animation:ac-rotor-spin 0.35s linear infinite"><path d="${HELI_ROTOR}"/></g></svg>`;
  }
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${color}"${st}><path d="${SYMBOL_PATHS[key]}"/></svg>`;
}
