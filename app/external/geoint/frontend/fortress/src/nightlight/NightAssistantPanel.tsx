/** Assistant of the night-light workspace: asks about the night light, why it may not be showing, a region's light, the rules. Answers come from the night-light data (see assistant-logic.ts). */
import { useEffect, useRef, useState } from "react";
import { Moon, Send, X } from "lucide-react";
import { useAppStore } from "@geoint/core";
import { Button, Input } from "@geoint/ui";
import { fetchEvents, fetchHealth, fetchRegions, fetchSettings } from "./api";
import { answer, SUGGESTIONS, type AssistantContext } from "./assistant-logic";
import { useNightState } from "./night-state";

interface Msg { who: "me" | "bot"; text: string }

export function NightAssistantPanel() {
  const close = useAppStore((s) => s.setAssistantOpen);
  const n = useNightState();
  const layers = useAppStore((s) => s.layers);
  const [msgs, setMsgs] = useState<Msg[]>([{ who: "bot", text: "Hello. Ask me about the night light: why it may not be showing, the latest night, a region, or how changes are judged." }]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [msgs]);

  const ask = async (q: string) => {
    const question = q.trim();
    if (!question || busy) return;
    setText(""); setBusy(true);
    setMsgs((m) => [...m, { who: "me", text: question }]);
    const [health, events, regions, settings] = await Promise.all([fetchHealth().catch(() => null), fetchEvents(undefined, 50).then((r) => r.events).catch(() => []), fetchRegions().catch(() => []), fetchSettings().then((r) => r.settings).catch(() => null)]);
    const pic = layers.find((l) => l.metadata?.workspace === "nightlight" && l.metadata?.nlRole === "display");
    const ctx: AssistantContext = { health, days: n.days, date: n.date, events, regions, settings, picture: { present: Boolean(pic), visible: pic?.visible ?? false, opacity: pic?.opacity ?? 0 } };
    setMsgs((m) => [...m, { who: "bot", text: answer(question, ctx) }]);
    setBusy(false);
  };

  return (
    <section aria-label="Night-light assistant" className="flex h-full w-[380px] max-w-full flex-col border-s bg-card shadow-xl" data-testid="nightlight-assistant">
      <header className="flex items-center gap-2 border-b px-3 py-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-amber-400/15 text-amber-500"><Moon className="h-[18px] w-[18px]" aria-hidden="true" /></span>
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">Night-light assistant</h2>
        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => close(false)} aria-label="Close the assistant"><X className="h-4 w-4" /></Button>
      </header>
      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3" aria-live="polite">
        {msgs.map((m, i) => <p key={i} className={`whitespace-pre-line rounded-lg px-3 py-2 text-sm ${m.who === "me" ? "ms-8 bg-primary text-primary-foreground" : "me-6 border bg-muted/40"}`}>{m.text}</p>)}
        {busy && <p className="text-xs text-muted-foreground">Looking…</p>}
        <div ref={end} />
      </div>
      <div className="space-y-2 border-t p-3">
        <div className="flex flex-wrap gap-1">{SUGGESTIONS.map((s) => <button key={s} type="button" onClick={() => void ask(s)} className="rounded-full border px-2 py-0.5 text-[11px] hover:bg-accent">{s}</button>)}</div>
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void ask(text); }}>
          <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Ask about the night light…" aria-label="Ask the night-light assistant" className="h-9 text-sm" />
          <Button type="submit" size="icon" className="h-9 w-9" disabled={busy || !text.trim()} aria-label="Send"><Send className="h-4 w-4" /></Button>
        </form>
        <p className="text-[10px] text-muted-foreground">Answers come from the night-light data of this workspace, not from an AI model.</p>
      </div>
    </section>
  );
}
