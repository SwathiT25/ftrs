/* Leaflet-compatible API implemented on MapLibre GL JS (Phase 1 of the Leaflet -> MapLibre migration).
 *
 * Purpose: the existing app code calls a Leaflet subset (L.map, L.tileLayer, L.imageOverlay, L.geoJSON, L.circleMarker, ...).
 * This file provides that subset on top of MapLibre so the app can run on the new engine unchanged, and call sites can then be
 * moved to native MapLibre one tab at a time. Enabled with  ?engine=maplibre  (see map/engine.js).
 *
 * Conventions
 *  - Leaflet zoom z  ==  MapLibre zoom z-1 (Leaflet tiles are 256 px, MapLibre zoom is 512 px based).
 *  - Leaflet is [lat, lng]; MapLibre is [lng, lat]. Conversion happens only in this file.
 *  - Leaflet "panes" become z-order: each layer is ordered by its pane z-index, then by insertion order.
 *  - Vector layers (circleMarker, rectangle, polygon, polyline, circle, geoJSON) are batched into one GeoJSON source per pane.
 * Known gaps (to be migrated natively): CSS applied to pane elements (clip / filter / opacity) has no effect on WebGL layers.
 */
(function () {
  "use strict";
  const ml = window.maplibregl;
  if (!ml) { console.error("maplibregl missing"); return; }
  const noop = () => {};
  const Z0 = { tilePane: 200, overlayPane: 400, shadowPane: 500, markerPane: 600, tooltipPane: 650, popupPane: 700 };

  // ---------- geometry helpers ----------
  const LatLng = (a, b) => {
    if (a && typeof a === "object" && !Array.isArray(a)) return { lat: +(a.lat), lng: +(a.lng !== undefined ? a.lng : a.lon) };
    if (Array.isArray(a)) return { lat: +a[0], lng: +a[1] };
    return { lat: +a, lng: +b };
  };
  const ll = (p) => LatLng(p);
  const lnglat = (p) => { const q = ll(p); return [q.lng, q.lat]; };
  class Bounds {
    constructor(a, b) {
      this._s = 90; this._n = -90; this._w = 180; this._e = -180; this._valid = false;
      if (Array.isArray(a) && a.length && (Array.isArray(a[0]) || (a[0] && a[0].lat !== undefined))) a.forEach((p) => this.extend(p));
      else if (a !== undefined && b !== undefined) { this.extend(a); this.extend(b); }
    }
    extend(p) {
      if (p instanceof Bounds) { if (p.isValid()) { this.extend([p._s, p._w]); this.extend([p._n, p._e]); } return this; }
      const q = ll(p); this._s = Math.min(this._s, q.lat); this._n = Math.max(this._n, q.lat); this._w = Math.min(this._w, q.lng); this._e = Math.max(this._e, q.lng); this._valid = true; return this;
    }
    isValid() { return this._valid; }
    getSouth() { return this._s; } getNorth() { return this._n; } getWest() { return this._w; } getEast() { return this._e; }
    getSouthWest() { return { lat: this._s, lng: this._w }; } getNorthEast() { return { lat: this._n, lng: this._e }; }
    getNorthWest() { return { lat: this._n, lng: this._w }; } getSouthEast() { return { lat: this._s, lng: this._e }; }
    getCenter() { return { lat: (this._s + this._n) / 2, lng: (this._w + this._e) / 2 }; }
    contains(p) { const q = ll(p); return q.lat >= this._s && q.lat <= this._n && q.lng >= this._w && q.lng <= this._e; }
    intersects(o) { return !(o._w > this._e || o._e < this._w || o._s > this._n || o._n < this._s); }
    pad(r) { const dh = (this._n - this._s) * r, dw = (this._e - this._w) * r; return new Bounds([this._s - dh, this._w - dw], [this._n + dh, this._e + dw]); }
    toBBoxString() { return [this._w, this._s, this._e, this._n].join(","); }
    toArray() { return [[this._s, this._w], [this._n, this._e]]; }
  }
  const toBounds = (b) => (b instanceof Bounds ? b : (b && b.getBounds ? b.getBounds() : new Bounds(b[0], b[1])));
  const haversine = (a, b) => {
    const R = 6371008.8, r = Math.PI / 180, p = ll(a), q = ll(b);
    const dLat = (q.lat - p.lat) * r, dLng = (q.lng - p.lng) * r;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(p.lat * r) * Math.cos(q.lat * r) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  };
  const circlePolygon = (c, radiusM, n = 96) => {
    const p = ll(c), out = [], r = Math.PI / 180, dLat = (radiusM / 6371008.8) / r;
    for (let i = 0; i <= n; i++) {
      const t = (i / n) * 2 * Math.PI;
      out.push([p.lng + (dLat * Math.sin(t)) / Math.cos(p.lat * r), p.lat + dLat * Math.cos(t)]);
    }
    return [out];
  };

  // ---------- events ----------
  class Evented {
    on(types, fn, ctx) { String(types).split(/\s+/).filter(Boolean).forEach((t) => { (this._ev = this._ev || {})[t] = (this._ev[t] || []).concat([[fn, ctx]]); this._evOn && this._evOn(t); }); return this; }
    off(types, fn) { if (!this._ev) return this; if (!types) { this._ev = {}; return this; } String(types).split(/\s+/).filter(Boolean).forEach((t) => { if (!fn) delete this._ev[t]; else this._ev[t] = (this._ev[t] || []).filter((x) => x[0] !== fn); }); return this; }
    once(types, fn, ctx) { const w = (e) => { this.off(types, w); fn.call(ctx || this, e); }; return this.on(types, w); }
    fire(type, data) { const list = (this._ev && this._ev[type]) || []; const e = Object.assign({ type, target: this }, data || {}); list.slice().forEach(([fn, ctx]) => { try { fn.call(ctx || this, e); } catch (err) { console.error(err); } }); return this; }
    listens(t) { return !!(this._ev && this._ev[t] && this._ev[t].length); }
  }

  // ---------- map ----------
  class MapShim extends Evented {
    constructor(container, opts) {
      super();
      opts = opts || {};
      const el = typeof container === "string" ? document.getElementById(container) : container;
      this._container = el; this._panes = {}; this._layers = new Set(); this._seq = 0; this._stores = {}; this._ctrlLayerHolders = []; this._stopped = false;
      this._m = new ml.Map({
        container: el, style: { version: 8, sources: {}, layers: [] }, center: [0, 0], zoom: 0, attributionControl: false,
        renderWorldCopies: !!opts.worldCopyJump || opts.renderWorldCopies !== false, doubleClickZoom: opts.doubleClickZoom !== false, boxZoom: false,
        minZoom: opts.minZoom !== undefined ? opts.minZoom - 1 : -1, maxZoom: opts.maxZoom !== undefined ? opts.maxZoom - 1 : 22, fadeDuration: 0, preserveDrawingBuffer: !!opts.preserveDrawingBuffer,
      });
      // rotate/tilt stay enabled (right-drag / ctrl-drag / two-finger): GeoInt-style compass + globe controls rely on them
      this.dragging = { enable: () => this._m.dragPan.enable(), disable: () => this._m.dragPan.disable(), enabled: () => this._m.dragPan.isEnabled() };
      this.doubleClickZoom = { enable: () => this._m.doubleClickZoom.enable(), disable: () => this._m.doubleClickZoom.disable(), enabled: () => this._m.doubleClickZoom.isEnabled() };
      this.scrollWheelZoom = { enable: () => this._m.scrollZoom.enable(), disable: () => this._m.scrollZoom.disable(), enabled: () => this._m.scrollZoom.isEnabled() };
      this.boxZoom = { enable: noop, disable: noop }; this.keyboard = { enable: () => this._m.keyboard.enable(), disable: () => this._m.keyboard.disable() };
      el.classList.add("leaflet-container", "ml-map");
      this._m.getCanvasContainer().style.isolation = "isolate";
      if (opts.zoomControl !== false) this._m.addControl(new ml.NavigationControl({ showCompass: true, visualizePitch: true }), "top-right");
      this._attrib = new ml.AttributionControl({ compact: true }); this._m.addControl(this._attrib, "bottom-right");
      this._whenReady = [];
      this._loaded = false;
      this._m.on("load", () => { this._loaded = true; this._whenReady.splice(0).forEach((f) => f()); this.fire("load"); });
      // Leaflet-style events
      const mapEv = (name, mlName, withPoint) => this._m.on(mlName, (e) => {
        const d = {};
        if (e && e.lngLat) { d.latlng = { lat: e.lngLat.lat, lng: e.lngLat.lng }; d.containerPoint = { x: e.point.x, y: e.point.y }; d.layerPoint = d.containerPoint; d.originalEvent = e.originalEvent; }
        this.fire(name, d);
      });
      mapEv("click", "click"); mapEv("dblclick", "dblclick"); mapEv("mousemove", "mousemove"); mapEv("mousedown", "mousedown"); mapEv("mouseup", "mouseup"); mapEv("contextmenu", "contextmenu");
      this._m.on("zoomstart", () => this.fire("zoomstart")); this._m.on("zoom", () => { this.fire("zoom"); this.fire("move"); this.fire("viewreset"); });
      this._m.on("zoomend", () => this.fire("zoomend")); this._m.on("movestart", () => this.fire("movestart"));
      this._m.on("move", () => this.fire("move")); this._m.on("moveend", () => this.fire("moveend")); this._m.on("resize", () => this.fire("resize"));
      this._m.on("error", (e) => { if (e && e.error && !/Failed to fetch|NetworkError|404|AJAXError|Load failed/i.test(String(e.error.message || e.error))) console.warn("maplibre:", e.error.message || e.error); });
      this.options = opts;
    }
    get maplibre() { return this._m; }
    _ready(fn) { if (this._m.isStyleLoaded() || this._loaded) fn(); else this._whenReady.push(fn); }
    // view
    setView(c, z, o) { const p = lnglat(c); const zz = z === undefined ? this._m.getZoom() + 1 : z; this._m.jumpTo({ center: p, zoom: zz - 1 }); return this; }
    getZoom() { return Math.round((this._m.getZoom() + 1) * 1000) / 1000; }
    setZoom(z) { this._m.setZoom(z - 1); return this; }
    getCenter() { const c = this._m.getCenter(); return { lat: c.lat, lng: c.lng }; }
    getMinZoom() { return this._m.getMinZoom() + 1; } getMaxZoom() { return this._m.getMaxZoom() + 1; }
    getBounds() { const b = this._m.getBounds(); return new Bounds([b.getSouth(), b.getWest()], [b.getNorth(), b.getEast()]); }
    getSize() { const c = this._m.getCanvas(); return { x: c.clientWidth, y: c.clientHeight }; }
    getContainer() { return this._container; }
    invalidateSize() { this._m.resize(); return this; }
    stop() { this._m.stop(); return this; }
    fitBounds(b, o) {
      o = o || {}; const bb = toBounds(b); if (!bb.isValid()) return this;
      let pad = o.padding !== undefined ? o.padding : [0, 0]; if (typeof pad === "number") pad = [pad, pad];
      const tl = o.paddingTopLeft || pad, br = o.paddingBottomRight || pad;
      const opt = { padding: { left: tl[0], top: tl[1], right: br[0], bottom: br[1] }, animate: o.animate !== false, duration: o.duration ? o.duration * 1000 : 400 };
      if (o.maxZoom !== undefined) opt.maxZoom = o.maxZoom - 1;
      try {
        // Leaflet snaps fitBounds to whole zoom levels (zoomSnap = 1); mimic it so the app keeps the same framing.
        const cam = this._m.cameraForBounds([[bb._w, bb._s], [bb._e, bb._n]], { padding: opt.padding, maxZoom: opt.maxZoom });
        if (cam && Number.isFinite(cam.zoom)) {
          const z = Math.max(this._m.getMinZoom(), Math.floor(cam.zoom + 1 + 1e-6) - 1);
          const t = { center: cam.center, zoom: z, duration: opt.duration };
          if (opt.animate === false) this._m.jumpTo(t); else this._m.easeTo(t);
        }
      } catch (e) { /* container not sized yet */ }
      return this;
    }
    flyTo(c, z, o) { this._m.flyTo({ center: lnglat(c), zoom: (z === undefined ? this.getZoom() : z) - 1, duration: o && o.duration ? o.duration * 1000 : 1200 }); return this; }
    flyToBounds(b, o) { return this.fitBounds(b, o); }
    panTo(c) { this._m.panTo(lnglat(c)); return this; }
    setMaxBounds(b) { const bb = toBounds(b); this._m.setMaxBounds([[bb._w, bb._s], [bb._e, bb._n]]); return this; }
    distance(a, b) { return haversine(a, b); }
    latLngToContainerPoint(p) { const x = this._m.project(lnglat(p)); return { x: x.x, y: x.y }; }
    latLngToLayerPoint(p) { return this.latLngToContainerPoint(p); }
    containerPointToLatLng(pt) { const l = this._m.unproject([pt.x, pt.y]); return { lat: l.lat, lng: l.lng }; }
    layerPointToLatLng(pt) { return this.containerPointToLatLng(pt); }
    // panes (z-order only)
    // A pane is a virtual object: Leaflet code sets pane.style.{zIndex,display,opacity,clip,pointerEvents} and the shim applies each one
    // to the MapLibre layers that belong to the pane (z-order, visibility, opacity multiplier, clip via a clipped overlay canvas).
    createPane(name) {
      const self = this, st = this._paneState(name), vals = {};
      const style = new Proxy(vals, { get: (t, k) => (t[k] === undefined ? "" : t[k]), set: (t, k, v) => { t[k] = v; self._paneStyle(name, k, v); return true; } });
      const pane = { style, dataset: {}, className: `leaflet-pane leaflet-${name}`, classList: { add: noop, remove: noop, contains: () => false }, appendChild: noop };
      this._panes[name] = pane; if (st.z === undefined) st.z = Z0[name]; return pane;
    }
    getPane(name) { if (!this._panes[name]) { if (Z0[name] === undefined) return undefined; this.createPane(name).style.zIndex = String(Z0[name]); } return this._panes[name]; }
    getPanes() { return this._panes; }
    _paneState(name) { return (this._pst = this._pst || {})[name] || (this._pst[name] = { z: undefined, display: "", opacity: 1, clip: "", pe: "" }); }
    _paneZ(name, def) { const z = name && this._pst && this._pst[name] ? this._pst[name].z : undefined; return Number.isFinite(z) ? z : (name && Z0[name] !== undefined ? Z0[name] : def); }
    _paneStyle(name, key, val) {
      const st = this._paneState(name), v = val === undefined || val === null ? "" : String(val);
      if (key === "zIndex") { st.z = parseFloat(v); this._scheduleOrder(); if (this._hosts && Object.keys(this._hosts).length) this._restack(); for (const h of Object.values(this._hosts || {}).concat(Object.values(this._fhosts || {}))) h._scheduleOrder(); }
      else if (key === "display") { st.display = v; this._applyPane(name); }
      else if (key === "opacity") { st.opacity = v === "" ? 1 : parseFloat(v); this._applyPane(name); }
      else if (key === "pointerEvents") st.pe = v;
      else if (key === "clip") { st.clip = v; this._applyClip(name); }
      else if (key === "filter" || key === "mixBlendMode") { st[key] = v; const h = this._hosts && this._hosts[name]; if (h) h._div.style[key === "filter" ? "filter" : "mixBlendMode"] = v; }
    }
    _applyPane(name) {
      this._layers.forEach((l) => { if (l.options && l.options.pane === name && l._applyPane) l._applyPane(); });
      const stores = [this._stores[name]].concat(Object.values(this._hosts || {}).concat(Object.values(this._fhosts || {})).map((h) => h._stores[name])).filter(Boolean); stores.forEach((x) => x.applyPane());
    }
    // ---- clip: layers of a clipped pane render on an overlay MapLibre canvas (camera-synced) cropped with CSS clip-path
    // Z-slicing: the primary canvas holds everything below the lowest clipped pane. Each clipped pane gets its own cropped canvas, and
    // unclipped layers that sit above a clipped pane go to a "free" canvas stacked right above it, so the Leaflet pane order is preserved.
    _target(pane) {
      if (pane && this._hosts && this._hosts[pane]) return this._hosts[pane];
      const names = Object.keys(this._hosts || {}); if (!names.length) return this;
      const z = this._paneZ(pane, 400), n = names.filter((k) => this._paneZ(k, 400) < z).length;
      if (!n) return this;
      this._fhosts = this._fhosts || {};
      if (!this._fhosts[n]) {
        this._fhosts[n] = new ClipHost(this, null, false);
        this._fhosts[n]._div.style.zIndex = String(10 + 2 * n);
      }
      return this._fhosts[n];
    }
    _restack() {
      const names = Object.keys(this._hosts || {}).sort((a, b) => this._paneZ(a, 400) - this._paneZ(b, 400));
      names.forEach((nm, i) => { this._hosts[nm]._div.style.zIndex = String(10 + 2 * i + 1); });
      Object.entries(this._fhosts || {}).forEach(([n, h]) => { h._div.style.zIndex = String(10 + 2 * Number(n)); });
      this._layers.forEach((l) => { if (!l._moveTo || !l._host) return; const t = this._target(l.options && l.options.pane); if (t !== l._host) l._moveTo(t); });
      Object.entries(this._fhosts || {}).forEach(([n, h]) => { if (![...this._layers].some((l) => l._host === h)) { h.destroy(); delete this._fhosts[n]; } });
    }
    _applyClip(name) {
      const st = this._paneState(name), num = "(-?[\\d.]+)(?:px)?";
      const mm = new RegExp(`rect\\(\\s*${num}[,\\s]+${num}[,\\s]+${num}[,\\s]+${num}\\s*\\)`).exec(st.clip || "");
      const gg = new RegExp(`^geo\\(\\s*${num}[,\\s]+${num}[,\\s]+${num}[,\\s]+${num}\\s*\\)$`).exec((st.clip || "").trim());
      this._hosts = this._hosts || {};
      st.geo = gg ? [+gg[1], +gg[2], +gg[3], +gg[4]] : null;   // geo(south, west, north, east): clip to a lat/lng box, follows rotation/tilt/globe
      if (!mm && !gg) { if (this._hosts[name]) this._dropHost(name); return; }
      let h = this._hosts[name];
      if (!h) { h = this._hosts[name] = new ClipHost(this, name, true); this._restack(); }
      if (gg) { this._watchGeo(); this._updateGeoClip(name); return; }
      const [t, r, b, l] = [+mm[1], +mm[2], +mm[3], +mm[4]], c = this._container, W = c.clientWidth, H = c.clientHeight;
      const cp = `inset(${Math.max(0, t)}px ${Math.max(0, W - r)}px ${Math.max(0, H - b)}px ${Math.max(0, l)}px)`; h._div.style.clipPath = cp; h._div.style.webkitClipPath = cp;
    }
    _watchGeo() {
      if (this._geoW) return;
      this._geoW = () => Object.keys(this._hosts || {}).forEach((n) => { const s = this._pst && this._pst[n]; if (s && s.geo) this._updateGeoClip(n); });
      ["move", "resize", "projectiontransition"].forEach((e) => this._m.on(e, this._geoW));
    }
    _updateGeoClip(name) {
      const st = this._pst && this._pst[name], h = this._hosts && this._hosts[name]; if (!st || !st.geo || !h) return;
      const [s, w, n, e] = st.geo, N = 24, pts = [], lerp = (a, b, i) => a + (b - a) * (i / N);
      for (let i = 0; i <= N; i++) pts.push([lerp(w, e, i), n]);          // north edge, west -> east
      for (let i = 1; i <= N; i++) pts.push([e, lerp(n, s, i)]);          // east edge, north -> south
      for (let i = 1; i <= N; i++) pts.push([lerp(e, w, i), s]);          // south edge, east -> west
      for (let i = 1; i < N; i++) pts.push([w, lerp(s, n, i)]);           // west edge, south -> north
      const cp = "polygon(" + pts.map((q) => { const p = this._m.project(q); return `${p.x.toFixed(1)}px ${p.y.toFixed(1)}px`; }).join(",") + ")";
      h._div.style.clipPath = cp; h._div.style.webkitClipPath = cp;
    }
    _dropHost(name) { const h = this._hosts[name]; delete this._hosts[name]; this._restack(); h.destroy(); }
    containerPointToLayerPoint(p) { const q = Array.isArray(p) ? { x: p[0], y: p[1] } : p; return { x: q.x, y: q.y }; }
    layerPointToContainerPoint(p) { return { x: p.x, y: p.y }; }
    // layers
    addLayer(l) { l.addTo(this); return this; }
    removeLayer(l) { if (l && l._remove) l._remove(); return this; }
    hasLayer(l) { return !!l && this._layers.has(l); }
    eachLayer(fn, ctx) { Array.from(this._layers).forEach((l) => fn.call(ctx || this, l)); return this; }
    addControl(c) { c.addTo(this); return this; }
    removeControl(c) { c.remove(); return this; }
    remove() { this._m.remove(); }
    // ordering: sort all shim-owned maplibre layers by (paneZ, seq)
    _scheduleOrder() { if (this._ordT) return; this._ordT = requestAnimationFrame(() => { this._ordT = 0; this._order(); }); }
    _order() {
      const m = this._m; if (!m.getStyle()) return;
      const items = []; this._layers.forEach((l) => { if (l._host && l._host !== this) return; const z = this._paneZ(l.options && l.options.pane, l._defZ || 400); (l._mlLayers ? l._mlLayers() : []).forEach((id) => items.push({ id, z, s: l._seq, sub: 0 })); });
      Object.values(this._stores).forEach((st) => st.layerIds().forEach((id, i) => items.push({ id, z: this._paneZ(st.pane, 400), s: st.seq, sub: i })));
      items.sort((a, b) => a.z - b.z || a.s - b.s || a.sub - b.sub);
      items.forEach((it) => { if (m.getLayer(it.id)) m.moveLayer(it.id); });
    }
    _vectorStore(pane) {
      const key = pane || "overlayPane";
      if (!this._stores[key]) this._stores[key] = new VectorStore(this, key);
      return this._stores[key];
    }
  }

  // ---------- clip host: a second, camera-synced MapLibre canvas that renders the layers of a clipped pane ----------
  class ClipHost {
    constructor(parent, pane, clipped) {
      this.parent = parent; this.pane = pane; this._clipped = clipped; this._layers = new Set(); this._stores = {}; this._whenReady = []; this._loaded = false;
      const d = this._div = document.createElement("div"); d.className = `ml-clip-host ${clipped ? "ml-clip-" + pane : "ml-free-host"}`;
      d.style.cssText = "position:absolute;inset:0;pointer-events:none;z-index:1;overflow:hidden";
      parent._container.appendChild(d);
      const pm = parent._m;
      this._m = new ml.Map({ container: d, style: { version: 8, sources: {}, layers: [] }, center: pm.getCenter(), zoom: pm.getZoom(), interactive: false, attributionControl: false, fadeDuration: 0, renderWorldCopies: pm.getRenderWorldCopies ? pm.getRenderWorldCopies() : true, minZoom: pm.getMinZoom(), maxZoom: pm.getMaxZoom() });
      this._m.on("load", () => { this._loaded = true; this._sync(); this._whenReady.splice(0).forEach((f) => f()); });
      this._sync = () => {
        this._m.jumpTo({ center: pm.getCenter(), zoom: pm.getZoom(), bearing: pm.getBearing(), pitch: pm.getPitch() });
        try { const p = pm.getProjection && pm.getProjection(), q = this._m.getProjection && this._m.getProjection(); if (p && this._m.setProjection && (!q || q.type !== p.type)) this._m.setProjection(p); } catch (e) { /* style not ready */ }
      };
      pm.on("projectiontransition", this._sync);
      this._rs = () => this._m.resize();
      pm.on("move", this._sync); pm.on("resize", this._rs); pm.on("moveend", this._sync);
    }
    get _seq() { return this.parent._seq; } set _seq(v) { this.parent._seq = v; }
    _paneZ(n, d) { return this.parent._paneZ(n, d); }
    destroy() { this._dead = true; const pm = this.parent._m; pm.off("move", this._sync); pm.off("resize", this._rs); pm.off("moveend", this._sync); pm.off("projectiontransition", this._sync); this._m.remove(); this._div.remove(); }
  }
  // children of a layer group added into a clip canvas stay on that canvas
ClipHost.prototype._target = function () { return this; };
  ClipHost.prototype._ready = function (fn) { if (this._dead) return; if (this._loaded || this._m.isStyleLoaded()) fn(); else this._whenReady.push(fn); };
  ClipHost.prototype._scheduleOrder = MapShim.prototype._scheduleOrder;
  ClipHost.prototype._order = MapShim.prototype._order;
  ClipHost.prototype._vectorStore = MapShim.prototype._vectorStore;
  ClipHost.prototype.fire = noop;

  // ---------- base layer ----------
  let UID = 0;
  class Layer extends Evented {
    constructor(opts) { super(); this.options = opts || {}; this._uid = ++UID; this._map = null; }
    addTo(map) {
      if (map && map.addLayer && map instanceof LayerGroup) { map.addLayer(this); return this; }
      if (this._map === map) return this; if (this._map) this._remove();
      this._map = map; this._seq = ++map._seq; map._layers.add(this);
      const host = map._target(this.options.pane); this._host = host; if (host !== map) host._layers.add(this);
      host._ready(() => { if (this._map === map && this._host === host) { this._onAdd(host); this._applyPane(); host._scheduleOrder(); } });
      map.fire("layeradd", { layer: this }); if (this._ctlLabel !== undefined) map.fire("overlayadd", { layer: this, name: this._ctlLabel });
      this.fire("add"); return this;
    }
    remove() { return this._remove(); }
    removeFrom(m) { return this._remove(); }
    _remove() { const map = this._map; if (!map) return this; const host = this._host || map; try { this._onRemove(host); } catch (e) { console.warn(e); } map._layers.delete(this); host._layers.delete(this); this._map = null; this._host = null; map.fire("layerremove", { layer: this }); if (this._ctlLabel !== undefined) map.fire("overlayremove", { layer: this, name: this._ctlLabel }); this.fire("remove"); return this; }
    _onAdd() {} _onRemove() {}
    _applyPane() {}
    _paneInfo() { return (this._map && this._map._pst && this._map._pst[this.options.pane]) || { opacity: 1, display: "" }; }
    _moveTo(host) {   // re-home this layer's MapLibre objects (used when its pane gains/loses a clip)
      const old = this._host; if (!old || old === host) return;
      if (old._m && this._onRemove) { try { this._onRemove(old); } catch (e) { /* not added yet */ } }
      if (old !== this._map) old._layers.delete(this); this._host = host; if (host !== this._map) host._layers.add(this);
      host._ready(() => { if (this._host === host) { this._onAdd(host); this._applyPane(); host._scheduleOrder(); } });
    }
    getPane() { return this._map && this._map.getPane(this.options.pane); }
    bringToFront() { if (this._map) { this._seq = ++this._map._seq; this._map._scheduleOrder(); } return this; }
    bringToBack() { if (this._map) { this._seq = -(++this._map._seq); this._map._scheduleOrder(); } return this; }
  }

  // ---------- raster layers ----------
  class TileLayer extends Layer {
    constructor(url, opts) { super(Object.assign({ opacity: 1, maxZoom: 18, tileSize: 256 }, opts || {})); this._url = url; this._defZ = 200; this._op = this.options.opacity; this._srcId = `tl${this._uid}`; }
    _onAdd(map) {
      const m = map._m, o = this.options, subs = Array.isArray(o.subdomains) ? o.subdomains : String(o.subdomains || "abc").split("");
      const urls = (this._url.includes("{s}") ? subs : [null]).map((s) => this._url.replace("{s}", s).replace("{r}", "").replace("{-y}", "{y}"));
      m.addSource(this._srcId, { type: "raster", tiles: urls, tileSize: o.tileSize || 256, minzoom: o.minNativeZoom || o.minZoom || 0, maxzoom: o.maxNativeZoom || o.maxZoom || 18, attribution: o.attribution || "", scheme: o.tms ? "tms" : "xyz" });
      m.addLayer({ id: this._srcId, type: "raster", source: this._srcId, paint: { "raster-opacity": this._op, "raster-fade-duration": 0 } });
    }
    _onRemove(map) { const m = map._m; if (m.getLayer(this._srcId)) m.removeLayer(this._srcId); if (m.getSource(this._srcId)) m.removeSource(this._srcId); }
    _mlLayers() { return [this._srcId]; }
    _applyPane() { const m = this._host && this._host._m; if (!m || !m.getLayer(this._srcId)) return; const pi = this._paneInfo(); m.setPaintProperty(this._srcId, "raster-opacity", this._op * pi.opacity); m.setLayoutProperty(this._srcId, "visibility", pi.display === "none" ? "none" : "visible"); }
    setOpacity(v) { this._op = v; this._applyPane(); return this; }
    setUrl(u) { this._url = u; if (this._map) { const map = this._map; this._remove(); this.addTo(map); } return this; }
    getContainer() { return null; }
    bringToFront() { return super.bringToFront(); }
  }
  class ImageOverlay extends Layer {
    constructor(url, bounds, opts) { super(Object.assign({ opacity: 1 }, opts || {})); this._url = url; this._bounds = toBounds(bounds); this._defZ = 400; this._op = this.options.opacity; this._srcId = `io${this._uid}`; this._el = null; }
    _coords() { const b = this._bounds; return [[b._w, b._n], [b._e, b._n], [b._e, b._s], [b._w, b._s]]; }
    _onAdd(map) {
      const m = map._m;
      m.addSource(this._srcId, { type: "image", url: this._url, coordinates: this._coords() });
      m.addLayer({ id: this._srcId, type: "raster", source: this._srcId, paint: { "raster-opacity": this._op, "raster-fade-duration": 0, "raster-resampling": this._pixelated ? "nearest" : "linear" } });
    }
    _onRemove(map) { const m = map._m; if (m.getLayer(this._srcId)) m.removeLayer(this._srcId); if (m.getSource(this._srcId)) m.removeSource(this._srcId); }
    _mlLayers() { return [this._srcId]; }
    _applyPane() { const m = this._host && this._host._m; if (!m || !m.getLayer(this._srcId)) return; const pi = this._paneInfo(); m.setPaintProperty(this._srcId, "raster-opacity", this._op * pi.opacity); m.setLayoutProperty(this._srcId, "visibility", pi.display === "none" ? "none" : "visible"); }
    setOpacity(v) { this._op = v; this._applyPane(); return this; }
    setUrl(u) { this._url = u; const s = this._host && this._host._m.getSource(this._srcId); if (s && s.updateImage) s.updateImage({ url: u, coordinates: this._coords() }); return this; }
    setBounds(b) { this._bounds = toBounds(b); const s = this._host && this._host._m.getSource(this._srcId); if (s && s.setCoordinates) s.setCoordinates(this._coords()); return this; }
    getBounds() { return this._bounds; }
    // Leaflet code sets image-rendering: pixelated on the <img>; emulate with nearest-neighbour resampling.
    getElement() {
      const self = this;
      if (!this._el) this._el = { style: { set imageRendering(v) { self._pixelated = v === "pixelated"; const hm = self._host && self._host._m; if (hm && hm.getLayer(self._srcId)) hm.setPaintProperty(self._srcId, "raster-resampling", self._pixelated ? "nearest" : "linear"); } } };
      return this._el;
    }
  }

  // ---------- vector layers (batched per pane) ----------
  class VectorStore {
    constructor(map, pane) {
      this.map = map; this.pane = pane; this.id = `vec_${pane}`; this.items = new Map(); this.seq = ++(map.parent || map)._seq; this.dirty = false; this.ready = false; this.hover = null;
    }
    layerIds() { return ["fill", "line", "dash", "circle"].map((k) => `${this.id}_${k}`); }
    ensure() {
      if (this.ready) return; const m = this.map._m, rootShim = this.map.parent || this.map, root = rootShim._m;
      m.addSource(this.id, { type: "geojson", data: { type: "FeatureCollection", features: [] }, promoteId: "_id" });
      const g = (t) => ["==", ["geometry-type"], t];
      const lineGeom = ["any", g("Polygon"), g("MultiPolygon"), g("LineString"), g("MultiLineString")];
      m.addLayer({ id: `${this.id}_fill`, type: "fill", source: this.id, filter: ["any", g("Polygon"), g("MultiPolygon")], paint: { "fill-color": ["get", "fillColor"], "fill-opacity": ["get", "fillOpacity"] } });
      m.addLayer({ id: `${this.id}_line`, type: "line", source: this.id, filter: ["all", ["!=", ["get", "dashed"], true], lineGeom], layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": ["get", "color"], "line-opacity": ["get", "opacity"], "line-width": ["get", "weight"] } });
      m.addLayer({ id: `${this.id}_dash`, type: "line", source: this.id, filter: ["all", ["==", ["get", "dashed"], true], lineGeom], layout: { "line-join": "round", "line-cap": "butt" }, paint: { "line-color": ["get", "color"], "line-opacity": ["get", "opacity"], "line-width": ["get", "weight"], "line-dasharray": [3, 2] } });
      m.addLayer({ id: `${this.id}_circle`, type: "circle", source: this.id, filter: ["any", g("Point")], paint: { "circle-radius": ["get", "radius"], "circle-color": ["get", "fillColor"], "circle-opacity": ["get", "fillOpacity"], "circle-stroke-color": ["get", "color"], "circle-stroke-width": ["get", "weight"], "circle-stroke-opacity": ["get", "opacity"], "circle-pitch-alignment": "map" } });
      this.ready = true; this.applyPane();
      const pick = (e) => { const ps = rootShim._pst && rootShim._pst[this.pane]; if (this.map._clipped || (ps && (ps.pe === "none" || ps.display === "none"))) return null; const f = m.queryRenderedFeatures(e.point, { layers: this.layerIds() }); for (const x of f) { const it = this.items.get(x.properties._id); if (it) return it; } return null; };
      const fwd = (type, mlType) => root.on(mlType, (e) => {
        const it = pick(e); if (!it) return;
        const ev = { latlng: { lat: e.lngLat.lat, lng: e.lngLat.lng }, containerPoint: e.point, originalEvent: e.originalEvent, layer: it };
        it.fire(type, ev); if (it._group) it._group._bubble(type, ev);
      });
      fwd("click", "click"); fwd("mouseover", "mousemove"); fwd("mousemove", "mousemove");
      root.on("mousemove", (e) => {
        const it = pick(e);
        if (it !== this.hover) {
          if (this.hover) { this.hover.fire("mouseout", { layer: this.hover }); if (this.hover._group) this.hover._group._bubble("mouseout", { layer: this.hover }); this.hover._closeTip(); }
          this.hover = it; root.getCanvas().style.cursor = it && it._interactive() ? "pointer" : "";
          if (it) { it.fire("mouseover", { latlng: { lat: e.lngLat.lat, lng: e.lngLat.lng }, layer: it }); if (it._group) it._group._bubble("mouseover", { layer: it }); it._openTip(e.lngLat); }
        } else if (it) it._moveTip(e.lngLat);
      });
      root.on("click", (e) => { const it = pick(e); if (it) it._openPopup(e.lngLat); });
    }
    applyPane() {
      if (!this.ready) return; const m = this.map._m, root = this.map instanceof ClipHost ? this.map.parent : this.map, ps = (root._pst && root._pst[this.pane]) || { opacity: 1, display: "" };
      const k = ps.opacity === undefined ? 1 : ps.opacity, vis = ps.display === "none" ? "none" : "visible";
      this.layerIds().forEach((id) => m.setLayoutProperty(id, "visibility", vis));
      m.setPaintProperty(`${this.id}_fill`, "fill-opacity", ["*", ["get", "fillOpacity"], k]); m.setPaintProperty(`${this.id}_line`, "line-opacity", ["*", ["get", "opacity"], k]); m.setPaintProperty(`${this.id}_dash`, "line-opacity", ["*", ["get", "opacity"], k]);
      m.setPaintProperty(`${this.id}_circle`, "circle-opacity", ["*", ["get", "fillOpacity"], k]); m.setPaintProperty(`${this.id}_circle`, "circle-stroke-opacity", ["*", ["get", "opacity"], k]);
    }
    add(item) { this.items.set(String(item._uid), item); this.touch(); }
    remove(item) { this.items.delete(String(item._uid)); this.touch(); }
    touch() { if (this.dirty) return; this.dirty = true; requestAnimationFrame(() => { this.dirty = false; this.flush(); }); }
    flush() {
      this.map._ready(() => {
        this.ensure(); const feats = [];
        this.items.forEach((it) => { const f = it._feature(); if (f) feats.push(f); });
        this.map._m.getSource(this.id).setData({ type: "FeatureCollection", features: feats }); this.map._order();
      });
    }
  }
  const styleProps = (o, extra) => Object.assign({
    color: o.stroke === false ? "rgba(0,0,0,0)" : (o.color || "#3388ff"), weight: o.stroke === false ? 0 : (o.weight !== undefined ? o.weight : 3), opacity: o.opacity !== undefined ? o.opacity : 1,
    fillColor: o.fill === false ? "rgba(0,0,0,0)" : (o.fillColor || o.color || "#3388ff"), fillOpacity: o.fill === false ? 0 : (o.fillOpacity !== undefined ? o.fillOpacity : 0.2), radius: o.radius || 10, dashed: Boolean(o.dashArray),
  }, extra || {});

  class Vector extends Layer {
    constructor(opts) { super(Object.assign({ pane: "overlayPane" }, opts || {})); this._defZ = 400; this._pop = null; this._tip = null; }
    _interactive() { return this.options.interactive !== false; }
    _onAdd(map) { this._store = map._vectorStore(this.options.pane); this._store.add(this); }
    _onRemove(map) { if (this._store) this._store.remove(this); this._closeTip(); this._closePopup(); this._store = null; }
    _geom() { return null; }
    _feature() { const g = this._geom(); if (!g) return null; return { type: "Feature", id: this._uid, geometry: g, properties: Object.assign({ _id: String(this._uid) }, styleProps(this.options, this._extra && this._extra())) }; }
    setStyle(s) { Object.assign(this.options, s); if (this._store) this._store.touch(); return this; }
    redraw() { if (this._store) this._store.touch(); return this; }
    bringToFront() { return this; } bringToBack() { return this; }
    getBounds() { const b = new Bounds(); const g = this._geom(); const walk = (c) => { if (typeof c[0] === "number") b.extend([c[1], c[0]]); else c.forEach(walk); }; if (g) walk(g.coordinates); return b; }
    // tooltips / popups
    bindTooltip(c, o) { this._tipC = c; this._tipO = o || {}; return this; }
    unbindTooltip() { this._tipC = null; return this; }
    bindPopup(c, o) { this._popC = c; this._popO = o || {}; return this; }
    unbindPopup() { this._popC = null; return this; }
    _content(c) { return typeof c === "function" ? c(this) : c; }
    _openTip(lngLat) {
      if (this._tipC === undefined || this._tipC === null || !this._map) return;
      const c = this._content(this._tipC); const d = document.createElement("div"); d.className = `leaflet-tooltip ${this._tipO.className || ""}`; if (c instanceof Node) d.appendChild(c); else d.innerHTML = c;
      this._tip = new ml.Popup({ closeButton: false, closeOnClick: false, offset: 8, className: "ml-tooltip" }).setLngLat(lngLat).setDOMContent(d).addTo(this._map._m);
    }
    _moveTip(lngLat) { if (this._tip) this._tip.setLngLat(lngLat); }
    _closeTip() { if (this._tip) { this._tip.remove(); this._tip = null; } }
    _openPopup(lngLat) {
      if (!this._popC || !this._map) return; this._closePopup(); const c = this._content(this._popC); const d = document.createElement("div"); if (c instanceof Node) d.appendChild(c); else d.innerHTML = c;
      this._pop = new ml.Popup({ maxWidth: (this._popO.maxWidth || 300) + "px", className: this._popO.className || "" }).setLngLat(lngLat).setDOMContent(d).addTo(this._map._m);
    }
    openPopup(p) { this._openPopup(p ? lnglat(p) : lnglat(this.getBounds().getCenter())); return this; }
    _closePopup() { if (this._pop) { this._pop.remove(); this._pop = null; } }
    closePopup() { this._closePopup(); return this; }
  }
  class CircleMarker extends Vector {
    constructor(latlng, opts) { super(Object.assign({ radius: 10, fill: true, fillOpacity: 0.2 }, opts || {})); this._ll = ll(latlng); }
    _geom() { return { type: "Point", coordinates: [this._ll.lng, this._ll.lat] }; }
    setLatLng(p) { this._ll = ll(p); if (this._store) this._store.touch(); return this; }
    getLatLng() { return this._ll; }
    setRadius(r) { this.options.radius = r; if (this._store) this._store.touch(); return this; }
    getBounds() { return new Bounds(this._ll, this._ll); }
  }
  class Circle extends Vector {
    constructor(latlng, opts, legacy) { if (typeof opts === "number") opts = Object.assign({ radius: opts }, legacy || {}); super(Object.assign({ radius: 10 }, opts || {})); this._ll = ll(latlng); }
    _geom() { return { type: "Polygon", coordinates: circlePolygon(this._ll, this.options.radius) }; }
    _extra() { return {}; }
    setLatLng(p) { this._ll = ll(p); if (this._store) this._store.touch(); return this; }
    setRadius(r) { this.options.radius = r; if (this._store) this._store.touch(); return this; }
    getLatLng() { return this._ll; } getRadius() { return this.options.radius; }
  }
  const ringOf = (pts) => { const r = pts.map(lnglat); if (r.length && (r[0][0] !== r[r.length - 1][0] || r[0][1] !== r[r.length - 1][1])) r.push(r[0]); return r; };
  const isLL = (p) => Array.isArray(p) ? typeof p[0] === "number" : (p && p.lat !== undefined);
  class Polygon extends Vector {
    constructor(latlngs, opts) { super(opts); this.setLatLngs(latlngs); }
    setLatLngs(l) { this._rings = isLL(l[0]) ? [l] : l; if (this._store) this._store.touch(); return this; }
    getLatLngs() { return this._rings; }
    _geom() { return { type: "Polygon", coordinates: this._rings.map(ringOf) }; }
    getCenter() { return this.getBounds().getCenter(); }
  }
  class Rectangle extends Polygon {
    constructor(bounds, opts) { const b = toBounds(bounds); super([[b._s, b._w], [b._n, b._w], [b._n, b._e], [b._s, b._e]], opts); this._b = b; }
    setBounds(bounds) { const b = toBounds(bounds); this._b = b; return this.setLatLngs([[b._s, b._w], [b._n, b._w], [b._n, b._e], [b._s, b._e]]); }
    getBounds() { return this._b; }
  }
  class Polyline extends Vector {
    constructor(latlngs, opts) { super(Object.assign({ fill: false }, opts || {})); this.setLatLngs(latlngs); }
    setLatLngs(l) { this._lines = isLL(l[0]) ? [l] : l; if (this._store) this._store.touch(); return this; }
    getLatLngs() { return this._lines; }
    addLatLng(p) { this._lines[this._lines.length - 1].push(p); if (this._store) this._store.touch(); return this; }
    _geom() { return this._lines.length === 1 ? { type: "LineString", coordinates: this._lines[0].map(lnglat) } : { type: "MultiLineString", coordinates: this._lines.map((x) => x.map(lnglat)) }; }
    _extra() { return { fillOpacity: 0 }; }
    getCenter() { return this.getBounds().getCenter(); }
  }

  // ---------- groups ----------
  class LayerGroup extends Layer {
    constructor(layers, opts) { super(opts); this._items = []; this._defZ = 400; (layers || []).forEach((l) => this.addLayer(l)); }
    addLayer(l) { if (!l) return this; if (!this._items.includes(l)) this._items.push(l); l._group = this; if (this._map) { l.options.pane = l.options.pane || this.options.pane; l.addTo(this._map); } return this; }
    removeLayer(l) { const i = this._items.indexOf(l); if (i >= 0) this._items.splice(i, 1); if (l && l._map) l._remove(); l._group = null; return this; }
    hasLayer(l) { return this._items.includes(l); }
    clearLayers() { this._items.slice().forEach((l) => { if (l._map) l._remove(); l._group = null; }); this._items = []; return this; }
    eachLayer(fn, ctx) { this._items.slice().forEach((l) => fn.call(ctx || this, l)); return this; }
    getLayers() { return this._items.slice(); }
    getLayer() { return undefined; }
    _onAdd(map) { this._items.forEach((l) => { l.addTo(map); }); }
    _onRemove(map) { this._items.forEach((l) => { if (l._map) l._remove(); }); }
    _mlLayers() { return []; }
    _bubble(type, ev) { this.fire(type, ev); if (this._group) this._group._bubble(type, ev); }
    setStyle(s) { this._items.forEach((l) => l.setStyle && l.setStyle(s)); return this; }
    setOpacity(v) { this._items.forEach((l) => l.setOpacity && l.setOpacity(v)); return this; }
    bringToFront() { this._items.forEach((l) => l.bringToFront && l.bringToFront()); return this; }
    bringToBack() { this._items.forEach((l) => l.bringToBack && l.bringToBack()); return this; }
    getBounds() { const b = new Bounds(); this._items.forEach((l) => { if (l.getBounds) { const x = l.getBounds(); if (x && x.isValid && x.isValid()) b.extend(x); } else if (l.getLatLng) b.extend(l.getLatLng()); }); return b; }
    bindPopup(c, o) { this._items.forEach((l) => l.bindPopup && l.bindPopup(c, o)); return this; }
    bindTooltip(c, o) { this._items.forEach((l) => l.bindTooltip && l.bindTooltip(c, o)); return this; }
    toGeoJSON() { return { type: "FeatureCollection", features: [] }; }
  }
  class FeatureGroup extends LayerGroup {}

  // ---------- geoJSON ----------
  class GeoJSON extends FeatureGroup {
    constructor(data, opts) { super([], opts); this._o = opts || {}; if (data) this.addData(data); }
    addData(data) {
      const o = this._o;
      const feats = data.type === "FeatureCollection" ? data.features : (Array.isArray(data) ? data : [data]);
      feats.forEach((f) => {
        if (!f) return; const g = f.type === "Feature" ? f.geometry : f; if (!g || o.filter && !o.filter(f)) return;
        const style = typeof o.style === "function" ? o.style(f) : (o.style || {});
        const mk = (geom) => {
          let layer;
          if (geom.type === "Point") { const p = [geom.coordinates[1], geom.coordinates[0]]; layer = o.pointToLayer ? o.pointToLayer(f, ll(p)) : new CircleMarker(p, Object.assign({ radius: 6 }, style)); }
          else if (geom.type === "LineString") layer = new Polyline(geom.coordinates.map((c) => [c[1], c[0]]), Object.assign({ pane: this.options.pane }, style));
          else if (geom.type === "MultiLineString") layer = new Polyline(geom.coordinates.map((l) => l.map((c) => [c[1], c[0]])), Object.assign({ pane: this.options.pane }, style));
          else if (geom.type === "Polygon") layer = new Polygon(geom.coordinates.map((r) => r.map((c) => [c[1], c[0]])), Object.assign({ pane: this.options.pane }, style));
          else if (geom.type === "MultiPolygon") geom.coordinates.forEach((poly) => mk({ type: "Polygon", coordinates: poly }));
          else if (geom.type === "GeometryCollection") geom.geometries.forEach(mk);
          else if (geom.type === "MultiPoint") geom.coordinates.forEach((c) => mk({ type: "Point", coordinates: c }));
          if (layer) { layer.feature = f; if (!layer.options.pane || layer.options.pane === "overlayPane") layer.options.pane = this.options.pane || layer.options.pane; if (o.onEachFeature) o.onEachFeature(f, layer); this.addLayer(layer); }
        };
        mk(g);
      });
      return this;
    }
    resetStyle() { return this; }
  }

  // ---------- markers, tooltips, popups ----------
  class DivIcon { constructor(o) { this.options = Object.assign({ className: "leaflet-div-icon", iconSize: [12, 12], html: "" }, o || {}); } }
  class Icon extends DivIcon { constructor(o) { super(o); this.options.html = `<img src="${(o && o.iconUrl) || ""}" style="width:100%;height:100%">`; } }
  class Marker extends Layer {
    constructor(latlng, opts) { super(Object.assign({ pane: "markerPane", interactive: true }, opts || {})); this._ll = ll(latlng); this._defZ = 600; this._pop = null; }
    _el() {
      const ic = this.options.icon || new DivIcon(), o = ic.options, el = document.createElement("div");
      el.className = `leaflet-marker-icon ${o.className || ""}`; el.innerHTML = o.html || ""; const s = o.iconSize || [12, 12];
      if (s !== false) { el.style.width = s[0] + "px"; el.style.height = s[1] + "px"; }
      el.style.pointerEvents = this.options.interactive === false ? "none" : "auto"; return el;
    }
    _onAdd(map) {
      const ic = this.options.icon, o = (ic && ic.options) || {}, s = o.iconSize || [12, 12], a = o.iconAnchor || [s[0] / 2, s[1] / 2];
      this._elm = this._el();
      if (this.options.zIndexOffset) this._elm.style.zIndex = String(100 + this.options.zIndexOffset);
      this._mk = new ml.Marker({ element: this._elm, anchor: "top-left", offset: [-a[0], -a[1]], draggable: !!this.options.draggable }).setLngLat([this._ll.lng, this._ll.lat]).addTo(map._m);
      this._elm.addEventListener("click", (ev) => { this.fire("click", { latlng: this._ll, originalEvent: ev }); if (this._popC) this._openPopup(); });
      if (this._tipC) { this._tp = null; this._elm.addEventListener("mouseenter", () => this._openTip()); this._elm.addEventListener("mouseleave", () => this._closeTip()); }
      if (this.options.draggable) this._mk.on("dragend", () => { const l = this._mk.getLngLat(); this._ll = { lat: l.lat, lng: l.lng }; this.fire("dragend", { target: this }); });
    }
    _onRemove() { if (this._mk) this._mk.remove(); this._mk = null; this._closePopup(); this._closeTip(); }
    _applyPane() { if (!this._elm) return; const pi = this._paneInfo(); this._elm.style.display = pi.display === "none" ? "none" : ""; this._elm.style.opacity = String(pi.opacity); }
    _mlLayers() { return []; }
    setLatLng(p) { this._ll = ll(p); if (this._mk) this._mk.setLngLat([this._ll.lng, this._ll.lat]); return this; }
    getLatLng() { return this._ll; }
    getBounds() { return new Bounds(this._ll, this._ll); }
    setOpacity(v) { if (this._elm) this._elm.style.opacity = v; return this; }
    getElement() { return this._elm; }
    setIcon(i) { this.options.icon = i; if (this._map) { const m = this._map; this._remove(); this.addTo(m); } return this; }
    bindPopup(c, o) { this._popC = c; this._popO = o || {}; return this; }
    bindTooltip(c, o) { this._tipC = c; this._tipO = o || {}; return this; }
    _openPopup() { this._closePopup(); const c = typeof this._popC === "function" ? this._popC(this) : this._popC; const d = document.createElement("div"); if (c instanceof Node) d.appendChild(c); else d.innerHTML = c; this._pop = new ml.Popup({ offset: 10 }).setLngLat([this._ll.lng, this._ll.lat]).setDOMContent(d).addTo(this._map._m); }
    openPopup() { if (this._map) this._openPopup(); return this; }
    _closePopup() { if (this._pop) { this._pop.remove(); this._pop = null; } }
    _openTip() { const c = typeof this._tipC === "function" ? this._tipC(this) : this._tipC; const d = document.createElement("div"); d.className = `leaflet-tooltip ${(this._tipO && this._tipO.className) || ""}`; if (c instanceof Node) d.appendChild(c); else d.innerHTML = c; this._tp = new ml.Popup({ closeButton: false, closeOnClick: false, offset: 10, className: "ml-tooltip" }).setLngLat([this._ll.lng, this._ll.lat]).setDOMContent(d).addTo(this._map._m); }
    _closeTip() { if (this._tp) { this._tp.remove(); this._tp = null; } }
  }
  // Standalone tooltip (permanent labels) and popup, added as HTML markers / maplibre popups
  class Tooltip extends Layer {
    constructor(opts) { super(Object.assign({ pane: "tooltipPane" }, opts || {})); this._defZ = 650; this._content = ""; this._ll = null; }
    setLatLng(p) { this._ll = ll(p); if (this._mk) this._mk.setLngLat([this._ll.lng, this._ll.lat]); return this; }
    setContent(c) { this._content = c; if (this._elm) { if (c instanceof Node) { this._elm.innerHTML = ""; this._elm.appendChild(c); } else this._elm.innerHTML = c; } return this; }
    getContent() { return this._content; }
    _onAdd(map) {
      if (!this._ll) return; const d = this.options.direction || "right", anchor = { top: "bottom", bottom: "top", center: "center", left: "right", right: "left" }[d] || "left";
      this._elm = document.createElement("div"); this._elm.className = `leaflet-tooltip leaflet-tooltip-${d} ${this.options.className || ""}`; this._elm.style.pointerEvents = "none"; this._elm.style.position = "relative"; this._elm.style.opacity = this.options.opacity !== undefined ? this.options.opacity : 0.9;
      this.setContent(this._content);
      this._mk = new ml.Marker({ element: this._elm, anchor }).setLngLat([this._ll.lng, this._ll.lat]).addTo(map._m);
    }
    _onRemove() { if (this._mk) this._mk.remove(); this._mk = null; }
    _mlLayers() { return []; }
  }
  class Popup extends Evented {
    constructor(opts) { super(); this.options = opts || {}; this._content = ""; this._ll = null; }
    setLatLng(p) { this._ll = ll(p); return this; }
    setContent(c) { this._content = c; return this; }
    openOn(map) { this.close(); const d = document.createElement("div"); if (this._content instanceof Node) d.appendChild(this._content); else d.innerHTML = this._content; this._p = new ml.Popup({ maxWidth: (this.options.maxWidth || 300) + "px", className: this.options.className || "" }).setLngLat([this._ll.lng, this._ll.lat]).setDOMContent(d).addTo(map._m); this._p.on("close", () => this.fire("remove")); return this; }
    addTo(map) { return this.openOn(map); }
    close() { if (this._p) { this._p.remove(); this._p = null; } return this; }
    remove() { return this.close(); }
  }

  // ---------- controls ----------
  class Control {
    constructor(o) { this.options = Object.assign({ position: "topright" }, o || {}); }
    addTo(map) {
      this._map = map; const pos = { topleft: "top-left", topright: "top-right", bottomleft: "bottom-left", bottomright: "bottom-right" }[this.options.position] || "top-right";
      const self = this; this._el = this.onAdd(map); if (this._el && !this._el.classList.contains("leaflet-control")) this._el.classList.add("leaflet-control");
      this._ic = { onAdd: () => { const w = document.createElement("div"); w.className = "maplibregl-ctrl ml-ctrl-wrap"; w.appendChild(self._el); return w; }, onRemove: () => { if (self._el && self._el.parentNode) self._el.parentNode.removeChild(self._el); } };
      map._m.addControl(this._ic, pos); return this;
    }
    remove() { if (this._map && this._ic) { this._map._m.removeControl(this._ic); if (this.onRemove) this.onRemove(this._map); this._map = null; } return this; }
    getContainer() { return this._el; } getPosition() { return this.options.position; } setPosition(p) { this.options.position = p; return this; }
    onAdd() { return document.createElement("div"); }
  }
  // Layer control: no floating UI is needed (the app renders its own layer panel); it keeps the registry + fires overlayadd/overlayremove.
  class LayersControl extends Control {
    constructor(base, overlays, opts) { super(Object.assign({ position: "topright" }, opts || {})); this._items = []; Object.entries(base || {}).forEach(([n, l]) => this._reg(l, n, true)); Object.entries(overlays || {}).forEach(([n, l]) => this._reg(l, n, false)); }
    _reg(l, name, base) { if (!l) return; l._ctlLabel = name; l._ctlBase = !!base; this._items.push({ l, name, base: !!base }); }
    addOverlay(l, name) { this._reg(l, name, false); return this; }
    addBaseLayer(l, name) { this._reg(l, name, true); return this; }
    removeLayer(l) { this._items = this._items.filter((x) => x.l !== l); if (l) l._ctlLabel = undefined; return this; }
    onAdd() { const d = document.createElement("div"); d.className = "leaflet-control-layers leaflet-control ml-layers-stub"; d.style.display = "none"; return d; }
    expand() { return this; } collapse() { return this; }
  }
  class ScaleControl extends Control {
    addTo(map) { this._map = map; this._sc = new ml.ScaleControl({ unit: this.options.imperial === false ? "metric" : "imperial" }); map._m.addControl(this._sc, { topleft: "top-left", topright: "top-right", bottomleft: "bottom-left", bottomright: "bottom-right" }[this.options.position] || "bottom-left"); return this; }
    remove() { if (this._map && this._sc) this._map._m.removeControl(this._sc); return this; }
  }
  Control.extend = function (proto) { const C = class extends Control {}; Object.assign(C.prototype, proto); return C; };

  // ---------- DOM helpers ----------
  const DomEvent = { disableClickPropagation(el) { ["click", "dblclick", "mousedown", "touchstart", "wheel", "contextmenu"].forEach((t) => el.addEventListener(t, (e) => e.stopPropagation())); return DomEvent; }, disableScrollPropagation(el) { el.addEventListener("wheel", (e) => e.stopPropagation()); return DomEvent; }, stopPropagation(e) { (e.originalEvent || e).stopPropagation(); return DomEvent; }, preventDefault(e) { (e.originalEvent || e).preventDefault(); return DomEvent; }, on: (el, t, f) => { el.addEventListener(t, f); return DomEvent; }, off: (el, t, f) => { el.removeEventListener(t, f); return DomEvent; } };
  const DomUtil = { create(tag, cls, parent) { const e = document.createElement(tag); if (cls) e.className = cls; if (parent) parent.appendChild(e); return e; }, addClass: (e, c) => e.classList.add(...c.split(" ")), removeClass: (e, c) => e.classList.remove(...c.split(" ")), hasClass: (e, c) => e.classList.contains(c) };

  // ---------- public namespace ----------
  const L = {
    version: "1.9.4-maplibre-compat", isMaplibreCompat: true,
    map: (c, o) => new MapShim(c, o), Map: MapShim,
    latLng: LatLng, LatLng: LatLng, latLngBounds: (a, b) => new Bounds(a, b), LatLngBounds: Bounds, bounds: (a, b) => new Bounds(a, b),
    point: (x, y) => ({ x, y }), Point: (x, y) => ({ x, y }),
    tileLayer: (u, o) => new TileLayer(u, o), TileLayer, imageOverlay: (u, b, o) => new ImageOverlay(u, b, o), ImageOverlay,
    circleMarker: (p, o) => new CircleMarker(p, o), CircleMarker, circle: (p, o, l) => new Circle(p, o, l), Circle,
    polygon: (p, o) => new Polygon(p, o), Polygon, rectangle: (b, o) => new Rectangle(b, o), Rectangle, polyline: (p, o) => new Polyline(p, o), Polyline,
    layerGroup: (l, o) => new LayerGroup(l, o), LayerGroup, featureGroup: (l, o) => new FeatureGroup(l, o), FeatureGroup,
    geoJSON: (d, o) => new GeoJSON(d, o), geoJson: (d, o) => new GeoJSON(d, o), GeoJSON,
    marker: (p, o) => new Marker(p, o), Marker, divIcon: (o) => new DivIcon(o), DivIcon, icon: (o) => new Icon(o), Icon,
    tooltip: (o) => new Tooltip(o), Tooltip, popup: (o) => new Popup(o), Popup,
    canvas: (o) => ({ options: o || {}, _canvasStub: true }), svg: (o) => ({ options: o || {} }),
    control: Object.assign((o) => new Control(o), { layers: (b, o, opts) => new LayersControl(b, o, opts), scale: (o) => new ScaleControl(o), zoom: (o) => new Control(o), attribution: (o) => new Control(o) }), Control,
    DomEvent, DomUtil, Evented, Layer,
    CRS: { EPSG3857: {} }, Util: { extend: Object.assign, stamp: (o) => (o._uid = o._uid || ++UID), setOptions: (o, x) => (o.options = Object.assign({}, o.options, x)) },
    Browser: { retina: window.devicePixelRatio > 1, mobile: /Mobi/i.test(navigator.userAgent) },
    noConflict() { return L; },
  };
  // renderer option: vector layers created with { renderer: L.canvas(...) } are accepted and ignored (WebGL renders them)
  window.L = L;
})();
