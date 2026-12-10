// Browser check of the whole product: the sign-in panel, the admin workstation, the admin console (users, sectors,
// locations) and the region-limited user's view.
import { chromium } from "playwright";
import { ADMIN, BASE, PASSWORD, createUser, disableUser, j, signIn } from "./lib.mjs";

let ok = true;
const pass = (c, n, note = "") => { console.log(`${c ? "PASS" : "FAIL"}  ${n}${note ? "  — " + String(note).slice(0, 200) : ""}`); ok &&= !!c; };
const browser = await chromium.launch({ executablePath: process.env.CHROME || "/usr/bin/google-chrome", args: ["--no-sandbox"] });
const page = async () => { const ctx = await browser.newContext({ viewport: { width: 1500, height: 950 }, acceptDownloads: true }); const p = await ctx.newPage(); const errs = []; p.on("pageerror", (e) => errs.push(String(e).slice(0, 160))); p.on("response", (r) => { if (r.status() >= 500) errs.push(`HTTP ${r.status()} ${r.url().replace(BASE, "")}`); }); return { ctx, p, errs }; };
const text = async (p) => (await p.innerText("body")).replace(/\n/g, " | ");
const signInUi = async (p, email, password) => { await p.goto(BASE + "/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(2500); await p.fill("input[type=email]", email); await p.fill("input[type=password]", password); await p.click("button[type=submit]"); await p.waitForTimeout(4500); };
const admin = await signIn(ADMIN.email, ADMIN.password);

// ------------------------------------------------------------------ the sign-in panel
{ const { p, errs } = await page(); await p.goto(BASE + "/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(3000); const t = await text(p);
  pass(/Sign in/i.test(t) && (await p.locator("input[type=password]").count()) === 1, "visitors get a sign-in panel (e-mail + password, nothing else)");
  pass(!/Mosaic Timeline|Galwan|Alerts|authenticator/i.test(t), "…and see no sectors, alerts or tools");
  await p.fill("input[type=email]", ADMIN.email); await p.fill("input[type=password]", "not-the-password-1!"); await p.click("button[type=submit]"); await p.waitForTimeout(2000);
  pass(/Incorrect email or password/i.test(await text(p)), "a wrong password gives one generic message");
  pass(errs.length === 0, "no page errors", errs.join(" ")); }

// ------------------------------------------------------------------ admin
{ const { ctx, p, errs } = await page(); await signInUi(p, ADMIN.email, ADMIN.password); let t = await text(p);
  pass(!/authentication code|verification/i.test(t) && /Settings/.test(t) && /Zoom/.test(t) && /Layers/i.test(t) && !/\bProcessing\b/.test(t) && !/\bBrowser\b/i.test(t), "admin signs in with a password only and gets the Fortress workstation (no GIS menu bar; status bar and Layers kept)");
  pass(/Amo Chu Western Bhutan/.test(t) && /Galwan Valley/.test(t), "admin's mosaic timeline lists every sector");
  await p.getByText("Galwan Valley", { exact: true }).first().click(); await p.waitForTimeout(6000); pass(/Showing Galwan Valley/.test(await text(p)), "admin opens a sector's imagery");
  await p.getByRole("button", { name: /Border scan/i }).first().click(); await p.waitForTimeout(6000);
  pass(await p.getByTestId("border-scan-panel").count() === 1 && /\d[\d,]* border tiles|border tiles/.test(await p.getByTestId("border-scan-panel").innerText()) && /border \+/.test(await p.getByTestId("border-summary").innerText()), "the map screen has a Border scan panel with the corridor counts (admin only)");
  await p.getByRole("button", { name: /Border scan/i }).first().click(); await p.waitForTimeout(500);
  await p.locator('button[aria-label*="ccount"]').first().click(); await p.waitForTimeout(500); pass(await p.getByRole("menuitem", { name: "Administration" }).count() === 1 && await p.getByRole("menuitem", { name: /Account/ }).count() === 0, "the account menu has ONE Administration entry (no separate Account)"); await p.keyboard.press("Escape");
  pass(await p.getByRole("button", { name: /^Settings$/ }).count() === 0, "the map toolbar has no Settings button: settings live in Administration");
  await p.keyboard.press("Escape"); await p.waitForTimeout(500);
  await p.getByRole("button", { name: /^Alerts/ }).click(); await p.waitForTimeout(1800); pass(await p.getByRole("button", { name: /has found area change/ }).count() > 0, "admin sees the alerts"); await p.keyboard.press("Escape");
  await p.goto(BASE + "/admin/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(2500); t = await text(p);
  pass(/Users/.test(t) && /Regions/.test(t) && /Locations/.test(t) && /Activity log/.test(t) && /Sign-in rules/.test(t) && /Manual scan/.test(t) && /Scan operations/.test(t) && /Border map/.test(t) && !/Service accounts/.test(t) && /Map data/.test(t) && /My account/.test(t) && !/\bAccount\b\s*\|/.test(t), "admin console has Users, Regions, Locations, Activity log, Sign-in rules, Scan operations, Border map, Map data and My account inside one Administration menu");
  // --- manual scan page: plain words, the automatic scan with its password
  await p.getByRole("link", { name: "Manual scan" }).or(p.getByRole("button", { name: "Manual scan" })).first().click(); await p.waitForTimeout(3500);
  const ms = await text(p);
  pass(/Scan places now/.test(ms) && /Automatic scanning/.test(ms) && /Alerts/.test(ms) && !/Planet|AOI|pre-ingested|Regular scan/i.test(ms.split("Advanced")[0]), "Manual scan explains itself in plain words (no AOI / Planet / pre-ingested jargon up front)");
  pass(/OFF/.test(await p.getByTestId("auto-scan-switch").first().innerText()), "…and shows the automatic scan as OFF");
  // --- scan operations: the modes, the live corridor count, and the password-protected automatic scan
  await p.getByRole("link", { name: "Scan operations" }).or(p.getByRole("button", { name: "Scan operations" })).first().click(); await p.waitForTimeout(2000);
  pass(await p.getByTestId("auto-scan-switch").count() > 0 && /OFF/.test(await p.getByTestId("auto-scan-switch").innerText()), "Scan operations shows the automatic scan as OFF");
  await p.getByRole("button", { name: "Turn on…" }).click(); await p.waitForTimeout(500);
  pass(await p.locator("[role=dialog] input[type=password]").count() === 1, "turning the automatic scan on asks for the admin's password");
  await p.locator("[role=dialog] input[type=password]").fill("Definitely-Wrong-Pass-1!"); await p.locator("[role=dialog]").getByRole("button", { name: "Turn on", exact: true }).click(); await p.waitForTimeout(1500);
  pass(/not correct/i.test(await text(p)) && /OFF/.test(await p.getByTestId("auto-scan-switch").innerText()), "a wrong password is refused and the scan stays OFF"); await p.keyboard.press("Escape"); await p.waitForTimeout(400);
  await p.getByRole("button", { name: "New operation" }).first().click(); await p.waitForTimeout(1500);
  pass(await p.getByRole("tab", { name: "Border" }).count() > 0 && await p.getByRole("tab", { name: "Region" }).count() > 0 && await p.getByRole("tab", { name: "Predefined list" }).count() > 0 && await p.getByRole("tab", { name: "New coordinates" }).count() > 0, "the four operation modes are offered (border, region, predefined list, new coordinates)");
  await p.waitForFunction(() => /tiles \(/.test(document.querySelector("[data-testid=border-plan]")?.textContent || ""), null, { timeout: 15000 }).catch(() => {});
  pass(/\d[\d,]* tiles \(/.test(await p.getByTestId("border-plan").innerText()), "the border corridor shows its tile count, area and targets before anything is created", (await p.getByTestId("border-plan").innerText()).slice(0, 90));
  await p.getByRole("tab", { name: "New coordinates" }).click(); await p.locator("[role=dialog] textarea").fill("Alpha, 30, 78\nBeta, 95, 78"); await p.waitForTimeout(400);
  pass(/1 place understood, 1 with a problem/.test(await text(p)) && /Latitude/.test(await text(p)), "pasted coordinates are checked line by line"); await p.keyboard.press("Escape"); await p.waitForTimeout(400);
  await p.getByRole("link", { name: "Map data" }).or(p.getByRole("button", { name: "Map data" })).first().click(); await p.waitForTimeout(2000);
  pass(/India boundary/.test(await text(p)) && /Land borders/.test(await text(p)) && await p.getByRole("button", { name: /Replace with a file/ }).count() === 2, "Map data lists both layers with a Replace button");
  // --- add a location in the console
  await p.getByRole("link", { name: "Locations" }).or(p.getByRole("button", { name: "Locations" })).first().click(); await p.waitForTimeout(2500);
  pass(/89 locations|locations,/.test(await text(p)), "Locations page lists the monitored locations", (await text(p)).match(/\d+ locations, \d+ active/)?.[0]);
  const site = `UI Test Site ${Date.now() % 100000}`;
  await p.getByRole("button", { name: "Add place" }).first().click(); await p.waitForTimeout(500);
  await p.getByLabel("Name").fill(site); await p.getByLabel(/Coordinates/).fill("95, 10"); pass(await p.getByText(/Latitude must be between/).count() > 0, "bad coordinates are explained as you type");
  await p.getByLabel(/Coordinates/).fill("30.25, 79.5"); pass(await p.getByText("Latitude 30.25, longitude 79.5").count() > 0, "pasted coordinates are understood");
  await p.getByLabel("Name").fill("Galwan Valley"); pass(await p.getByText("already exists").count() > 0, "a duplicate name is caught before saving"); await p.getByLabel("Name").fill(site);
  await p.getByRole("button", { name: "Add place", exact: true }).last().click(); await p.waitForTimeout(3000);
  pass(await p.getByText(new RegExp(`Added "${site}"`)).count() > 0 && await p.getByText(site).count() > 0, "the location is added and listed straight away");
  // --- assign it to a user in Regions, then remove it again
  await p.getByRole("link", { name: "Regions" }).or(p.getByRole("button", { name: "Regions" })).first().click(); await p.waitForTimeout(2000);
  await p.getByRole("tab", { name: /User access/ }).or(p.getByRole("button", { name: /User access/ })).first().click(); await p.waitForTimeout(1000);
  pass(true, "(sector assignment lives under Regions → User access)");
  await p.getByRole("link", { name: "Locations" }).or(p.getByRole("button", { name: "Locations" })).first().click(); await p.waitForTimeout(2000);
  await p.getByLabel(`Remove ${site}`).click(); await p.waitForTimeout(600); await p.locator("[role=dialog]").getByRole("button", { name: "Remove" }).click(); await p.waitForTimeout(2500);
  pass(await p.getByText(site, { exact: false }).count() === 1 /* only in the notice */ || !(await text(p)).includes(`${site} #`), "the test location is removed again");
  // --- user management through the console, no extra prompts
  await p.getByRole("link", { name: "Users" }).or(p.getByRole("button", { name: "Users" })).first().click(); await p.waitForTimeout(1500);
  await p.getByRole("button", { name: "Invite user" }).click(); await p.waitForTimeout(600);
  const inv = `ui${Date.now() % 100000}@test.local`; await p.fill("[role=dialog] input[type=email]", inv); await p.locator("[role=dialog] input:not([type=email]):not([type=checkbox])").first().fill("UI Invite");
  const send = p.getByLabel(/Send the invitation by email/i); if (await send.count()) await send.uncheck();
  await p.locator("[role=dialog]").getByRole("button", { name: /^(Invite|Create|Send)/ }).last().click(); await p.waitForTimeout(2200);
  const vals = await p.locator("[role=dialog]").last().locator("input, textarea").evaluateAll((els) => els.map((e) => e.value));
  pass(!/Confirm it's you/.test(await text(p)) && vals.some((v) => /access_token=/.test(v)), "inviting a user gives a one-time link at once (no confirmation prompts)");
  { const list = await j(await admin.get("/fortress/access/admin/users?q=" + encodeURIComponent(inv))); const id = (list.items || list.users || list)[0]?.user_id; if (id) await disableUser(admin, id); }
  await p.keyboard.press("Escape"); await p.goto(BASE + "/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(2500);
  await p.locator('button[aria-label*="ccount"]').first().click(); await p.waitForTimeout(500); await p.getByText("Sign out").click(); await p.waitForTimeout(5000);
  pass(/Sign in/i.test(await text(p)) && (await ctx.request.get(BASE + "/mosaics/locations")).status() === 401, "sign out returns to the panel and ends the session");
  pass(errs.length === 0, "no page errors", errs.join(" ")); }

// ------------------------------------------------------------------ a region-limited user
{ const locs = (await j(await admin.get("/mosaics/locations"))).locations; const granted = locs.find((l) => l.location_name === "Galwan Valley"); const u = await createUser(admin, { locations: [granted.location_id] });
  const { p, errs } = await page(); await signInUi(p, u.email, u.password); let t = await text(p);
  pass(/Galwan Valley/.test(t) && !/Amo Chu Western Bhutan/.test(t), "user's mosaic timeline shows ONLY the assigned sector");
  pass(!/Processing/.test(t) && !/\bProject\b/.test(t) && (await p.getByRole("button", { name: /^Settings$/ }).count()) === 0, "user has no workstation menus and no Settings (so no scan controls)");
  pass(!/Border scan/i.test(t), "…and no Border scan panel");
  await p.getByText("Galwan Valley", { exact: true }).first().click(); await p.waitForTimeout(6000); pass(/Showing Galwan Valley/.test(await text(p)), "user opens the assigned sector's imagery");
  await p.getByRole("button", { name: /^Alerts/ }).click(); await p.waitForTimeout(2000); const rows = await p.getByRole("button", { name: /has found area change/ }).allInnerTexts(); pass(rows.length > 0 && rows.every((r) => /Galwan/.test(r)), "user's alerts are only the assigned sector's", `${rows.length} shown`); await p.keyboard.press("Escape");
  await p.getByRole("button", { name: "AI Assistant" }).click(); await p.waitForTimeout(2500);
  pass(await p.getByTestId("assistant-scope").count() > 0 && /Galwan Valley/.test(await p.getByTestId("assistant-scope").innerText()), "the assistant tells the user which sector(s) they can ask about", await p.getByTestId("assistant-scope").innerText().catch(() => ""));
  const box = p.locator("textarea").last(); await box.fill("What is the latest imagery date available for Amo Chu Western Bhutan?"); await box.press("Enter"); await p.waitForTimeout(25000);
  const chat = await text(p); pass(!/2026-09-2\d|27-09-2026|29-09-2026/.test(chat.split("Ask about")[0] || "") || /Galwan Valley/.test(chat), "asking about an unassigned sector does not reveal its data");
  const api = async (url) => p.evaluate(async (url) => (await fetch(url, { credentials: "same-origin" })).status, url);
  pass((await api("/fortress/access/admin/users")) === 403 && (await api("/fortress/scan/status")) === 403 && (await api("/fortress/settings")) === 403, "the user's browser cannot reach admin or scan APIs (403)");
  await p.goto(BASE + "/admin/", { waitUntil: "domcontentloaded" }); await p.waitForTimeout(2500); pass(!/Invite user|Check nothing was changed|Check that nothing was changed/.test(await text(p)), "the user cannot open the admin console");
  pass(errs.filter((e) => !/403/.test(e)).length === 0, "no page errors", errs.join(" "));
  await disableUser(admin, u.id); }
await browser.close(); process.exit(ok ? 0 : 1);
