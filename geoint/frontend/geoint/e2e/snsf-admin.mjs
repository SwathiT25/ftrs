import w from "./snsf-admin-lib.mjs";
const { f, p, txt, errs } = w;
let pass = 0, fail = 0;
const check = (n, ok, x = "") => { ok ? pass++ : fail++; console.log(ok ? "PASS" : "FAIL", n, x ? "— " + String(x).slice(0, 200) : ""); };
const go = async (sec, sub) => { await f.getByRole("link", { name: sec, exact: true }).first().click(); await p.waitForTimeout(900); if (sub) { const t = f.getByRole("tab", { name: sub, exact: true }).first(); if (await t.count()) await t.click(); else await f.getByRole("link", { name: sub, exact: true }).first().click(); await p.waitForTimeout(1500); } };

// ---------- A. Add user dialog (nothing is created)
await go("User Management", "Users");
check("Users page lists people", /Users/.test(await txt()) && /@snsf\.sso|developer_testing/i.test(await txt()));
check("the sidebar entry is called User Management (not People)", (await f.getByRole("link", { name: "User Management", exact: true }).count()) > 0 && (await f.getByRole("link", { name: "People", exact: true }).count()) === 0);
await f.getByRole("button", { name: "Add user", exact: true }).click(); await p.waitForTimeout(800);
const dlg = f.getByRole("dialog");
const roleField = dlg.getByRole("radiogroup", { name: "Standard access level" });
check("A1 the standard access level is a single choice", (await roleField.locator("input[type=radio]").count()) >= 2);
check("A2 the User access level is selected by default", (await roleField.locator("input[type=radio]:checked").count()) === 1 && await roleField.locator("input[type=radio]:checked").inputValue() === "watchstander");
const hint = (await dlg.innerText()).replace(/\s+/g, " ");
const m = /At least (\d+) characters, with an uppercase letter, a lowercase letter, a number and a symbol\. \((\d+) so far\)/.exec(hint);
check("A3 password hint shows the server's minimum, the character rule and a live count", !!m, m ? `min=${m[1]}, now ${m[2]}` : hint.slice(0, 120));
const min = m ? Number(m[1]) : 12;
const pw = dlg.locator("input[autocomplete=new-password]");
await pw.fill("abcdefgh"); await p.waitForTimeout(300);
const short = (await dlg.innerText()).replace(/\s+/g, " ");
check("A4 typing a short password shows the red error at once (before Create)", new RegExp(`Too short: 8 of at least ${min}`).test(short), short.match(/Too short[^.]*\./)?.[0]);
check("A5 Create user is disabled while the password is too short", await dlg.getByRole("button", { name: "Create user" }).isDisabled());
await pw.fill("x".repeat(min)); await p.waitForTimeout(300);
const weak = (await dlg.innerText()).replace(/\s+/g, " ");
check("A5b a long password with no capital, number or symbol is refused with what to add", /Add an uppercase letter, a number and a symbol/.test(weak), weak.match(/Add [^.]*\./)?.[0]);
check("A5c Create user stays disabled until the password has every kind of character", await dlg.getByRole("button", { name: "Create user" }).isDisabled());
await pw.fill("Aa1!" + "x".repeat(Math.max(0, min - 4))); await dlg.getByLabel("Username").fill("ab"); await p.waitForTimeout(300);
const bad = (await dlg.innerText()).replace(/\s+/g, " ");
check("A6 a bad username shows its error while typing", /Not a valid sign-in name/.test(bad));
check("A7 Create user stays disabled for a bad username", await dlg.getByRole("button", { name: "Create user" }).isDisabled());
await dlg.getByLabel("Username").fill("e2e.check_user"); await p.waitForTimeout(300);
check("A8 a good username + long-enough password enables Create user", await dlg.getByRole("button", { name: "Create user" }).isEnabled());
await dlg.getByRole("button", { name: "Cancel" }).click(); await p.waitForTimeout(500);

