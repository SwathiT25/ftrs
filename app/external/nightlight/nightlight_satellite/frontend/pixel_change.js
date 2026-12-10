/* BBOX heat-map change detection inside the existing Change Detection page (no page / section of its own).
 *  - for the selected target + BBOX radius: nights that are mostly cloud are eliminated ("Fully cloudy"), every usable night is a heat map of the pixel radiance
 *    (black = no light, green = low, yellow = average, red = peak), the dashboard stores each night's peak; change = after minus before (alerts drawn as rings with before -> after nW)
 *  - the existing timeline chips show cloud / flag / alerts per night; Spike Telemetry text shows the night's status, peak, flag and alerts; the bell is empty (no alerts there).
 * Data: outputs/change_pixel/heat/<region>_r<R>.json and heat/<region>/r<R>/<night>.png (written by change_pixel/13_heat.py). */
(function () {
  "use strict";
  const BASE = "/outputs/change_pixel/heat/";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  const S = { tok: 0, opacity: 1, base: "dark", dnbOn: false, region: null, night: null, data: null, cache: {}, regions: null, aoiMap: {}, ov: null, grp: null, focusSpike: null, pinNight: null, openKey: null, openData: null, mapClickBound: false };
  const map = () => window.worldMapState && window.worldMapState.map;
  const key = (name) => String(name || "").replace(/ /g, "_");
  const radius = () => { let r = 20; try { r = typeof currentAoiRegionRadiusKm === "number" ? currentAoiRegionRadiusKm : 20; } catch (_) { /* default */ } return Math.max(5, Math.min(50, Math.round(r / 5) * 5)); };
  async function getJson(u) { try { const r = await fetch(u, { cache: "no-store" }); return r.ok ? await r.json() : null; } catch (_) { return null; } }
  async function loadRegions(force) {
    if (!S.regions || force) {
      S.regions = (await getJson(BASE + "regions.json")) || [];
      // the user's AOI monitors: the page knows them by name, the heat-map files by id (aoi-xxxxxxxx)
      const mons = await getJson("/api/v1/aoi/monitors"); S.aoiMap = {};
      ((mons && mons.monitors) || []).forEach((m) => { S.aoiMap[key(m.name)] = m.id; });
    }
    return S.regions;
  }
  const isAoi = (r) => /^aoi-[0-9a-f]{8}$/.test(r || "");
  async function loadData() { const k = isAoi(S.region) ? `${S.region}_aoi` : `${S.region}_r${radius()}`; if (!S.cache[k]) S.cache[k] = await getJson(`${BASE}${k}.json`); S.data = S.cache[k]; return S.data; }
  const nightObj = (d) => S.data && S.data.nights.find((n) => n.night === d);
  const pane = (name, z) => { const m = map(); if (!m) return undefined; let p = m.getPane(name); if (!p) { p = m.createPane(name); p.style.zIndex = z; p.style.pointerEvents = "none"; } return name; };
  function clip() {
    const m = map(); if (!m || !S.bounds) return; const lab = m.getPane("pcLabels"), osm = m.getPane("pcOsm");
    if (window.NL_ENGINE === "maplibre") {          // clip to the lat/lng box; the shim keeps the polygon in step with rotation, tilt and globe
      const g = `geo(${S.bounds[0][0]}, ${S.bounds[0][1]}, ${S.bounds[1][0]}, ${S.bounds[1][1]})`; if (lab) lab.style.clip = g; if (osm) osm.style.clip = g; return;
    }
    const nw = m.latLngToLayerPoint([S.bounds[1][0], S.bounds[0][1]]), se = m.latLngToLayerPoint([S.bounds[0][0], S.bounds[1][1]]), r = `rect(${nw.y}px, ${se.x}px, ${se.y}px, ${nw.x}px)`;
    if (lab) lab.style.clip = r; if (osm) osm.style.clip = r;
  }
  function frames(hide) { const m = map(), p = m && m.getPane("aoiFrames"); if (p) p.style.display = hide ? "none" : ""; if (p && !hide) p.style.opacity = 0.85; }       // the page's raw-DNB frame under the box would be a second picture of the same night

  function addOsm(d) {                                                  // real OpenStreetMap under the heat map, inside the box only (visible when the opacity is lowered)
    const m = map(), L = window.L; if (!m || !L || S.base !== "osm" || !S.grp) return;
    L.tileLayer(window.NL_TILES.osm, { pane: pane("pcOsm", 405), maxZoom: 19, attribution: window.NL_TILES.attribution }).addTo(S.grp); S.bounds = d.bounds; clip(); m.on("move zoom viewreset", clip);
  }
  // the analysed BBOX: a single authoritative cyan outline above the heat map (suppress duplicate aoiOutline while active)
  function setAoiOutlineVis(show) { const m = map(), p = m && m.getPane && m.getPane("aoiOutline"); if (p) p.style.display = show ? "" : "none"; }
  function outline(d) { const m = map(), L = window.L; if (!m || !L || !S.grp || !d || !d.bounds) return;
    setAoiOutlineVis(false);
    if (d.aoi && d.polygon && d.polygon.length > 2) L.polygon(d.polygon, { pane: pane("pcBox", 600), color: "#06b6d4", weight: 2.5, fill: false, interactive: false, className: "pc-bbox-line" }).addTo(S.grp);   // the outline the user drew
    else L.rectangle(d.bounds, { pane: pane("pcBox", 600), color: "#06b6d4", weight: 2.5, fill: false, interactive: false, className: "pc-bbox-line" }).addTo(S.grp); }
  function clearLayers() { const m = map(); if (m) { if (S.ov) m.removeLayer(S.ov); if (S.grp) m.removeLayer(S.grp); } S.ov = null; S.grp = null; S.lbl = null; S.bounds = null; setAoiOutlineVis(true); if (m) m.off("move zoom viewreset", clip); }
  const spikeKey = (c, a) => `${S.night || a.first_date || ""}|${(+c[0]).toFixed(2)}|${(+c[1]).toFixed(2)}|${a.kind || "SPIKE"}`;
  function closeAllSpikeCards() {
    S.openKey = null;
    S.openData = null;
    const fc = $("pcSpikeFloatingCard");
    if (fc) fc.classList.remove("is-open");
    document.querySelectorAll(".pc-spike-mk.is-open").forEach((el) => el.classList.remove("is-open"));
  }
  function positionFloatingCard() {
    const fc = $("pcSpikeFloatingCard"), m = map();
    if (!fc || !fc.classList.contains("is-open") || !m || !S.openData) return;
    const cont = m.getContainer && m.getContainer();
    if (!cont) return;
    const mw = cont.clientWidth || 900, mh = cont.clientHeight || 700;
    const cw = fc.offsetWidth || 260, ch = fc.offsetHeight || 105;
    const pt = m.latLngToContainerPoint(S.openData.c);
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    if (S.bounds && m.latLngToContainerPoint) {
      const nw = m.latLngToContainerPoint([S.bounds[1][0], S.bounds[0][1]]);
      const se = m.latLngToContainerPoint([S.bounds[0][0], S.bounds[1][1]]);
      const bLeft = Math.min(nw.x, se.x), bRight = Math.max(nw.x, se.x);
      const bTop = Math.min(nw.y, se.y), bBottom = Math.max(nw.y, se.y);
      const pad = 14, safeRight = mw - 56, safeBottom = mh - 68;
      let left, top;
      if (bRight + pad + cw <= safeRight) {
        left = bRight + pad;
        top = clamp(pt.y - ch / 2, 12, safeBottom - ch);
      } else if (bLeft - pad - cw >= 12) {
        left = bLeft - pad - cw;
        top = clamp(pt.y - ch / 2, 12, safeBottom - ch);
      } else if (bTop - pad - ch >= 12) {
        left = clamp(pt.x - cw / 2, 12, safeRight - cw);
        top = bTop - pad - ch;
      } else if (bBottom + pad + ch <= safeBottom) {
        left = clamp(pt.x - cw / 2, 12, safeRight - cw);
        top = bBottom + pad;
      } else {
        left = 12;
        top = 12;
      }
      fc.style.left = `${Math.round(left)}px`;
      fc.style.top = `${Math.round(top)}px`;
      return;
    }
    fc.style.left = `${Math.round(clamp(pt.x + 24, 12, mw - cw - 56))}px`;
    fc.style.top = `${Math.round(clamp(pt.y - ch / 2, 12, mh - ch - 68))}px`;
  }
  function openSpikeCard(keyId, c, a) {
    const m = map();
    const cont = m && m.getContainer && m.getContainer();
    if (!cont) return;
    let fc = $("pcSpikeFloatingCard");
    if (!fc) {
      fc = document.createElement("div");
      fc.id = "pcSpikeFloatingCard";
      fc.className = "pc-spike-card pc-spike-floating";
      fc.addEventListener("click", (ev) => ev.stopPropagation());
      cont.appendChild(fc);
    }
    const col = a.kind === "NEW PEAK LIGHT" ? "#ef4444" : (KIND_COLOR[a.kind] || "#ef4444");
    const px = Number(a.px || 1);
    const deltaNum = (Number.isFinite(+a.after_nw) && Number.isFinite(+a.before_nw)) ? (+a.after_nw - +a.before_nw) : null;
    const deltaStr = deltaNum !== null ? `${deltaNum >= 0 ? "+" : ""}${deltaNum.toFixed(1)} nW` : "";
    const pctStr = (deltaNum !== null && +a.before_nw > 0) ? ` (+${Math.round((deltaNum / +a.before_nw) * 100)}%)` : "";
    const km2 = a.area_km2 ?? a.footprint_km2;
    const dateStr = a.night || a.first_date || S.night || "—";
    const metaParts = [];
    if (a.before_night) metaParts.push(`vs ${esc(a.before_night)}`);
    metaParts.push(`${px} px${km2 ? ` (${km2} km²)` : ""}`);
    if (a.cloud_pct != null) metaParts.push(`cloud ${a.cloud_pct}%`);
    if (a.moon_pct != null) metaParts.push(`moon ${a.moon_pct}%`);
    fc.style.setProperty("--ring-col", col);
    fc.innerHTML = `<div class="pc-spike-card-hd"><span class="pc-spike-kind" style="color:${col}">▲ ${esc(a.kind || "SPIKE")}</span><span class="pc-spike-date">${esc(dateStr)}</span><button type="button" class="pc-spike-close" aria-label="Close">×</button></div>`
      + `<div class="pc-spike-val">${a.before_nw} → <strong>${a.after_nw} nW</strong> <span class="pc-lbl-delta">${esc(deltaStr)}${esc(pctStr)}</span></div>`
      + `<div class="pc-spike-meta">${metaParts.join(" · ")}</div>`
      + `<div class="pc-spike-coord">${(+c[0]).toFixed(4)}, ${(+c[1]).toFixed(4)}</div>`;
    fc.querySelector(".pc-spike-close")?.addEventListener("click", (ev) => { ev.stopPropagation(); closeAllSpikeCards(); });
    S.openKey = keyId;
    S.openData = { c, a };
    fc.classList.add("is-open");
    positionFloatingCard();
  }
  function bindMapClose() {
    const m = map();
    if (!m || S.mapClickBound) return;
    S.mapClickBound = true;
    m.on("click", () => closeAllSpikeCards());
    m.on("move zoom", () => positionFloatingCard());
  }
  function spikeSvg(col, focused) {
    return `<svg class="pc-spike-svg" viewBox="0 0 44 44" width="38" height="38" aria-hidden="true">`
      + `<circle cx="22" cy="22" r="18" fill="none" stroke="${col}" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.75"/>`
      + `<circle cx="22" cy="22" r="11" fill="${col}" fill-opacity="${focused ? "0.22" : "0.14"}" stroke="#EEEEF5" stroke-width="1.8"/>`
      + `<path d="M22 13 L27 22 L22 31 L17 22 Z" fill="${col}" stroke="#EEEEF5" stroke-width="1.2"/>`
      + `<circle cx="22" cy="22" r="2.6" fill="#EEEEF5"/>`
      + `</svg>`;
  }
  function drawAlertMarker(c, a, focused) {
    const m = map(), L = window.L; if (!m || !L || !S.grp || !c) return;
    bindMapClose();
    const col = a.kind === "NEW PEAK LIGHT" ? "#ef4444" : (KIND_COLOR[a.kind] || "#ef4444");
    const keyId = spikeKey(c, a);
    const isOpen = S.openKey === keyId;
    const html = `<div class="pc-spike-pulse${focused || isOpen || a.kind === "NEW PEAK LIGHT" ? " is-active" : ""}" style="--ring-col:${col}"></div>`
      + `<button type="button" class="pc-spike-btn" title="Click for spike intensity details">${spikeSvg(col, focused || isOpen)}</button>`;
    const mk = L.marker(c, {
      pane: "markerPane",
      zIndexOffset: focused || isOpen ? 2500 : 1200,
      interactive: true,
      icon: L.divIcon({ className: `pc-spike-mk${isOpen ? " is-open" : ""}`, iconSize: [44, 44], iconAnchor: [22, 22], html })
    }).addTo(S.grp);
    const el = mk.getElement && mk.getElement();
    if (el) {
      const btn = el.querySelector(".pc-spike-btn");
      if (btn) btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const wasOpen = S.openKey === keyId;
        closeAllSpikeCards();
        if (!wasOpen) {
          el.classList.add("is-open");
          openSpikeCard(keyId, c, a);
        }
      });
    }
    if (isOpen) openSpikeCard(keyId, c, a);
  }
  const enabled = () => { const t = $("regionSpikesToggle"); return !t || t.checked !== false; };
  const loadImg = (u) => new Promise((res, rej) => { const i = new Image(); i.onload = () => res(i); i.onerror = rej; i.src = u; });
  // Grabient palette (cream -> orange -> plum). Low light = plum, peak = cream. The python PNGs still hold green->yellow->red; it is recoloured here.
  const GRAB = ["#4f1b49","#5c1f4c","#69244f","#772a51","#873252","#983b52","#a94550","#b9524c","#c96047","#d66f42","#e17f3e","#ea8f3d","#f09d3f","#f5aa47","#f8b552","#fac061","#fbc970","#fdd180","#fed98f","#ffdf9d","#ffe4ac","#ffe9ba","#ffedc5","#fff1d0"].map((h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16)));
  function grabient(r, g) { const t = r < 255 ? (r / 255) * 0.5 : 0.5 + 0.5 * Math.min(1, Math.max(0, (234 - g) / 211)), x = t * (GRAB.length - 1), i = Math.min(GRAB.length - 2, Math.floor(x)), f = x - i; return GRAB[i].map((c, k) => Math.round(c + (GRAB[i + 1][k] - c) * f)); }
  const KIND_COLOR = { "NEW PEAK LIGHT": "#ef4444", "NEW LIGHT": "#f59e0b", "LOST LIGHT": "#3b82f6", "PATTERN CHANGE": "#8b5cf6" };

  async function draw() {
    const tok = ++S.tok, m = map(), L = window.L; clearLayers(); if (!S.region) return; await loadData(); if (tok !== S.tok) return; frames(!(S.data && enabled() && S.dnbOn)); const d = S.data, n = d && nightObj(S.night); info();
    if (m && L && d && n && !n.usable && enabled()) {                                        // eliminated night: say so ON THE MAP (no heat map is drawn for it)
      S.grp = L.layerGroup().addTo(m); outline(d); const [[s0, w0], [n0, e0]] = d.bounds; addOsm(d);
      if (n.cloud_png) {                                                                         // show the cloud mask that eliminated the night: white = confident cloud, pale = safety buffer
        try { const ci = await loadImg(`${BASE}${S.region}/${d.dir || "r" + d.radius_km}/cloud_${S.night}.png`); if (tok !== S.tok) return; const K2 = 10, c2 = document.createElement("canvas"); c2.width = ci.width * K2; c2.height = ci.height * K2; const g2 = c2.getContext("2d"); g2.imageSmoothingEnabled = false; g2.drawImage(ci, 0, 0, c2.width, c2.height);
          S.ov = L.imageOverlay(c2.toDataURL("image/png"), d.bounds, { pane: pane("pcHeat", 590), opacity: S.opacity, interactive: false, className: "pc-pixel", attribution: "Cloud mask CLDMSK" }).addTo(m); } catch (_) { /* no cloud picture */ }
      }
      L.tooltip({ permanent: true, direction: "center", className: "pc-msg", pane: "markerPane" }).setLatLng([(s0 + n0) / 2, (w0 + e0) / 2]).setContent(`☁ ${esc(n.message)}`).addTo(S.grp); return;
    }
    if (m && L && d && !n && S.night && enabled()) {                                         // night missing from this box's heat-map file: flag it ON THE MAP too
      const last = d.nights && d.nights.length ? d.nights[d.nights.length - 1].night : null, [[s1, w1], [n1, e1]] = d.bounds;
      S.grp = L.layerGroup().addTo(m); outline(d); addOsm(d);
      const msg = last && S.night > last ? `⚑ Not processed yet · heat map built up to ${esc(last)}` : `⚑ No heat map for ${esc(S.night)} in this box`;
      L.tooltip({ permanent: true, direction: "center", className: "pc-msg", pane: "markerPane" }).setLatLng([(s1 + n1) / 2, (w1 + e1) / 2]).setContent(msg).addTo(S.grp); S.bounds = d.bounds; clip(); m.on("move zoom viewreset", clip); return;
    }
    const drawFocusedFallback = () => {
      if (!S.focusSpike || S.focusSpike.first_date !== S.night || !m || !L) return;
      if (!S.grp) S.grp = L.layerGroup().addTo(m);
      drawAlertMarker([+S.focusSpike.lat, +S.focusSpike.lon], S.focusSpike, true);
    };
    if (!m || !L || !d || !n || !n.usable || !enabled()) { drawFocusedFallback(); return; }
    const imgUrl = `${BASE}${S.region}/${d.dir || "r" + d.radius_km}/${S.night}.png`;
    let img; try { img = await loadImg(imgUrl); } catch (err) { console.error("[pixelChange] Failed to load heat-map image:", imgUrl, err); drawFocusedFallback(); return; }
    if (tok !== S.tok) return;
    // smooth but BRIGHT heat map: black (no light) cells are drawn as sharp black squares, the lit cells are glowed on top (blurring a colour into opaque black would dim it, so the colours are blurred on their own transparent layer)
    const K = 10, w = img.width, h = img.height, src = document.createElement("canvas"); src.width = w; src.height = h; const sg = src.getContext("2d"); sg.drawImage(img, 0, 0); const px = sg.getImageData(0, 0, w, h).data;
    const col = document.createElement("canvas"); col.width = w; col.height = h; const cg = col.getContext("2d"), ci = cg.createImageData(w, h);
    const cv = document.createElement("canvas"); cv.width = w * K; cv.height = h * K; const g = cv.getContext("2d");
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const p = (y * w + x) * 4, a = px[p + 3]; if (a === 0) continue;
      if (px[p] === 0 && px[p + 1] === 0 && px[p + 2] === 0) { g.fillStyle = "#000"; g.fillRect(x * K, y * K, K, K); } else { const q = grabient(px[p], px[p + 1]); ci.data[p] = q[0]; ci.data[p + 1] = q[1]; ci.data[p + 2] = q[2]; ci.data[p + 3] = 255; } }
    cg.putImageData(ci, 0, 0); g.imageSmoothingEnabled = true; g.imageSmoothingQuality = "high";
    g.filter = `blur(${Math.round(K * 0.9)}px)`; g.drawImage(col, 0, 0, w * K, h * K);                     // wide soft glow, no saturation/brightness boost (that made the plum/pink too hot)
    g.globalAlpha = 0.55; g.filter = `blur(${Math.round(K * 0.35)}px)`; g.drawImage(col, 0, 0, w * K, h * K); g.globalAlpha = 1; g.filter = "none";   // bright core
    S.grp = L.layerGroup().addTo(m); outline(d); addOsm(d);
    S.ov = L.imageOverlay(cv.toDataURL("image/png"), d.bounds, { pane: pane("pcHeat", 590), opacity: S.opacity, interactive: false, className: "pc-smooth", attribution: "BBOX heat map" }).addTo(m);                   // over the page's dark base map
    S.lbl = L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", { pane: pane("pcLabels", 592), maxZoom: 19, opacity: 0.95, attribution: "Labels © Esri" }).addTo(S.grp);   // place names on top of the heat map, inside the box only
    S.bounds = d.bounds; clip(); m.on("move zoom viewreset", clip);
    let drewFocused = false;
    const seenAlerts = new Set();
    d.alerts.filter((a) => a.night === S.night && a.bounds).forEach((a) => {
      const c = [(a.bounds[0][0] + a.bounds[1][0]) / 2, (a.bounds[0][1] + a.bounds[1][1]) / 2];
      const sk = spikeKey(c, a);
      if (seenAlerts.has(sk)) return;
      seenAlerts.add(sk);
      const isFocused = Boolean(S.focusSpike && S.focusSpike.first_date === S.night && Math.abs(c[0] - +S.focusSpike.lat) < 0.05 && Math.abs(c[1] - +S.focusSpike.lon) < 0.05);
      if (isFocused) drewFocused = true;
      drawAlertMarker(c, isFocused ? { ...a, ...S.focusSpike } : a, isFocused);
    });
    if (S.focusSpike && S.focusSpike.first_date === S.night && !drewFocused) {
      drawAlertMarker([+S.focusSpike.lat, +S.focusSpike.lon], S.focusSpike, true);
    }
  }
  function legend(st) {
    if (!st) return "";
    return `<div class="pc-scale"><i></i><div><span>black · no light &lt; ${st.lo} nW</span><span>orange · average ${st.mid.toFixed(1)} nW</span><span>cream · peak ≥ ${st.p95.toFixed(1)} nW</span></div><small>Grey = cloud / not observed</small></div>`;
  }
  function info() {
    try { renderAnalytics(); } catch (_) { /* optional */ }
    const el = $("regionSpikeInfo"); if (!el || !S.region) return; const d = S.data, n = d && nightObj(S.night);
    if (!d) { el.innerHTML = `<div style="color:var(--muted)">No heat-map data for this target yet (run change_pixel/13_heat.py).</div>`; return; }
    if (!n) {                                                                                    // night is not in this box's heat-map file: flag WHY instead of a bare "no data"
      const last = d.nights && d.nights.length ? d.nights[d.nights.length - 1].night : null;
      const why = last && S.night && S.night > last
        ? `⚑ Not processed yet: this box's heat map was built up to ${esc(last)}. The nightly grid, quality flags and cloud mask for ${esc(S.night)} have to be built (and the heat map re-run) before it can be flagged or drawn. On a bright-moon night the moon filter can also leave nothing usable.`
        : `⚑ This night is not in the heat-map file for this box (not observed over the box, or not processed).`;
      el.innerHTML = `<div><strong>BBOX heat map</strong> · ${esc(S.night || "—")}</div><div style="margin-top:3px;padding:5px 7px;border-radius:5px;background:color-mix(in srgb, var(--text-muted) 25%, transparent);font-weight:700;">${why}</div>`; return;
    }
    const al = d.alerts.filter((a) => a.night === S.night), sat = n.sats.join(" + ").replace(/NOAA(\d+)/g, "NOAA-$1");
    const pill = (t, c) => `<span class="pc-pill" style="--c:${c}">${t}</span>`;
    let h = `<div class="pc-head"><div><b>${esc(S.night)}</b><span class="pc-sub">${d.aoi ? "your AOI" : d.radius_km + " km box"} · ${esc(sat || "—")}</span></div>${!n.usable ? pill("CLOUDY", "var(--text-muted)") : n.flag ? pill("FLAGGED", "var(--amber)") : pill("CLEAR", "var(--text-secondary)")}</div>`;
    if (!n.usable) {
      const stat0 = (l, v) => `<div class="pc-st"><span class="l">${l}</span><b>${v}</b></div>`, src = (n.cloud_source || []).join(", ");
      h += `<div class="pc-flag pc-cloudmsg"><b>☁ Night not used</b><div>${esc(n.message)}</div></div>`
        + `<div class="pc-stats">${stat0("Cloud", `${n.cloud_pct}%`)}${stat0("Coverage", `${n.cover_pct}%`)}${stat0("Moon", `${n.moon_pct ?? "—"}%`)}</div>`
        + (n.cloud_png ? `<div class="pc-cloudkey"><i></i>White on the map = cloud (confident cloud + 1-cell buffer)</div>` : "")
        + `<details class="pc-src"><summary>Cloud-mask source files</summary><div class="mono">${src ? esc(src).split(", ").join("<br>") : "CLDMSK granule not found"}</div></details>`;
      el.innerHTML = h; return; }
    const stat = (l, v, sub) => `<div class="pc-st"><span class="l">${l}</span><b>${v}</b>${sub ? `<span class="s">${sub}</span>` : ""}</div>`, f3 = (v) => (Number.isFinite(+v) ? (+v).toFixed(3) : "—");
    h += `<div class="pc-stats">${stat("Peak", `${n.peak_nw} nW`, `${f3(n.peak_lat)}, ${f3(n.peak_lon)}`)}${stat("Mean", `${n.mean_nw} nW`)}${stat("Lit pixels", Number(n.lit_px).toLocaleString())}${stat("Red pixels", Number(n.red_px).toLocaleString())}${stat("Cloud", `${n.cloud_pct}%`)}${stat("Moon", `${n.moon_pct ?? "—"}%`)}</div>` + legend(d.stretch);
    if (n.flag) { const fp = String(n.flag).split(/\s*Masks:\s*/); h += `<div class="pc-flag"><b>⚑ Flagged night · not compared</b><div>${esc(fp[0])}</div>${fp[1] ? `<details><summary>Mask details</summary>${esc(fp[1])}</details>` : ""}</div>`; }
    h += al.length ? `<div style="margin-top:4px;"><b>Change vs ${esc(al[0].before_night)} (after − before)</b>${al.map((a) => `<div class="pc-al" style="border-left-color:${KIND_COLOR[a.kind]}"><b>${esc(a.kind)}</b> · ${a.px ? `${a.before_nw} → ${a.after_nw} nW · ${a.px} px (${a.area_km2} km²)` : `correlation ${a.corr}, peak moved ${a.peak_shift_km} km, bright area ${a.lit_change_pct}%`}</div>`).join("")}</div>`
      : `<div style="margin-top:4px;color:var(--muted)">${n.flag ? "" : "No change vs the previous clear night."}</div>`;
    el.innerHTML = h;
  }
  async function showRegion(name) { await loadRegions(); const k = S.aoiMap[key(name)] || key(name); if (!S.regions.includes(k)) return false; S.region = k; await loadData(); if (S.pinNight && nightObj(S.pinNight)) S.night = S.pinNight; else if (!S.night || !nightObj(S.night)) S.night = S.data && S.data.nights.length ? S.data.nights[S.data.nights.length - 1].night : null; await draw(); return true; }
  async function showAoi(id) {                       // a freshly built AOI (draft or monitor), by id
    if (!isAoi(id)) return false;
    S.cache = {}; S.region = id;
    await loadData();
    if (!S.data || !S.data.nights || !S.data.nights.length) {
      console.error("[pixelChange] No heat-map JSON data found for AOI:", id);
      return false;
    }
    const lastUsable = [...S.data.nights].reverse().find((x) => x.usable);
    S.night = lastUsable ? lastUsable.night : S.data.nights[S.data.nights.length - 1].night;
    await draw();
    return true;
  }
  async function refresh() {                          // new files on the server (an AOI became a monitor and got its alerts): reload the lists, the data and the bell
    S.cache = {}; await loadRegions(true); S.feed = null; try { await renderBell(); } catch (_) { /* bell is optional */ }
    if (S.region) { await loadData(); await draw(); }
  }
  const has = (name) => !!(S.regions && (S.regions.includes(key(name)) || S.aoiMap[key(name)]));
  function setNight(date) { if (!S.region || date === S.night) return; if (S.pinNight && date !== S.pinNight) return; S.night = date; draw(); }
  function clear(dropFocus = false) { try { S.data = null; renderAnalytics(); } catch (_) { /* optional */ } S.tok++; if (dropFocus) { S.focusSpike = null; S.pinNight = null; S.openKey = null; } clearLayers(); frames(false); S.region = null; S.data = null; }
  // timeline chips: how the box develops night by night
  function markTimeline() {
    try {
      if (!S.region || !S.data || typeof regionTl === "undefined" || !regionTl.active) return;
      document.querySelectorAll(".temporal-date-chip").forEach((c) => {
        const d = datasetTimeline.dates[+c.dataset.index] && datasetTimeline.dates[+c.dataset.index].night_id, n = d && nightObj(d); let bd = c.querySelector(".pc-chip-badge");
        if (!n) { if (bd) bd.remove(); return; } if (!bd) { bd = document.createElement("span"); c.appendChild(bd); }
        const t = !n.usable ? "☁" : n.flag ? "⚑" : n.alerts ? "▲" + n.alerts : "0", cls = !n.usable ? "cloud" : n.flag ? "warn" : n.alerts ? "on" : "off";
        if (bd.textContent !== t) bd.textContent = t; bd.className = "pc-chip-badge " + cls;
        bd.title = !n.usable ? n.message : n.flag ? "FLAGGED: " + n.flag : n.alerts ? `${n.alerts} change alert(s) vs the previous clear night` : "clear night, no change vs the previous clear night";
      });
    } catch (_) { /* timeline not drawn yet */ }
  }
  // ---- bell: NEW SPIKES only (a pixel group that turned RED = peak class, vs the previous clear night), June -> latest date ----
  const bellRows = () => {                                                  // overlapping monitored boxes (e.g. Korla-1 / Korla-2) see the same spike: list it once, with both site names
    const by = new Map();
    ((S.feed && S.feed.alerts) || []).filter((a) => a.kind === "NEW PEAK LIGHT").forEach((a) => { const k = `${a.first_date}|${(+a.lat).toFixed(2)}|${(+a.lon).toFixed(2)}`; if (!by.has(k)) by.set(k, { ...a, sites: [a.region] }); else by.get(k).sites.push(a.region); });
    return [...by.values()].map((a) => ({ ...a, region: a.sites[0], label: a.sites.join(" / ") })).sort((x, y) => (y.first_date + y.id).localeCompare(x.first_date + x.id));
  };
  async function renderBell() {
    if (!S.feed) S.feed = (await getJson("/outputs/change_pixel/region_alerts.json")) || { alerts: [] };
    const body = document.querySelector("#topbarAlertPopover .popover-body"), rows = bellRows(), badge = document.querySelector("#topbarAlertNoticeBtn .topbar-badge-indicator"); if (!body) return;
    const dates = (S.feed.peak_table || []).map((p) => p.date).sort(), span = dates.length ? `${dates[0]} → ${dates[dates.length - 1]}` : "";
    if (badge) { badge.style.display = rows.length ? "" : "none"; badge.title = `${rows.length} new spike(s)`; }
    body.innerHTML = `<div class="pc-bell-head"><b>New spikes</b> <span class="pc-mono">${rows.length} · ${esc(span)}</span></div>` + (rows.length ? rows.map((a) => `<div class="pc-al" data-id="${esc(a.id)}"><b style="color:var(--red-alert)">▲ NEW SPIKE</b> · ${esc(a.label)} · <b>${esc(a.first_date)}</b><br>
        <small>Intensity <b>${a.before_nw} → ${a.after_nw} nW</b> (+${(a.after_nw - a.before_nw).toFixed(1)} nW) · vs ${esc(a.before_night)}<br>Location ${(+a.lat).toFixed(4)}, ${(+a.lon).toFixed(4)} · ${a.px} px (${a.footprint_km2} km²) · cloud ${a.cloud_pct}% · moon ${a.moon_pct}%<br>${/^pending/.test(a.confirm || "") ? '<span style="color:var(--amber)">⏳ not confirmed yet — no clear night after it</span>' : '✔ ' + esc(a.confirm || "")}</small></div>`).join("") : `<span class="pc-mono">No new spikes.</span>`)
      + `<p class="pc-mono">A new spike is a pixel group that turned <span style="color:var(--red-alert)">red</span> (peak class of its box) compared with the previous clear night, after removing cloud, moonlight offset and one-cell shifts. Cloudy and flagged nights are skipped.</p>`;
    body.querySelectorAll(".pc-al").forEach((el) => el.onclick = () => {
      const p = $("topbarAlertPopover"); if (p) p.style.display = "none";
      $("topbarAlertNoticeBtn")?.classList.remove("is-active");
      gotoSpike(el.dataset.id);
    });
  }
  async function gotoSpike(id) {
    const a = bellRows().find((x) => x.id === id); if (!a) return;
    S.focusSpike = a;
    S.pinNight = a.first_date;
    S.night = a.first_date;
    S.openKey = spikeKey([+a.lat, +a.lon], a);
    try {
      const cand = (a.sites && a.sites.length ? a.sites : [a.region]).map((s) => String(s || "").trim().toLowerCase());
      const idx = AOI_REGIONS.findIndex((r) => cand.includes(r.name.trim().toLowerCase()));
      if (idx < 0) throw new Error("no preset");
      if (typeof showWindow === "function") showWindow("changeWindow");
      const sel = $("aoiTlRegion"); if (sel) sel.value = String(idx);
      await aoiTlSelectRegion(idx);
      if (typeof cdRange !== "undefined" && a.first_date) {
        if (!cdRange.startDate || a.first_date < cdRange.startDate) cdRange.startDate = a.first_date;
        if (!cdRange.endDate || a.first_date > cdRange.endDate) cdRange.endDate = a.first_date;
        if (typeof cdRenderCalendar === "function") cdRenderCalendar();
        if (typeof cdUpdateRangeReadout === "function") cdUpdateRangeReadout();
      }
      const m = map();
      if (m) m.setView([AOI_REGIONS[idx].lat, AOI_REGIONS[idx].lon], 10);
      S.night = a.first_date;
      await showRegion(AOI_REGIONS[idx].name);
      try { aoiTlStop(); } catch (_) { /* not playing */ }
      await cdSubmitAnalysis({ targetDate: a.first_date, autoPlay: false });
      try { aoiTlStop(); } catch (_) { /* not playing */ }
      const i = aoiTl.data && aoiTl.data.nights ? aoiTl.data.nights.findIndex((n) => n.date === a.first_date) : -1;
      if (i >= 0) await aoiTlGoTo(i, true);
      S.pinNight = null;
      S.night = a.first_date;
      await draw();
      info();
      if (m) m.setView([AOI_REGIONS[idx].lat, AOI_REGIONS[idx].lon], 10);
    } catch (_) {
      S.pinNight = null;
      const m = map(); if (m) m.setView([+a.lat, +a.lon], 10);
      await draw();
      info();
    }
  }
  function controls() {                                                 // opacity / basemap picker / real DNB, inside the existing "Spike Telemetry" card
    const info = $("regionSpikeInfo"); if (!info || $("pcCtl")) return;
    const d = document.createElement("div"); d.id = "pcCtl"; d.className = "pc-ctl";
    d.innerHTML = `<label>Heat map opacity <input type="range" id="pcOp" min="0" max="1" step="0.05" value="${S.opacity}"><span id="pcOpV" class="pc-mono">${Math.round(S.opacity * 100)}%</span></label>
      <div class="pc-ctl-row"><button type="button" id="pcChangeBasemapBtn" class="btn-micro" style="padding:3px 9px;font-size:10.5px;">Change Basemap</button><label><input type="checkbox" id="pcDnb" ${S.dnbOn ? "checked" : ""}> Real DNB data</label></div>`;
    info.parentNode.insertBefore(d, info);
    $("pcOp").addEventListener("input", (e) => { S.opacity = +e.target.value; $("pcOpV").textContent = Math.round(S.opacity * 100) + "%"; if (S.ov) S.ov.setOpacity(S.opacity); });
    $("pcChangeBasemapBtn").addEventListener("click", () => {
      if (typeof window.openBasemapPicker === "function") window.openBasemapPicker();
      else ($("mapLayersBtn") || $("panelOpenBasemapBtn"))?.click();
    });
    $("pcDnb").addEventListener("change", (e) => { S.dnbOn = e.target.checked; draw(); });
  }

  // ---- Section 03: peak intensity per night + KPIs (replaces the old radiance-trend chart) ----
  const dispName = () => (S.region || "").replace(/_/g, " ");
  const spikesOf = () => ((S.feed && S.feed.alerts) || []).filter((a) => a.kind === "NEW PEAK LIGHT" && a.region === dispName());
  function renderAnalytics() {
    const k = $("pcKpis"), c = $("pcPeakChart"); if (!k || !c) return; const d = S.data, n = d && nightObj(S.night);
    const card = (lab, val, sub, col) => `<div class="pc-kpi"><span class="l">${lab}</span><strong style="color:${col}">${val}</strong><span class="s">${sub}</span></div>`;
    if (!d) { k.innerHTML = card("Peak intensity", "—", "pick a target", "#ef4444") + card("Clear nights", "—", "", "#A6B0D0") + card("Cloud", "—", "", "#A6B0D0") + card("New spikes", "—", "", "#f59e0b"); c.innerHTML = `<div class="pc-mono">Select a target and press Submit to see the night-by-night peak intensity of its box.</div>`; return; }
    const ns = d.nights, clear = ns.filter((x) => x.usable).length, flagged = ns.filter((x) => x.flag).length, sp = spikesOf();
    k.innerHTML = card("Peak intensity", n && n.usable ? `${n.peak_nw} nW` : "—", n ? esc(n.night) : "", "#ef4444") + card("Clear nights", `${clear} / ${ns.length}`, `${ns.length - clear} cloudy / no data · ${flagged} flagged`, "#A6B0D0")
      + card("Cloud (this night)", n ? `${n.cloud_pct}%` : "—", n ? esc(n.status) : "", "#06b6d4") + card("New spikes", `${sp.length}`, "in this box, June → latest", "#f59e0b");
    const st = d.stretch || { mid: 2, p95: 8 }, W = 340, H = 118, top = 14, bot = 18, bw = W / ns.length, mx = Math.max(1, ...ns.filter((x) => x.usable).map((x) => x.peak_nw)), hh = H - top - bot;
    const spikeNights = new Set(sp.map((a) => a.first_date)); let g = ""; const pk = ns.filter((x) => x.usable).map((x) => x.peak_nw).sort((u, v) => u - v), q1 = pk[Math.floor(pk.length / 3)] ?? 0, q2 = pk[Math.floor(pk.length * 2 / 3)] ?? 0;   // colour = where the night's peak sits among this box's own nights (lowest third green, middle yellow, top third red)
    ns.forEach((x, i) => {
      const xx = i * bw + 1, w = Math.max(2, bw - 2), sel = x.night === S.night;
      if (x.usable) { const h2 = Math.max(3, (Math.log10(1 + x.peak_nw) / Math.log10(1 + mx)) * hh), col = x.peak_nw >= q2 ? "#ef4444" : x.peak_nw >= q1 ? "#f59e0b" : "#10b981";
        g += `<g class="pcb" data-n="${x.night}"><rect x="${xx}" y="${top + hh - h2}" width="${w}" height="${h2}" rx="1" fill="${col}" ${x.flag ? 'stroke="#f59e0b" stroke-width="1.6" stroke-dasharray="2 1.5" fill-opacity=".55"' : ""}/><title>${esc(x.night)} · peak ${x.peak_nw} nW at ${x.peak_lat}, ${x.peak_lon}${x.flag ? " · FLAGGED" : ""}</title>`;
        if (spikeNights.has(x.night)) g += `<path d="M${xx + w / 2} ${top + hh - h2 - 9} l4 7 h-8 z" fill="#ef4444" stroke="#EEEEF5" stroke-width=".6"/>`; g += `</g>`; }
      else g += `<g class="pcb" data-n="${x.night}"><rect x="${xx}" y="${top + hh - 6}" width="${w}" height="6" rx="1" fill="#8492D3" fill-opacity=".55"/><title>${esc(x.night)} · ${esc(x.message)}</title></g>`;
      if (sel) g += `<rect x="${xx - 1}" y="${top - 2}" width="${w + 2}" height="${hh + 4}" fill="none" stroke="#EEEEF5" stroke-width="1.2" rx="2"/>`;
    });
    g += `<text x="2" y="${H - 4}" fill="#A6B0D0" font-size="8">${esc(ns[0].night.slice(5))}</text><text x="${W - 2}" y="${H - 4}" fill="#A6B0D0" font-size="8" text-anchor="end">${esc(ns[ns.length - 1].night.slice(5))}</text>`;
    c.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Peak intensity per night">${g}</svg><div class="pc-leg"><span><i style="background:var(--green-ok)"></i>low night</span><span><i style="background:var(--amber)"></i>average night</span><span><i style="background:var(--red-alert)"></i>peak night</span><span><i class="fl"></i>flagged</span><span><i style="background:var(--purple)"></i>cloudy / no data</span><span><b style="color:var(--red-alert)">▲</b> new spike</span></div><div class="pc-mono">Bar = the box's brightest clear pixel that night (log scale). Click a bar to open that night.</div>`;
    c.querySelectorAll(".pcb").forEach((el) => el.onclick = () => { try { const i = aoiTl.data.nights.findIndex((x) => x.date === el.dataset.n); if (i >= 0) { aoiTlStop(); aoiTlGoTo(i, true); } } catch (_) { /* timeline not ready */ } });
  }
  function download(name, text, type) { const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type })); a.download = name; a.click(); }
  function exportCsv(ev) {
    ev.stopImmediatePropagation(); ev.preventDefault(); const rows = ((S.feed && S.feed.peak_table) || []).filter((p) => !S.region || p.region === dispName()), q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const cols = ["region", "date", "status", "cloud_pct", "cover_pct", "moon_pct", "sats", "peak_nw", "peak_lat", "peak_lon", "mean_nw", "median_lit_nw", "lit_px", "red_px", "alerts", "flag"];
    download(`peak_intensity_${S.region || "all_sites"}.csv`, [cols.join(",")].concat(rows.map((r) => cols.map((c) => q(r[c])).join(","))).join("\n"), "text/csv");
  }
  function exportGeo(ev) {
    ev.stopImmediatePropagation(); ev.preventDefault(); const rows = bellRows().filter((a) => !S.region || a.sites.includes(dispName()));
    download(`new_spikes_${S.region || "all_sites"}.geojson`, JSON.stringify({ type: "FeatureCollection", features: rows.map((a) => ({ type: "Feature", geometry: { type: "Point", coordinates: [+a.lon, +a.lat] }, properties: { site: a.label, date: a.first_date, before_nw: a.before_nw, after_nw: a.after_nw, delta_nw: +(a.after_nw - a.before_nw).toFixed(2), pixels: a.px, km2: a.footprint_km2, cloud_pct: a.cloud_pct, moon_pct: a.moon_pct, confirm: a.confirm } })) }, null, 1), "application/geo+json");
  }
  function init() {
    controls();
    renderBell(); loadRegions(); renderAnalytics();
    $("cdExportCsvBtn")?.addEventListener("click", exportCsv, true); $("cdExportGeoJsonBtn")?.addEventListener("click", exportGeo, true);
    document.querySelectorAll(".cd-radius-pill").forEach((p) => p.addEventListener("click", () => setTimeout(draw, 80)));
    $("cdRadiusSlider")?.addEventListener("input", () => setTimeout(draw, 80));
    setInterval(markTimeline, 700);
  }
  window.pixelChange = { showRegion, showAoi, refresh, has, setNight, clear, redraw: draw, isPinned: () => Boolean(S.pinNight) };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
