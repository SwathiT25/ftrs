/* GeoInt-style map control stack (top-right), in this order:
 *   zoom in / zoom out / compass (click = reset north + pitch; icon rotates with the map)   [MapLibre NavigationControl, added in the shim]
 *   globe       toggles the globe projection (MapLibre 5)
 *   base map    the existing Dark OSM / Light OSM / Satellite chooser
 *   search      offline place search (map/search.js)
 * Rotate: right-drag or two fingers.  Tilt: ctrl+drag or two-finger vertical drag. */
(function () {
  "use strict";
  const ml = window.maplibregl;
  const mlMap = () => { const m = window.worldMapState && window.worldMapState.map; return m && m._m ? m._m : null; };

  class GlobeControl {
    onAdd(map) {
      this._map = map;
      const box = this._el = document.createElement("div"); box.className = "maplibregl-ctrl maplibregl-ctrl-group nl-globe-ctrl";
      const b = this._btn = document.createElement("button"); b.type = "button"; b.id = "mapGlobeBtn";
      b.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.8 3 2.8 15 0 18M12 3c-2.8 3-2.8 15 0 18"/></svg>';
      b.addEventListener("click", () => {
        const globe = this._isGlobe();
        map.setProjection({ type: globe ? "mercator" : "globe" });
      });
      box.appendChild(b);
      this._sync = () => {
        const g = this._isGlobe();
        b.classList.toggle("active", g); b.setAttribute("aria-pressed", String(g));
        b.title = b.ariaLabel = g ? "Switch to flat map" : "Switch to globe";
      };
      map.on("projectiontransition", this._sync); this._sync();
      return box;
    }
    _isGlobe() { const p = this._map.getProjection && this._map.getProjection(); return !!p && p.type === "globe"; }
    onRemove() { this._map.off("projectiontransition", this._sync); this._el.remove(); this._map = null; }
  }

  // wraps an existing DOM element as a MapLibre control so it sits in the same stack
  class ElementControl {
    constructor(el) { this._el = el; }
    onAdd() { const box = document.createElement("div"); box.className = "maplibregl-ctrl nl-ctrl-slot"; box.appendChild(this._el); return box; }
    onRemove() { this._el.remove(); }
  }

  function setup(m) {
    if (!ml || m.__nlControls) return; m.__nlControls = true;
    const globe = new GlobeControl(); m.addControl(globe, "top-right");
    const search = document.getElementById("mapSearchWrap");
    if (search) m.addControl(new ElementControl(search), "top-right");
    // the base-map chooser is added later by app.js; keep the stack order (zoom/compass, globe, base map, search) once it exists
    const reorder = () => {
      const c = m.getContainer().querySelector(".maplibregl-ctrl-top-right"); if (!c) return false;
      const nav = c.querySelector(".maplibregl-ctrl-zoom-in")?.closest(".maplibregl-ctrl");
      const g = c.querySelector(".nl-globe-ctrl"), base = c.querySelector(".basemap-control")?.closest(".maplibregl-ctrl") || c.querySelector(".basemap-control"), s = c.querySelector(".nl-ctrl-slot");
      if (!base) return false;
      [nav, g, base, s].forEach((el) => el && c.appendChild(el));
      return true;
    };
    let tries = 0; const t = setInterval(() => { if (reorder() || ++tries > 120) clearInterval(t); }, 500);
  }

  const wait = setInterval(() => { const m = mlMap(); if (m) { clearInterval(wait); if (m.loaded() || m.getStyle()) setup(m); else m.once("load", () => setup(m)); } }, 200);
})();
