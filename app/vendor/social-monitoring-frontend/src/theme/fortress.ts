/**
 * Fortress mode: this app embedded in the Fortress platform (built with
 * `vite build --mode fortress`, see .env.fortress). In that mode it takes the
 * colours and text styling of the platform's S2 Grid (Instability Analysis)
 * page and follows the platform's theme toggle instead of owning one. Layout
 * is untouched.
 *
 * Values are the CSS custom properties S2 Grid uses (Fotress_SNSF/src/index.css,
 * :root[data-theme="light"|"dark"], applied in src/pages/S2Grid/S2Grid.module.css):
 * page --bg-void, rails/cards --bg-panel / --bg-surface, borders --border-dim,
 * accent --blue-electric, text --text-primary / --text-secondary.
 * Keep them in step if those change.
 */
export const FORTRESS = import.meta.env.VITE_FORTRESS_THEME === "true";

export const FORTRESS_FONT_UI = '"Inter", system-ui, -apple-system, sans-serif';

export const fortressTokens = {
    light: {
        primary: "#2563eb",
        secondary: "#7c3aed",
        success: "#059669",
        warning: "#d97706",
        error: "#dc2626",
        info: "#0891b2",
        bg: "#f8fafc",
        paper: "#ffffff",
        divider: "#e2e8f0",
        text: "#0f172a",
        textSecondary: "#334155",
        subtle: "#f1f5f9",
        hover: "#f1f5f9",
    },
    dark: {
        primary: "#3b82f6",
        secondary: "#8b5cf6",
        success: "#10b981",
        warning: "#f59e0b",
        error: "#ef4444",
        info: "#06b6d4",
        bg: "#04080B",
        paper: "#0A112B",
        divider: "#1a2d45",
        text: "#EEEEF5",
        textSecondary: "#A6B0D0",
        subtle: "#0F1A2E",
        hover: "#16223A",
    },
} as const;

type Mode = "light" | "dark";

/** The platform page hosting this iframe (same origin), or null when standalone. */
function hostDocument(): Document | null {
    try {
        return window.parent !== window ? window.parent.document : null;
    } catch {
        return null;
    }
}

/** The theme the Fortress platform is currently showing. */
export function hostThemeMode(): Mode {
    const host = hostDocument();
    const value = host?.documentElement.getAttribute("data-theme");
    return value === "light" ? "light" : "dark";
}

/** Calls `onChange` whenever the platform's TopBar toggles the theme. */
export function onHostThemeChange(onChange: (mode: Mode) => void): () => void {
    let parentWindow: Window | null = null;
    try {
        parentWindow = window.parent !== window ? window.parent : null;
    } catch {
        parentWindow = null;
    }
    if (!parentWindow) return () => {};

    // Fortress's TopBar dispatches `themechange` on its window after setting
    // data-theme on <html>; reading the attribute keeps one source of truth.
    const handler = () => onChange(hostThemeMode());
    parentWindow.addEventListener("themechange", handler);
    return () => parentWindow?.removeEventListener("themechange", handler);
}
