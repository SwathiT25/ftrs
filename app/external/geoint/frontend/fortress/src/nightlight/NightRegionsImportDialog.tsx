import { useRef, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Download, FileSpreadsheet } from "lucide-react";
import { Badge, ErrorNote, TableScroll, useAction } from "@app/admin/ui";
import { commitRegionSheet, downloadRegionSheet, previewRegionSheet, type SheetPreview } from "./api";

const STATUS = { new: { label: "New region", tone: "ok" }, update: { label: "Moved / updated", tone: "info" }, problem: { label: "Problem", tone: "bad" } } as const;

/** Add or move regions from an Excel/CSV sheet. Nothing is saved until the person has seen the preview and confirmed. */
export function NightRegionsImportDialog({ onClose, onDone }: { onClose: () => void; onDone: (message: string) => void }) {
  const [preview, setPreview] = useState<SheetPreview | null>(null);
  const { busy, error, run } = useAction();
  const input = useRef<HTMLInputElement>(null);
  const c = preview?.counts ?? { new: 0, update: 0, problem: 0 };
  const choose = async (file: File | undefined) => {
    if (!file) return;
    setPreview(null);
    const r = await run(() => previewRegionSheet(file));
    if (r.ok) setPreview(r.value);
  };
  const commit = async () => {
    if (!preview) return;
    const r = await run(() => commitRegionSheet(preview.import_id));
    if (!r.ok) return;
    const v = r.value;
    const parts = [v.added ? `${v.added} added` : "", v.changed ? `${v.changed} updated` : "", v.skipped ? `${v.skipped} skipped` : ""].filter(Boolean);
    onDone(`Regions saved: ${parts.join(", ") || "nothing to change"}.${v.skipped_rows.length ? ` First problem: ${v.skipped_rows[0].name} - ${v.skipped_rows[0].error}` : ""}`);
  };
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>Add regions from Excel</DialogTitle>
          <DialogDescription>Download the template or the current sheet, edit one row per region (name, latitude, longitude, half-width in km), then upload it. A name that already exists is moved to the new point. Review the preview before anything is saved.</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => void run(() => downloadRegionSheet(true))}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Template</Button>
          <Button type="button" variant="outline" size="sm" onClick={() => void run(() => downloadRegionSheet(false))}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Current regions</Button>
          <Button type="button" size="sm" onClick={() => input.current?.click()} disabled={busy}><FileSpreadsheet className="mr-1 h-4 w-4" aria-hidden="true" />{preview ? "Choose another file" : "Choose file (.xlsx or .csv)"}</Button>
          <input ref={input} className="hidden" type="file" accept=".xlsx,.csv" data-testid="regions-file" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; void choose(f); }} />
        </div>
        <ErrorNote error={error} />
        {preview && (
          <div className="space-y-2" data-testid="regions-import-preview">
            <p className="text-sm"><strong>{preview.filename}</strong>: {c.new} new, {c.update} to update{c.problem ? `, ${c.problem} with a problem (left out)` : ""}.</p>
            <div className="max-h-72 overflow-auto">
              <TableScroll>
                <Table>
                  <TableHeader><TableRow><TableHead>Row</TableHead><TableHead>Region</TableHead><TableHead>Where</TableHead><TableHead>What happens</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {preview.rows.map((r) => {
                      const st = STATUS[r.status];
                      return (
                        <TableRow key={r.row_number}>
                          <TableCell className="tabular-nums text-muted-foreground">{r.row_number}</TableCell>
                          <TableCell className="font-medium">{r.name || "-"}</TableCell>
                          <TableCell className="whitespace-nowrap text-muted-foreground">{r.lat !== undefined && r.lon !== undefined ? `${r.lat.toFixed(4)}, ${r.lon.toFixed(4)} · ±${r.half_width_km} km` : "-"}</TableCell>
                          <TableCell><Badge tone={st.tone}>{st.label}</Badge>{r.error ? <span className="ml-2 text-xs text-destructive">{r.error}</span> : null}</TableCell>
                        </TableRow>);
                    })}
                  </TableBody>
                </Table>
              </TableScroll>
            </div>
          </div>)}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="button" onClick={() => void commit()} disabled={busy || !preview?.requires_commit} data-testid="regions-commit">{busy ? "Working…" : preview ? `Save ${c.new + c.update} region${c.new + c.update === 1 ? "" : "s"}` : "Save"}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
