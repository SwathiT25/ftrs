/** "E-mail me alerts": the signed-in person gives their own address, confirms it with the code sent to it, and picks the alerts of this workspace, the other, or both. Same in both workspaces. */
import { useEffect, useState } from "react";
import { Mail } from "lucide-react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Input } from "@geoint/ui";
import { useActiveWorkspace } from "@app/modules/workspace";
import { confirmMail, fetchMailState, removeMail, saveMail, type MailState } from "../lib/alerts";

export function EmailAlertsDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const ws = useActiveWorkspace();
  const night = ws.id === "nightlight";
  const [state, setState] = useState<MailState | null>(null);
  const [email, setEmail] = useState("");
  const [imagery, setImagery] = useState(!night);
  const [nightlight, setNightlight] = useState(night);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "bad"; text: string } | null>(null);

  useEffect(() => {
    if (!open) return;
    setMsg(null); setCode("");
    fetchMailState().then((s) => { setState(s); if (s.subscription) { setEmail(s.subscription.email); setImagery(s.subscription.imagery); setNightlight(s.subscription.nightlight); } })
      .catch((e: unknown) => setMsg({ tone: "bad", text: e instanceof Error ? e.message : "Could not read your e-mail settings." }));
  }, [open]);

  const run = async (fn: () => Promise<MailState>, done: (s: MailState) => string): Promise<void> => {
    setBusy(true); setMsg(null);
    try { const s = await fn(); setState(s); setMsg({ tone: "ok", text: done(s) }); } catch (e) { setMsg({ tone: "bad", text: e instanceof Error ? e.message : "That did not work." }); } finally { setBusy(false); }
  };
  const sub = state?.subscription;
  const available = state?.available !== false;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(92vw,480px)] max-w-none">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Mail className="h-4 w-4" aria-hidden="true" />E-mail me alerts</DialogTitle>
          <DialogDescription>Give your own e-mail address and you get the alerts you choose in your inbox, in this module and the other. The address is only used after you confirm it with a code.</DialogDescription>
        </DialogHeader>
        {!available && <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">Your account is limited to certain places, so alert e-mails are not available to it. The bell still shows your alerts.</p>}
        {available && (
          <div className="space-y-3 text-sm">
            <label className="block text-xs font-medium">Your e-mail address
              <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.org" autoComplete="email" className="mt-1" aria-label="Your e-mail address" /></label>
            <fieldset className="space-y-1.5" aria-label="Which alerts">
              <legend className="text-xs font-medium">Send me</legend>
              <label className="flex items-center gap-2"><input type="checkbox" checked={imagery} onChange={(e) => setImagery(e.target.checked)} />Satellite imagery alerts <span className="text-xs text-muted-foreground">(changes, border scans, OSM, aircraft)</span></label>
              <label className="flex items-center gap-2"><input type="checkbox" checked={nightlight} onChange={(e) => setNightlight(e.target.checked)} />Night-light alerts <span className="text-xs text-muted-foreground">(outages and surges)</span></label>
            </fieldset>
            {sub && <p className="text-xs">{sub.verified ? <span className="text-emerald-500">Confirmed: alerts go to {sub.email}.</span> : <span className="text-amber-500">Waiting for the code sent to {sub.email}.</span>}</p>}
            {sub && !sub.verified && (
              <div className="flex gap-2">
                <Input value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric" placeholder="6-digit code" aria-label="Confirmation code" className="h-9 w-40" />
                <Button size="sm" disabled={busy || code.length !== 6} onClick={() => void run(() => confirmMail(code), () => "Confirmed. Alerts now go to your e-mail.")}>Confirm</Button>
              </div>)}
            {msg && <p role="status" className={`text-xs ${msg.tone === "ok" ? "text-emerald-500" : "text-destructive"}`}>{msg.text}</p>}
            <div className="flex flex-wrap justify-between gap-2 border-t pt-3">
              {sub ? <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(removeMail, () => "Removed. No alert e-mail will go to you.")}>Stop e-mails</Button> : <span />}
              <Button size="sm" disabled={busy || !email.trim() || (!imagery && !nightlight)} onClick={() => void run(() => saveMail(email.trim(), imagery, nightlight), (s) => (s.code_sent ? `A code was sent to ${email.trim()}. Enter it above.` : "Saved."))}>{sub ? "Save" : "Send me a code"}</Button>
            </div>
          </div>)}
      </DialogContent>
    </Dialog>
  );
}
