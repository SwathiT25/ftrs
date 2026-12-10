// Feature check through a real login: does every part of GeoInt work, the way a person reaches it (SNSF page -> GeoInt framed inside)?
//
//   E2E_SNSF_BASE=http://snsf-host:9002  E2E_BASE=http://geoint-host:8396  E2E_USER=...  E2E_PW=...  node frontend/geoint/e2e/feature-check.mjs
//
// READ-ONLY by construction: every request that is not a GET is blocked in the browser, except the sign-in calls and ONE dry-run trigger of the
// imagery feed (it reads the NAS for one place and delivers nothing). Safe to run against a live stack with a real login.
// Optional: E2E_PLACE (default: "Changji Air Base", else the first place), E2E_TRIGGER=0 (skip the dry run), E2E_REPORT=<file.md|.json>,
//           E2E_NO_SNSF=1 (GeoInt is reached directly with a local login: E2E_BASE only), E2E_EXPECT_FEEDS=osm_sync,imagery_catalog,annotations
// Credentials come from the environment only; nothing is written to disk except the report you ask for (it contains no credentials).
import { writeFileSync } from "node:fs";
import { chromium } from "playwright";

const SN = (process.env.E2E_SNSF_BASE || "").replace(/\/$/, "");
const GI = (process.env.E2E_BASE || "").replace(/\/$/, "");
const USER = process.env.E2E_USER || "", PW = process.env.E2E_PW || "";
const PLACE = process.env.E2E_PLACE || "Changji Air Base";
const TRIGGER = process.env.E2E_TRIGGER !== "0";
const DIRECT = process.env.E2E_NO_SNSF === "1";
const EXPECT_FEEDS = (process.env.E2E_EXPECT_FEEDS || "osm_sync,imagery_catalog,annotations").split(",").filter(Boolean);
if (!GI || !USER || !PW || (!DIRECT && !SN)) {
  console.error("set E2E_BASE, E2E_USER, E2E_PW and (unless E2E_NO_SNSF=1) E2E_SNSF_BASE");
  process.exit(2);
}

const results = [], blocked = [], bad5xx = [], pageErrors = [];
const step = async (group, name, fn) => {
  const t0 = Date.now();
  try {
    const detail = await fn();
    results.push({ group, name, ok: true, detail: detail || "", ms: Date.now() - t0 });
  } catch (e) {
    results.push({ group, name, ok: false, detail: String(e.message || e).split("\n")[0].slice(0, 220), ms: Date.now() - t0 });
  }
  const r = results[results.length - 1];
  console.log(`${r.ok ? "PASS" : "FAIL"}  [${group}] ${name}${r.detail ? "  - " + r.detail : ""}`);
};

const browser = await chromium.launch({ args: ["--no-sandbox"] });
const ctx = await browser.newContext({ viewport: { width: 1500, height: 920 } });
await ctx.route("**/*", (route) => {
  const r = route.request(), m = r.method(), u = r.url();
  const dry = m === "POST" && /\/fortress\/feeds\/imagery_catalog\/run$/.test(u) && /"dry_run"\s*:\s*true/.test(r.postData() || "");
  if (["GET", "HEAD", "OPTIONS"].includes(m) || dry || /\/api\/auth\/(login|sso|sessions\/activity)|\/access\/(login|sso|session)/.test(u)) return route.continue();
  blocked.push(`${m} ${u.slice(0, 110)}`);
  return route.abort();
});
ctx.on("response", (r) => { if (r.status() >= 500) bad5xx.push(`${r.status()} ${r.url().slice(0, 120)}`); });
const page = await ctx.newPage();
page.on("pageerror", (e) => pageErrors.push(e.message.slice(0, 140)));

