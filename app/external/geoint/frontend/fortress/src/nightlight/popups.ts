/** What a click on a night-light dot says: a platform, a sea zone, a light at sea, a new or lost light, a region. Pure (returns HTML text, every value escaped), so it is testable. */
const esc = (v: unknown): string => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
const row = (k: string, v: unknown): string => (v === null || v === undefined || v === "" ? "" : `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`);
const SEA: Record<string, string> = { platform: "Explained by an offshore platform", ais: "A ship was reporting nearby", no_ais: "Nobody was reporting there", unknown: "No AIS was recorded that day" };
const SPIKE: Record<string, string> = { NEW_HIGH: "Much brighter than before", NEW_SPIKE: "New light", MAIN_SPIKE: "The main bright spot", SPIKE: "Bright spot", LOST_SPIKE: "Light that is gone", NOT_COMPARED: "Not compared (not seen on one night)" };

export function popupHtml(p: Record<string, unknown> | null | undefined): string | null {
  if (!p) return null;
  // a title (with an optional tag under it), a label / value list, and an optional source line at the foot
  const card = (title: string, rows: string[], tag = "", foot = ""): string =>
    `<div class="nl-pop"><div class="nl-pop-head"><b>${esc(title)}</b>${tag ? `<span class="nl-tag">${esc(tag)}</span>` : ""}</div><dl>${rows.join("")}</dl>${foot ? `<p class="nl-foot">${esc(foot)}</p>` : ""}</div>`;
  if (p.ASSET_NAME) return card(String(p.ASSET_NAME), [row("Area", p.REGION), row("Position", p.GE_COORD), row("Status", p.STATUS), row("Notice", p.NOTICE), row("Position date", p.POS_DATE)], String(p.ASSET_TYPE ?? ""), p.SOURCE ? `Source: ${p.SOURCE}` : "");
  if (p.GEONAME) return card(String(p.GEONAME), [row("Country", p.SOVEREIGN1), row("Zone", p.POL_TYPE), row("Area", p.AREA_KM2 ? `${Number(p.AREA_KM2).toLocaleString("en-US")} km²` : "")]);
  if (typeof p.class === "string" && p.radiance !== undefined) return card("Light at sea", [row("Brightness", `${Number(p.radiance).toFixed(1)} nW/cm²/sr`), row("What explains it", SEA[p.class] ?? p.class)]);
  if (typeof p.status === "string" && (p.rad_aft !== undefined || p.rad_bef !== undefined)) {
    return card(SPIKE[p.status] ?? p.status, [row("Region", p.region), row("Before", p.rad_bef === null ? "not seen" : `${Number(p.rad_bef).toFixed(1)} nW (${p.date_bef})`), row("After", p.rad_aft === null ? "not seen" : `${Number(p.rad_aft).toFixed(1)} nW (${p.date_aft})`),
      row("Change", p.ratio ? `x${Number(p.ratio).toFixed(2)}` : ""), row("Note", p.note), row("Position", p.lat !== undefined ? `${Number(p.lat).toFixed(4)}, ${Number(p.lon).toFixed(4)}` : "")]);
  }
  if (p.region_id !== undefined && p.name) return card(String(p.name), [row("Kind", p.kind === "drawn" ? "Area you drew" : "Monitored region"), row("Watched", p.watched ? "yes" : "no")]);
  return null;
}

export const POPUP_CSS = `.nl-popup .maplibregl-popup-content{background:#0b1220;color:#e5e7eb;border:1px solid #1e3a5f;border-radius:8px;padding:8px 10px;font:12px/1.4 system-ui,sans-serif;box-shadow:0 6px 18px rgba(0,0,0,.45);max-width:300px}
.nl-popup.maplibregl-popup-anchor-top .maplibregl-popup-tip{border-bottom-color:#0b1220}.nl-popup.maplibregl-popup-anchor-bottom .maplibregl-popup-tip{border-top-color:#0b1220}
.nl-popup.maplibregl-popup-anchor-left .maplibregl-popup-tip{border-right-color:#0b1220}.nl-popup.maplibregl-popup-anchor-right .maplibregl-popup-tip{border-left-color:#0b1220}
.nl-popup .maplibregl-popup-close-button{color:#94a3b8;font-size:16px;padding:2px 6px}.nl-popup .maplibregl-popup-close-button:hover{background:transparent;color:#f1f5f9}
.nl-pop{min-width:230px;padding-top:2px}.nl-pop-head{display:flex;flex-direction:column;gap:5px;padding:0 18px 8px 0;border-bottom:1px solid #1e3a5f}
.nl-pop-head b{font-size:13px;line-height:1.25;color:#f8fafc}.nl-tag{align-self:flex-start;padding:2px 8px;border-radius:999px;background:rgba(245,158,11,.15);color:#fbbf24;font-size:10.5px;font-weight:500}
.nl-pop dl{display:grid;grid-template-columns:auto 1fr;gap:5px 12px;margin:8px 0 0}.nl-pop dt{color:#94a3b8}.nl-pop dd{margin:0;color:#e5e7eb;word-break:break-word}
.nl-foot{margin:9px 0 0;padding-top:7px;border-top:1px solid #1e3a5f;color:#64748b;font-size:10.5px;line-height:1.35}
.nl-switch{display:flex;flex-direction:column;align-items:stretch;gap:2px;margin:0 0 8px 10px;padding:3px;border-radius:12px;background:rgba(10,17,43,.92);border:1px solid #1e3a5f;box-shadow:0 1px 4px rgba(0,0,0,.4);font:500 11px/1 system-ui,sans-serif}
.nl-switch button{display:flex;align-items:center;gap:8px;padding:6px 12px;border:0;border-radius:9px;text-align:left;background:transparent;color:#94a3b8;cursor:pointer;white-space:nowrap;transition:background .15s,color .15s}
.nl-switch button:hover{background:rgba(148,163,184,.14);color:#e5e7eb}
.nl-switch button:focus-visible{outline:2px solid #38bdf8;outline-offset:1px}
.nl-switch button[aria-pressed=true]{background:rgba(56,189,248,.2);color:#f1f5f9}
.nl-switch i{width:8px;height:8px;border-radius:50%;border:1.5px solid currentColor;box-sizing:border-box}
.nl-switch button[aria-pressed=true] i{background:#38bdf8;border-color:#38bdf8}`;
