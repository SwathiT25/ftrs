/** A short, readable name for a browser sign-in ("Chrome on Linux") from its user-agent text. */
export function friendlyDevice(ua: string | null | undefined): string {
  const s = (ua ?? "").trim();
  if (!s) return "Unknown device";
  if (/^curl\//i.test(s)) return "Command line (curl)";
  const browser = /Edg\//.test(s) ? "Edge" : /OPR\/|Opera/.test(s) ? "Opera" : /Firefox\//.test(s) ? "Firefox" : /Chrome\//.test(s) ? "Chrome" : /Safari\//.test(s) ? "Safari" : null;
  const os = /Windows/.test(s) ? "Windows" : /Android/.test(s) ? "Android" : /iPhone|iPad|iOS/.test(s) ? "iOS" : /Mac OS X|Macintosh/.test(s) ? "macOS" : /Linux|X11/.test(s) ? "Linux" : null;
  if (browser && os) return `${browser} on ${os}`;
  return browser ?? os ?? s.slice(0, 40);
}

/** Up to two letters for an avatar: the first letters of the name, or the start of the username. */
export function initials(name: string | null | undefined, fallback: string): string {
  const parts = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  const one = parts[0] ?? fallback;
  return one.slice(0, 2).toUpperCase();
}