const cspViolations = [];
page.on("console", (m) => { if (/Content Security Policy|Refused to (load|execute|apply)/i.test(m.text())) cspViolations.push(m.text().slice(0, 160)); });
const frame = () => (DIRECT ? page.mainFrame() : page.frames().find((x) => x.url().startsWith(GI)));
const text = async () => ((await frame().locator("body").innerText()).replace(/\s+/g, " "));
const pause = (ms) => page.waitForTimeout(ms);
const api = (method, path, body) => frame().evaluate(async ([m, u, b]) => {
  const r = await fetch(u, { method: m, credentials: "include", headers: b ? { "Content-Type": "application/json" } : {}, body: b ? JSON.stringify(b) : undefined });
  let j = null; try { j = await r.json(); } catch { /* not json */ }
  return { status: r.status, json: j };
}, [method, path, body]);

// ------------------------------------------------------------------------------------------------------------------------------ sign-in
await step("sign-in", DIRECT ? "local sign-in" : "SNSF sign-in", async () => {
  if (DIRECT) {
    await page.goto(GI + "/", { waitUntil: "networkidle" });
    await page.getByLabel(/email|username/i).first().fill(USER); await page.getByLabel(/password/i).first().fill(PW);
    await page.getByRole("button", { name: /sign in|log in/i }).first().click(); await pause(4000);
  } else {
    await page.goto(SN + "/login", { waitUntil: "networkidle" });
    await page.fill("#lg-username", USER); await page.fill("#lg-password", PW);
    await page.getByRole("button", { name: /sign in/i }).click(); await pause(4000);
    if (/\/login/.test(page.url())) throw new Error("still on the login page: credentials refused");
  }
  return "signed in";
});
await step("sign-in", "GeoInt is shown with the map and places", async () => {
  if (!DIRECT) { await page.goto(SN + "/satellite-imagery", { waitUntil: "domcontentloaded" }); await pause(11000); }
  if (!frame()) throw new Error("GeoInt did not load inside the SNSF page (is the address trusted by SNSF?)");
  const t = await text();
  if (!/Mosaic Timeline/i.test(t)) throw new Error("the map page did not render: " + t.slice(0, 100));
  return `${(t.match(/\d{2,4}\s+\w/g) || []).length > 0 ? "places listed" : "page rendered"}`;
});

