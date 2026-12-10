import { createContext, useContext, useState, useEffect, useRef } from 'react';

const ThemeContext = createContext(null);

// The platform's own theme toggle (src/layout/TopBar.jsx) owns the real
// theme state: a `data-theme` attribute on <html>, persisted under this
// localStorage key, broadcast on change via a "themechange" CustomEvent.
// This context used to keep its own disconnected `isDark` boolean (default
// true, flipped only by a second hidden toggle in this app's own Navbar),
// so the platform's toggle never reached anything in .adsb-root -- that's
// why the sidebar, timeline, etc. stayed dark under light theme. Reading
// and writing through the platform's own signal makes both toggles (the
// platform's and this app's) a single source of truth.
const PLATFORM_THEME_KEY = 'intel_ops_theme';

function readPlatformTheme() {
  // localStorage, not the attribute, is the durable source of truth here.
  // index.html hardcodes `<html data-theme="dark">` statically to avoid a
  // flash before JS runs; on every other route TopBar.jsx's mount effect
  // immediately corrects that attribute from localStorage, but TopBar never
  // mounts on /adsb-data (it brings its own Navbar instead) -- so trusting
  // the attribute first meant a hard reload on this route always read the
  // static "dark" default and ignored whatever the user had actually saved,
  // even with the platform's own toggle showing "light" in localStorage.
  let stored = null;
  try { stored = localStorage.getItem(PLATFORM_THEME_KEY); } catch { /* storage unavailable */ }
  if (stored === 'light' || stored === 'dark') return stored;
  const attr = document.documentElement.getAttribute('data-theme');
  if (attr === 'light' || attr === 'dark') return attr;
  return 'dark';
}

export function ThemeProvider({ children }) {
  const [theme, setTheme] = useState(readPlatformTheme);
  const isDark = theme !== 'light';
  const originalDocumentTheme = useRef(null);

  useEffect(() => {
    // Snapshot what the page looked like before ADS-B touched it, once.
    if (!originalDocumentTheme.current) {
      originalDocumentTheme.current = {
        backgroundColor: document.body.style.backgroundColor,
        darkClass: document.documentElement.classList.contains('dark'),
      };
    }
  }, []);

  // Leaving /adsb-data must not leak ADS-B styling into other pages.
  useEffect(() => () => {
    if (!originalDocumentTheme.current) return;
    document.body.style.backgroundColor = originalDocumentTheme.current.backgroundColor;
    document.documentElement.classList.toggle('dark', originalDocumentTheme.current.darkClass);
  }, []);

  useEffect(() => {
    // adsb.css's light-mode overrides (the `html:not(.dark) .adsb-root ...`
    // rules for .adsb-card/.adsb-chip/.adsb-nav-link) are keyed to a `.dark`
    // class on <html>, not the platform's `data-theme` attribute -- keep
    // both in sync rather than rewriting that CSS.
    document.documentElement.classList.toggle('dark', isDark);

    // The platform's own CSS variables (src/index.css's `:root[data-theme]`
    // blocks, which .adsb-root's background/text/.adsb-card/etc. now inherit
    // from directly -- see adsb.css) key off this attribute, not isDark. On
    // /adsb-data the attribute starts stuck at index.html's static "dark"
    // default (TopBar.jsx, which normally corrects it on mount, never mounts
    // here), so this app has to assert the real value itself rather than
    // only mirror it onto the .dark class.
    if (document.documentElement.getAttribute('data-theme') !== theme) {
      document.documentElement.setAttribute('data-theme', theme);
    }
  }, [theme, isDark]);

  useEffect(() => {
    const syncFromPlatform = () => setTheme(readPlatformTheme());
    window.addEventListener('themechange', syncFromPlatform);

    // Catches the data-theme attribute changing without the event firing,
    // e.g. another tab's TopBar writing localStorage before this app mounts.
    const observer = new MutationObserver(syncFromPlatform);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

    return () => {
      window.removeEventListener('themechange', syncFromPlatform);
      observer.disconnect();
    };
  }, []);

  const toggleTheme = () => {
    const next = isDark ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem(PLATFORM_THEME_KEY, next); } catch { /* storage unavailable */ }
    window.dispatchEvent(new CustomEvent('themechange', { detail: next }));
    setTheme(next);
  };

  return (
    <ThemeContext.Provider value={{ isDark, toggleTheme }}>
      {children}
    </ThemeContext.Provider>
  );
}

export function useTheme() {
  const ctx = useContext(ThemeContext);
  return ctx || { isDark: true, toggleTheme: () => {} };
}
