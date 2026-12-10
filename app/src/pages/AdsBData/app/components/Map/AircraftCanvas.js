/**
 * AircraftCanvas.js -- draws the ordinary (non-selected, non-watchlist, non-anomalous) aircraft
 * on ONE canvas instead of one DOM marker each, and does hover/click hit-testing for them.
 *
 * Positioning follows Leaflet's own canvas renderer: the canvas lives in a map pane, is larger
 * than the viewport by PAD on each side, and is placed with L.DomUtil.setPosition at the layer
 * point of its top-left corner. While panning it moves with the pane for free; it is redrawn
 * on moveend/zoomend/viewreset/resize, and during a move only when the view has drifted close
 * to the edge of the padded area. Redraws are coalesced to one per animation frame.
 */
import L from 'leaflet';
import { symbolClassOf, symbolPath2D } from '../../lib/aircraftSymbols';
import { attachPhoto } from '../../lib/aircraftPhoto';
import { wrapLonNear } from '../../lib/mapWrap';

const ICON = 22;                      // ICON_NORMAL box
const GLYPH = Math.round(ICON * 0.75); // same as the DOM icon's svg size
const HIT_R = ICON / 2;
const PAD = 0.2;
const CELL = 32;
const PLANE = new Path2D('M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z');
const SCALE = GLYPH / 24;
const DEG = Math.PI / 180;

export default class AircraftCanvas {
  /**
   * @param map            Leaflet map
   * @param opts.handlers  ref whose .current has { selectFlight, onMouseEnter, onMouseLeave }
   * @param opts.buildHtml (flight) => tooltip html, called lazily
   */
  constructor(map, { handlers, buildHtml }) {
    this.map = map;
    this.handlers = handlers;
    this.buildHtml = buildHtml;
    this.items = new Map(); // hex -> { hex, flight, lat, lon, color, heading }
    this.grid = new Map();  // cell key -> items drawn there (layer-point space)
    this.pts = new Map();   // hex -> [layerX, layerY]
    this.dirty = false;
    this.raf = 0;
    this.hoverRaf = 0;
    this.hoverPt = null;
    this.hover = null;
    this.zooming = false;
    this.origin = null;     // layer point of the canvas top-left at last draw
    this.dpr = window.devicePixelRatio || 1;
    this.downPt = null;

    const c = document.createElement('canvas');
    c.style.cssText = 'position:absolute;left:0;top:0;pointer-events:none;z-index:340;';
    this.canvas = c;
    this.ctx = c.getContext('2d');
    map.getPanes().overlayPane.appendChild(c);

    this.tooltip = L.tooltip({
      className: 'custom-flight-hover-tooltip',
      direction: 'top',
      offset: [0, -10],
      opacity: 1,
    });

    this._onMoveEnd = () => this.schedule();
    this._onMove = () => {
      if (!this.origin || this.zooming) return;
      const cur = map.containerPointToLayerPoint([0, 0]);
      const s = map.getSize();
      const lim = Math.min(s.x, s.y) * PAD * 0.8;
      if (Math.abs(cur.x - this.origin.x - this.padPx.x) > lim || Math.abs(cur.y - this.origin.y - this.padPx.y) > lim) this.schedule();
    };
    this._onZoomStart = () => {
      this.zooming = true;
      this.canvas.style.visibility = 'hidden';
      this._clearHover();
    };
    this._onZoomEnd = () => {
      this.zooming = false;
      this.canvas.style.visibility = '';
      this.schedule();
    };
    this._onMouseMove = (e) => {
      if (this.zooming || (e.originalEvent && e.originalEvent.buttons)) {
        if (this.hover) this._clearHover();
        return;
      }
      const tg = e.originalEvent && e.originalEvent.target;
      // Over a DOM marker (selected/watchlist/anomalous): that marker owns the hover.
      this.hoverPt = tg && tg.closest && tg.closest('.leaflet-marker-icon') ? null : e.layerPoint;
      if (!this.hoverRaf) this.hoverRaf = requestAnimationFrame(() => { this.hoverRaf = 0; this._checkHover(); });
    };
    this._onMouseOut = () => { this.hoverPt = null; this._clearHover(); };
    this._onDown = (e) => { this.downPt = { x: e.clientX, y: e.clientY }; };
    // Capture phase on the map container, so a click on a canvas aircraft is handled here and
    // never reaches Leaflet (which would treat it as a plain map click, e.g. geofence drawing),
    // matching DOM markers whose clicks do not bubble to the map.
    this._onClick = (e) => {
      if (this.zooming) return;
      const t = e.target;
      if (t && t.closest && t.closest('.leaflet-marker-icon, .leaflet-popup, .leaflet-control, .leaflet-tooltip')) return;
      if (this.downPt && Math.hypot(e.clientX - this.downPt.x, e.clientY - this.downPt.y) > 4) return;
      const hit = this._hitTest(map.mouseEventToLayerPoint(e));
      if (!hit) return;
      e.stopPropagation();
      this.handlers.current.selectFlight?.(hit.hex);
    };

    map.on('moveend zoomend viewreset resize', this._onMoveEnd);
    map.on('move', this._onMove);
    map.on('zoomstart', this._onZoomStart);
    map.on('zoomend', this._onZoomEnd);
    map.on('mousemove', this._onMouseMove);
    map.on('mouseout', this._onMouseOut);
    this.container = map.getContainer();
    this.container.addEventListener('mousedown', this._onDown, true);
    this.container.addEventListener('click', this._onClick, true);
    this.schedule();
  }

