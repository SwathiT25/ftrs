/* Economic Boom page: Asia nighttime-light growth 2019-2025 (VJ146A4). Reads what tools/economic_boom/run_all.sh writes to outputs/economic_boom:
 *   layers.json (XYZ tile layers), summary.json (Jenks breaks, top-20 regions, Asia totals, hotspots), *.csv, fig_*.png
 * Shows a "run this command" notice until those files exist. Map layers are XYZ tiles, never the raw raster. */
(function () {
  "use strict";
  const BASE = "/outputs/economic_boom/";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  const S = { sum: null, layers: null, layer: null, tile: null, lvl: "adm1", opacity: 0.8, loaded: false, shown: false, rank: "combined", flareTile: null, flareOn: false,
    year: 2025, years: [], swipe: false, yearA: 2019, yearB: 2025, split: 0.5, tileL: null, tileR: null, base: "osm", osm: null,
    focus: "ipc", topN: 20, hl: null, rows: [] };
  const FOCUS_IPC = ["IND", "PAK", "CHN", "NPL", "BTN", "BGD", "LKA", "AFG", "MMR"];   // India, Pakistan, China + neighbours
  const PIN = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-7-6.2-7-11.5A7 7 0 0 1 19 9.5C19 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.6"/></svg>';
  const CMD = "cd /home/keerthana/thrisha/NightLight_JPSS_Live/tools/economic_boom && ./run_all.sh";
  const fmt = (v, d = 0) => (v == null || !Number.isFinite(+v) ? "—" : (+v).toLocaleString(undefined, { maximumFractionDigits: d }));
  const map = () => window.worldMapState && window.worldMapState.map;

  async function getJson(name) {
    try { const r = await fetch(BASE + name, { cache: "no-store" }); return r.ok ? await r.json() : null; } catch (_) { return null; }
  }
  async function load() {
    S.sum = await getJson("summary.json"); S.layers = await getJson("layers.json"); S.loaded = true; render();
  }
  function render() {
    const badge = $("ebBadge"), note = $("ebNotReady");
    const ready = !!(S.sum && S.layers && Object.keys(S.layers.layers || {}).length);
    if (!S.sum) {
      badge.textContent = "NOT PROCESSED"; badge.className = "status";
      note.hidden = false;
      note.innerHTML = `No nighttime-light growth results found yet. Process the VJ146A4 tiles first, then reload this page:<br><code>${esc(CMD)}</code><br>Quick 2-tile check: <code>${esc(CMD)} test</code>`;
      ["ebLayerSeg", "ebLegend", "ebHotspots", "ebTopChart", "ebYearChart"].forEach((i) => { if ($(i)) $(i).innerHTML = ""; });
      return;
    }
    badge.textContent = ready ? `${S.sum.first_year}–${S.sum.last_year} · READY` : "NO MAP TILES"; badge.className = "status " + (ready ? "success" : "warn");
    note.hidden = ready;
    if (!ready) note.innerHTML = `Statistics are available but map tiles are missing. Run <code>python tools/economic_boom/05_web_tiles.py</code>.`;
    const b = S.sum.jenks_breaks_nw; $("ebBreaks").textContent = `Jenks: ${b[0].toFixed(1)} / ${b[1].toFixed(1)} nW`;
    renderLayerSeg(); renderHotspots(); renderFocus(); renderTop(); renderYears();
  }
  function layerLabel(k) { return k === "trend" ? "Light growth trend" : k.replace("class_", "Light classes "); }
  const compact = (v) => { const a = Math.abs(+v); return v == null || !Number.isFinite(+v) ? "—" : a >= 1e6 ? (v / 1e6).toFixed(2) + "M" : a >= 1e3 ? (v / 1e3).toFixed(0) + "k" : (+v).toFixed(0); };
  const RANK_LABEL = { combined: "combined rank", abs: "absolute growth", pct: "% growth" };
  function renderLayerSeg() {
    const seg = $("ebLayerSeg"), keys = Object.keys((S.layers && S.layers.layers) || {}).filter((k) => k !== "flare_removed");
    const fc = $("ebFlareChk"); if (fc) { const has = !!(S.layers && S.layers.layers && S.layers.layers.flare_removed); fc.disabled = !has; fc.parentElement.style.opacity = has ? 1 : 0.45; }
    S.years = keys.filter((k) => k.startsWith("class_")).map((k) => +k.slice(6)).sort();
    if (!S.years.includes(S.year)) S.year = S.years.includes(S.sum.last_year) ? S.sum.last_year : S.years[S.years.length - 1];
    if (!S.years.includes(S.yearA)) S.yearA = S.years[0]; if (!S.years.includes(S.yearB)) S.yearB = S.years[S.years.length - 1];
    if (!S.layer || !keys.includes(S.layer)) S.layer = S.years.length ? `class_${S.year}` : (keys.includes("trend") ? "trend" : keys[0]);
    const isTrend = S.layer === "trend";
    seg.innerHTML = `<button type="button" data-k="classes" class="${!isTrend ? "on" : ""}" ${S.years.length ? "" : "disabled"}>Light classes (by year)</button><button type="button" data-k="trend" class="${isTrend ? "on" : ""}" ${keys.includes("trend") ? "" : "disabled"}>Light growth trend</button>`;
    seg.querySelectorAll("button").forEach((bt) => bt.onclick = () => { S.layer = bt.dataset.k === "trend" ? "trend" : `class_${S.year}`; if (S.layer === "trend") S.swipe = false; renderLayerSeg(); applyLayer(); });
    const ys = $("ebYearSeg"); ys.hidden = isTrend || S.swipe;
    ys.innerHTML = S.years.map((y) => `<button type="button" data-y="${y}" class="${y === S.year ? "on" : ""}">${y}</button>`).join("");
    ys.querySelectorAll("button").forEach((bt) => bt.onclick = () => { S.year = +bt.dataset.y; S.layer = `class_${S.year}`; renderLayerSeg(); applyLayer(); });
    const opt = (sel) => S.years.map((y) => `<option value="${y}" ${y === sel ? "selected" : ""}>${y}</option>`).join("");
    $("ebYearA").innerHTML = opt(S.yearA); $("ebYearB").innerHTML = opt(S.yearB);
    $("ebSwipeChk").checked = S.swipe; $("ebSwipeChk").disabled = !S.years.length; $("ebSwipeBox").hidden = !S.swipe;
    renderLegend();
  }
  function renderLegend() {
    const L = $("ebLegend"); if (!S.sum) return;
    if (S.layer === "trend") {
      const cls = S.layers.trend_classes || [], br = S.layers.trend_breaks_pct || [0, 0], cap = S.layers.rel_cap_pct || 100, th = S.layers.trend_thresholds || { strong_p: 0.05, weak_p: 0.10 };
      const c = Object.fromEntries(cls.map((x) => [x.key, x.color]));
      const row = (lab, s, w) => `<div class="eb-leg-row"><span class="eb-leg-lbl">${lab}</span><span><i style="background:${s}"></i>strong</span><span><i style="background:${w}"></i>weak</span></div>`;
      L.innerHTML = `<div class="eb-leg-grid">`
        + row(`Increase High (≥ ${br[1].toFixed(1)} %/yr)`, c.inc_high_s, c.inc_high_w)
        + row(`Increase Mid (${br[0].toFixed(1)}–${br[1].toFixed(1)} %/yr)`, c.inc_mid_s, c.inc_mid_w)
        + row(`Increase Low (&lt; ${br[0].toFixed(1)} %/yr)`, c.inc_low_s, c.inc_low_w)
        + row("Decrease", c.dec_s, c.dec_w)
        + `<div class="eb-leg-row"><span class="eb-leg-lbl">Newly lit (dark 2019 → lit 2025)</span><span><i style="background:${c.newly_lit}"></i>own class</span></div></div>`
        + `<p class="eb-foot">Strong: Mann-Kendall p &lt; ${th.strong_p}. Weak: ${th.strong_p} ≤ p &lt; ${th.weak_p}. p ≥ ${th.weak_p}: not significant, transparent. Relative Sen slope (% of mean radiance per year) is capped at ±${cap} %/yr; Low/Mid/High are Jenks breaks on the significant increasing pixels. Newly-lit pixels are not mixed into the growth classes. Night lights are a proxy for economic activity, not a direct measure.</p>`;
    } else {
      const b = S.sum.jenks_breaks_nw, n = S.sum.class_names, c = S.sum.class_colors;
      L.innerHTML = [`${n[0]} &lt; ${b[0].toFixed(1)}`, `${n[1]} ${b[0].toFixed(1)}–${b[1].toFixed(1)}`, `${n[2]} ≥ ${b[1].toFixed(1)}`].map((t, i) => `<span><i style="background:${c[i]}"></i>${t} nW</span>`).join("");
    }
  }
  // Own panes ABOVE the app's DNB image overlay (400) / DNB backdrop (250) and BELOW markers, because tiles in the default tile pane (200) are hidden by them.
  function mkPane(name, z, events) {
    const m = map(); if (!m) return undefined;
    let p = m.getPane(name); if (!p) { p = m.createPane(name); p.style.zIndex = z; p.style.pointerEvents = events ? "auto" : "none"; }
    return name;
  }
  const ebPane = () => mkPane("economicPane", 430);
  // While this tab is open, hide other tabs' night-light images / markers (they cover or clutter the layer); restored on leaving.
  const HIDE_PANES = ["overlayPane", "dnbBackdrop", "filterMasks", "markerPane", "intensityClusterPane"];
  function otherPanes(hide) {
    const m = map(); if (!m) return;
    HIDE_PANES.forEach((n) => { const el = m.getPane(n); if (!el) return;
      if (hide) { if (el.dataset.ebPrev === undefined) el.dataset.ebPrev = el.style.display || ""; el.style.display = "none"; }
      else if (el.dataset.ebPrev !== undefined) { el.style.display = el.dataset.ebPrev; delete el.dataset.ebPrev; } });
  }
  // OpenStreetMap under the economic layers, so it shows through when the opacity is lowered (or choose "Dark" for the app's dark basemap).
  function applyBase() {
    const m = map(), L = window.L; if (!m || !L) return;
    const want = S.shown && S.base === "osm";
    if (S.osm && !want) { m.removeLayer(S.osm); S.osm = null; }
    if (want && !S.osm) S.osm = L.tileLayer(window.NL_TILES.osm, { pane: mkPane("ebOsm", 420), maxZoom: 19, attribution: window.NL_TILES.attribution }).addTo(m);
  }
  function setOpacityAll() { [S.tile, S.tileL, S.tileR].forEach((t) => t && t.setOpacity(S.opacity)); }
  function applyLayer() {
    const m = map(), L = window.L; if (!m || !L) return;
    ["tile", "tileL", "tileR"].forEach((k) => { if (S[k]) { m.removeLayer(S[k]); S[k] = null; } });
    applyBase(); stopSwipeUi();
    if (!S.shown || !S.layers) { applyFlare(); return; }
    const mk = (key, pane) => { const d = S.layers.layers[key]; return d ? L.tileLayer(d.url, { pane, minZoom: 2, maxNativeZoom: d.max_native_zoom, maxZoom: 14, opacity: S.opacity, zIndex: 450, attribution: "VJ146A4 Black Marble" }).addTo(m) : null; };
    if (S.swipe) { S.tileL = mk(`class_${S.yearA}`, mkPane("ebLeft", 430)); S.tileR = mk(`class_${S.yearB}`, mkPane("ebRight", 431)); startSwipeUi(); }
    else S.tile = mk(S.layer, ebPane());
    applyFlare();
  }
  function applyFlare() {   // optional QA overlay: pixels removed by the gas-flare heuristic
    const m = map(), L = window.L; if (!m || !L) return;
    if (S.flareTile) { m.removeLayer(S.flareTile); S.flareTile = null; }
    const d = S.layers && S.layers.layers && S.layers.layers.flare_removed;
    if (!S.shown || !S.flareOn || !d) return;
    S.flareTile = L.tileLayer(d.url, { pane: mkPane("ebFlare", 440), minZoom: 2, maxNativeZoom: d.max_native_zoom, maxZoom: 14, opacity: 1, zIndex: 460, attribution: "Removed flare pixels (QA)" }).addTo(m);
  }
  // ---- swipe compare: left of the divider = year A, right = year B ----
  let swipeEl = null;
  function updateClip() {
    const m = map(); if (!m || !S.swipe) return;
    const sz = m.getSize(), nw = m.containerPointToLayerPoint([0, 0]), se = m.containerPointToLayerPoint(sz), x = nw.x + (se.x - nw.x) * S.split;
    const l = m.getPane("ebLeft"), r = m.getPane("ebRight");
    if (l) l.style.clip = `rect(${nw.y}px, ${x}px, ${se.y}px, ${nw.x}px)`;
    if (r) r.style.clip = `rect(${nw.y}px, ${se.x}px, ${se.y}px, ${x}px)`;
  }
  function posDivider() { const m = map(); if (swipeEl && m) swipeEl.style.left = (S.split * m.getContainer().clientWidth) + "px"; }
  function startSwipeUi() {
    const m = map(); if (!m || swipeEl) return; const c = m.getContainer();
    swipeEl = document.createElement("div"); swipeEl.className = "eb-swipe";
    swipeEl.innerHTML = `<span class="eb-swipe-handle">◀ ▶</span><span class="eb-swipe-lbl l">${S.yearA}</span><span class="eb-swipe-lbl r">${S.yearB}</span>`;
    c.appendChild(swipeEl);
    swipeEl.addEventListener("pointerdown", (ev) => {
      ev.preventDefault(); swipeEl.setPointerCapture(ev.pointerId); m.dragging.disable();
      const move = (e) => { const r = c.getBoundingClientRect(); S.split = Math.min(0.98, Math.max(0.02, (e.clientX - r.left) / r.width)); posDivider(); updateClip(); };
      const up = () => { swipeEl.removeEventListener("pointermove", move); swipeEl.removeEventListener("pointerup", up); m.dragging.enable(); };
      swipeEl.addEventListener("pointermove", move); swipeEl.addEventListener("pointerup", up);
    });
    m.on("move zoom viewreset resize", updateClip); posDivider(); updateClip();
  }
  function stopSwipeUi() {
    const m = map(); if (m) { m.off("move zoom viewreset resize", updateClip); ["ebLeft", "ebRight"].forEach((n) => { const p = m.getPane(n); if (p) p.style.clip = ""; }); }
    if (swipeEl) { swipeEl.remove(); swipeEl = null; }
  }
  // ---- location pin + bbox for a state / country ----
  function clearHl() { const m = map(); if (S.hl && m) m.removeLayer(S.hl); S.hl = null; }
  function locate(r) {
    const m = map(), L = window.L; if (!m || !L || !r || !r.bbox) return; clearHl();
    let [w, s, e, n] = r.bbox; if (e - w > 200) w = 60;                     // Russia (Asian part) crosses the antimeridian: show the Asian side
    const pane = mkPane("ebHl", 640, true), cx = (w + e) / 2, cy = (s + n) / 2;
    const rect = L.rectangle([[s, w], [n, e]], { pane, color: "#22d3ee", weight: 2, dashArray: "6 4", fillColor: "#22d3ee", fillOpacity: 0.06, interactive: false });
    const icon = L.divIcon({ className: "eb-pin-icon", html: PIN.replace('width="14" height="14"', 'width="30" height="30"'), iconSize: [30, 30], iconAnchor: [15, 28], popupAnchor: [0, -26] });
    const mk = L.marker([cy, cx], { pane, icon, keyboard: false });
    const y0 = S.sum.first_year, y1 = S.sum.last_year;
    mk.bindPopup(`<b>${esc(r.name)}</b>${r.country && r.country !== r.name ? ` <small>${esc(r.country)}</small>` : ""}<br>Nighttime-light ${y0}→${y1}: <b>+${fmt(r.pct_change, 0)}%</b> · +${compact(r.abs_change)}<br><span class="eb-mono">bbox W ${w.toFixed(2)} · S ${s.toFixed(2)} · E ${e.toFixed(2)} · N ${n.toFixed(2)}</span>`);
    S.hl = L.layerGroup([rect, mk]).addTo(m); m.fitBounds([[s, w], [n, e]], { maxZoom: 9, padding: [30, 30] }); mk.openPopup();
  }
  function renderHotspots() {
    const h = S.sum.hotspots || {};
    $("ebHotspots").innerHTML = Object.keys(h).map((k) => `<button type="button" class="btn-micro" data-h="${esc(k)}">${esc(k)}</button>`).join("");
    $("ebHotspots").querySelectorAll("button").forEach((bt) => bt.onclick = () => { const [w, s, e, n] = h[bt.dataset.h]; const m = map(); if (m) m.fitBounds([[s, w], [n, e]], { maxZoom: 11 }); });
  }
  const focusSet = () => (S.focus === "all" ? null : S.focus === "ipc" ? new Set(FOCUS_IPC) : new Set([S.focus]));
  function focusLabel() {
    if (S.focus === "all") return "All Asia"; if (S.focus === "ipc") return "India · Pakistan · China region";
    const c = ((S.sum.regions || {}).adm0 || []).find((r) => r.iso3 === S.focus); return c ? c.name : S.focus;
  }
  function computeRows() {                                   // re-rank INSIDE the focus area (eligible regions only)
    const regs = S.sum.regions && S.sum.regions[S.lvl]; if (!regs) return null;
    const fs = focusSet(); let rows = regs.filter((r) => r.eligible && (!fs || fs.has(r.iso3))).map((r) => ({ ...r }));
    const rk = (key) => { const o = [...rows].sort((a, b) => b[key] - a[key]); o.forEach((r, i) => { r["_" + key] = i + 1; }); };
    rk("abs_change"); rk("pct_change"); rows.forEach((r) => { r.rank_abs = r._abs_change; r.rank_pct = r._pct_change; r.score = (r.rank_abs + r.rank_pct) / 2; });
    rows.sort(S.rank === "pct" ? (a, b) => b.pct_change - a.pct_change : S.rank === "abs" ? (a, b) => b.abs_change - a.abs_change : (a, b) => a.score - b.score || b.abs_change - a.abs_change);
    rows.forEach((r, i) => { r.rank = i + 1; r.rank_combined = i + 1; });
    return { rows: S.topN > 0 ? rows.slice(0, S.topN) : rows, total: rows.length };
  }
  function renderFocus() {
    const sel = $("ebFocus"); if (!sel) return; const c0 = ((S.sum.regions || {}).adm0 || []).slice().sort((a, b) => a.name.localeCompare(b.name));
    sel.innerHTML = `<option value="ipc">India · Pakistan · China region</option><option value="all">All Asia</option><option value="PAK">Pakistan</option><option value="IND">India</option><option value="CHN">China</option><optgroup label="Other countries">${c0.map((r) => `<option value="${esc(r.iso3)}">${esc(r.name)}</option>`).join("")}</optgroup>`;
    sel.value = S.focus; $("ebTopN").value = String(S.topN);
  }
  function fitFocus() {
    const m = map(); if (!m) return; const fs = focusSet(), list = ((S.sum.regions || {}).adm0 || []).filter((r) => (!fs || fs.has(r.iso3)) && r.iso3 !== "RUS" && r.bbox);
    if (!fs || !list.length) { m.fitBounds([[-11, 25], [75, 150]]); return; }
    const w = Math.min(...list.map((r) => r.bbox[0])), s = Math.min(...list.map((r) => r.bbox[1])), e = Math.max(...list.map((r) => r.bbox[2])), n = Math.max(...list.map((r) => r.bbox[3]));
    m.fitBounds([[s, w], [n, e]], { padding: [20, 20] });
  }
  function renderTop() {
    const res = computeRows();
    if (!res) { $("ebTopChart").innerHTML = "<span class='eb-mono'>Run 03_classify_aggregate.py --rank-only to add the full region table.</span>"; return; }
    const rows = S.rows = res.rows, y0 = S.sum.first_year, y1 = S.sum.last_year;
    const val = (r) => (S.rank === "pct" ? r.pct_change : r.abs_change) || 0, mx = Math.max(1, ...rows.map(val));
    $("ebTopTitle").textContent = `Top ${rows.length} nighttime-light growth · ${S.lvl === "adm1" ? "states / provinces" : "countries"} · ${RANK_LABEL[S.rank]} · ${focusLabel()}`;
    $("ebTopChart").innerHTML = rows.map((r, i) => `<div class="eb-bar" data-i="${i}" title="${esc(r.name)} (${esc(r.country)})&#10;Sum of light ${fmt(r.sol_first)} → ${fmt(r.sol_last)}&#10;Absolute change +${fmt(r.abs_change)}  ·  % change +${fmt(r.pct_change, 0)}%&#10;Rank in this view: absolute ${fmt(r.rank_abs)} · % ${fmt(r.rank_pct)}&#10;1st-year mean radiance ${fmt(r.mean_rad_first_year, 2)} nW${r.low_base_growth ? "&#10;LOW-BASE GROWTH: started very dim, may be electrification / recovery" : ""}&#10;Click to zoom + show bbox">
      <span class="nm">${r.rank}. ${esc(r.name)}${r.low_base_growth ? " ⚠" : ""}${S.lvl === "adm1" ? ` <small>${esc(r.iso3)}</small>` : ""}</span><span class="tr"><span style="width:${Math.max(2, (val(r) / mx) * 100)}%"></span></span><span class="v">+${S.rank === "pct" ? fmt(r.pct_change, 0) + "%" : compact(r.abs_change)}</span><button type="button" class="eb-pin" aria-label="Show ${esc(r.name)} location and bounding box">${PIN}</button></div>`).join("") || "<span class='eb-mono'>no eligible regions in this focus</span>";
    $("ebTopChart").querySelectorAll(".eb-bar").forEach((el) => el.onclick = () => locate(rows[+el.dataset.i]));
    const rule = S.sum.ranking_rule || {}, lv = (rule.levels || {})[S.lvl] || {};
    $("ebTopNote").textContent = `Change in sum of light ${y0}→${y1}, shown as ${S.rank === "pct" ? "% change" : "absolute change (nW/cm²/sr, summed)"}. Focus: ${focusLabel()} (${res.total} eligible ${S.lvl === "adm1" ? "regions" : "countries"}); ranks are recomputed inside this focus. Eligible = ≥${rule.min_lit_px_first_year} lit pixels in ${y0} and ${y0} total light above the ${rule.min_start_percentile}th percentile (Asia-wide ${fmt(lv.min_first_year_total_light)}). Combined = average of the absolute-growth rank and the %-growth rank. ⚠ = low-base growth (first-year mean radiance < ${rule.low_base_mean_nw} nW). Lights are a proxy for economic activity. Click a row or the pin to zoom and draw its bounding box.`;
  }
  function renderYears() {
    const T = S.sum.asia_totals || []; if (!T.length) return;
    const W = 330, H = 130, bw = W / T.length, mxSol = Math.max(...T.map((t) => t.sol.reduce((a, b) => a + b, 0)));
    let g = "";
    T.forEach((t, i) => {
      let y = 100; const x = i * bw + 6;
      for (let c = 0; c < 3; c++) { const h = t.share[c]; y -= h; g += `<rect x="${x}" y="${y}" width="${bw - 12}" height="${h}" fill="${S.sum.class_colors[c]}"><title>${t.year} ${S.sum.class_names[c]}: ${t.share[c].toFixed(1)}% of lit pixels</title></rect>`; }
      g += `<text x="${x + (bw - 12) / 2}" y="114" fill="#94a3b8" font-size="9" text-anchor="middle">${t.year}</text>`;
    });
    const pts = T.map((t, i) => `${i * bw + bw / 2},${100 - (t.sol.reduce((a, b) => a + b, 0) / mxSol) * 90}`).join(" ");
    g += `<polyline points="${pts}" fill="none" stroke="#fff" stroke-width="1.5"/>` + T.map((t, i) => { const [x, y] = pts.split(" ")[i].split(","); return `<circle cx="${x}" cy="${y}" r="2.5" fill="#fff"><title>${t.year} sum of light ${fmt(t.sol.reduce((a, b) => a + b, 0))}</title></circle>`; }).join("");
    $("ebYearChart").innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="Class share per year">${g}</svg><div class="eb-mono">Bars: % of lit pixels per class · line: total sum of light (relative)</div>`;
  }
  function init() {
    $("ebOpacity")?.addEventListener("input", (e) => { S.opacity = +e.target.value; $("ebOpacityVal").textContent = Math.round(S.opacity * 100) + "%"; setOpacityAll(); });
    $("ebFlareChk")?.addEventListener("change", (e) => { S.flareOn = e.target.checked; applyFlare(); });
    $("ebSwipeChk")?.addEventListener("change", (e) => { S.swipe = e.target.checked; if (S.swipe && S.layer === "trend") S.layer = `class_${S.year}`; renderLayerSeg(); applyLayer(); });
    $("ebYearA")?.addEventListener("change", (e) => { S.yearA = +e.target.value; applyLayer(); });
    $("ebYearB")?.addEventListener("change", (e) => { S.yearB = +e.target.value; applyLayer(); });
    document.querySelectorAll("#ebBaseSeg button").forEach((bt) => bt.onclick = () => { S.base = bt.dataset.base; document.querySelectorAll("#ebBaseSeg button").forEach((x) => x.classList.toggle("on", x === bt)); applyBase(); });
    $("ebFocus")?.addEventListener("change", (e) => { S.focus = e.target.value; if (S.sum) { renderTop(); fitFocus(); } });
    $("ebTopN")?.addEventListener("change", (e) => { S.topN = +e.target.value; if (S.sum) renderTop(); });
    $("ebClearHl")?.addEventListener("click", clearHl);
    document.querySelectorAll("#ebRankSeg button").forEach((bt) => bt.onclick = () => { S.rank = bt.dataset.rank; document.querySelectorAll("#ebRankSeg button").forEach((x) => x.classList.toggle("on", x === bt)); if (S.sum) renderTop(); });
    document.querySelectorAll("#ebLevelSeg button").forEach((bt) => bt.onclick = () => { S.lvl = bt.dataset.lvl; document.querySelectorAll("#ebLevelSeg button").forEach((x) => x.classList.toggle("on", x === bt)); if (S.sum) renderTop(); });
  }
  window.economicBoom = {
    onShow() { S.shown = true; otherPanes(true); if (!S.loaded) load().then(applyLayer); else { load().then(applyLayer); } },
    onHide() { S.shown = false; otherPanes(false); clearHl(); applyLayer(); },
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  if (location.hash === "#economic") setTimeout(() => window.economicBoom.onShow(), 600);
})();
