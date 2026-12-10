// Leaflet divIcon builders for the map tools. Everything is inline-styled HTML with pointer-events
// disabled (except pins), sized to read on both the MAP and SAT basemaps in either theme.
import L from 'leaflet';
import { escapeHtml } from './toolUtils';

export const HALO = 'rgba(2, 6, 23, 0.6)';
const PLANE = 'M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z';
const FLAG = 'M5 2v20M5 3h13l-3 4.5L18 12H5';

export const divAt = (html, extra = {}) => L.divIcon({ className: '', html, iconSize: [0, 0], iconAnchor: [0, 0], ...extra });

function pillStyle(isDark, tone, accent) {
  if (tone === 'total') return `background:${accent};color:#fff;border:1px solid rgba(255,255,255,0.55);`;
  if (tone === 'name') return `background:${isDark ? 'rgba(88,28,135,0.92)' : 'rgba(250,245,255,0.97)'};color:${isDark ? '#f5d0fe' : '#6b21a8'};border:1px solid #c026d3;`;
  return `background:${isDark ? 'rgba(8,13,32,0.88)' : 'rgba(255,255,255,0.94)'};color:${isDark ? '#e2e8f0' : '#0f172a'};`
    + `border:1px solid ${isDark ? 'rgba(148,163,184,0.35)' : 'rgba(15,23,42,0.25)'};`;
}

/** One compact single-line pill (no wrapping). */
export function pill(text, { isDark, tone = 'default', accent = '#0ea5e9', extra = '' } = {}) {
  return `<div style="display:inline-block;white-space:nowrap;pointer-events:none;padding:1px 6px;border-radius:999px;`
    + `font:600 9px/14px ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:0.02em;`
    + `box-shadow:0 1px 4px rgba(0,0,0,0.4);${pillStyle(isDark, tone, accent)}${extra}">${escapeHtml(text)}</div>`;
}

/** A pill centred on the anchor point and shifted by (dx, dy) px. */
export function centredPill(text, dx, dy, opts) {
  return `<div style="position:absolute;left:${dx.toFixed(1)}px;top:${dy.toFixed(1)}px;transform:translate(-50%,-50%);pointer-events:none">${pill(text, opts)}</div>`;
}

/** Column of pills beside a vertex; side 'left' right-aligns the stack against the vertex. */
export function stackHtml(items, side = 'right') {
  if (!items.length) return '';
  const pos = side === 'left' ? 'right:14px;align-items:flex-end;' : 'left:14px;align-items:flex-start;';
  return `<div style="position:absolute;${pos}top:-9px;display:flex;flex-direction:column;gap:2px;pointer-events:none">${items.join('')}</div>`;
}

const circle = (size, inner, style) => `<div style="position:absolute;left:${-size / 2}px;top:${-size / 2}px;width:${size}px;height:${size}px;`
  + `border-radius:50%;display:flex;align-items:center;justify-content:center;pointer-events:none;`
  + `box-shadow:0 0 0 2px ${HALO},0 2px 6px rgba(0,0,0,0.5);${style}">${inner}</div>`;

const planeSvg = (color, size = 12) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${color}"><path d="${PLANE}"/></svg>`;
const flagSvg = (size = 11) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="#fff" stroke="#fff" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"><path d="${FLAG}"/></svg>`;
const num = (t, color, size = 9) => `<span style="font:800 ${size}px/1 ui-monospace,monospace;color:${color}">${escapeHtml(t)}</span>`;

/** kind: 'start' | 'mid' | 'end'. snapped: show a plane glyph (the point sits on an aircraft). */
export function vertexIcon({ kind, n, color, snapped }) {
  if (kind === 'start') {
    return divAt(circle(20, snapped ? planeSvg('#fff') : num(n, '#fff', 10), 'background:#22c55e;border:2px solid #fff;'));
  }
  if (kind === 'end') {
    return divAt(circle(20, snapped ? planeSvg('#fff') : flagSvg(), 'background:#f43f5e;border:2px solid #fff;'));
  }
  return divAt(circle(18, snapped ? planeSvg(color, 11) : num(n, color), `background:#fff;border:3px solid ${color};`));
}

export function arrowIcon(bearing, color) {
  return divAt(`<div style="position:absolute;left:-8px;top:-8px;width:16px;height:16px;transform:rotate(${bearing.toFixed(1)}deg);pointer-events:none">`
    + `<svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 1.5 L13.5 13 L8 10 L2.5 13 Z" fill="${color}" stroke="${HALO}" stroke-width="1.2" stroke-linejoin="round"/></svg></div>`);
}

export function squareIcon({ color, highlight, size = 10 }) {
  const s = highlight ? size + 6 : size;
  const glow = highlight ? ',0 0 0 4px rgba(34,197,94,0.35)' : '';
  return divAt(`<div style="position:absolute;left:${-s / 2}px;top:${-s / 2}px;width:${s}px;height:${s}px;pointer-events:none;`
    + `background:${highlight ? '#22c55e' : color};border:2px solid #fff;border-radius:2px;box-shadow:0 0 0 1px ${HALO},0 2px 4px rgba(0,0,0,0.5)${glow}"></div>`);
}

/** Teardrop pin, tip at the anchor. name pill sits beside it. */
export function pinIcon({ n, name, isDark }) {
  const label = name ? `<div style="position:absolute;left:30px;top:4px;pointer-events:none">${pill(name.length > 28 ? `${name.slice(0, 27)}…` : name, { isDark, tone: 'name' })}</div>` : '';
  return L.divIcon({
    className: 'adsb-pin-marker', iconSize: [28, 36], iconAnchor: [14, 36], popupAnchor: [0, -32],
    html: `<div style="position:relative;width:28px;height:36px;cursor:grab"><svg width="28" height="36" viewBox="0 0 28 36" style="filter:drop-shadow(0 2px 3px rgba(0,0,0,0.55))">`
      + `<path d="M14 35C14 35 2 21.5 2 13.5a12 12 0 0 1 24 0C26 21.5 14 35 14 35z" fill="#c026d3" stroke="#fff" stroke-width="2"/>`
      + `<circle cx="14" cy="13.5" r="7" fill="#fff"/></svg>`
      + `<div style="position:absolute;left:0;top:7px;width:28px;text-align:center;font:800 9px/13px ui-monospace,monospace;color:#86198f">${n}</div>${label}</div>`,
  });
}
