/**
 * Night-light Threshold Calibration & Accuracy Review panel (inside the Intelligence Hub):
 * shows precision / false-alarm rate from analyst confirm/reject labels, rule & threat-level breakdown,
 * rejection causes, calibrated threshold recommendations with replay impact, and calibration history.
 */
import { useEffect, useState } from "react";
import { CheckCircle2, Sliders, Sparkles } from "lucide-react";
import { Button, Input, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Badge, Card, EmptyState, ErrorNote, Field, Section, Spinner, TableScroll, Time, useAction, useLoad, useNotice } from "@app/admin/ui";
import { useCan } from "@app/access/SessionContext";
import { applyCalibration, fetchCalibration } from "./api";
import { LEVEL_META, pctRatioText, reasonText } from "./dashboard-logic";
import { changeText, dayText } from "./logic";

export function NightCalibrationPanel({ onCalibrated }: { onCalibrated?: () => void }) {
  const canManage = useCan("fortress_sicd.nightlight.manage");
  const notice = useNotice();
  const act = useAction();
  const cal = useLoad(fetchCalibration, [], 60_000);
  const d = cal.data;
  const rec = d?.calibration;

  const [drop, setDrop] = useState("");
  const [surge, setSurge] = useState("");
  const [minObs, setMinObs] = useState("");
  const [notes, setNotes] = useState("");

  useEffect(() => {
    if (!rec) return;
    setDrop(String(rec.recommended.drop_percent));
    setSurge(String(rec.recommended.surge_percent));
    setMinObs(String(rec.recommended.min_observed_percent));
  }, [rec?.recommended.drop_percent, rec?.recommended.surge_percent, rec?.recommended.min_observed_percent]);

  const apply = async () => {
    const dp = Number(drop), sp = Number(surge), mo = Number(minObs);
    if (![dp, sp, mo].every(Number.isFinite)) return;
    const res = await act.run(() => applyCalibration({ drop_percent: dp, surge_percent: sp, min_observed_percent: mo, notes }));
    if (res.ok) {
      notice.show("Calibrated thresholds saved and logged.");
      setNotes("");
      cal.reload();
      onCalibrated?.();
    }
  };

  if (cal.loading && !d) return <Spinner />;
  if (cal.error) return <ErrorNote error={cal.error} onRetry={cal.reload} />;
  if (!d || !rec) return null;

  return (
    <div className="space-y-6">
      {notice.node}
      <ErrorNote error={act.error} />

      {/* Accuracy KPIs */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <Card>
          <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Analyst precision</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums">{d.precision_percent !== null ? `${d.precision_percent.toFixed(1)}%` : "—"}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{d.confirmed} confirmed of {d.total_labeled} labeled</p>
        </Card>
        <Card>
          <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">False-alarm rate</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums">{d.false_alarm_rate_percent !== null ? `${d.false_alarm_rate_percent.toFixed(1)}%` : "—"}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{d.rejected} rejected as false alarm</p>
        </Card>
        <Card>
          <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Labeled alerts</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums">{d.total_labeled}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{d.unlabeled} awaiting analyst review</p>
        </Card>
        <Card>
          <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Outage precision</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums">{d.by_rule.outage?.precision !== null && d.by_rule.outage?.precision !== undefined ? `${d.by_rule.outage.precision.toFixed(1)}%` : "—"}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{d.by_rule.outage?.total ?? 0} outage labels</p>
        </Card>
        <Card>
          <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Surge precision</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums">{d.by_rule.surge?.precision !== null && d.by_rule.surge?.precision !== undefined ? `${d.by_rule.surge.precision.toFixed(1)}%` : "—"}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{d.by_rule.surge?.total ?? 0} surge labels</p>
        </Card>
      </div>

      {/* Threshold Calibration Card */}
      <Section
        title="Threshold calibration from analyst feedback"
        description="Evaluates outage drop %, surge %, and minimum seen % against stored confirm/reject labels to reduce false alarms without losing real events."
      >
        <Card className="space-y-4 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-primary" aria-hidden="true" />
              <span className="text-sm font-semibold">Calibration readiness</span>
              <Badge tone={rec.ready ? "ok" : "info"}>{rec.ready ? "Ready to calibrate" : `Collecting labels (${rec.sample_count}/${rec.min_required})`}</Badge>
            </div>
            <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
              <span>Replay precision: <b className="text-foreground">{pctRatioText(rec.before.precision)}</b> → <b className="text-emerald-600 dark:text-emerald-400">{pctRatioText(rec.after.precision)}</b></span>
              <span>False alarms suppressed: <b className="text-foreground">{rec.after.suppressed_false_alarms}</b></span>
              <span>Confirmed recall: <b className="text-foreground">{pctRatioText(rec.after.recall)}</b></span>
            </div>
          </div>

          <ul className="space-y-1 rounded-lg border border-border/70 bg-muted/25 px-3 py-2 text-xs">
            {rec.rationale.map((line, i) => (
              <li key={i} className="flex items-center gap-2"><Sparkles className="h-3.5 w-3.5 shrink-0 text-amber-500" aria-hidden="true" /><span>{line}</span></li>
            ))}
          </ul>

          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Outage drop threshold (%)" hint={`Current: ${rec.current.drop_percent}% · Recommended: ${rec.recommended.drop_percent}%`}>
              {(id) => <Input id={id} inputMode="decimal" value={drop} onChange={(e) => setDrop(e.target.value)} disabled={!canManage || act.busy} />}
            </Field>
            <Field label="Surge threshold (%)" hint={`Current: ${rec.current.surge_percent}% · Recommended: ${rec.recommended.surge_percent}%`}>
              {(id) => <Input id={id} inputMode="decimal" value={surge} onChange={(e) => setSurge(e.target.value)} disabled={!canManage || act.busy} />}
            </Field>
            <Field label="Minimum seen (%)" hint={`Current: ${rec.current.min_observed_percent}% · Recommended: ${rec.recommended.min_observed_percent}%`}>
              {(id) => <Input id={id} inputMode="decimal" value={minObs} onChange={(e) => setMinObs(e.target.value)} disabled={!canManage || act.busy} />}
            </Field>
          </div>

          {canManage && (
            <div className="flex flex-wrap items-end gap-3 border-t pt-3">
              <div className="min-w-[16rem] flex-1">
                <Field label="Calibration note">
                  {(id) => <Input id={id} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="e.g. 2-month review: raised minimum seen to filter thin cloud" />}
                </Field>
              </div>
              <Button variant="outline" onClick={() => { setDrop(String(rec.recommended.drop_percent)); setSurge(String(rec.recommended.surge_percent)); setMinObs(String(rec.recommended.min_observed_percent)); }}>
                Use recommended
              </Button>
              <Button onClick={() => void apply()} disabled={act.busy}>
                <CheckCircle2 className="me-2 h-4 w-4" aria-hidden="true" />Apply calibrated thresholds
              </Button>
            </div>
          )}
        </Card>
      </Section>

      {/* Level Breakdown & Rejection Reasons */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Section title="Accuracy by threat level">
          <Card className="p-3">
            {d.by_level.length === 0 ? (
              <EmptyState title="No labeled alerts yet" hint="Confirm or reject alerts in the Active anomaly register tab to measure accuracy by threat level." />
            ) : (
              <TableScroll>
                <Table>
                  <TableHeader><TableRow><TableHead>Threat level</TableHead><TableHead className="text-right">Labeled</TableHead><TableHead className="text-right">Confirmed</TableHead><TableHead className="text-right">Rejected</TableHead><TableHead className="text-right">Precision</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {d.by_level.map((row) => (
                      <TableRow key={row.level}>
                        <TableCell>
                          <span className="inline-flex items-center gap-1.5 font-semibold" style={{ color: LEVEL_META[row.level]?.color }}>
                            <span className="h-2 w-2 rounded-full" style={{ background: LEVEL_META[row.level]?.color }} aria-hidden="true" />
                            {row.level}
                          </span>
                        </TableCell>
                        <TableCell className="text-right tabular-nums">{row.total}</TableCell>
                        <TableCell className="text-right tabular-nums text-emerald-600 dark:text-emerald-400">{row.confirmed}</TableCell>
                        <TableCell className="text-right tabular-nums text-red-600 dark:text-red-400">{row.rejected}</TableCell>
                        <TableCell className="text-right font-semibold tabular-nums">{row.precision.toFixed(1)}%</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableScroll>
            )}
          </Card>
        </Section>

        <Section title="False-alarm causes">
          <Card className="p-3">
            {d.rejection_reasons.length === 0 ? (
              <EmptyState title="No false alarms recorded" hint="When an analyst marks an alert as rejected with a reason (e.g. Cloud artifact, Festival lights), the causes appear here." />
            ) : (
              <ul className="divide-y text-sm">
                {d.rejection_reasons.map((r) => (
                  <li key={r.reason} className="flex items-center justify-between py-2">
                    <span>{reasonText(r.reason)}</span>
                    <Badge tone="neutral" icon={false}>{r.count}</Badge>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </Section>
      </div>

      {/* Analyst Label Log & Calibration History */}
      <div className="grid gap-4 lg:grid-cols-2">
        <Section title="Recent analyst labels">
          <Card className="p-3">
            {d.feedback_log.length === 0 ? (
              <EmptyState title="No labels recorded yet" hint="Use Confirm / Reject on any row in the Anomaly Register." />
            ) : (
              <div className="max-h-72 overflow-auto">
                <TableScroll>
                  <Table>
                    <TableHeader><TableRow><TableHead>Night</TableHead><TableHead>Region</TableHead><TableHead>Verdict</TableHead><TableHead>Reason</TableHead><TableHead className="text-right">Change</TableHead></TableRow></TableHeader>
                    <TableBody>
                      {d.feedback_log.map((f) => (
                        <TableRow key={f.event_id}>
                          <TableCell className="whitespace-nowrap tabular-nums text-xs">{dayText(f.date)}</TableCell>
                          <TableCell className="font-medium">{f.region}</TableCell>
                          <TableCell><Badge tone={f.label === "confirmed" ? "ok" : "bad"} icon={false}>{f.label === "confirmed" ? "Confirmed" : "False alarm"}</Badge></TableCell>
                          <TableCell className="text-xs text-muted-foreground">{reasonText(f.reason)}{f.note ? ` · ${f.note}` : ""}</TableCell>
                          <TableCell className="text-right tabular-nums text-xs">{changeText(f.change_percent)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </TableScroll>
              </div>
            )}
          </Card>
        </Section>

        <Section title="Calibration history">
          <Card className="p-3">
            {d.history.length === 0 ? (
              <EmptyState title="No calibration applied yet" hint="Applied threshold updates are recorded here with before/after precision." />
            ) : (
              <div className="max-h-72 overflow-auto">
                <TableScroll>
                  <Table>
                    <TableHeader><TableRow><TableHead>When</TableHead><TableHead>Thresholds</TableHead><TableHead className="text-right">Labels</TableHead><TableHead className="text-right">Precision</TableHead></TableRow></TableHeader>
                    <TableBody>
                      {d.history.map((h) => (
                        <TableRow key={h.calibration_id}>
                          <TableCell className="whitespace-nowrap text-xs"><Time iso={h.created_at} relative /></TableCell>
                          <TableCell className="text-xs">
                            Drop {h.old.drop_percent}%→{h.new.drop_percent}% · Surge {h.old.surge_percent}%→{h.new.surge_percent}% · Seen {h.old.min_observed_percent}%→{h.new.min_observed_percent}%
                            {h.notes && <span className="block text-muted-foreground">{h.notes}</span>}
                          </TableCell>
                          <TableCell className="text-right tabular-nums text-xs">{h.sample_count}</TableCell>
                          <TableCell className="text-right tabular-nums text-xs">{pctRatioText(h.precision_before)} → {pctRatioText(h.precision_after)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </TableScroll>
              </div>
            )}
          </Card>
        </Section>
      </div>
    </div>
  );
}
