/* RGB temporal composite side page.
 * Reads /api/rgb/meta + /api/rgb/day/<date>.png (written by
 * tools/build_rgb_composites.py), composes R/G/B (or change-intensity) in a
 * canvas and drops it on the shared Leaflet map as an image overlay. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const SWATCH = ["#dddddd", "#ff3030", "#3a6bff", "#ffe14a", "#35e6e6", "#6fe36f"];
  const S = {
    meta: null, layers: {}, imgs: {}, off: new Set(), idx: [], triplets: { sliding: [], random: [] },
    mode: "sliding", view: "rgb", slot: 0, custom: [], overlay: null, aoiRect: null, base: "osm",
    darkTiles: null, active: false, timer: null, loaded: false, loading: false,
  };

  function map() { return window.worldMapState && window.worldMapState.map; }

  // ---- load metadata + the per-day PNGs ----
  async function load() {
    if (S.loaded || S.loading) return;
    S.loading = true;
    try {
      const r = await fetch("/api/rgb/meta");
      if (!r.ok) throw new Error("not built");
      S.meta = await r.json();
    } catch (e) {
      $("rgbBadge").textContent = "not built";
      const el = $("rgbEmpty");
      el.style.display = "";
      el.innerHTML = "No composites yet. Build them with:<br><code>../common_venv/bin/python tools/build_rgb_composites.py</code>";
      S.loading = false;
      return;
    }
    $("rgbBadge").textContent = `${S.meta.days.length} dates`;
    $("rgbEmpty").style.display = "none";
    $("rgbBody").style.display = "";
    $("rgbCloudThr").textContent = S.meta.cloud_flag_pct;
    $("rgbLegend").innerHTML = S.meta.legend.map((l, i) =>
      `<div><i style="background:${SWATCH[i] || "#888"}"></i><b>${l[0]}</b> = ${l[1]}</div>`).join("");
    const st = S.meta.stretch;
    $("rgbStretch").textContent = `Global stretch (P${st.pct[0]}–P${st.pct[1]} of all days): ${(10 ** st.lo).toFixed(2)}–${(10 ** st.hi).toFixed(1)} nW/cm²/sr · ${S.meta.satellite} · cells <${S.meta.min_radiance_nw} masked`;
    await Promise.all(S.meta.days.map((d) => new Promise((res) => {
      const im = new Image();
      im.onload = () => { S.imgs[d.date] = grab(im); res(); };
      im.onerror = () => { console.warn("RGB layer missing", d.date); res(); };
      im.src = `/api/rgb/day/${d.date}.png`;
    })));
    S.loaded = true; S.loading = false;
    recompute(); renderDates(); bind(); render(true);
  }

  function grab(im) {
    const c = document.createElement("canvas"); c.width = im.naturalWidth; c.height = im.naturalHeight;
    const x = c.getContext("2d", { willReadFrequently: true }); x.drawImage(im, 0, 0);
    const d = x.getImageData(0, 0, c.width, c.height).data, a = new Uint8Array(c.width * c.height);
    for (let p = 0; p < a.length; p++) a[p] = d[p * 4];
    return a;
  }

  // ---- dates / triplets ----
  function activeDays() {
    return S.meta.days.map((d, i) => i).filter((i) => !S.off.has(i) && S.imgs[S.meta.days[i].date]);
  }
  function recompute() {
    const act = activeDays();
    S.triplets.sliding = [];
    for (let i = 0; i + 2 < act.length; i++) S.triplets.sliding.push([act[i], act[i + 1], act[i + 2]]);
    // keep the Python-side seeded random sets when all their days are still active
    S.triplets.random = S.meta.random.filter((t) => t.every((i) => act.includes(i)));
    if (!S.triplets.random.length) S.triplets.random = pickRandom(act, 8);
    const sl = $("rgbSlider"); sl.max = Math.max(0, S.triplets.sliding.length - 1);
    if (+sl.value > +sl.max) sl.value = sl.max;
    const rl = $("rgbRandList");
    rl.innerHTML = S.triplets.random.map((t, i) => `<option value="${i}">${t.map((k) => S.meta.days[k].date.slice(5)).join(" · ")}</option>`).join("");
    $("rgbDatesNote").textContent = `${act.length} of ${S.meta.days.length} used · ${S.triplets.sliding.length} sliding sets`;
  }
  function pickRandom(act, n) {
    const out = new Set(), all = [];
    for (let a = 0; a < act.length; a++) for (let b = a + 1; b < act.length; b++) for (let c = b + 1; c < act.length; c++) all.push([act[a], act[b], act[c]]);
    while (out.size < Math.min(n, all.length)) out.add(Math.floor(Math.random() * all.length));
    return [...out].map((i) => all[i]).sort((x, y) => x[0] - y[0] || x[1] - y[1]);
  }
  function current() {
    if (S.mode === "sliding") return S.triplets.sliding[+$("rgbSlider").value];
    if (S.mode === "random") return S.triplets.random[+$("rgbRandList").value];
    return S.custom.length === 3 ? [...S.custom].sort((a, b) => a - b) : null;
  }

  function renderDates() {
    const t = current() || [];
    const role = (i) => (t[0] === i ? "r" : t[1] === i ? "g" : t[2] === i ? "b" : "");
    $("rgbDates").innerHTML = S.meta.days.map((d, i) => {
      const cl = d.cloud_pct > S.meta.cloud_flag_pct;
      return `<button type="button" class="rgb-date ${role(i)} ${cl ? "cloudy" : ""} ${S.off.has(i) ? "off" : ""}" data-i="${i}" title="${d.date}: ${d.cloud_pct}% cloud, ${d.valid_pct}% valid DNB">${d.date.slice(5)}<small>${d.cloud_pct.toFixed(0)}% cloud${cl ? " ⚠" : ""}</small></button>`;
    }).join("");
    $("rgbDates").querySelectorAll(".rgb-date").forEach((b) => b.addEventListener("click", () => {
      const i = +b.dataset.i;
      if (S.mode === "custom") {
        S.custom = S.custom.includes(i) ? S.custom.filter((x) => x !== i) : [...S.custom.slice(-2), i];
        render();
      } else {
        S.off.has(i) ? S.off.delete(i) : S.off.add(i);
        if (activeDays().length < 3) { S.off.delete(i); return; }
        recompute(); render();
      }
    }));
    const lab = (cls, k) => (k == null ? "" : `<span class="${cls}">${cls.toUpperCase()} ${S.meta.days[k].date}</span>`);
    $("rgbRoles").innerHTML = t.length ? lab("r", t[0]) + lab("g", t[1]) + lab("b", t[2]) : "";
  }

  // ---- compose + show on map ----
  function compose(t) {
    const W = S.meta.nx, H = S.meta.ny, cv = document.createElement("canvas"); cv.width = W; cv.height = H;
    const cx = cv.getContext("2d"), o = cx.createImageData(W, H), od = o.data;
    const A = S.imgs[S.meta.days[t[0]].date], B = S.imgs[S.meta.days[t[1]].date], C = S.imgs[S.meta.days[t[2]].date];
    if (S.view === "rgb") {
      for (let p = 0; p < W * H; p++) {            // masked (0) -> black + transparent
        od[p * 4] = A[p]; od[p * 4 + 1] = B[p]; od[p * 4 + 2] = C[p];
        od[p * 4 + 3] = (A[p] | B[p] | C[p]) ? 255 : 0;
      }
    } else {                                       // std of the three log values, inferno-like ramp
      const lo = S.meta.stretch.lo, rng = S.meta.stretch.hi - lo, vmax = S.meta.std_max || 1;
      for (let p = 0; p < W * H; p++) {
        if (!(A[p] && B[p] && C[p])) { od[p * 4 + 3] = 0; continue; }
        const v = [A[p], B[p], C[p]].map((g) => lo + ((g - 1) / 254) * rng);
        const m = (v[0] + v[1] + v[2]) / 3, sd = Math.sqrt(((v[0] - m) ** 2 + (v[1] - m) ** 2 + (v[2] - m) ** 2) / 3);
        const [r, g, b] = heat(Math.min(1, sd / vmax));
        od[p * 4] = r; od[p * 4 + 1] = g; od[p * 4 + 2] = b; od[p * 4 + 3] = 255;
      }
    }
    cx.putImageData(o, 0, 0);
    return cv.toDataURL("image/png");
  }
  const HEAT = [[0, 0, 4], [87, 16, 110], [188, 55, 84], [249, 142, 9], [252, 255, 164]];
  function heat(u) {
    const x = u * (HEAT.length - 1), i = Math.min(HEAT.length - 2, Math.floor(x)), f = x - i;
    return HEAT[i].map((c, k) => Math.round(c + (HEAT[i + 1][k] - c) * f));
  }

  function render(fit) {
    if (!S.loaded) return;
    renderDates();
    const m = map(), t = current();
    $("rgbCustomHint").style.display = S.mode === "custom" ? "" : "none";
    if (!m) return;
    if (!S.aoiRect) {
      S.aoiRect = L.rectangle(S.meta.bounds, { color: "#4dc3ff", weight: 1.5, dashArray: "5 4", fill: false, interactive: false })
        .bindTooltip(`AOI · ${S.meta.satellite}`, { permanent: true, direction: "top", className: "rgb-aoi-label" });
    }
    if (S.active && !m.hasLayer(S.aoiRect)) S.aoiRect.addTo(m);
    if (fit) m.fitBounds(S.meta.bounds, { padding: [30, 30] });
    if (!t) { if (S.overlay) { m.removeLayer(S.overlay); S.overlay = null; } return; }
    const url = compose(t), op = +$("rgbOpacity").value / 100;
    if (S.overlay) m.removeLayer(S.overlay);
    S.overlay = L.imageOverlay(url, S.meta.bounds, { opacity: op, interpolate: false, className: "rgb-overlay", zIndex: 500 });
    if (S.active) S.overlay.addTo(m);
    const el = S.overlay.getElement && S.overlay.getElement(); if (el) el.style.imageRendering = "pixelated";
    const d = t.map((k) => S.meta.days[k].date);
    const kind = S.view === "rgb" ? "RGB" : "Change intensity";
    $("rgbBadge").textContent = `${d[0].slice(5)} → ${d[2].slice(5)}`;
    const st = $("statusDataMeta"); if (st) st.textContent = `${kind} · R ${d[0]} · G ${d[1]} · B ${d[2]}`;
  }

  // The workstation's own night-light layers would hide the base map, so park them while this page is open.
  function hideBackground(m) {
    const w = window.worldMapState; S.parked = [];
    ["nightBasemap", "dnbLayer", "smoothDnbLayer", "nightLayer"].forEach((k) => {
      const l = w[k]; if (l && m.hasLayer(l) && !S.parked.includes(l)) { S.parked.push(l); m.removeLayer(l); }
    });
    setBase(S.base);
  }
  function restoreBackground(m) {
    (S.parked || []).forEach((l) => l.addTo(m)); S.parked = [];
    if (S.darkTiles && m.hasLayer(S.darkTiles)) m.removeLayer(S.darkTiles);
    const w = window.worldMapState; if (w.osm && !m.hasLayer(w.osm) && !(w.imagery && m.hasLayer(w.imagery))) w.osm.addTo(m);
  }

  // ---- base map (re-uses osm / imagery from the main map, adds a dark option) ----
  function setBase(kind) {
    const m = map(), w = window.worldMapState; if (!m) return;
    S.base = kind;
    if (!S.darkTiles) S.darkTiles = L.tileLayer(window.NL_TILES.url("dark-preview"), { maxZoom: 19, attribution: window.NL_TILES.attribution });
    [w.osm, w.imagery, S.darkTiles].forEach((l) => l && m.hasLayer(l) && m.removeLayer(l));
    const layer = kind === "imagery" ? w.imagery : kind === "dark" ? S.darkTiles : w.osm;
    layer.addTo(m); layer.bringToBack();
    document.querySelectorAll("#rgbBase button").forEach((b) => b.classList.toggle("on", b.dataset.base === kind));
  }

  function bind() {
    if (S.bound) return; S.bound = true;
    const seg = (id, attr, fn) => document.querySelectorAll(`#${id} button`).forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll(`#${id} button`).forEach((x) => x.classList.toggle("on", x === b)); fn(b.dataset[attr]);
    }));
    seg("rgbBase", "base", setBase);
    seg("rgbView", "view", (v) => { S.view = v; render(); });
    seg("rgbMode", "mode", (v) => {
      S.mode = v; stop();
      $("rgbSlideRow").style.display = v === "sliding" ? "" : "none";
      $("rgbRandRow").style.display = v === "random" ? "" : "none";
      render();
    });
    $("rgbSlider").addEventListener("input", () => render());
    $("rgbPrev").addEventListener("click", () => step(-1));
    $("rgbNext").addEventListener("click", () => step(1));
    $("rgbPlay").addEventListener("click", () => (S.timer ? stop() : play()));
    $("rgbRandom").addEventListener("click", () => {
      S.triplets.random = pickRandom(activeDays(), 1);
      $("rgbRandList").innerHTML = S.triplets.random.map((t, i) => `<option value="${i}">${t.map((k) => S.meta.days[k].date.slice(5)).join(" · ")}</option>`).join("");
      $("rgbRandList").value = 0; render();
    });
    $("rgbRandList").addEventListener("change", () => render());
    $("rgbOpacity").addEventListener("input", () => S.overlay && S.overlay.setOpacity(+$("rgbOpacity").value / 100));
    $("rgbSkipCloudy").addEventListener("change", (e) => {
      S.meta.days.forEach((d, i) => { if (d.cloud_pct > S.meta.cloud_flag_pct) e.target.checked ? S.off.add(i) : S.off.delete(i); });
      if (activeDays().length < 3) { S.off.clear(); e.target.checked = false; }
      recompute(); render();
    });
  }
  function step(dir) {
    const sl = $("rgbSlider"), n = S.triplets.sliding.length; if (!n) return;
    sl.value = (+sl.value + dir + n) % n; render();
  }
  function play() { $("rgbPlay").textContent = "❚❚ Pause"; S.timer = setInterval(() => step(1), 1600); }
  function stop() { if (S.timer) clearInterval(S.timer); S.timer = null; const b = $("rgbPlay"); if (b) b.textContent = "▶ Play"; }

  window.rgbComposite = {
    onShow() {
      S.active = true;
      const m = map(); if (!m) { setTimeout(() => S.active && this.onShow(), 600); return; }
      hideBackground(m);
      if (!S.loaded) { load(); return; }
      if (S.aoiRect) S.aoiRect.addTo(m);
      if (S.overlay) S.overlay.addTo(m);
      m.fitBounds(S.meta.bounds, { padding: [30, 30] });
    },
    onHide() {
      if (!S.active) return; S.active = false; stop();
      const m = map(); if (!m) return;
      if (S.overlay) m.removeLayer(S.overlay);
      if (S.aoiRect) m.removeLayer(S.aoiRect);
      restoreBackground(m);
    },
  };
  if (location.hash === "#rgb") setTimeout(() => window.rgbComposite.onShow(), 800);
})();
