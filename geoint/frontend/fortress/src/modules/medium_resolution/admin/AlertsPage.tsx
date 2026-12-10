import { useEffect, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Download, Mail, Plus, RefreshCw, Trash2 } from "lucide-react";
import { Badge, Card, ErrorNote, Field, PageHeader, Section, Spinner, useAction, useLoad, useNotice } from "@app/admin/ui";
import { call } from "../../../lib/api";
import { downloadExcel } from "@app/admin/export";

type AlertConfig = { from_email: string; to_emails: string[]; cc_emails: string[] };
type FortressSettings = { alert_enabled: boolean; recipient_emails?: string | null };

export default function AlertsPage() {
  const config = useLoad(() => call<AlertConfig>("/alerts/config"), []);
  const settings = useLoad(() => call<FortressSettings>("/fortress/settings"), []);
  const save = useAction();
  const retry = useAction();
  const notice = useNotice();
  const [toEmails, setToEmails] = useState<string[]>([""]);
  const [ccEmails, setCcEmails] = useState<string[]>([]);

  useEffect(() => {
    if (!config.data) return;
    setToEmails(config.data.to_emails.length ? config.data.to_emails : [""]);
    setCcEmails(config.data.cc_emails ?? []);
  }, [config.data]);

  const mailOk = /^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/;
  const cleanTo = toEmails.map((email) => email.trim()).filter(Boolean);
  const badEmail = [...cleanTo, ...ccEmails.map((email) => email.trim()).filter(Boolean)].find((email) => !mailOk.test(email));
  const recipientProblem = cleanTo.length === 0 ? "Add at least one To address." : badEmail ? `Not a valid e-mail address: ${badEmail}` : null;   // told here, not only after Save
  const saveRecipients = async () => {
    if (recipientProblem) return;
    const result = await save.run(() => call<AlertConfig>("/alerts/config", { method: "PUT", body: JSON.stringify({ from_email: config.data?.from_email || "", to_emails: toEmails.map((email) => email.trim()).filter(Boolean), cc_emails: ccEmails.map((email) => email.trim()).filter(Boolean) }) }));
    if (result.ok) { config.reload(); notice.show("Alert recipients saved."); }
  };
  const retryEmails = async () => {
    const result = await retry.run(() => call<{ retried: number }>("/fortress/alerts/retry-email", { method: "POST", body: JSON.stringify({}) }));
    if (result.ok) notice.show(`Retried ${result.value.retried} alert email${result.value.retried === 1 ? "" : "s"}.`);
  };
  const exportRows = () => config.data && downloadExcel("geoint-alert-recipients", [
    { key: "kind", label: "Type" }, { key: "email", label: "E-mail" }, { key: "sender", label: "Sender" },
  ], [...config.data.to_emails.map((email) => ({ kind: "To", email, sender: config.data?.from_email ?? "" })), ...config.data.cc_emails.map((email) => ({ kind: "Cc", email, sender: config.data?.from_email ?? "" }))]);

  return (
    <div className="space-y-6">
      <PageHeader title="Alert e-mails" description="Choose who receives alert e-mails and re-send any that failed. The mail server itself is set up when the system is installed." actions={<><Button variant="outline" onClick={exportRows} disabled={!config.data}><Download className="me-2 h-4 w-4" aria-hidden="true" />Excel</Button><Button variant="outline" onClick={() => { config.reload(); settings.reload(); }} disabled={config.loading}><RefreshCw className="me-2 h-4 w-4" aria-hidden="true" />Refresh</Button></>} />
      {notice.node}
      <ErrorNote error={config.error ?? settings.error ?? save.error ?? retry.error} />
      {!config.data && config.loading && <Spinner />}
      {config.data && <>
        <Section title="Delivery status">
          <div className="grid gap-3 sm:grid-cols-3">
            <Card><Mail className="mb-2 h-5 w-5 text-blue-600" aria-hidden="true" /><p className="font-medium">Change alerts</p><Badge tone={settings.data?.alert_enabled ? "ok" : "warn"}>{settings.data?.alert_enabled ? "Enabled" : "Disabled"}</Badge></Card>
            <Card><p className="font-medium">Approved recipients</p><p className="mt-1 text-2xl font-semibold">{config.data.to_emails.length + config.data.cc_emails.length}</p><p className="text-xs text-muted-foreground">{config.data.to_emails.length} To · {config.data.cc_emails.length} Cc</p></Card>
            <Card><p className="font-medium">Sender</p><p className="mt-1 break-all text-sm">{config.data.from_email || "Deployment default"}</p><p className="text-xs text-muted-foreground">SMTP credentials are never shown here.</p></Card>
          </div>
        </Section>
        <Section title="Recipients" description="Use To for primary delivery and add as many Cc recipients as needed. Each address is validated and recorded in the audit trail.">
          <Card className="space-y-4">
            <div className="space-y-2">
              <Field label="To">{(id) => <>
                {toEmails.map((email, index) => <div className="mt-2 flex items-center gap-2" key={`admin-to-${index}`}><Input id={`${id}-${index}`} value={email} onChange={(e) => setToEmails((current) => current.map((item, itemIndex) => itemIndex === index ? e.target.value : item))} placeholder="ops@example.org" type="email" autoComplete="off" /><Button aria-label="Remove To recipient" className="shrink-0" onClick={() => setToEmails((current) => current.length === 1 ? [""] : current.filter((_, itemIndex) => itemIndex !== index))} size="icon" type="button" variant="ghost"><Trash2 className="h-4 w-4" /></Button></div>)}
                <Button className="mt-2" onClick={() => setToEmails((current) => [...current, ""])} size="sm" type="button" variant="outline"><Plus className="me-1.5 h-3.5 w-3.5" />Add To</Button>
              </>}</Field>
            </div>
            <div className="space-y-2 border-t pt-4">
              <Field label="Cc">{(id) => <>
                {ccEmails.map((email, index) => <div className="mt-2 flex items-center gap-2" key={`admin-cc-${index}`}><Input id={`${id}-${index}`} value={email} onChange={(e) => setCcEmails((current) => current.map((item, itemIndex) => itemIndex === index ? e.target.value : item))} placeholder="reviewer@example.org" type="email" autoComplete="off" /><Button aria-label="Remove Cc recipient" className="shrink-0" onClick={() => setCcEmails((current) => current.filter((_, itemIndex) => itemIndex !== index))} size="icon" type="button" variant="ghost"><Trash2 className="h-4 w-4" /></Button></div>)}
                <Button className="mt-2" onClick={() => setCcEmails((current) => [...current, ""])} size="sm" type="button" variant="outline"><Plus className="me-1.5 h-3.5 w-3.5" />Add Cc</Button>
              </>}</Field>
            </div>
            <div className="flex flex-wrap gap-2 border-t pt-4">{recipientProblem ? <p role="alert" className="w-full text-xs text-destructive">{recipientProblem}</p> : null}<Button onClick={() => void saveRecipients()} disabled={save.busy || recipientProblem !== null}>{save.busy ? "Saving…" : "Save recipients"}</Button><Button variant="outline" onClick={() => void retryEmails()} disabled={retry.busy}>{retry.busy ? "Retrying…" : "Retry failed deliveries"}</Button></div>
          </Card>
        </Section>
      </>}
    </div>
  );
}
