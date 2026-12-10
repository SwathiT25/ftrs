import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import { SET_THEME_EVENT } from "../access/host-theme";

export type ThemeMode = "light" | "dark";

const THEME_MODE_STORAGE_KEY = "geoint.themeMode";

function storedThemeMode(): ThemeMode | null {
  try {
    const v = window.localStorage.getItem(THEME_MODE_STORAGE_KEY);
    return v === "dark" || v === "light" ? v : null;
  } catch {
    return null;
  }
}

/** Paint the mode on <html>. Shared by the workstation, the sign-in panel and /admin/ so every page matches. */
export function applyThemeMode(mode: ThemeMode): void {
  document.documentElement.classList.toggle("dark", mode === "dark");
  document.documentElement.style.colorScheme = mode;
}

export function getInitialThemeMode(): ThemeMode {
  if (typeof window === "undefined") {
    return "dark";
  }

  // An explicit `?theme=dark` / `?theme=light` overrides the default on load
  // (handy for embeds); the in-app toggle still works afterwards.
  const themeParam = new URLSearchParams(window.location.search).get("theme")?.trim().toLowerCase();
  if (themeParam === "dark" || themeParam === "light") {
    return themeParam;
  }

  const stored = storedThemeMode();
  if (stored) return stored;

  // Dark is the default regardless of the OS/browser's preferred color
  // scheme; the user picks light explicitly via the toggle if they want it.
  return "dark";
}

export function useThemeMode() {
  const [themeMode, setThemeMode] = useState<ThemeMode>(getInitialThemeMode);

  useLayoutEffect(() => {
    applyThemeMode(themeMode);
    try { window.localStorage.setItem(THEME_MODE_STORAGE_KEY, themeMode); } catch { /* private mode: not remembered */ }
  }, [themeMode]);

  // The framing SNSF page decides the theme in production (see access/host-theme.ts).
  useEffect(() => {
    const onSet = (e: Event) => {
      const mode = (e as CustomEvent<string>).detail;
      if (mode === "dark" || mode === "light") setThemeMode(mode);
    };
    window.addEventListener(SET_THEME_EVENT, onSet);
    return () => window.removeEventListener(SET_THEME_EVENT, onSet);
  }, []);

  const toggleThemeMode = useCallback(() => {
    setThemeMode((currentThemeMode) => (currentThemeMode === "dark" ? "light" : "dark"));
  }, []);

  return { themeMode, toggleThemeMode };
}
