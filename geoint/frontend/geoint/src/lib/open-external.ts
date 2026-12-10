// Open a link in the system browser.
export async function openExternalLink(url: string): Promise<void> {
  // Only ever hand http(s) URLs to the opener so a call site can't open
  // arbitrary schemes (javascript:, file:, ...) in the system browser.
  try {
    const { protocol } = new URL(url);
    if (protocol !== "https:" && protocol !== "http:") return;
  } catch {
    return;
  }
  // window.open from this click (a user gesture) is normally allowed, but a
  // strict popup blocker can still return null; log it so the dead click is
  // debuggable rather than silent.
  const opened = window.open(url, "_blank", "noopener,noreferrer");
  if (!opened) {
    console.warn("[GeoInt] failed to open external link (popup blocked?)", url);
  }
}
