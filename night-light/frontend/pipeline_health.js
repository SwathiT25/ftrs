/* Data Hub > Pipeline > "Pipeline health": one dashboard for the whole chain, NASA -> raw -> processed -> database -> disk.
 * Data: GET /api/v1/pipeline-health (read-only; the slow stage checks run in the background on the server). */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  // Colour only what needs a look: normal = neutral text colour, waiting / partial = amber, problem = red, in progress = blue. Green (color.md: "success, healthy") is used ONCE: the banner when everything is fine.
  const C = { ok: "var(--text-secondary)", good: "var(--green-ok)", warn: "var(--amber)", bad: "var(--red-alert)", info: "var(--blue-electric)", mute: "var(--text-muted)" };   // design-system tokens only (color.md)
  const STATUS = { PASS: C.ok, WARN: C.warn, FAIL: C.bad, SKIP: C.mute, WAIT: C.info };
  const STATUS_TXT = { PASS: "OK", WARN: "Warning", FAIL: "Failed", SKIP: "Skipped", WAIT: "Waiting" };
  const LABEL = { scheduler: "Scheduler", credentials: "NASA login", nasa: "NASA has data", raw: "Raw download", processed: "Processing", nas_copy: "NAS copy", database: "Database", continuity: "Continuity (7 nights)", disk: "Disk space" };
  let timer = null, busy = false;
  const S = { night: null, month: null, cal: {}, base: null, details: false };      // night = picked date (null = newest), month = calendar month shown, base = last result for the newest night (drives the banner)
  const WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  const wday = (iso) => WD[(new Date(iso + "T00:00:00Z").getUTCDay() + 6) % 7];

  function ago(iso) {
    if (!iso) return "—"; const t = Date.parse(iso); if (!Number.isFinite(t)) return esc(iso);
    const m = Math.max(0, Math.round((Date.now() - t) / 60000));
    if (m < 1) return "just now";
    if (m < 60) return m + " min ago";
    const h = Math.floor(m / 60), r = m % 60;
    if (h < 24) return `${h} hr${r ? " " + r + " min" : ""} ago`;
    const dd = Math.floor(h / 24), hh = h % 24;
    return `${dd} d${hh ? " " + hh + " hr" : ""} ago`;
  }
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const dayLabel = (iso) => `${+iso.slice(8, 10)} ${MON[+iso.slice(5, 7) - 1]}`;
  const dot = (txt, c) => `<span class="ph-status" style="--c:${c}"><i></i>${txt}</span>`;
  // tile: label, value, sub-line. The value is coloured only when it needs a look (amber / red); everything else stays in the normal text colour.
  const kpi = (l, v, s, c) => `<div class="ph-kpi"><span class="l">${l}</span><b${c === C.warn || c === C.bad ? ` style="--v:${c}"` : ""}>${v}</b><span class="s">${s || "&nbsp;"}</span></div>`;

  const DL = (n) => (n.dnb == null ? ["No data", C.mute] : n.complete ? ["Complete", C.ok] : [`Partial · ${n.pct ?? 0}%`, (n.pct || 0) >= 60 ? C.warn : C.bad]);
  const PR = (n) => (n.state === "processed" ? ["Processed", C.ok] : n.proc && (n.proc.NOAA20 || n.proc.NOAA21) ? ["Partly processed", C.warn] : n.dnb == null ? ["Not yet", C.mute] : ["Waiting", C.info]);
  const sats = (n) => `NOAA-20 ${n.proc && n.proc.NOAA20 ? "✓" : "–"} &nbsp; NOAA-21 ${n.proc && n.proc.NOAA21 ? "✓" : "–"}`;
  const pcol = (p) => (p >= 100 ? "var(--blue-electric)" : p >= 60 ? C.warn : C.bad);

  function card(n, selNight) {
    const [dt, dc] = DL(n), [pt, pc] = PR(n), p = n.pct == null ? 0 : n.pct;
    return `<div class="ph-card ${n.night === selNight ? "on" : ""}" data-n="${esc(n.night)}" title="Show this night">`
      + `<div class="ph-card-h"><b>${esc(dayLabel(n.night))}</b><span>${esc(wday(n.night))}</span></div>`
      + `<div class="ph-card-l">Download</div>${dot(dt, dc)}`
      + `<div class="ph-card-n">${n.dnb ?? "–"} / ${n.geo ?? "–"} / ${n.cloud ?? "–"}<small>DNB / geolocation / cloud</small></div>`
      + `<div class="ph-card-bar"><i style="width:${p}%;background:${pcol(p)}"></i></div>`
      + `<div class="ph-card-l">Processing</div>${dot(pt, pc)}<div class="ph-card-s">${sats(n)}</div>${n.state === "processed" && (n.cloud_status === "none" || n.cloud_status === "partial") ? `<div class="ph-cloudtag" title="Processed without all cloud masks; updated automatically when NASA publishes them">${n.cloud_status === "none" ? "No cloud mask yet" : "Cloud masks partial"}</div>` : ""}</div>`;
  }

  function detail(n, rep) {
    if (!n) return `<div class="ph-note">No information for this night.</div>`;
    const [dt, dc] = DL(n), [pt, pc] = PR(n), t = (v) => (v ? esc(String(v).replace("T", " ").slice(0, 16)) : "–");
    const raw = rep && (rep.stages.find((s) => s.stage === "raw") || {}).data, have = raw && raw.have;
    let per = "";
    if (have) per = `<table class="ph-mt"><thead><tr><th>Product</th><th>NOAA-20</th><th>NOAA-21</th></tr></thead><tbody>${[["dnb", "DNB radiance"], ["geo", "Geolocation"], ["cloud", "Cloud mask"], ["fire", "Fire"], ["img", "Imagery"], ["mod", "Moderate resolution"]].filter(([k]) => have[k]).map(([k, l]) => `<tr><td>${l}</td><td>${have[k].NOAA20 ?? 0}</td><td>${have[k].NOAA21 ?? 0}</td></tr>`).join("")}</tbody></table>`;
    return `<div class="ph-dl"><div><span class="l">Download</span>${dot(dt, dc)}<small>${n.dnb ?? "–"} DNB · ${n.geo ?? "–"} geolocation · ${n.cloud ?? "–"} cloud</small></div>`
      + `<div><span class="l">Processing</span>${dot(pt, pc)}<small>${sats(n)}</small></div></div>`
      + per
      + `<dl class="ph-kv"><dt title="The last time the scheduler asked NASA for this night. It is updated at every check, even when nothing new was found.">Last NASA check</dt><dd>${t(n.downloaded_at)}</dd><dt>Processed</dt><dd>${t(n.processed_at)}</dd><dt>Last attempt</dt><dd>${t(n.last_attempt)}</dd><dt>Attempts</dt><dd>${n.attempts ?? "–"}</dd></dl>`;
  }

  // ---- calendar ----
  async function drawCal(selNight, latest) {
    const host = $("phCal"); if (!host) return;
    if (!S.month) S.month = (selNight || latest).slice(0, 7);
    const mk = S.month;
    if (!S.cal[mk] || Date.now() - S.cal[mk].at > 120000) {
      try { const r = await fetch("/api/v1/pipeline-health/calendar?month=" + mk); if (r.ok) S.cal[mk] = { at: Date.now(), d: await r.json() }; } catch (_) { /* keep the old one */ }
    }
    const cal = S.cal[mk] && S.cal[mk].d; if (!cal) { host.innerHTML = `<div class="ph-note">Calendar not available.</div>`; return; }
    const [y, m] = mk.split("-").map(Number), first = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7, SCOL = { processed: C.ok, partial: C.warn, waiting: C.info, none: "var(--text-muted)" };
    let cells = "".padEnd(0); for (let i = 0; i < first; i++) cells += `<i class="e"></i>`;
    cal.days.forEach((x) => { const dn = +x.date.slice(8), off = x.state === "future";
      cells += `<button type="button" class="ph-cd ${x.date === selNight ? "on" : ""} ${off ? "off" : ""}" data-d="${x.date}" ${off ? "disabled" : ""} title="${x.date}: ${x.state}"><span>${dn}</span>${off ? "" : `<u style="background:${SCOL[x.state] || "var(--text-muted)"}"></u>`}</button>`; });
    host.innerHTML = `<div class="ph-calh"><button type="button" class="ph-cn" data-s="-1" aria-label="Previous month">‹</button><b>${MONTHS[m - 1]} ${y}</b><button type="button" class="ph-cn" data-s="1" aria-label="Next month">›</button></div>`
      + `<div class="ph-cgrid">${WD.map((w) => `<em>${w[0]}</em>`).join("")}${cells}</div>`
      + `<div class="ph-cleg"><span><u style="background:${C.ok}"></u>Processed</span><span><u style="background:${C.warn}"></u>Partly</span><span><u style="background:${C.info}"></u>Waiting</span><span><u style="background:var(--text-muted)"></u>No data</span></div>`;
    host.querySelectorAll(".ph-cd:not(.off)").forEach((b) => b.addEventListener("click", () => pick(b.dataset.d)));
    host.querySelectorAll(".ph-cn").forEach((b) => b.addEventListener("click", () => { const dt = new Date(Date.UTC(y, m - 1 + Number(b.dataset.s), 1)); S.month = dt.toISOString().slice(0, 7); drawCal(selNight, latest); }));
  }

  function pick(n) { S.night = n; S.month = n.slice(0, 7); load(false, true); }

  function render(d) {
    const host = $("pipelineHealthBody"); if (!host) return;
    const sel = d;                                                   // the picked night (stages, details)
    if (d.night === d.default_night) S.base = d; else if (!S.base) S.base = d;
    d = S.base;                                                      // overall health, KPIs and the banner always describe the newest night
    const rep = d.check.report, stages = rep ? rep.stages : [], logs = d.logs, sch = d.scheduler;
    const fails = stages.filter((s) => s.status === "FAIL").length, warns = stages.filter((s) => s.status === "WARN").length, waits = stages.filter((s) => s.status === "WAIT").length;
    const lastRunBad = /fail|error/i.test(sch.last_status || "");
    let level = fails || logs.errors > 0 && lastRunBad ? "bad" : warns || d.summary.waiting || logs.errors ? "warn" : "ok";
    const onlyWaiting = !fails && !warns && !logs.errors && (d.summary.waiting || waits);
    if (onlyWaiting) level = "info";
    else if (!rep && d.check.state !== "error") level = d.summary.waiting ? "warn" : "info";
    const word = onlyWaiting ? "Waiting for NASA" : { ok: "Healthy", warn: "Needs attention", bad: "Problem", info: "Checking…" }[level];
    const why = [];
    if (fails) why.push(`${fails} stage${fails > 1 ? "s" : ""} failing`);
    if (warns) why.push(`${warns} warning${warns > 1 ? "s" : ""}`);
    if (d.summary.waiting) why.push(`${d.summary.waiting} night${d.summary.waiting > 1 ? "s" : ""} waiting for NASA`);
    if (logs.errors) why.push(`${logs.errors} error line${logs.errors > 1 ? "s" : ""} in the log (last 24 h)`);
    if (waits && !why.length) why.push("night is waiting for NASA data; later stages will run once it is complete");
    if (!why.length) why.push(rep ? "all checks passed" : "stage checks are running (about a minute)");
    const sub = rep ? `Stage checks for night ${esc(rep.night)} · ${ago(rep.checked_at)}` : "Stage checks not available yet";

    const disk = stages.find((s) => s.stage === "disk"), free = disk && disk.data && disk.data.free_gb;
    const bestN = d.nights.find((n) => n.state === "processed");
    // clickable details: which stage fails / warns and the log lines behind the error count
    const bad = stages.filter((x) => x.status === "FAIL" || x.status === "WARN");
    const errLines = (logs.error_lines || []).filter((l) => !/404 Client Error|Not Found for url|listing failed|retry \d+\/\d+/i.test(l));
    const hasDetails = bad.length || errLines.length || (logs.errors && !(logs.error_lines || []).length);
    let h = `<div class="ph-banner" style="--c:${level === "ok" ? C.good : C[level]}"><span class="big">${word}</span><div class="txt">${esc(why.join(" · "))}<small>${sub}</small></div>`
      + (hasDetails ? `<button type="button" class="ph-info" id="phInfoBtn" aria-expanded="${S.details ? "true" : "false"}" title="Show what is wrong">Details ${S.details ? "▴" : "▾"}</button>` : "") + `</div>`;
    if (hasDetails) {
      h += `<div class="ph-details" id="phDetails" ${S.details ? "" : "hidden"}>`
        + (bad.length ? `<div class="ph-dh">Stages needing attention · ${esc(dayLabel(rep ? rep.night : d.night))}</div>` + bad.map((x) => `<div class="ph-dl2"><b>${esc(LABEL[x.stage] || x.stage)}</b>${dot(STATUS_TXT[x.status] || x.status, STATUS[x.status])}<span>${esc(x.detail)}</span></div>`).join("") : "")
        + (errLines.length ? `<div class="ph-dh">Error lines in the log · last 24 h (${errLines.length})</div>` + errLines.slice().reverse().map((l) => `<div class="ph-logl">${esc(l)}</div>`).join("") : "")
        + (logs.errors && !(logs.error_lines || []).length ? `<div class="ph-dh">${logs.errors} error line(s) counted in the log</div><div class="ph-logl">${esc(logs.last_error || "")}</div><div class="ph-note">The list of lines appears after the server's next restart.</div>` : "")
        + `</div>`;
    }

    h += `<div class="ph-kpis">`
      + kpi("Last run", (d.next_run || {}).running ? "running now" : ago(sch.last_run_at), /fail|error/i.test(sch.last_status || "") ? "failed" : /partial/i.test(sch.last_status || "") ? "partial · waiting for NASA" : "ok", /fail|error/i.test(sch.last_status || "") ? C.bad : /partial/i.test(sch.last_status || "") ? C.warn : C.ok)
      + kpi("Last download", ago(sch.last_download_at_ist), sch.last_download_date ? "night " + esc(sch.last_download_date) : "", C.info)
      + (() => { const nr = d.next_run || {}, t = nr.at ? Date.parse(nr.at) : NaN; if (nr.running) return kpi("Next run", "Running now", esc((nr.stage || "cycle in progress").replace(/_/g, " ").toLowerCase()) + (Number.isFinite(t) ? ` · then ${new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })} IST` : ""), C.warn); if (!Number.isFinite(t)) return kpi("Next run", "—", "", C.mute); if (nr.enabled === false) return kpi("Next run", "Off", "scheduler is switched off", C.bad);
          const m = Math.max(0, Math.round((t - Date.now()) / 60000)), inTxt = m < 1 ? "any moment" : m < 90 ? `in ${m} min` : `in ${Math.round(m / 60)} h`, clock = new Date(t).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });
          return kpi("Next run", inTxt, nr.kind === "retry" ? `${clock} IST · retry night ${esc((nr.night || "").slice(5))}` : `${clock} IST · daily run`, C.info); })()
      + kpi("Latest processed night", bestN ? esc(dayLabel(bestN.night)) : "–", bestN ? "at " + esc((bestN.processed_at || "").replace("T", " ").slice(5, 16)) : "none in the last 10", C.ok)
      + kpi("Disk free", free ? `${Math.round(free.outputs)} GB` : "—", free ? `outputs · raw ${Math.round(free.raw / 1000 * 10) / 10} TB` : "", free && free.outputs < 30 ? C.bad : C.ok)
      + kpi("Log errors, 24 h", logs.errors, `${logs.warnings} warnings`, logs.errors ? C.bad : C.ok)
      + kpi("Nights waiting", d.summary.waiting, `${d.summary.processed} processed of ${d.summary.nights_listed}`, d.summary.waiting ? C.warn : C.ok)
      + `</div>`;
    if (logs.errors && logs.last_error && !/404 Client Error|Not Found for url|listing failed|retry \d+\/\d+/i.test(logs.last_error)) h += `<div class="ph-err">Last error: ${esc(logs.last_error)}</div>`;

    // ---- nights: calendar + last 7 nights, each with its download and processing health ----
    h += `<div class="ph-sec">Nights<span>Select a date to see its health</span></div><div class="ph-nrow"><div class="ph-cal" id="phCal"></div><div class="ph-cards">${d.nights.map((n) => card(n, sel.night)).join("")}</div></div>`;

    // ---- the picked night: its stages and details ----
    const srep = sel.check.report, sstages = srep ? srep.stages : [], sn = sel.selected;
    h += `<div class="ph-cols"><div>`;
    h += `<div class="ph-sec">Pipeline stages<span>${esc(dayLabel(sel.night))}</span></div>`;
    if (sel.check.state === "error") h += `<div class="ph-err">Stage check failed to run: ${esc(sel.check.error)}</div>`;
    else if (!sstages.length) h += `<div class="ph-note">${sel.check.state === "queued" ? "Another night is being checked first… this one is next." : "Running the stage checks for this night in the background (about a minute)…"}</div>`;
    if (sstages.length) h += `<div class="ph-tbl"><div class="ph-tr ph-th"><span>Stage</span><span>Status</span><span>Detail</span></div>${sstages.map((s) => `<div class="ph-tr"><b>${esc(LABEL[s.stage] || s.stage)}</b>${dot(STATUS_TXT[s.status] || s.status, STATUS[s.status] || C.mute)}<span>${esc(s.detail)}</span></div>`).join("")}</div>`;
    h += `</div><div>`;
    h += `<div class="ph-sec">Night details<span>${esc(dayLabel(sel.night))} · ${esc(wday(sel.night))}</span></div>` + detail(sn, srep) + `</div></div>`;
    h += `<div class="ph-foot">A night is complete when geolocation matches DNB and cloud masks reach 90% of DNB. NASA publishes cloud masks late, so a night can wait a day or two and is then processed with what exists. Counts are finished files on the NAS.</div>`;
    host.innerHTML = h;
    const ib = $("phInfoBtn"); if (ib) ib.addEventListener("click", () => { S.details = !S.details; const dp = $("phDetails"); if (dp) dp.hidden = !S.details; ib.setAttribute("aria-expanded", String(S.details)); ib.textContent = "Details " + (S.details ? "▴" : "▾"); });
    host.querySelectorAll(".ph-card").forEach((el) => el.addEventListener("click", () => pick(el.dataset.n)));
    drawCal(sel.night, d.default_night);
    const pill = $("pipelineHealthPill"); if (pill) { pill.textContent = word; pill.style.setProperty("--c", level === "ok" ? C.good : C[level]); }
    const mini = $("pipelineHealthMini"); if (mini) mini.textContent = why.join(" · ");
    const hk = $("dhKpiHealthVal");
    if (hk) { hk.textContent = word; hk.className = "dh-kpi-val " + (level === "ok" ? "is-good" : level === "warn" ? "is-warn" : level === "bad" ? "is-bad" : ""); }
    const pk = $("dhKpiPipelineVal"), st = $("autoPipelineStage");
    if (pk && st) pk.textContent = st.textContent.trim() || "Idle";
    const nk = $("dhKpiNextVal"), nx = $("autoPipelineNextRun");
    if (nk && nx) nk.textContent = nx.textContent.trim() || "—";
    const lk = $("dhKpiLastVal"), ld = $("autoPipelineLastDownload");
    if (lk && ld) lk.textContent = ld.textContent.trim() || "—";
    const up = $("pipelineHealthUpdated"); if (up) up.textContent = "Updated " + new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    schedule(sel.check.state === "ready" || sel.check.state === "error" ? 60000 : 8000);
  }

  let seq = 0;
  async function load(refresh, force) {
    if (busy && !force) return;                    // the 60 s auto-refresh yields to a running load; a click on a date never does
    busy = true; const my = ++seq;
    try { const q = [S.night ? "night=" + encodeURIComponent(S.night) : "", refresh ? "refresh=true" : ""].filter(Boolean).join("&"); const r = await fetch("/api/v1/pipeline-health" + (q ? "?" + q : "")); if (!r.ok) throw new Error("HTTP " + r.status); const j = await r.json(); if (my === seq) render(j); }
    catch (e) { const host = $("pipelineHealthBody"); if (host && !host.dataset.ok) host.innerHTML = `<div class="ph-err">Could not load pipeline health: ${esc(e.message)}</div>`; schedule(30000); }
    finally { if (my === seq) busy = false; }
  }
  function schedule(ms) { clearTimeout(timer); timer = setTimeout(() => { const p = $("dhPanePipeline"), o = $("phOverlay"); if (((p && !p.hidden) || (o && !o.hidden)) && !document.hidden) load(false); else schedule(15000); }, ms); }

  function init() {
    const b = $("pipelineHealthRefresh"); if (b) b.addEventListener("click", () => { b.textContent = "Checking…"; load(true).finally(() => { b.textContent = "Re-check"; }); });
    const open = () => { const o = $("phOverlay"); if (o) { o.hidden = false; document.body.style.overflow = "hidden"; load(false); } };
    const close = () => { const o = $("phOverlay"); if (o) { o.hidden = true; document.body.style.overflow = ""; } };
    if ($("pipelineHealthOpen")) $("pipelineHealthOpen").addEventListener("click", open);
    if ($("phClose")) $("phClose").addEventListener("click", close);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    if (location.hash === "#pipeline-health") open();
    const tab = $("dhSubnavPipeline"); if (tab) tab.addEventListener("click", () => setTimeout(() => load(false), 50));
    const p = $("dhPanePipeline"); if (p && !p.hidden) load(false); else { setTimeout(() => load(false), 600); schedule(15000); }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
