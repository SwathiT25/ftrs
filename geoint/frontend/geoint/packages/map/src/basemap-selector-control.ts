import type maplibregl from "maplibre-gl";

/**
 * Lucide's "map" icon paths (https://lucide.dev/icons/map), inlined rather
 * than imported: this control lives outside React (see terrain-control.ts's
 * TerrainControl for the same pattern), so it can't pull in `lucide-react`.
 * Evokes "pick a basemap" at a glance, distinct from the generic stacked-
 * layers icon `maplibre-gl-layer-control` used for this slot before.
 */
const MAP_ICON_SVG = `
<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
     stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d="M14.106 5.553a2 2 0 0 0 1.788 0l3.659-1.83A1 1 0 0 1 21 4.619v12.764a1 1 0 0 1-.553.894l-4.553 2.277a2 2 0 0 1-1.788 0l-4.212-2.106a2 2 0 0 0-1.788 0l-3.659 1.83A1 1 0 0 1 3 19.381V6.618a1 1 0 0 1 .553-.894l4.553-2.277a2 2 0 0 1 1.788 0z"/>
  <path d="M15 5.764v15"/>
  <path d="M9 3.236v15"/>
</svg>`;

export interface BasemapSelectorControlOptions {
  /** Tooltip/aria label for the button. */
  label?: string;
  /** Invoked on click, so the caller (outside React) can open the basemap
   * picker dialog — see MapController's BASEMAP_SELECTOR_EVENT. */
  onOpen: () => void;
}

/**
 * A single-button MapLibre control that opens the app's basemap picker,
 * replacing the on-map spot `maplibre-gl-layer-control`'s LayerControl used
 * to occupy. Full layer management (visibility, opacity, reorder, and the
 * same basemap picker) already lives in the sidebar Layer panel
 * (`LayerPanel.tsx`) — this on-map button is a quick-access shortcut
 * specifically for the thing users reach for it most: switching the
 * basemap, without opening the sidebar.
 */
export class BasemapSelectorControl implements maplibregl.IControl {
  private container: HTMLDivElement | null = null;
  private button: HTMLButtonElement | null = null;
  private label: string;
  private readonly onOpen: () => void;

  constructor(options: BasemapSelectorControlOptions) {
    this.label = options.label ?? "Change basemap";
    this.onOpen = options.onOpen;
  }

  onAdd(_map: maplibregl.Map): HTMLElement {
    const container = document.createElement("div");
    container.className = "maplibregl-ctrl maplibregl-ctrl-group geoint-basemap-selector-ctrl";

    const button = document.createElement("button");
    button.type = "button";
    button.className = "geoint-basemap-selector-button";
    // The SVG goes straight into the button, NOT wrapped in a
    // `.maplibregl-ctrl-icon` span (that class's default MapLibre CSS sizes
    // it for a background-image icon, which doesn't center an inline SVG
    // child -- it stayed pinned to a corner even though the button itself
    // was already flex-centering the span). Same fix as
    // maplibre-graticule.ts's GraticuleControl, which sets `button.innerHTML`
    // directly for the same reason.
    button.innerHTML = MAP_ICON_SVG;
    button.addEventListener("click", this.handleClick);

    container.appendChild(button);
    this.container = container;
    this.button = button;
    this.applyLabel();

    return container;
  }

  onRemove(): void {
    this.button?.removeEventListener("click", this.handleClick);
    this.container?.remove();
    this.container = null;
    this.button = null;
  }

  private readonly handleClick = () => this.onOpen();

  /** Update the tooltip/aria label, e.g. after a UI language change. */
  setLabel(label: string): void {
    this.label = label;
    this.applyLabel();
  }

  private applyLabel(): void {
    if (!this.button) return;
    this.button.title = this.label;
    this.button.setAttribute("aria-label", this.label);
  }
}
