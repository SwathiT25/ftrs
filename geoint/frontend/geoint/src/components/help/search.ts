import type { GuideContent } from "./types";

export interface SearchEntry {
  anchor: string;          // data-anchor of the element to scroll to
  kind: "section" | "subsection" | "text" | "figure";
  text: string;            // plain text, markup removed
  sectionId: string;
  sectionLabel: string;    // "5 · AI Assistant & Reviewing Changes"
  subLabel?: string;       // "5.2 Reading the Change Detection card"
}

export interface SearchResult extends SearchEntry { score: number; snippet: string }

export const stripMarkup = (s: string) => s.replace(/\*\*([^*]+)\*\*/g, "$1").replace(/\*([^*]+)\*/g, "$1").replace(/\s+/g, " ").trim();

export function tokenize(query: string): string[] {
  return query.toLowerCase().split(/\s+/).map((t) => t.trim()).filter((t) => t.length > 0);
}

export function buildIndex(content: GuideContent): SearchEntry[] {
  const out: SearchEntry[] = [];
  content.sections.forEach((sec, si) => {
    const sectionLabel = `${sec.num} · ${sec.title}`;
    out.push({ anchor: sec.id, kind: "section", text: sec.title, sectionId: sec.id, sectionLabel });
    let subLabel: string | undefined;
    sec.blocks.forEach((b, bi) => {
      const anchor = `b-${si}-${bi}`;
      const add = (text: string, kind: SearchEntry["kind"] = "text") =>
        out.push({ anchor, kind, text: stripMarkup(text), sectionId: sec.id, sectionLabel, subLabel });
      switch (b.t) {
        case "h2":
          subLabel = `${b.num} ${b.title}`;
          out.push({ anchor: b.id, kind: "subsection", text: b.title, sectionId: sec.id, sectionLabel, subLabel });
          break;
        case "h3": add(b.text); break;
        case "p": add(b.text); break;
        case "ul": case "ol": b.items.forEach((it) => add(it)); break;
        case "table": b.rows.forEach((r) => add(r.join(" — ").replace(/\n/g, " "))); break;
        case "callout": add([b.title, ...b.lines].join(" — ")); break;
        case "fig": add(`Figure ${b.n} — ${b.caption}`, "figure"); break;
      }
    });
  });
  return out;
}

function makeSnippet(text: string, tokens: string[], radius = 70): string {
  const lower = text.toLowerCase();
  let first = -1;
  for (const t of tokens) { const i = lower.indexOf(t); if (i >= 0 && (first < 0 || i < first)) first = i; }
  if (first < 0) first = 0;
  const start = Math.max(0, first - radius);
  const end = Math.min(text.length, first + radius * 2);
  return (start > 0 ? "…" : "") + text.slice(start, end) + (end < text.length ? "…" : "");
}

export function search(index: SearchEntry[], query: string, limit = 40): SearchResult[] {
  const tokens = tokenize(query);
  if (!tokens.length) return [];
  const res: SearchResult[] = [];
  for (const e of index) {
    const lower = e.text.toLowerCase();
    if (!tokens.every((t) => lower.includes(t))) continue;
    let score = 10;
    if (e.kind === "section") score = 100;
    else if (e.kind === "subsection") score = 80;
    else if (e.kind === "figure") score = 8;
    if (lower.startsWith(tokens[0])) score += 5;
    tokens.forEach((t) => { score += Math.min(5, lower.split(t).length - 1); });
    res.push({ ...e, score, snippet: makeSnippet(e.text, tokens) });
  }
  res.sort((a, b) => b.score - a.score);
  return res.slice(0, limit);
}
