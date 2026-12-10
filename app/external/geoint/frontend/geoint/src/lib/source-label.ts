/** A short, readable name for where a layer came from; the full path stays one click away. */
export function shortSource(value: string): { short: string; full: string } {
  const full = value.trim();
  if (!full) return { short: "", full };
  let rest = full, host = "";
  try {
    const u = new URL(full);
    if (u.protocol === "http:" || u.protocol === "https:") { host = u.host; rest = u.pathname; }
  } catch { /* a file path, not a URL */ }
  const parts = rest.split(/[\\/]/).filter(Boolean);
  if (host) return { short: parts.length ? `${host}/…/${parts[parts.length - 1]}` : host, full };
  if (parts.length <= 2) return { short: parts.join("/") || full, full };
  return { short: `…/${parts.slice(-2).join("/")}`, full };
}
