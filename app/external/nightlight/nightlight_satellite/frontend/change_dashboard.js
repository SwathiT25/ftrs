/* Light-change alert dashboard for the 20 monitored regions.
 * Reads /api/v1/change/region-alerts (falls back to /outputs/change/region_alerts.json), written by tools/region_change_alerts.py.
 *   - sidebar summary card on the Change page
 *   - full-screen dashboard: KPIs, scatter (baseline vs peak), per-night activity, region ranking, change table, quiet fade log
 *   - alert emojis on the shared map (one per region when zoomed out, one per alert when zoomed in)
 * Open it with the button, or with #change-dashboard in the URL. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const LV = {
    // colours follow the Change Detection map (pixel_change.js KIND_COLOR): pattern change purple, new light yellow, new peak light red, lost light blue
    INFO: { c: "#8b5cf6", e: "🟣", t: "INFO", r: 1 }, AVERAGE: { c: "#f59e0b", e: "🟡", t: "AVERAGE", r: 2 }, HIGH: { c: "#ef4444", e: "🔴", t: "HIGH", r: 3 },
    BLACKOUT: { c: "#3b82f6", e: "🔵", t: "BLACKOUT", r: 2 }, FLOOD: { c: "#3b82f6", e: "🔵", t: "FLOOD", r: 2 }, FADED: { c: "#8492D3", e: "⚪", t: "FADED", r: 0 },
  };
  const S = { data: null, rows: [], fades: [], tab: "changes", levels: new Set(["INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD"]), showFaded: false, region: "", q: "",
    sort: { k: "date", dir: -1 }, sel: null, layer: null, emojiOn: true, keep: false, sig: "", loaded: false };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  const n1 = (v, d = 1) => (v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toFixed(d));
  const kind = (r) => (r.type === "SPIKE" ? r.level : r.type);                    // INFO | AVERAGE | HIGH | BLACKOUT | FLOOD

  /* ---------------- data ---------------- */
  async function load() {
    let j = null;
    for (const u of ["/outputs/change_pixel/region_alerts.json"]) {   // BBOX heat-map feed only (the old spike feed was removed)
      try { const r = await fetch(u, { cache: "no-store" }); if (r.ok) { j = await r.json(); break; } } catch (_) { /* try next */ }
    }
    if (!j) { S.data = null; S.loaded = true; return null; }
    S.data = j;
    const alerts = (j.alerts || []).map((a) => ({
      id: a.id, date: a.first_date, region: a.region, type: "SPIKE", level: a.level, state: a.state, lat: a.lat, lon: a.lon, peak: a.first_peak_nw, base: a.baseline_nw,
      x: a.baseline_nw ? a.first_peak_nw / a.baseline_nw : null, km2: a.footprint_km2, cells: a.cells, hist: a.history || [], utc: a.first_seen_utc, ist: a.first_seen_ist,
      cause: a.cause || "—", conf: a.confidence || "LOW", resolved: a.resolved_date, escalated: a.escalated_date,
    }));
    const events = (j.region_events || []).map((e) => ({
      id: e.alert_id, date: e.date, region: e.region, type: e.type, level: e.level, state: e.state, lat: e.lat, lon: e.lon, peak: null, base: null, x: e.ratio, km2: null,
      cells: e.lit_cells, hist: [], utc: e.first_utc, ist: e.first_ist, cause: e.cause || "—", conf: e.confidence || "LOW", resolved: null, escalated: null,
    }));
    S.rows = alerts.concat(events);
    S.fades = j.fades || []; S.peaks = j.peak_table || [];
    S.loaded = true;
    return j;
  }
  const isFaded = (r) => r.state === "RESOLVED";
  const active = () => S.rows.filter((r) => !isFaded(r));
  const counts = () => {
    const a = active(), c = { INFO: 0, AVERAGE: 0, HIGH: 0, BLACKOUT: 0, FLOOD: 0 };
    a.forEach((r) => { c[kind(r)] = (c[kind(r)] || 0) + 1; });
    return { ...c, faded: S.rows.filter(isFaded).length, total: S.rows.length, active: a.length };
  };

  /* ---------------- sidebar card (integrated into unified workstation) ---------------- */
  function injectCard() {
    $("cdOpenBtn")?.addEventListener("click", openDash);
    $("cdEmojiToggle")?.addEventListener("change", (e) => { S.emojiOn = e.target.checked; drawMap(); });
    $("cdKeepToggle")?.addEventListener("change", (e) => { S.keep = e.target.checked; drawMap(); });
    window.openChangeDashboard = openDash;
  }
  function renderCard() {
    const t = $("cdTiles"), b = $("cdBadge"), note = $("cdMiniNote");
    if (!S.data) {
      if (t) t.innerHTML = "";
      if (b) b.textContent = "NO ALERTS";
      if (note) note.textContent = "No alert data recorded.";
      return;
    }
    const c = counts();
    if (t) {
      t.innerHTML = [
        ["Active Alerts", c.active, "#3b82f6"],
        ["New light", c.AVERAGE, LV.AVERAGE.c],
        ["New peak light", c.HIGH, LV.HIGH.c],
        ["Lost light", c.BLACKOUT + c.FLOOD, LV.BLACKOUT.c]
      ].map(([l, n, col]) => `
        <div class="cd-tactical-pill" style="--pill-color:${col};">
          <span class="pill-dot" style="background:${col};"></span>
          <span class="pill-val mono">${n}</span>
          <span class="pill-label">${l}</span>
        </div>
      `).join("");
    }
    if (b) {
      b.textContent = `${c.active} ACTIVE`;
      b.className = "status " + (c.HIGH ? "danger" : c.AVERAGE ? "warn" : "success");
    }
    if (note) note.textContent = `${c.faded} resolved baseline events · Synced ${S.data.generated_utc || "?"} UTC`;
  }

  /* ---------------- map emojis: dynamic, follow the selected night ---------------- */
  // An emoji exists only on the night something CHANGED there: first detection (NEW), a rise to AVERAGE/HIGH (ESCALATED), or a region
  // blackout/flood. The next night it is gone again (unless "keep until it fades" is ticked). Fades never show an emoji.
  function currentDate() {
    try {
      if (typeof regionTl !== "undefined" && regionTl.active && typeof aoiTl !== "undefined" && aoiTl.data && aoiTl.data.nights && aoiTl.data.nights[aoiTl.idx]) return aoiTl.data.nights[aoiTl.idx].date;
      if (typeof unifiedIntensityState !== "undefined") return unifiedIntensityState.isMerged ? null : unifiedIntensityState.selectedDate;
    } catch (_) { /* app not ready */ }
    return null;
  }
  const EV_TXT = { NEW: "NEW spike", ESCALATED: "↑ ESCALATED", CONTINUING: "continuing", WATCH: "watching" };
  function popupHtml(r, ev, evx) {
    const lv = LV[kind(r)] || LV.INFO, shown = evx && evx.k ? LV[evx.k] : lv;
    const head = ev === "NEW" ? "New light spike detected" : ev === "ESCALATED" ? "Spike is rising — escalated" : ev === "WATCH" ? "Still being watched" : r.type === "SPIKE" ? "Light spike" : r.type;
    return `<div style="min-width:220px;font:12px/1.45 var(--font-ui)"><strong>${shown.e} ${esc(head)} · ${esc(r.region)}</strong>
      <div><b style="color:${shown.c}">${shown.t}</b> · now ${esc(r.state)} · confidence <b>${esc(r.conf)}</b></div>
      ${r.peak != null ? `<div>First peak <b>${n1(r.peak)} nW</b> · usual <b>${n1(r.base, 2)} nW</b> (×${n1(r.x)})</div>` : `<div>Lit cells now <b>${n1(r.x, 2)}×</b> of usual</div>`}
      ${evx && evx.peak != null && ev === "ESCALATED" ? `<div>Tonight <b>${n1(evx.peak)} nW</b> (×${n1(evx.x)} of first)</div>` : ""}
      <div style="opacity:.8">First seen ${esc(r.ist || "?")} IST · ${esc(r.utc || "?")} UTC</div><div style="opacity:.8">${esc(r.cause)}</div></div>`;
  }
  // The yellow / orange / red alert EMOJIS on the map belonged to the old method and were removed: alerts are shown by the BBOX heat map (rings + labels) only.
  function drawMap() {
    const map = window.worldMapState && window.worldMapState.map;
    if (map && S.layer) { map.removeLayer(S.layer); S.layer = null; }
  }
  function hookMap() {
    const map = window.worldMapState && window.worldMapState.map;
    if (!map) { setTimeout(hookMap, 800); return; }
    map.on("zoomend", drawMap);
    drawMap();
    // follow the timeline: redraw whenever the selected night (or region playback frame) changes
    setInterval(() => {
      const sig = [currentDate(), map.getZoom(), S.emojiOn, S.keep, S.rows.length].join("|");
      if (sig !== S.sig) { S.sig = sig; drawMap(); }
    }, 350);
  }

  /* ---------------- dashboard overlay ---------------- */
  function build() {
    if ($("cdOverlay")) return;
    const o = document.createElement("div"); o.id = "cdOverlay";
    o.innerHTML = `
      <div class="cd-head">
        <div class="cd-head-branding">
          <div class="cd-hub-badge">SATELLITE SURVEILLANCE MATRIX · 20 MONITORED SECTORS</div>
          <h1>🛰️ Nightlight Intelligence Hub</h1>
          <div class="sub" id="cdSub"></div>
        </div>
        <div class="sp"></div>
        <button class="cd-btn-tactical" id="cdCsv" title="Export filtered anomaly records as CSV">⬇ Export CSV</button>
        <button class="cd-btn-close" id="cdClose">✕ Close Hub</button>
      </div>
      <div class="cd-body">
        <div class="cd-kpis" id="cdKpis"></div>
        <div class="cd-grid">
          <div class="cd-card">
            <h3>Before → After intensity of every new spike</h3>
            <div id="cdScatter"></div>
            <div class="cd-legend" id="cdLegend"></div>
          </div>
          <div class="cd-card">
            <h3>Sites ranked by new spikes</h3>
            <div id="cdRegions"></div>
          </div>
        </div>
        <div class="cd-card" style="margin-bottom:14px">
          <h3>Changes per night · all sites</h3>
          <div id="cdNights"></div>
        </div>
        <div class="cd-card">
          <div class="cd-tabs" id="cdTabs"></div>
          <div class="cd-tabs" id="cdFilters"></div>
          <div id="cdTableHost"></div>
          <div class="cd-note" id="cdMethod" hidden></div>
        </div>
      </div>
      <div class="cd-tip" id="cdTip"></div>`;
    document.body.appendChild(o);
    $("cdClose").onclick = closeDash; $("cdCsv").onclick = exportCsv;
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && o.classList.contains("open")) closeDash(); });
  }
  async function openDash() {
    build();
    if (!S.loaded || !S.data) { await load(); renderCard(); drawMap(); }
    $("cdOverlay").classList.add("open"); document.body.style.overflow = "hidden";
    renderDash();
  }
  function closeDash() { $("cdOverlay").classList.remove("open"); document.body.style.overflow = ""; if (location.hash === "#change-dashboard") history.replaceState(null, "", location.pathname + location.search); }

  function renderDash() {
    const d = S.data;
    if (!d) { $("cdKpis").innerHTML = `<div class="cd-empty" style="grid-column:1/-1">No alert file found. Please ensure alerts pipeline is generated.</div>`; return; }
    const c = counts(), p = d.params || {}, nights = Object.keys(d.replay_per_night || {}), pk = d.method === "heat" ? (d.kpi_notes || {}) : null;
    $("cdSub").textContent = `20 Strategic Border Sectors · BBOX heat map · after − before on clear nights · ${nights.length} Monitored Nights · Synced ${d.generated_utc || "?"} UTC`;
    $("cdKpis").innerHTML = [
      ["Active Surveillance", c.active, "#3b82f6", pk.active],
      ["New peak light", c.HIGH, LV.HIGH.c, pk.high],
      ["New light", c.AVERAGE, LV.AVERAGE.c, pk.average],
      ["Pattern change", c.INFO, LV.INFO.c, pk.info],
      ["Lost light", c.BLACKOUT + c.FLOOD, LV.BLACKOUT.c, pk.blackout],
      ["Resolved Baseline", c.faded, LV.FADED.c, pk.resolved],
    ].map(([l, n, col, s]) => `<div class="cd-kpi" style="--tc:${col}"><div class="n">${n}</div><div class="l">${l}</div><div class="d">${s}</div></div>`).join("");
    $("cdLegend").innerHTML = ["INFO", "AVERAGE", "HIGH"].map((k) => `<span><i style="background:${LV[k].c}"></i>${LV[k].t}</span>`) + `<span><i style="background:var(--purple)"></i>Resolved Baseline</span><span style="margin-left:auto;color:var(--purple);">Dot size = footprint km²</span>`;
    // method explainer hidden on purpose (d.method_html is no longer shown)
    renderScatter(); renderRegions(); renderNights(); renderTabs(); renderTable();
  }

  /* --- scatter (log-log) --- */
  function renderScatter() {
    const pts = S.rows.filter((r) => r.peak != null && r.base != null && r.base > 0 && (S.showFaded || !isFaded(r)));
    const W = 640, H = 400, m = { l: 52, r: 14, t: 12, b: 42 };
    if (!pts.length) { $("cdScatter").innerHTML = `<div class="cd-empty">No spike alerts to plot.</div>`; return; }
    const lo = Math.log10(Math.max(0.2, Math.min(...pts.map((p) => Math.min(p.base, p.peak))) * 0.7)), hi = Math.log10(Math.max(...pts.map((p) => p.peak)) * 1.5);
    const X = (v) => m.l + ((Math.log10(v) - lo) / (hi - lo)) * (W - m.l - m.r), Y = (v) => H - m.b - ((Math.log10(v) - lo) / (hi - lo)) * (H - m.t - m.b);
    let g = `<rect x="${m.l}" y="${m.t}" width="${W - m.l - m.r}" height="${H - m.t - m.b}" fill="#0A112B" stroke="#1e3554"/>`;
    for (let e = Math.ceil(lo); e <= Math.floor(hi); e++) {
      const v = 10 ** e;
      g += `<line x1="${X(v)}" x2="${X(v)}" y1="${m.t}" y2="${H - m.b}" stroke="#1e3554"/><line y1="${Y(v)}" y2="${Y(v)}" x1="${m.l}" x2="${W - m.r}" stroke="#1e3554"/>
        <text x="${X(v)}" y="${H - m.b + 16}" fill="#8492D3" font-size="11" text-anchor="middle">${v >= 1 ? v : v.toFixed(1)}</text><text x="${m.l - 7}" y="${Y(v) + 4}" fill="#8492D3" font-size="11" text-anchor="end">${v >= 1 ? v : v.toFixed(1)}</text>`;
    }
    const lines = [[1, "#8492D3", "", "1× Baseline"], [2, "#f59e0b", "5 4", "2× Warning"], [5, "#f97316", "5 4", "5× Surge"], [20, "#ef4444", "5 4", "20× Critical"]];
    lines.forEach(([f, col, dash, lab]) => {
      const ca = lo, cb = Math.min(hi, hi - Math.log10(f));
      if (ca >= cb) return;
      g += `<line x1="${X(10 ** ca)}" y1="${Y(10 ** ca * f)}" x2="${X(10 ** cb)}" y2="${Y(10 ** cb * f)}" stroke="${col}" stroke-dasharray="${dash}" stroke-width="1.2" opacity=".75"/>
        <text x="${m.l + 7}" y="${Math.max(m.t + 11, Y(10 ** ca * f) - 6)}" fill="${col}" font-size="10.5" opacity=".95">${lab}</text>`;
    });
    g += `<text x="${(W + m.l - m.r) / 2}" y="${H - 6}" fill="#8492D3" font-size="11.5" text-anchor="middle">Previous clear night (nW, log)</text>
      <text transform="translate(13 ${(H - m.b + m.t) / 2}) rotate(-90)" fill="#8492D3" font-size="11.5" text-anchor="middle">Observed Anomaly Radiance (nW, log)</text>`;
    pts.slice().sort((a, b) => LV[kind(a)].r - LV[kind(b)].r).forEach((r) => {
      const k = isFaded(r) ? "FADED" : kind(r), sel = S.sel === r.id;
      const rad = Math.max(4, Math.min(11, 3.5 + Math.sqrt(r.km2 || 4) * 0.9));
      g += `<circle class="cd-dot" data-id="${esc(r.id)}" cx="${X(r.base)}" cy="${Y(r.peak)}" r="${sel ? rad + 3 : rad}" fill="${LV[k].c}" fill-opacity="${isFaded(r) ? 0.35 : 0.75}" stroke="${sel ? "#EEEEF5" : LV[k].c}" stroke-width="${sel ? 2.5 : 1}" style="cursor:pointer"/>`;
    });
    const host = $("cdScatter"); host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Scatter of usual versus detected brightness">${g}</svg>`;
    host.querySelectorAll(".cd-dot").forEach((el) => {
      const r = S.rows.find((x) => x.id === el.dataset.id);
      el.onmousemove = (ev) => tip(ev, `<b>${esc(r.region)}</b> · ${esc(r.date)}<br><span style="color:${LV[kind(r)].c};font-weight:700;">${LV[kind(r)].t}</span> · State: ${esc(r.state)}<br>Baseline: ${n1(r.base, 2)} nW → <b>Observed: ${n1(r.peak)} nW</b> (<b>▲ ×${n1(r.x)}</b>)<br>Footprint: ${n1(r.km2, 1)} km² · Confidence: <b>${esc(r.conf)}</b><br>${esc(r.cause)}`);
      el.onmouseleave = () => tip(null);
      el.onclick = () => { S.sel = r.id; renderScatter(); renderTable(true); };
    });
  }
  function tip(ev, html) {
    const t = $("cdTip"); if (!t) return;
    if (!html) { t.style.display = "none"; return; }
    t.innerHTML = html; t.style.display = "block"; t.style.left = Math.min(ev.clientX + 14, innerWidth - 300) + "px"; t.style.top = ev.clientY + 14 + "px";
  }

  /* --- region ranking --- */
  function renderRegions() {
    const names = (typeof AOI_REGIONS !== "undefined" ? AOI_REGIONS : []).map((r) => r.name);
    const by = {}; (names.length ? names : [...new Set(S.rows.map((r) => r.region))]).forEach((n) => { by[n] = { INFO: 0, AVERAGE: 0, HIGH: 0, BLACKOUT: 0, FLOOD: 0 }; });
    active().forEach((r) => { (by[r.region] = by[r.region] || { INFO: 0, AVERAGE: 0, HIGH: 0, BLACKOUT: 0, FLOOD: 0 })[kind(r)]++; });
    const score = (b) => b.HIGH * 100 + (b.AVERAGE + b.BLACKOUT + b.FLOOD) * 10 + b.INFO;
    const list = Object.entries(by).sort((a, b) => score(b[1]) - score(a[1]) || a[0].localeCompare(b[0]));
    const mx = Math.max(1, ...list.map(([, b]) => b.INFO + b.AVERAGE + b.HIGH + b.BLACKOUT + b.FLOOD));
    $("cdRegions").innerHTML = list.map(([n, b]) => {
      const tot = b.INFO + b.AVERAGE + b.HIGH + b.BLACKOUT + b.FLOOD, seg = (k) => (b[k] ? `<span style="width:${(b[k] / mx) * 100}%;background:${LV[k].c}" title="${k}: ${b[k]}"></span>` : "");
      return `<div class="cd-regbar" data-r="${esc(n)}" title="${esc(n)} — click to filter"><span class="nm" style="${S.region === n ? "color:#3b82f6;font-weight:800" : ""}">${esc(n)}</span><span class="bar">${seg("HIGH")}${seg("AVERAGE")}${seg("BLACKOUT")}${seg("FLOOD")}${seg("INFO")}</span><span class="ct">${tot || "·"}</span></div>`;
    }).join("");
    $("cdRegions").querySelectorAll(".cd-regbar").forEach((el) => { el.onclick = () => { S.region = S.region === el.dataset.r ? "" : el.dataset.r; renderRegions(); renderFilters(); renderTable(); }; });
  }

  /* --- per-night activity --- */
  function renderNights() {
    // Stacked columns on a real calendar axis: one column per night, split by change type (same colours as the map),
    // plus a 7-night average line, month labels, a "busiest night" marker and a hover card.
    const rows = active().filter((r) => r.date), host = $("cdNights");
    if (!rows.length) { host.innerHTML = `<div class="cd-empty">No changes to plot.</div>`; return; }
    const TYPES = [["HIGH", "New peak light"], ["AVERAGE", "New light"], ["INFO", "Pattern change"], ["LOST", "Lost light"]];
    const grp = (r) => { const k = kind(r); return k === "BLACKOUT" || k === "FLOOD" ? "LOST" : k; };
    const col = (k) => (k === "LOST" ? LV.BLACKOUT.c : LV[k].c);
    const by = {};
    rows.forEach((r) => { const o = (by[r.date] = by[r.date] || { HIGH: 0, AVERAGE: 0, INFO: 0, LOST: 0, n: 0 }); o[grp(r)]++; o.n++; });
    const day = (d) => Date.parse(d + "T00:00:00Z") / 864e5, iso = (n) => new Date(n * 864e5).toISOString().slice(0, 10);
    const keys = Object.keys(by).sort(), d0 = day(keys[0]), d1 = day(keys[keys.length - 1]);
    // start the axis at the first busy stretch so the chart is not 70% empty (early sparse nights are summarised, not drawn)
    const span = Math.max(1, d1 - d0), W = 1100, H = 250, m = { l: 40, r: 12, t: 22, b: 30 };
    const X = (n) => m.l + ((n - d0 + 0.5) / (span + 1)) * (W - m.l - m.r), bw = Math.max(5, Math.min(26, ((W - m.l - m.r) / (span + 1)) * 0.78));
    const top = Math.max(4, ...keys.map((k) => by[k].n)), mx = Math.ceil(top / 4) * 4, Y = (v) => H - m.b - (v / mx) * (H - m.t - m.b);
    let g = `<defs>${TYPES.map(([k]) => `<linearGradient id="cdg${k}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${col(k)}"/><stop offset="1" stop-color="${col(k)}" stop-opacity=".62"/></linearGradient>`).join("")}</defs>`;
    for (let v = 0; v <= mx; v += mx / 4) g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#1e3554" ${v ? 'stroke-dasharray="3 4"' : ""}/><text x="${m.l - 8}" y="${Y(v) + 4}" fill="#8492D3" font-size="12" text-anchor="end">${v}</text>`;
    // month ticks
    for (let n = d0; n <= d1; n++) { const dt = new Date(n * 864e5); if (dt.getUTCDate() === 1 || n === d0) {
      g += `<line x1="${X(n) - bw / 2}" x2="${X(n) - bw / 2}" y1="${m.t}" y2="${H - m.b}" stroke="#1e3554" stroke-dasharray="2 5"/><text x="${X(n) - bw / 2 + 4}" y="${H - 9}" fill="#A6B0D0" font-size="12" font-weight="600">${dt.toLocaleString("en", { month: "short", timeZone: "UTC" })}${dt.getUTCDate() === 1 ? "" : " " + dt.getUTCDate()}</text>`; } }
    // columns
    keys.forEach((k) => {
      const o = by[k], x = X(day(k)) - bw / 2; let y = H - m.b;
      TYPES.forEach(([t, lbl]) => { const h = (o[t] / mx) * (H - m.t - m.b); if (!h) return; y -= h;
        g += `<rect x="${x}" y="${y}" width="${bw}" height="${Math.max(1, h - 1)}" rx="2.5" fill="url(#cdg${t})"/>`; });
      g += `<rect class="cd-nbar" data-d="${k}" x="${x - 2}" y="${m.t}" width="${bw + 4}" height="${H - m.t - m.b}" fill="#EEEEF5" fill-opacity="0"/>`;
    });
    // 7-night rolling average (calendar days, so quiet nights count as zero)
    const pts = []; for (let n = d0; n <= d1; n++) { let t = 0; for (let q = n - 6; q <= n; q++) t += (by[iso(q)] || { n: 0 }).n; pts.push([X(n), Y(t / 7)]); }
    g += `<polyline points="${pts.map((p) => p.join(",")).join(" ")}" fill="none" stroke="#EEEEF5" stroke-width="2" stroke-linejoin="round" opacity=".85"/>`;
    // busiest night marker
    const best = keys.reduce((a, k) => (by[k].n > by[a].n ? k : a), keys[0]), bx = X(day(best)), by_ = Y(by[best].n);
    g += `<circle cx="${bx}" cy="${by_ - 6}" r="3.5" fill="#EEEEF5"/><text x="${Math.min(bx, W - 120)}" y="${by_ - 14}" fill="#EEEEF5" font-size="12.5" font-weight="700" text-anchor="${bx > W - 120 ? "end" : "middle"}">${best.slice(5)} · ${by[best].n}</text>`;
    const last7 = keys.filter((k) => day(k) > d1 - 7).reduce((a, k) => a + by[k].n, 0), tot = rows.length;
    host.innerHTML = `<div class="cd-nsum"><span><b>${tot}</b> changes</span><span><b>${keys.length}</b> nights with changes</span><span>Busiest night <b>${best}</b> (${by[best].n})</span><span>Last 7 days <b>${last7}</b></span></div>`
      + `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto">${g}</svg>`
      + `<div class="cd-legend">${TYPES.map(([k, l]) => `<span><i style="background:${col(k)}"></i>${l}</span>`).join("")}<span><i style="background:var(--text-primary);height:3px;margin-top:5px"></i>7-night average</span><span style="margin-left:auto;color:var(--purple)">Each column = one night · hover for details</span></div>`;
    host.querySelectorAll(".cd-nbar").forEach((el) => {
      el.onmousemove = (ev) => { const o = by[el.dataset.d]; el.setAttribute("fill-opacity", ".07");
        tip(ev, `<b>${el.dataset.d}</b> · ${o ? o.n : 0} change${o && o.n === 1 ? "" : "s"}` + (o ? TYPES.filter(([k]) => o[k]).map(([k, l]) => `<br><span style="color:${col(k)}">●</span> ${l}: <b>${o[k]}</b>`).join("") : "")); };
      el.onmouseleave = () => { el.setAttribute("fill-opacity", "0"); tip(null); };
    });
  }

  /* --- tabs / filters / table --- */
  function renderTabs() {
    $("cdTabs").innerHTML = [["changes", "📋 Change Alert Register"], ["peaks", "🔥 Peak Intensity per Night"]].map(([k, l]) => `<button class="cd-tab ${S.tab === k ? "on" : ""}" data-t="${k}">${l}</button>`).join("");
    $("cdTabs").querySelectorAll(".cd-tab").forEach((b) => { b.onclick = () => { S.tab = b.dataset.t; renderTabs(); renderFilters(); renderTable(); }; });
    renderFilters();
  }
  function renderFilters() {
    const f = $("cdFilters"); if (!f) return;
    const regs = [...new Set(S.rows.map((r) => r.region))].sort();
    const chips = S.tab === "changes" ? ["INFO", "AVERAGE", "HIGH", "BLACKOUT", "FLOOD"].map((k) => `<button class="cd-chip lv-${k} ${S.levels.has(k) ? "on" : ""}" data-l="${k}">${LV[k].e} ${LV[k].t}</button>`).join("") +
      `<label class="cd-faded"><input type="checkbox" id="cdFaded" ${S.showFaded ? "checked" : ""}> include resolved</label>` : "";
    f.innerHTML = `${chips}<span class="cd-sp"></span><select class="cd-select" id="cdReg"><option value="">All Border Sectors</option>${regs.map((r) => `<option ${S.region === r ? "selected" : ""}>${esc(r)}</option>`).join("")}</select>
      <input class="cd-input" id="cdQ" placeholder="Search sector, cause, date…" value="${esc(S.q)}">`;
    f.querySelectorAll(".cd-chip").forEach((b) => { b.onclick = () => { S.levels.has(b.dataset.l) ? S.levels.delete(b.dataset.l) : S.levels.add(b.dataset.l); renderFilters(); renderTable(); renderScatter(); }; });
    const fd = $("cdFaded"); if (fd) fd.onchange = () => { S.showFaded = fd.checked; renderTable(); renderScatter(); };
    $("cdReg").onchange = (e) => { S.region = e.target.value; renderRegions(); renderTable(); };
    $("cdQ").oninput = (e) => { S.q = e.target.value; renderTable(); };
  }
  function filtered() {
    const q = S.q.trim().toLowerCase();
    return S.rows.filter((r) => S.levels.has(kind(r)) && (S.showFaded || !isFaded(r)) && (!S.region || r.region === S.region) &&
      (!q || `${r.region} ${r.date} ${r.cause} ${r.conf} ${r.state}`.toLowerCase().includes(q)));
  }
  const spark = (h) => {
    if (!h || h.length < 2) return `<span style="color:var(--purple)">—</span>`;
    const v = h.map((x) => x.peak_nw), mn = Math.min(...v), mx = Math.max(...v), W = 78, H = 20;
    const pts = v.map((y, i) => `${(i / (v.length - 1)) * W},${H - 2 - ((y - mn) / Math.max(mx - mn, 1e-6)) * (H - 4)}`).join(" ");
    const up = v[v.length - 1] >= v[0];
    return `<svg width="${W}" height="${H}" style="vertical-align:middle"><polyline points="${pts}" fill="none" stroke="${up ? "#f97316" : "#8492D3"}" stroke-width="1.6"/></svg>`;
  };
  const COLS = [["date", "Date"], ["region", "Border Sector"], ["lvl", "Threat Level"], ["state", "Status"], ["peak", "Observed Peak"], ["base", "Normal Baseline"], ["x", "Multiplier"], ["km2", "Footprint"], ["trend", "7-Night Trend"], ["ist", "Time IST"], ["utc", "UTC"], ["conf", "Confidence"], ["cause", "Analysis & Cause"], ["go", "Action"]];
  function renderTable(scroll) {
    const host = $("cdTableHost"); if (!host) return;
    if (S.tab === "peaks") {
      const q = S.q.trim().toLowerCase(), rows = (S.peaks || []).filter((p) => (!S.region || p.region === S.region) && (!q || `${p.region} ${p.date} ${p.status} ${p.flag || ""}`.toLowerCase().includes(q))).sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : a.region.localeCompare(b.region)));
      host.innerHTML = rows.length ? `<div class="cd-tablewrap"><table class="cd-table"><thead><tr><th>Date</th><th>Border Sector</th><th>Status</th><th>Cloud</th><th>Peak Intensity</th><th>Peak Location</th><th>Mean</th><th>Lit px</th><th>Red px</th><th>Alerts</th><th>Quality / cloud-mask flag</th></tr></thead><tbody>${rows.map((p) => `<tr><td>${esc(p.date)}</td><td><b>${esc(p.region)}</b></td>
        <td><span class="cd-pill" style="--c:${p.peak_nw == null ? "#8492D3" : p.flag ? "#f59e0b" : "#10b981"}">${p.peak_nw == null ? "☁ " : p.flag ? "⚑ " : ""}${esc(p.status)}</span></td><td>${n1(p.cloud_pct, 1)}%</td><td>${p.peak_nw == null ? "—" : `<strong style="color:var(--text-primary);">${n1(p.peak_nw, 1)} nW</strong>`}</td><td class="mono" style="font-size:11px;">${p.peak_nw == null ? "—" : p.peak_lat + ", " + p.peak_lon}</td>
        <td>${p.mean_nw == null ? "—" : n1(p.mean_nw, 2) + " nW"}</td><td>${p.lit_px ?? "—"}</td><td>${p.red_px ?? "—"}</td><td>${p.alerts || "—"}</td><td class="cause">${esc(p.flag || (p.peak_nw == null ? p.message : ""))}</td></tr>`).join("")}</tbody></table></div><div style="color:var(--purple);font-size:11px;margin-top:8px">${rows.length} night record(s) at the 20 km box. Peak = brightest clear pixel of the box that night; cloudy nights are eliminated.</div>` : `<div class="cd-empty">No records.</div>`;
      return;
    }
    if (S.tab === "fades") {
      const rows = S.fades.filter((f) => (!S.region || f.region === S.region) && (!S.q || JSON.stringify(f).toLowerCase().includes(S.q.toLowerCase())));
      host.innerHTML = rows.length ? `<div class="cd-tablewrap"><table class="cd-table"><thead><tr><th>Sector</th><th>First Detected</th><th>Resolved Baseline</th><th>First Peak</th><th>Final Peak</th><th>Coordinates</th><th>Resolution Analysis</th></tr></thead><tbody>${rows.map((f) =>
        `<tr><td><b>${esc(f.region)}</b></td><td>${esc(f.first_date)}</td><td>${esc(f.resolved_date)}</td><td>${n1(f.peak_first_nw)} nW</td><td>${n1(f.peak_last_nw)} nW</td><td>${f.lat}, ${f.lon}</td><td class="cause">${esc(f.note)}</td></tr>`).join("")}</tbody></table></div>`
        : `<div class="cd-empty">No resolved alerts recorded.</div>`;
      return;
    }
    const k = S.sort.k, dir = S.sort.dir, val = (r) => ({ lvl: LV[kind(r)].r, peak: r.peak ?? -1, base: r.base ?? -1, x: r.x ?? -1, km2: r.km2 ?? -1, conf: ({ HIGH: 3, MEDIUM: 2, LOW: 1 })[r.conf] || 0, trend: (r.hist || []).length })[k] ?? r[k] ?? "";
    const rows = filtered().sort((a, b) => { const x = val(a), y = val(b); return (x > y ? 1 : x < y ? -1 : 0) * dir; });
    if (!rows.length) { host.innerHTML = `<div class="cd-empty">No records match the active filters.</div>`; return; }
    host.innerHTML = `<div class="cd-tablewrap"><table class="cd-table"><thead><tr>${COLS.map(([key, l]) => `<th data-k="${key}" class="${S.sort.k === key ? "sorted" + (S.sort.dir > 0 ? " asc" : "") : ""}">${l}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => {
      const kk = isFaded(r) ? "FADED" : kind(r), lv = LV[kk];
      return `<tr class="row ${S.sel === r.id ? "sel" : ""}" data-id="${esc(r.id)}">
        <td>${esc(r.date)}</td>
        <td><b>${esc(r.region)}</b></td>
        <td><span class="cd-pill" style="--c:${lv.c}">${lv.e} ${esc(r.type === "SPIKE" ? r.level : r.type)}</span></td>
        <td><span class="mono" style="font-size:11px;color:var(--text-secondary);">${esc(r.state)}</span></td>
        <td><strong style="color:var(--text-primary);">${n1(r.peak)} nW</strong></td>
        <td><span style="color:var(--text-secondary);">${n1(r.base, 2)} nW</span></td>
        <td>${r.x != null ? `<span style="font-weight:700;color:${r.x >= 3 ? 'var(--red-alert)' : r.x >= 1.5 ? 'var(--orange)' : 'var(--amber)'};">▲ ×${n1(r.x, 1)}</span>` : "—"}</td>
        <td>${n1(r.km2, 1)} km²</td>
        <td>${spark(r.hist)}</td>
        <td><span class="mono" style="font-size:11px;">${esc(r.ist || "—")}</span></td>
        <td><span class="mono" style="font-size:11px;color:var(--text-secondary);">${esc(r.utc || "—")}</span></td>
        <td><span class="cd-conf ${esc(r.conf)}">${esc(r.conf)}</span></td>
        <td class="cause">${esc(r.cause)}</td>
        <td><button class="cd-go" data-go="${esc(r.id)}" title="Focus map on this anomaly">🎯 Focus Map</button></td>
      </tr>`;
    }).join("")}</tbody></table></div>`;
    host.querySelectorAll("th").forEach((th) => { th.onclick = () => { const key = th.dataset.k; if (!key || key === "go") return; S.sort = { k: key, dir: S.sort.k === key ? -S.sort.dir : (["date", "peak", "x", "lvl", "conf", "km2", "trend"].includes(key) ? -1 : 1) }; renderTable(); }; });
    host.querySelectorAll("tr.row").forEach((tr) => { tr.onclick = (e) => { if (e.target.closest("[data-go]")) return; S.sel = S.sel === tr.dataset.id ? null : tr.dataset.id; renderTable(); renderScatter(); }; });
    host.querySelectorAll("[data-go]").forEach((b) => { b.onclick = () => goMap(S.rows.find((r) => r.id === b.dataset.go)); });
    if (scroll) { const el = host.querySelector("tr.sel"); if (el) el.scrollIntoView({ block: "center", behavior: "smooth" }); }
  }
  function goMap(r) {
    if (!r) return;
    closeDash();
    const map = window.worldMapState && window.worldMapState.map, L = window.L;
    if (!map || !L) return;
    const tab = document.querySelector('[data-window="changeWindow"]'); if (tab) tab.click();
    try { if (typeof selectIntensityDate === "function") selectIntensityDate(r.date); } catch (_) { /* night not available */ }   // show the night the change happened

    // Synchronize strategic AOI selection in the workstation & bottom timeline
    if (typeof AOI_REGIONS !== "undefined" && typeof aoiTlSelectRegion === "function") {
      const idx = AOI_REGIONS.findIndex(x => x.name.toLowerCase() === r.region.toLowerCase());
      if (idx >= 0) {
        const sel = $("aoiTlRegion");
        if (sel) sel.value = String(idx);
        aoiTlSelectRegion(idx);
        document.querySelectorAll(".aoi-tactical-reticle").forEach(el => {
          el.classList.toggle("active-target", el.dataset.regionIdx === String(idx));
        });
      }
    }

    if (map.flyTo) map.flyTo([r.lat, r.lon], 11, { duration: 1.2 });
    else map.setView([r.lat, r.lon], 11);
    // (the old emoji popup was removed)
  }
  function exportCsv() {
    const rows = S.tab === "peaks" ? (S.peaks || []) : S.tab === "fades" ? S.fades : filtered();
    const cols = S.tab === "peaks" ? ["region", "date", "status", "cloud_pct", "cover_pct", "moon_pct", "sats", "peak_nw", "peak_lat", "peak_lon", "mean_nw", "median_lit_nw", "lit_px", "red_px", "alerts", "flag"] : S.tab === "fades" ? ["region", "alert_id", "first_date", "resolved_date", "peak_first_nw", "peak_last_nw", "lat", "lon", "note"]
      : ["date", "region", "type", "level", "state", "lat", "lon", "peak", "base", "x", "km2", "ist", "utc", "conf", "cause"];
    const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const csv = [cols.join(",")].concat(rows.map((r) => cols.map((c) => q(r[c])).join(","))).join("\n");
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = S.tab === "fades" ? "region_fade_log.csv" : "region_changes_view.csv"; a.click();
  }

  /* ---------------- boot ---------------- */
  async function boot() {
    injectCard();
    await load();
    renderCard();
    hookMap();
    if (location.hash === "#change-dashboard") openDash();
    if (location.hash.startsWith("#change-map")) {                          // deep link, e.g. #change-map=2026-11-10  (optionally &z=9&lat=39.5&lon=100)
      const dm = location.hash.match(/=(\d{4}-\d{2}-\d{2})/), zm = location.hash.match(/z=(\d+)&lat=([-\d.]+)&lon=([-\d.]+)/);
      let tries = 0;
      const go = () => {
        const ready = typeof unifiedIntensityState !== "undefined" && unifiedIntensityState.dates && unifiedIntensityState.dates.length && window.worldMapState && window.worldMapState.map;
        if (!ready && tries++ < 80) { setTimeout(go, 500); return; }
        const t = document.querySelector('[data-window="changeWindow"]'); if (t) t.click();
        if (dm && typeof selectIntensityDate === "function") selectIntensityDate(dm[1]);
        if (zm && window.worldMapState && window.worldMapState.map) window.worldMapState.map.setView([+zm[2], +zm[3]], +zm[1]);
      };
      go();
    }
  }
  window.changeDashboard = { open: openDash, reload: async () => { await load(); renderCard(); drawMap(); if ($("cdOverlay")?.classList.contains("open")) renderDash(); } };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
