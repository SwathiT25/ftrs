/* Collapsible #side / #metrics rails: a small arrow tab sits on the panel/map seam, vertically
   centred. Click it and the panel goes to width:0 -- fully off the edge -- so #map (flex:1)
   reclaims the space; click again to bring it back. State persists in localStorage. */

const PANELS = [
  { id: "side", edge: "left", toggleId: "sideToggle", label: "filters" },
  { id: "metrics", edge: "right", toggleId: "metricsToggle", label: "metrics" },
];

const STORAGE_KEY = "s2grid.panels.v1";

function loadState() {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY)) || {}; }
  catch { return {}; }
}
function saveState(state) {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch {}
}
const state = loadState();

function pulseInvalidate() {
  // The panel width is mid CSS-transition, so nudge Leaflet a few times as it animates --
  // one invalidateSize() at the end leaves the map briefly stale-sized mid-slide.
  for (let i = 1; i <= 6; i++) {
    setTimeout(() => { if (window.map) window.map.invalidateSize(); }, i * 35);
  }
}

function positionToggle(panel) {
  const el = document.getElementById(panel.id);
  const btn = document.getElementById(panel.toggleId);
  if (!el || !btn) return;
  const collapsed = el.classList.contains("collapsed");
  const offset = collapsed ? 0 : (panel.expandedWidth ?? el.getBoundingClientRect().width);
  btn.style[panel.edge] = offset + "px";
  const pointsLeft = collapsed === (panel.edge === "right");
  btn.textContent = pointsLeft ? "‹" : "›";
  btn.setAttribute("aria-expanded", String(!collapsed));
  btn.title = (collapsed ? "Show " : "Collapse ") + panel.label;
}

function measureExpandedWidth(panel) {
  const el = document.getElementById(panel.id);
  if (el && !el.classList.contains("collapsed")) {
    panel.expandedWidth = el.getBoundingClientRect().width;
  }
}

function toggle(panel) {
  const el = document.getElementById(panel.id);
  const collapsing = !el.classList.contains("collapsed");
  if (collapsing) measureExpandedWidth(panel); // capture width before it animates to 0
  el.classList.toggle("collapsed", collapsing);
  state[panel.id] = collapsing;
  saveState(state);
  positionToggle(panel);
  pulseInvalidate();
}

function init() {
  PANELS.forEach((panel) => {
    const el = document.getElementById(panel.id);
    const btn = document.getElementById(panel.toggleId);
    if (!el || !btn) return;
    measureExpandedWidth(panel);
    if (state[panel.id]) el.classList.add("collapsed");
    positionToggle(panel);
    btn.addEventListener("click", () => toggle(panel));
  });

  window.addEventListener("resize", () => {
    PANELS.forEach((panel) => { measureExpandedWidth(panel); positionToggle(panel); });
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
