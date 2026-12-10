import { useState } from "react";
import { Badge } from "@app/admin/ui";
import { summariseTags, tagText } from "./logic";

const OP_CLASS: Record<string, string> = { ADDED: "text-emerald-600 dark:text-emerald-400", CHANGED: "text-amber-600 dark:text-amber-400", REMOVED: "text-red-600 dark:text-red-400" };
const Line = ({ text }: { text: string }) => {
  const [op, ...rest] = text.split(" ");
  return <li className="break-words"><span className={`font-semibold ${OP_CLASS[op] ?? ""}`}>{op in OP_CLASS ? op : ""}</span>{op in OP_CLASS ? " " : ""}{op in OP_CLASS ? rest.join(" ") : text}</li>;
};

/** What changed on an object, readable: the first few tag changes, the long run of translated names counted, the rest one click away. */
export default function TagChanges({ text, type, max = 4 }: { text: string; type?: string; max?: number }) {
  const [all, setAll] = useState(false);
  const plain = tagText(text, type);
  if (plain !== text || !text.includes(" ")) return <span className="text-xs text-muted-foreground">{plain}</span>;
  const t = summariseTags(text, max);
  const more = t.hidden.length + t.translations.length;
  const shown = all ? [...t.shown, ...t.hidden] : t.shown;
  return (
    <div className="space-y-1 font-mono text-xs">
      <ul className="space-y-0.5">{shown.map((x, i) => <Line key={i} text={x} />)}</ul>
      {all && t.translations.length > 0 && <ul className="space-y-0.5 text-muted-foreground">{t.translations.map((x, i) => <Line key={i} text={x} />)}</ul>}
      {!all && t.translations.length > 0 && <p><Badge tone="info" icon={false}>{t.translations.length} translated name{t.translations.length === 1 ? "" : "s"}</Badge></p>}
      {more > 0 && <button type="button" className="font-sans text-primary hover:underline" onClick={() => setAll(!all)}>{all ? "Show less" : `Show all ${t.shown.length + more} changes`}</button>}
    </div>
  );
}
