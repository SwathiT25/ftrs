/* Fotress_SICD-style Map Right-Click Context Menu
 * Mirrors Fotress_SICD/frontend/geoint/src/components/layout/MapContextMenu.tsx */
(function () {
  "use strict";

  const COORD_PRECISION = 6;
  const GOOGLE_MAPS_MIN_ZOOM = 2;
  const GOOGLE_MAPS_MAX_ZOOM = 21;
  const GOOGLE_EARTH_DISTANCE_AT_ZOOM_0 = 248500000;
  const GOOGLE_EARTH_MIN_DISTANCE = 150;
  const GOOGLE_EARTH_MAX_DISTANCE = 65000000;

  const clamp = (v, min, max) => Math.min(max, Math.max(min, v));
  const wrapLng = (lng) => {
    const w = ((((lng + 180) % 360) + 360) % 360) - 180;
    return Object.is(w, -0) ? 0 : w;
  };
  const fmtCoords = (lat, lng) => `${lat.toFixed(COORD_PRECISION)}, ${lng.toFixed(COORD_PRECISION)}`;

  function googleMapsUrl(lat, lng, zoom) {
    const latT = clamp(lat, -90, 90).toFixed(COORD_PRECISION);
    const lngT = wrapLng(lng).toFixed(COORD_PRECISION);
    const zT = String(Number(clamp(zoom, GOOGLE_MAPS_MIN_ZOOM, GOOGLE_MAPS_MAX_ZOOM).toFixed(2)));
    return `https://www.google.com/maps/place/${latT},${lngT}/@${latT},${lngT},${zT}z`;
  }

  function googleEarthUrl(lat, lng, zoom) {
    const cLat = clamp(lat, -90, 90);
    const dist = Math.round(
      clamp(
        (GOOGLE_EARTH_DISTANCE_AT_ZOOM_0 * Math.cos((cLat * Math.PI) / 180)) / (2 ** zoom),
        GOOGLE_EARTH_MIN_DISTANCE,
        GOOGLE_EARTH_MAX_DISTANCE,
      ),
    );
    return `https://earth.google.com/web/@${cLat.toFixed(COORD_PRECISION)},${wrapLng(lng).toFixed(COORD_PRECISION)},0a,${dist}d,35y,0h,0t,0r`;
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* fallback below */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.cssText = "position:fixed;left:-9999px;top:-9999px;opacity:0;";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return ok;
    } catch (_) {
      return false;
    }
  }

  function formatDms(deg, posHem, negHem) {
    const abs = Math.abs(deg);
    const d = Math.floor(abs);
    const mFloat = (abs - d) * 60;
    const m = Math.floor(mFloat);
    const s = ((mFloat - m) * 60).toFixed(1);
    return `${d}°${String(m).padStart(2, "0")}'${s.padStart(4, "0")}"${deg >= 0 ? posHem : negHem}`;
  }

  let menuEl = null;
  let toastEl = null;
  let toastTimer = 0;
  let current = null;

  function showToast(text, x, y) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "nl-ctx-toast";
      toastEl.setAttribute("role", "status");
      document.body.appendChild(toastEl);
    }
    clearTimeout(toastTimer);
    const estW = 160;
    toastEl.textContent = text;
    toastEl.style.left = `${Math.min(Math.max(x, estW / 2 + 8), window.innerWidth - estW / 2 - 8)}px`;
    toastEl.style.top = `${Math.min(y + 12, window.innerHeight - 48)}px`;
    toastEl.hidden = false;
    toastTimer = setTimeout(() => { if (toastEl) toastEl.hidden = true; }, 1600);
  }

  function closeMenu() {
    if (menuEl) menuEl.hidden = true;
    current = null;
  }

  function ensureMenu() {
    if (menuEl) return menuEl;
    menuEl = document.createElement("div");
    menuEl.id = "mapContextMenu";
    menuEl.className = "nl-ctx-menu";
    menuEl.setAttribute("role", "menu");
    menuEl.hidden = true;
    menuEl.innerHTML = `
      <button type="button" class="nl-ctx-item nl-ctx-coords" id="ctxCopyCoordsBtn" role="menuitem" title="Copy coordinates to clipboard">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/></svg>
        <span id="ctxCoordsText" class="nl-ctx-coords-text"></span>
      </button>
      <div class="nl-ctx-sep"></div>
      <div class="nl-ctx-label">Quick actions</div>
      <button type="button" class="nl-ctx-item" id="ctxWhatsHereBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/></svg>
        <span>What's here?</span>
      </button>
      <button type="button" class="nl-ctx-item" id="ctxCopyGeoJsonBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5c0 1.1.9 2 2 2h1"/><path d="M16 21h1a2 2 0 0 0 2-2v-5c0-1.1.9-2 2-2a2 2 0 0 1-2-2V5a2 2 0 0 0-2-2h-1"/></svg>
        <span>Copy as GeoJSON</span>
      </button>
      <button type="button" class="nl-ctx-item" id="ctxCenterHereBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="22" y1="12" x2="18" y2="12"/><line x1="6" y1="12" x2="2" y2="12"/><line x1="12" y1="6" x2="12" y2="2"/><line x1="12" y1="22" x2="12" y2="18"/></svg>
        <span>Center map here</span>
      </button>
      <button type="button" class="nl-ctx-item" id="ctxZoomInHereBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>
        <span>Zoom in here</span>
      </button>
      <div class="nl-ctx-sep"></div>
      <button type="button" class="nl-ctx-item" id="ctxGoogleMapsBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14.106 5.553a2 2 0 0 0 1.788 0l3.659-1.83A1 1 0 0 1 21 4.619v12.764a1 1 0 0 1-.553.894l-4.553 2.277a2 2 0 0 1-1.788 0l-4.212-2.106a2 2 0 0 0-1.788 0l-3.659 1.83A1 1 0 0 1 3 19.381V6.618a1 1 0 0 1 .553-.894l4.553-2.277a2 2 0 0 1 1.788 0z"/><path d="M15 5.764v15"/><path d="M9 3.236v15"/></svg>
        <span>View in Google Maps</span>
      </button>
      <button type="button" class="nl-ctx-item" id="ctxGoogleEarthBtn" role="menuitem">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/></svg>
        <span>View in Google Earth</span>
      </button>
    `;
    document.body.appendChild(menuEl);

    const getZoom = (map) => (map && map._m ? map._m.getZoom() : (map ? Math.max(0, map.getZoom() - 1) : 6));

    menuEl.querySelector("#ctxCopyCoordsBtn").addEventListener("click", async () => {
      if (!current) return;
      const { lat, lng, x, y } = current;
      closeMenu();
      const ok = await copyText(fmtCoords(lat, lng));
      showToast(ok ? "Copied to clipboard" : "Could not copy", x, y);
    });

    menuEl.querySelector("#ctxCopyGeoJsonBtn").addEventListener("click", async () => {
      if (!current) return;
      const { lat, lng, x, y } = current;
      closeMenu();
      const feature = { type: "Feature", geometry: { type: "Point", coordinates: [lng, lat] }, properties: {} };
      const ok = await copyText(JSON.stringify(feature, null, 2));
      showToast(ok ? "Copied to clipboard" : "Could not copy", x, y);
    });

    menuEl.querySelector("#ctxCenterHereBtn").addEventListener("click", () => {
      if (!current) return;
      const { lat, lng } = current;
      closeMenu();
      const map = window.worldMapState?.map;
      if (!map) return;
      if (map._m) map._m.flyTo({ center: [lng, lat] });
      else map.panTo([lat, lng]);
    });

    menuEl.querySelector("#ctxZoomInHereBtn").addEventListener("click", () => {
      if (!current) return;
      const { lat, lng } = current;
      closeMenu();
      const map = window.worldMapState?.map;
      if (!map) return;
      if (map._m) map._m.flyTo({ center: [lng, lat], zoom: map._m.getZoom() + 1 });
      else map.setView([lat, lng], map.getZoom() + 1);
    });

    menuEl.querySelector("#ctxGoogleMapsBtn").addEventListener("click", () => {
      if (!current) return;
      const { lat, lng } = current;
      const z = getZoom(window.worldMapState?.map);
      closeMenu();
      window.open(googleMapsUrl(lat, lng, z), "_blank", "noopener,noreferrer");
    });

    menuEl.querySelector("#ctxGoogleEarthBtn").addEventListener("click", () => {
      if (!current) return;
      const { lat, lng } = current;
      const z = getZoom(window.worldMapState?.map);
      closeMenu();
      window.open(googleEarthUrl(lat, lng, z), "_blank", "noopener,noreferrer");
    });

    menuEl.querySelector("#ctxWhatsHereBtn").addEventListener("click", async () => {
      if (!current) return;
      const { lat, lng } = current;
      closeMenu();
      const map = window.worldMapState?.map;
      if (!map || !window.L) return;
      const dms = `${formatDms(lat, "N", "S")} · ${formatDms(lng, "E", "W")}`;
      const pop = window.L.popup({ maxWidth: 290 })
        .setLatLng([lat, lng])
        .setContent(`<div class="nl-whats-here"><strong>Location Info</strong><div class="nl-wh-coords mono">${fmtCoords(lat, lng)}</div><div class="nl-wh-dms">${dms}</div><div class="nl-wh-place" id="nlWhPlace">Looking up nearby place…</div></div>`)
        .openOn(map);
      const geocodeBase = (window.NL_TILES && window.NL_TILES.geocode) || "";
      const reverseUrl = geocodeBase ? geocodeBase.replace(/\/search\/?$/, "/reverse") : "";
      let placeText = "";
      if (reverseUrl) {
        try {
          const r = await fetch(`${reverseUrl}?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lng)}&format=json`);
          if (r.ok) {
            const d = await r.json();
            if (d && d.display_name) placeText = d.display_name;
          }
        } catch (_) { /* offline or reverse unavailable */ }
      }
      const el = document.getElementById("nlWhPlace");
      if (el) el.textContent = placeText || "No offline gazetteer match nearby.";
      void pop;
    });

    document.addEventListener("mousedown", (e) => {
      if (menuEl && !menuEl.hidden && !menuEl.contains(e.target)) closeMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && menuEl && !menuEl.hidden) closeMenu();
    });
    return menuEl;
  }

  function openMenu(lat, lng, clientX, clientY) {
    const el = ensureMenu();
    current = { lat, lng, x: clientX, y: clientY };
    el.querySelector("#ctxCoordsText").textContent = fmtCoords(lat, lng);
    el.hidden = false;
    const rect = el.getBoundingClientRect();
    const left = Math.min(Math.max(8, clientX), Math.max(8, window.innerWidth - rect.width - 8));
    const top = Math.min(Math.max(8, clientY), Math.max(8, window.innerHeight - rect.height - 8));
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
  }

  function attach(map) {
    if (!map || map.__nlContextMenu) return;
    map.__nlContextMenu = true;
    const container = map.getContainer();
    container?.addEventListener("contextmenu", (ev) => ev.preventDefault());
    map.on("contextmenu", (e) => {
      if (!e || !e.latlng) return;
      const oe = e.originalEvent || {};
      oe.preventDefault?.();
      openMenu(e.latlng.lat, e.latlng.lng, oe.clientX ?? 200, oe.clientY ?? 200);
    });
    map.on("movestart zoomstart click", closeMenu);
  }

  const wait = setInterval(() => {
    const map = window.worldMapState && window.worldMapState.map;
    if (map) {
      clearInterval(wait);
      attach(map);
    }
  }, 200);
})();
