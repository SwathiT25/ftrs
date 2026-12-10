import w from "./snsf-admin-lib.mjs";
const { f, p, errs } = w;
await f.getByRole("link", { name: "Review & activity", exact: true }).first().click(); await p.waitForTimeout(900);
await f.getByRole("tab", { name: "Corrections", exact: true }).first().click(); await p.waitForTimeout(2000);
console.log("frame token held:", await f.evaluate(() => !!sessionStorage.getItem("geoint.frame-session")));
const link = f.locator('a[href*="/fortress/"][download], a[href*="samples/export"], a:has-text("JSON Lines")').first();
console.log("download link found:", await link.count(), (await link.getAttribute("href").catch(() => "")) || "");
const [dl] = await Promise.all([p.waitForEvent("download", { timeout: 20000 }).catch(() => null), link.click()]);
if (dl) { const path = await dl.path(); const fs = await import("node:fs"); console.log("DOWNLOADED:", dl.suggestedFilename(), fs.statSync(path).size, "bytes; first bytes:", fs.readFileSync(path, "utf8").slice(0, 60).replace(/\s+/g, " ")); }
else console.log("NO DOWNLOAD EVENT");
console.log("ERRORS:", errs.length ? [...new Set(errs)].join("\n  ") : "none");
await w.b.close();