const have = !!frame();
let place = PLACE;
if (have) {
  await step("map", "a place opens in the Mosaic Timeline", async () => {
    const t = await text();
    if (!new RegExp(PLACE, "i").test(t)) { const m = t.match(/DATASET\s+(.+?)\s+\d+/); if (m) place = m[1].trim(); }
    await frame().getByText(place).first().click(); await pause(3500);
    const dates = (await text()).match(/\b\d{2}-\d{2}-\d{4}\b/g) || [];
    if (!dates.length) throw new Error("no picture dates shown for " + place);
    return `${place}: ${new Set(dates).size} date(s)`;
  });
  await step("map", "Trend analysis loads observations", async () => {
    await frame().getByText(/Trend Analysis/i).first().click(); await pause(3000);
    const box = frame().getByPlaceholder(/Search or select a place/i).first();
    await box.click(); await box.fill(place.slice(0, 8)); await pause(1500);
    await frame().getByRole("option").first().click(); await pause(1000);
    await frame().getByRole("button", { name: /Load timeline|Update timeline/i }).first().click(); await pause(10000);
    const m = (await text()).match(/(\d+) observations?/i);
    if (!m || +m[1] < 1) throw new Error("no observations shown");
    return `${m[1]} observations`;
  });
  await step("map", "Border scan panel opens", async () => {
    await page.keyboard.press("Escape"); await frame().getByText(/Border Scan/i).first().click(); await pause(3000);
    if (!/border/i.test(await text())) throw new Error("panel did not open");
  });
  await step("map", "OSM monitor panel: filters, real changes with a History button, five dock tabs", async () => {
    await page.keyboard.press("Escape"); await frame().getByText(/OSM MONITORING/i).first().click(); await pause(8000);
    const t = await text();
    for (const w of ["OSM monitor", "WATCHED AREA", "TIME RANGE", "What changed", "Sensitive", "Changesets", "Editors", "Past vs now", "Analytics & Health", "Watched areas"]) if (!new RegExp(w, "i").test(t)) throw new Error(`"${w}" not in the OSM monitor panel`);
    if (/Something went wrong|internal_error/i.test(t)) throw new Error("the OSM monitor shows an error");
    const rows = await frame().locator("tbody tr").count();
    if (rows < 1) throw new Error("the changes log is empty");
    if (!(await frame().getByRole("button", { name: /History/ }).count())) throw new Error("no History button");
    return `${rows} change row(s) shown, ${(t.match(/([\d,]+) changes/) || [])[1] || "?"} changes in range`;
  });
  await step("map", "OSM monitor panel: Past vs now, Analytics & Health, Watched areas tabs", async () => {
    for (const [tab, words] of [["Past vs now", ["Edits", "Who is editing"]], ["Analytics & Health", ["TOTAL EDITS", "PIPELINE STATUS"]], ["Watched areas", ["Arunachal Pradesh", "Aksai Chin"]]]) {
      await frame().getByRole("tab", { name: new RegExp("^" + tab) }).first().click(); await pause(3500);
      const t = await text();
      if (/Something went wrong|internal_error/i.test(t)) throw new Error(`${tab} shows an error`);
      for (const w of words) if (!new RegExp(w, "i").test(t)) throw new Error(`"${w}" missing on ${tab}`);
    }
    return "three tabs render with data";
  });
  await step("map", "alerts list opens", async () => {
    await page.keyboard.press("Escape"); await frame().getByRole("button", { name: "Alerts" }).first().click(); await pause(2500);
    if (!/alert/i.test(await text())) throw new Error("no alert panel");
  });
  await step("map", "Processing menu offers Change Detection (not run)", async () => {
    await page.keyboard.press("Escape"); await frame().getByText("Processing", { exact: true }).first().click(); await pause(1000);
    await frame().getByRole("menuitem", { name: /Change Detection/i }).first().waitFor({ timeout: 4000 });
  });
  await step("map", "Tools menu offers Measure", async () => {
    await page.keyboard.press("Escape"); await frame().getByText("Tools", { exact: true }).first().click(); await pause(1000);
    await frame().getByRole("menuitem", { name: /Measure distance/i }).first().waitFor({ timeout: 4000 });
    await page.keyboard.press("Escape");
  });

  // ---------------------------------------------------------------------------------------------------------------------------- the APIs behind it
  await step("api", "backend health", async () => { const r = await api("GET", "/sidecar/health"); if (r.status !== 200) throw new Error("HTTP " + r.status); });
  await step("api", "customer module and access guard", async () => {
    const r = await api("GET", "/sidecar/customer"); if (r.status !== 200 || !r.json?.customer?.id) throw new Error("HTTP " + r.status);
    return `${r.json.customer.id} (${r.json.customer.access_mode})`;
  });
  await step("api", "ingestion container is connected and lists its feeds", async () => {
    const r = await api("GET", "/fortress/feeds");
    if (r.status === 403) throw new Error("this login is not an administrator");
    if (r.status !== 200 || !r.json?.connected) throw new Error(r.json?.reason || "HTTP " + r.status);
    const names = r.json.feeds.map((f) => f.feed);
    const missing = EXPECT_FEEDS.filter((f) => !names.includes(f));
    if (missing.length) throw new Error("missing feeds: " + missing.join(", "));
    return r.json.feeds.map((f) => `${f.feed}:${f.configured ? "ready" : "not configured"}`).join(" ");
  });
  await step("api", "OSM monitor reports its collector", async () => {
    const r = await api("GET", "/fortress/osm-monitor/api/health");
    const c = r.json?.collector;
    if (r.status !== 200 || !c?.connected) throw new Error(c?.error || `not connected (HTTP ${r.status})`);
    if (r.json.overall?.status === "fail") throw new Error("the pipeline verdict is a failure: " + (r.json.overall.headline || ""));
    return `collector connected, ${c.schedule || "schedule"}, verdict: ${r.json.overall?.headline || "n/a"}`;
  });
  await step("api", "weather layers are connected and serve a tile and the wind field", async () => {
    const st = await api("GET", "/fortress/weather/status");
    if (st.status !== 200 || !st.json?.configured) throw new Error(`weather not connected (HTTP ${st.status}, db_reachable=${st.json?.db_reachable})`);
    const tl = await api("GET", "/fortress/weather/timeline");
    const hours = tl.json?.timeline || [];
    if (!hours.length) throw new Error("weather timeline is empty (no forecast loaded)");
    const t = await api("GET", "/fortress/weather/tiles/temperature_2m/3/5/3.png?time=current&profile=global&model=gfs");
    if (t.status !== 200) throw new Error(`temperature tile HTTP ${t.status}`);
    const d = new Date().toISOString();
    const w = await api("GET", `/fortress/weather/wind/${d.slice(0, 10)}/${d.slice(11, 13)}.json`);
    if (w.status !== 200) throw new Error(`wind field HTTP ${w.status}`);
    return `${hours.length} forecast hours, tile and wind field answer`;
  });
  await step("api", "alerts and scan status answer", async () => {
    for (const p of ["/alerts/unread-count", "/fortress/scan/status"]) { const r = await api("GET", p); if (r.status >= 400) throw new Error(`${p} HTTP ${r.status}`); }
  });
  if (TRIGGER) {
    await step("ingestion", "a dry run of the imagery feed completes (reads the NAS, delivers nothing)", async () => {
      const t = await api("POST", "/fortress/feeds/imagery_catalog/run", { options: { dry_run: true, places: [place] } });
      if (t.status !== 202) throw new Error(`trigger refused: HTTP ${t.status} ${JSON.stringify(t.json).slice(0, 100)}`);
      for (let i = 0; i < 40; i++) {
        await pause(3000);
        const s = await api("GET", `/fortress/feeds/requests/${t.json.request_id}`);
        if (["ok", "partial", "failed", "cancelled"].includes(s.json?.state)) {
          if (s.json.state !== "ok") throw new Error(`run ${s.json.state}: ${s.json.run?.error || ""}`);
          return `run ${s.json.run.run_id} ok, ${s.json.run.rows_in} new picture(s) found`;
        }
      }
      throw new Error("the run did not finish in 2 minutes");
    });
  }

  // ---------------------------------------------------------------------------------------------------------------------------- the admin console
  await step("admin", "Administration opens and reports healthy", async () => {
    await page.keyboard.press("Escape"); await frame().getByRole("button", { name: /Account/ }).first().click(); await pause(700);
    await frame().getByRole("menuitem", { name: /Administration/ }).first().click(); await pause(3500);
    const t = await text();
    if (!/ADMINISTRATION/i.test(t)) throw new Error("no admin console");
    if (/\b(problem|failing|not working)\b/i.test(t.slice(t.indexOf("Overview"), t.indexOf("Overview") + 900)) && !/Everything is working/i.test(t)) throw new Error("the overview reports a problem: " + t.slice(t.indexOf("Overview"), t.indexOf("Overview") + 200));
    return (t.match(/Everything is working|All checks passed/i) || [/Needs attention/i.test(t) ? "opened (some item needs attention, see the overview)" : "opened"])[0];
  });
  const adminPage = async (nav, expect, extra) => {
    await frame().getByRole("link", { name: nav }).first().click({ timeout: 5000 }); await pause(2500);
    const t = await text();
    for (const w of expect) if (!new RegExp(w, "i").test(t)) throw new Error(`"${w}" not found on ${nav}`);
    if (extra) await extra();
    return "";
  };
  await step("admin", "Administration: people, roles, sessions, download quotas", () => adminPage("Administration", ["Roles", "Sessions", "People", "Download quotas"]));
  await step("admin", "Places & regions: places list", () => adminPage("Places & regions", ["monitored places", "Border map", "Region groups"]));
  await step("admin", "Scans & data: scan places, border scans, alert e-mails", () => adminPage("Scans & data", ["Scan places", "Border & region scans", "Alert e-mails", "Data feeds"], async () => {
    if (/Something went wrong|internal_error/i.test(await text())) throw new Error("the page shows an error");
  }));
  await step("admin", "Scans & data: Data feeds page lists every ingestor", async () => {
    await frame().getByRole("link", { name: "Scans & data" }).first().click(); await pause(2000);
    await frame().getByRole("tab", { name: /Data feeds/i }).first().click(); await pause(3500);
    const t = await text();
    for (const w of ["Data feeds", "OpenStreetMap monitor", "Imagery catalog", "Change annotations", "Run now", "Dry run"]) if (!new RegExp(w, "i").test(t)) throw new Error(`"${w}" not shown`);
    if (/Something went wrong/i.test(t)) throw new Error("the feeds page shows an error");
    return "feeds listed with Run now / Dry run";
  });
  await step("admin", "OSM monitoring (administration): health, schedule, storage, tools", async () => {
    await frame().getByRole("link", { name: "OSM monitoring" }).first().click({ timeout: 5000 }); await pause(4500);
    let t = await text();
    for (const w of ["OSM monitoring", "OSM basemap update", "PIPELINE", "LAST GOOD CHECK", "STORED"]) if (!new RegExp(w, "i").test(t)) throw new Error(`"${w}" not on the page`);
    if (/Something went wrong|internal_error/i.test(t)) throw new Error("the page shows an error (the health card must load): " + (t.match(/.{0,40}internal_error.{0,20}/i) || [""])[0]);
    for (const tab of ["Health", "Schedule & storage", "Tools"]) {
      await frame().getByRole("tab", { name: tab }).first().click({ timeout: 4000 }); await pause(2500);
      t = await text(); if (/Something went wrong|internal_error/i.test(t)) throw new Error(`the ${tab} tab shows an error`);
    }
    return "health, schedule & storage and tools render without errors";
  });
  await step("admin", "Activity & review: corrections, scan history, change history", () => adminPage("Activity & review", ["Corrections", "Scan history", "Change history"], async () => {
    await frame().getByRole("tab", { name: /Scan history/i }).first().click(); await pause(2500);
    if (/Something went wrong|internal_error/i.test(await text())) throw new Error("scan history shows an error");
  }));
}

