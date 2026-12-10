import assert from "node:assert/strict";
import { readFileSync, readdirSync, existsSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { DATA_SOURCE_CATALOG, MENU_ITEM_CATALOG } from "./ui-profile";

const root = path.resolve(import.meta.dirname, "../../..");
const menus = ["project", "edit", "view", "addData", "processing", "controls", "plugins", "help"];
const extraDataSources = ["imagery-sources"];

for (const dir of readdirSync(root, { withFileTypes: true }).filter((d) => d.isDirectory())) {
  const file = path.join(root, dir.name, "admin-profile.json");
  if (!existsSync(file)) continue;
  test(`${dir.name}/admin-profile.json only names menus, items and data sources that exist`, () => {
    const p = JSON.parse(readFileSync(file, "utf8"));
    const items = new Set(MENU_ITEM_CATALOG.map((e) => e.id));
    const sources = new Set([...DATA_SOURCE_CATALOG.map((e) => e.id), ...extraDataSources]);
    for (const m of p.hiddenMenus ?? []) assert.ok(menus.includes(m), `menu ${m}`);
    for (const i of p.hiddenMenuItems ?? []) assert.ok(items.has(i), `item ${i}`);
    for (const s of p.hiddenDataSources ?? []) assert.ok(sources.has(s), `data source ${s}`);
  });
}
