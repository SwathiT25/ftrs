import * as React from "react";

export interface RichCtx {
  tokens: string[];
  hasSection: (id: string) => boolean;
  openFigure: (n: number) => void;
  goTo: (id: string) => void;
}

const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function highlight(text: string, tokens: string[], key: string): React.ReactNode {
  if (!tokens.length) return text;
  const re = new RegExp(`(${tokens.map(esc).join("|")})`, "gi");
  const parts = text.split(re);
  if (parts.length === 1) return text;
  return parts.map((p, i) =>
    i % 2 === 1 ? <mark key={`${key}-${i}`} className="hc-mark">{p}</mark> : <React.Fragment key={`${key}-${i}`}>{p}</React.Fragment>
  );
}

// "Figure 12", "Section 4", "Sections 2", "see 2.3", "in 5.1"
const XREF = /\b(Figure \d+|Sections? \d+|(?:see|in) \d+\.\d+)\b/g;

function plain(text: string, ctx: RichCtx, key: string): React.ReactNode[] {
  const out: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  XREF.lastIndex = 0;
  while ((m = XREF.exec(text))) {
    const raw = m[0];
    let onClick: (() => void) | null = null;
    let label = raw;
    let prefix = "";
    const fig = /^Figure (\d+)$/.exec(raw);
    const sec = /^(Sections?) (\d+)$/.exec(raw);
    const sub = /^(see|in) (\d+)\.(\d+)$/.exec(raw);
    if (fig) onClick = () => ctx.openFigure(Number(fig[1]));
    else if (sec && ctx.hasSection(`s${sec[2]}`)) onClick = () => ctx.goTo(`s${sec[2]}`);
    else if (sub && ctx.hasSection(`s${sub[2]}-${sub[3]}`)) {
      prefix = sub[1] + " ";
      label = `${sub[2]}.${sub[3]}`;
      onClick = () => ctx.goTo(`s${sub[2]}-${sub[3]}`);
    }
    if (!onClick) continue;
    if (m.index > last) out.push(<React.Fragment key={`${key}-t${last}`}>{highlight(text.slice(last, m.index) + prefix, ctx.tokens, `${key}-h${last}`)}</React.Fragment>);
    else if (prefix) out.push(prefix);
    out.push(
      <a key={`${key}-x${m.index}`} className="hc-xref" href="#" onClick={(e) => { e.preventDefault(); onClick!(); }}>{label}</a>
    );
    last = m.index + raw.length;
  }
  if (last < text.length) out.push(<React.Fragment key={`${key}-e`}>{highlight(text.slice(last), ctx.tokens, `${key}-he`)}</React.Fragment>);
  return out;
}

/** Renders **bold**, *italic*, line breaks, cross-references (Figure N / Section N / see X.Y) and search highlights. */
export function Rich({ text, ctx }: { text: string; ctx: RichCtx }) {
  const nodes: React.ReactNode[] = [];
  text.split("\n").forEach((line, li) => {
    if (li > 0) nodes.push(<br key={`br${li}`} />);
    const re = /(\*\*[^*]+\*\*|\*[^*]+\*)/g;
    let last = 0;
    let m: RegExpExecArray | null;
    while ((m = re.exec(line))) {
      if (m.index > last) nodes.push(...plain(line.slice(last, m.index), ctx, `l${li}-${last}`));
      const t = m[0];
      if (t.startsWith("**")) nodes.push(<strong key={`l${li}-b${m.index}`}>{plain(t.slice(2, -2), ctx, `l${li}-bb${m.index}`)}</strong>);
      else nodes.push(<em key={`l${li}-i${m.index}`}>{plain(t.slice(1, -1), ctx, `l${li}-ii${m.index}`)}</em>);
      last = m.index + t.length;
    }
    if (last < line.length) nodes.push(...plain(line.slice(last), ctx, `l${li}-${last}e`));
  });
  return <>{nodes}</>;
}

/** Plain-text highlighter used for search-result snippets. */
export function Highlight({ text, tokens }: { text: string; tokens: string[] }) {
  return <>{highlight(text, tokens, "hl")}</>;
}