// ---------- B. Users list: own row and Locked filter
const row = f.locator("tr", { hasText: "developer_testing" }).first();
await row.getByRole("button", { name: /Actions for/ }).click(); await p.waitForTimeout(500);
const menu = (await f.getByRole("menu").innerText()).replace(/\s+/g, " ");
check("B1 own row: no Disable / Delete / Reset password / Sign out everywhere", !/Disable|Delete user|Reset password|Sign out everywhere|Reset MFA/.test(menu), menu);
check("B2 own row says it is you", /This is you/.test(menu));
await p.keyboard.press("Escape"); await p.waitForTimeout(300);
const sel = f.locator("select").filter({ has: f.locator("option", { hasText: "Locked" }) }).first();
await sel.selectOption({ label: "Locked" }); await p.waitForTimeout(1500);
const lockedText = await txt();
check("B3 the Locked filter works (no error)", !/Something went wrong|Request failed|error/i.test(lockedText.slice(0, 600)), lockedText.match(/No users[^.]*\.|Showing[^A-Z]*/)?.[0]);
await sel.selectOption({ index: 0 }); await p.waitForTimeout(800);

// ---------- C. Roles: create dialog rules (nothing is created)
await go("User Management", "Roles");
await f.getByRole("button", { name: "Create role" }).click(); await p.waitForTimeout(800);
const rd = f.getByRole("dialog");
await rd.getByLabel("Role ID").fill("ops-lead"); await p.waitForTimeout(300);
check("C1 role id with a hyphen is refused while typing (server has no hyphen)", /3–41 characters/.test(await rd.innerText()));
await rd.getByLabel("Role ID").fill("ops_lead"); await rd.getByLabel("Name").fill("Ops lead"); await p.waitForTimeout(300);
check("C2 Create role stays disabled with no permission chosen", await rd.getByRole("button", { name: "Create role" }).isDisabled());
await rd.getByRole("button", { name: /Cancel|Close/ }).first().click().catch(() => p.keyboard.press("Escape")); await p.waitForTimeout(500);

// ---------- D. Sign-in rules page shows real values
await f.getByRole("link", { name: "Overview", exact: true }).first().click(); await p.waitForTimeout(1500);
await f.getByRole("link", { name: /View sign-in rules/ }).first().click(); await p.waitForTimeout(1800);
const rules = await txt();
check("D1 sign-in rules show real numbers (no '?' / 'a while')", /Shortest password\s*\d+ characters/.test(rules) && /\d+ tries/.test(rules) && !/\? tries|a while|a few days/.test(rules), rules.match(/Shortest password.{0,200}/)?.[0]);

// ---------- E. My account (SNSF person)
await f.getByRole("link", { name: "My account", exact: true }).first().click(); await p.waitForTimeout(1500);
const acct = await txt();
check("E1 an SNSF person is not offered 'Change password' here", !(await f.getByRole("button", { name: "Change password" }).count()) && /managed in SNSF/.test(acct));

// ---------- F. Scan settings: alert-size fields
await go("Monitoring", "Scan settings");
const area = f.getByLabel("Area that raises an alert (m²)"), share = f.getByLabel("Share that raises an alert (%)");
check("F1 area field has min 500, share has max 100", (await area.getAttribute("min")) === "500" && (await share.getAttribute("max")) === "100");

// ---------- G. Alert e-mails: recipient rules
await go("Monitoring", "Alert e-mails");
const to = f.locator("input[type=email], input[placeholder*='@']").first();
const before = await to.inputValue().catch(() => "");
await to.fill("not-an-address"); await p.waitForTimeout(400);
check("G1 an invalid address disables Save recipients and says why", (await f.getByRole("button", { name: "Save recipients" }).isDisabled()) && /Not a valid e-mail address/.test(await txt()));
await to.fill(before); // restore the field; nothing was saved
// ---------- H. Corrections page loads (+ image pane if there is one)
await go("Review & activity", "Corrections");
const ct = await txt();
check("H1 Corrections page loads", /Corrections/.test(ct) && !/Something went wrong/.test(ct), ct.match(/Totals.{0,80}|No corrections.{0,40}/)?.[0]);

console.log(`\n${pass} passed, ${fail} failed`);
console.log("BROWSER ERRORS:", errs.length ? "\n  " + [...new Set(errs)].join("\n  ") : "none");
await w.b.close();
process.exit(fail ? 1 : 0);