await browser.close();
if (cspViolations.length) results.push({ group: "security", name: "no content-security-policy violation on any page", ok: false, detail: cspViolations[0], ms: 0 });
else results.push({ group: "security", name: "no content-security-policy violation on any page", ok: true, detail: "", ms: 0 });
console.log(`${results[results.length - 1].ok ? "PASS" : "FAIL"}  [security] no content-security-policy violation on any page${cspViolations.length ? "  - " + cspViolations[0] : ""}`);
const failed = results.filter((r) => !r.ok);
const summary = `${results.length - failed.length}/${results.length} checks passed; server errors (5xx): ${bad5xx.length}; page script errors: ${pageErrors.length}; mutations blocked: ${blocked.length}`;
console.log("\n" + summary);
if (bad5xx.length) console.log("5xx:", bad5xx.slice(0, 5).join(" | "));
if (pageErrors.length) console.log("page errors:", pageErrors.slice(0, 3).join(" | "));
if (blocked.length) console.log("blocked (the check is read-only, so a page tried to change something):", blocked.slice(0, 5).join(" | "));
if (process.env.E2E_REPORT) {
  const rep = process.env.E2E_REPORT;
  const doc = { date: new Date().toISOString(), geoint: GI, summary, results, bad5xx, pageErrors, blocked };
  writeFileSync(rep, rep.endsWith(".json") ? JSON.stringify(doc, null, 1) : `# Feature check\n\n${doc.date} against ${GI}\n\n${summary}\n\n| Area | Check | Result | Detail |\n|---|---|---|---|\n` +
    results.map((r) => `| ${r.group} | ${r.name} | ${r.ok ? "pass" : "**FAIL**"} | ${r.detail.replace(/\|/g, "/")} |`).join("\n") + "\n");
}
process.exit(failed.length || bad5xx.length ? 1 : 0);
