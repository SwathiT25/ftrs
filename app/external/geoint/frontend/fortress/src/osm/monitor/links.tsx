import { useState, type ReactNode } from "react";
import { ExternalLink } from "lucide-react";

/** GeoInt runs inside another site's frame that does not allow pop-ups, so a link out to OpenStreetMap is silently blocked. Everything that matters opens here, in GeoInt;
 *  the few "open on OpenStreetMap" links try a new window and, when the frame refuses, copy the address instead and say so. */
export const osmUrl = (path: string): string => `https://www.openstreetmap.org/${path}`;

export type OsmRef = { kind: "object"; type: "node" | "way" | "relation"; id: number } | { kind: "changeset"; id: string } | { kind: "user"; name: string };

/** What an OpenStreetMap address points at (an alert stores one), or null. */
export function parseOsmUrl(url: string | null | undefined): OsmRef | null {
  const m = /openstreetmap\.org\/(node|way|relation)\/(\d+)/.exec(url ?? "");
  if (m) return { kind: "object", type: m[1] as "node" | "way" | "relation", id: Number(m[2]) };
  const c = /openstreetmap\.org\/changeset\/(\d+)/.exec(url ?? "");
  if (c) return { kind: "changeset", id: c[1] };
  const u = /openstreetmap\.org\/user\/([^/?#]+)/.exec(url ?? "");
  return u ? { kind: "user", name: decodeURIComponent(u[1]) } : null;
}

export function OutsideLink({ href, children, className = "" }: { href: string; children: ReactNode; className?: string }) {
  const [copied, setCopied] = useState(false);
  const go = async () => {
    const w = window.open(href, "_blank", "noopener,noreferrer");
    if (w) return;
    try { await navigator.clipboard.writeText(href); } catch { /* clipboard blocked too: the address is shown in the title */ }
    setCopied(true); window.setTimeout(() => setCopied(false), 2500);
  };
  return (
    <button type="button" onClick={() => void go()} title={copied ? href : `Open ${href}`} className={`inline-flex items-center gap-1 text-primary hover:underline ${className}`}>
      {copied ? "Link copied (pop-ups are blocked here)" : children}<ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
    </button>
  );
}