  has(hex) { return this.items.has(hex); }

  /** Insert or update an aircraft (flight is the latest data object). */
  set(hex, flight, lat, lon, color, heading) {
    const it = this.items.get(hex);
    if (it) {
      it.flight = flight; it.lat = lat; it.lon = lon; it.color = color; it.heading = heading;
      it.cls = symbolClassOf(flight);
    } else {
      this.items.set(hex, { hex, flight, lat, lon, color, heading, cls: symbolClassOf(flight) });
    }
    this.dirty = true;
  }

  remove(hex) {
    if (!this.items.delete(hex)) return;
    if (this.hover && this.hover.hex === hex) this._clearHover();
    this.dirty = true;
  }

  /** Call after a batch of set/remove. */
  flush() {
    if (this.dirty) this.schedule();
  }

  schedule() {
    if (this.raf) return;
    this.raf = requestAnimationFrame(() => { this.raf = 0; this.draw(); });
  }

  draw() {
    this.dirty = false;
    const { map, canvas, ctx } = this;
    if (this.zooming) return;
    const s = map.getSize();
    const padX = Math.round(s.x * PAD);
    const padY = Math.round(s.y * PAD);
    this.padPx = { x: padX, y: padY };
    const w = s.x + 2 * padX;
    const h = s.y + 2 * padY;
    const dpr = (this.dpr = window.devicePixelRatio || 1);
    const bw = Math.round(w * dpr);
    const bh = Math.round(h * dpr);
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
      canvas.style.width = `${w}px`;
      canvas.style.height = `${h}px`;
    }
    const topLeft = map.containerPointToLayerPoint([-padX, -padY]).round();
    this.origin = topLeft;
    L.DomUtil.setPosition(canvas, topLeft);

    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, bw, bh);
    ctx.lineJoin = 'round';

    this.grid.clear();
    this.pts.clear();
    const margin = ICON;
    const ox = topLeft.x;
    const oy = topLeft.y;
    const grid = this.grid;
    let lastColor = null;
    const refLon = map.getCenter().lng;   // each aircraft is drawn on the copy of the world nearest the view
    for (const it of this.items.values()) {
      it.wlon = wrapLonNear(it.lon, refLon);
      const p = map.latLngToLayerPoint([it.lat, it.wlon]);
      const x = p.x - ox;
      const y = p.y - oy;
      if (x < -margin || y < -margin || x > w + margin || y > h + margin) continue;
      this.pts.set(it.hex, [p.x, p.y]);
      const key = ((p.x / CELL) | 0) + ',' + ((p.y / CELL) | 0);
      // `| 0` truncates toward zero, which is fine: neighbours are always searched.
      let b = grid.get(key);
      if (!b) { b = []; grid.set(key, b); }
      b.push(it);

      const a = it.heading * DEG;
      const cos = Math.cos(a) * SCALE * dpr;
      const sin = Math.sin(a) * SCALE * dpr;
      // glyph centre (12,12) maps to (x,y), rotated about the centre
      ctx.setTransform(cos, sin, -sin, cos, x * dpr - 12 * cos + 12 * sin, y * dpr - 12 * sin - 12 * cos);
      if (it.color !== lastColor) { ctx.fillStyle = it.color; lastColor = it.color; }
      ctx.lineWidth = 2.2;
      ctx.strokeStyle = 'rgba(0,0,0,0.75)';
      const glyph = symbolPath2D(it.cls);   // colour above is unchanged: the symbol only decides the shape
      ctx.stroke(glyph);
      ctx.fill(glyph);
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);

    // Re-validate hover against the fresh positions.
    if (this.hover) {
      const pt = this.pts.get(this.hover.hex);
      if (!pt) this._clearHover();
      else this.tooltip.setLatLng([this.hover.lat, this.hover.wlon ?? this.hover.lon]);
    }
  }

  /** Topmost canvas aircraft whose icon contains layer point `lp`. Later-drawn wins. */
  _hitTest(lp) {
    if (!lp || this.zooming) return null;
    const cx = (lp.x / CELL) | 0;
    const cy = (lp.y / CELL) | 0;
    let best = null;
    let bestD = HIT_R * HIT_R;
    for (let i = cx - 1; i <= cx + 1; i++) {
      for (let j = cy - 1; j <= cy + 1; j++) {
        const b = this.grid.get(i + ',' + j);
        if (!b) continue;
        for (let k = 0; k < b.length; k++) {
          const it = b[k];
          const pt = this.pts.get(it.hex);
          if (!pt) continue;
          const dx = pt[0] - lp.x;
          const dy = pt[1] - lp.y;
          const d = dx * dx + dy * dy;
          if (d <= bestD) { best = it; bestD = d; }
        }
      }
    }
    return best;
  }

  _checkHover() {
    const hit = this.hoverPt ? this._hitTest(this.hoverPt) : null;
    if (hit === this.hover) return;
    if (this.hover) this._clearHover();
    if (!hit) return;
    this.hover = hit;
    this.container.style.cursor = 'pointer';
    this.tooltip.setContent(() => this.buildHtml(hit.flight)).setLatLng([hit.lat, hit.wlon ?? hit.lon]);
    this.map.openTooltip(this.tooltip);
    attachPhoto(this.tooltip.getElement && this.tooltip.getElement(), hit.flight, () => this.hover === hit);
    this.handlers.current.onMouseEnter?.({ latlng: L.latLng(hit.lat, hit.wlon ?? hit.lon), target: this }, hit.flight);
  }

  _clearHover() {
    if (!this.hover) return;
    this.hover = null;
    this.container.style.cursor = '';
    this.map.closeTooltip(this.tooltip);
    this.handlers.current.onMouseLeave?.();
  }

  destroy() {
    const { map } = this;
    if (this.raf) cancelAnimationFrame(this.raf);
    if (this.hoverRaf) cancelAnimationFrame(this.hoverRaf);
    this.raf = this.hoverRaf = 0;
    this._clearHover();
    map.off('moveend zoomend viewreset resize', this._onMoveEnd);
    map.off('move', this._onMove);
    map.off('zoomstart', this._onZoomStart);
    map.off('zoomend', this._onZoomEnd);
    map.off('mousemove', this._onMouseMove);
    map.off('mouseout', this._onMouseOut);
    this.container.removeEventListener('mousedown', this._onDown, true);
    this.container.removeEventListener('click', this._onClick, true);
    map.closeTooltip(this.tooltip);
    if (this.canvas.parentNode) this.canvas.parentNode.removeChild(this.canvas);
    this.items.clear(); this.grid.clear(); this.pts.clear();
  }
}
