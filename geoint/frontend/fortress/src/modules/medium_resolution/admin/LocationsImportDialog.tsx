import { useRef, useState } from "react";
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@geoint/ui";
import { Download, FileSpreadsheet } from "lucide-react";
import { commitFortressLocations, downloadFortressPlaces, downloadFortressPlaceTemplate, previewFortressLocations, type FortressImportPreview, type FortressImportResult } from "../../../lib/fortress";
import { Badge, ErrorNote, TableScroll, useAction } from "@app/admin/ui";
import { PasswordConfirmDialog } from "@app/features/monitoring/PasswordConfirmDialog";

const STATUS: Record<string, { label: string; tone: "ok" | "info" | "bad" | "neutral" }> = {
  new: { label: "New place", tone: "ok" }, valid: { label: "Update", tone: "info" },
  rejected: { label: "Problem", tone: "bad" }, unmatched: { label: "Problem", tone: "bad" }, ambiguous: { label: "Problem", tone: "bad" },
};

/** Add places from an Excel/CSV sheet (new names are added, names that exist are updated). Nothing is saved until the person confirms the preview. */
export function LocationsImportDialog({ onClose, onDone, createOnly = false }: { onClose: () => void; onDone: (message: string) => void; createOnly?: boolean }) {
  const [preview, setPreview] = useState<FortressImportPreview | null>(null);
  const [confirming, setConfirming] = useState(false);
  const { busy, error, run } = useAction();
  const input = useRef<HTMLInputElement>(null);
  const counts = preview?.counts ?? {};
  const newN = counts.new ?? 0, updN = counts.valid ?? 0;
  const bad = (counts.rejected ?? 0) + (counts.unmatched ?? 0) + (counts.ambiguous ?? 0);

  const choose = async (file: File | undefined) => {
    if (!file) return;
    setPreview(null);
    const r = await run(() => previewFortressLocations(file, createOnly));
    if (r.ok) setPreview(r.value);
  };
  const commit = async (password = "") => {
    if (!preview) return;
    const v: FortressImportResult = await commitFortressLocations(preview.import_id, createOnly, password);
    const parts = [v.added ? `${v.added} added` : "", v.changed ? `${v.changed} updated` : "", v.unchanged ? `${v.unchanged} already the same` : "", v.skipped ? `${v.skipped} skipped` : ""].filter(Boolean);
    setConfirming(false);
    onDone(`Places saved: ${parts.join(", ") || "nothing to change"}.${v.skipped_rows?.length ? ` First problem: ${v.skipped_rows[0].location_name ?? "row"} — ${v.skipped_rows[0].error}` : ""}`);
  };

  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>Add places from Excel</DialogTitle>
          <DialogDescription>{createOnly
            ? "Use the template to add several new places at once. Existing places are left unchanged. Review the preview before anything is saved."
            : "Download the current sheet or template, edit one row per place, then upload it. Review every addition and update before anything is saved."}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="sm" onClick={() => void run(() => createOnly ? downloadFortressPlaceTemplate() : downloadFortressPlaces(true))}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Download template</Button>
          {!createOnly && <Button type="button" variant="outline" size="sm" onClick={() => void run(() => downloadFortressPlaces(false))}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Current places</Button>}
          <Button type="button" size="sm" onClick={() => input.current?.click()} disabled={busy}><FileSpreadsheet className="mr-1 h-4 w-4" aria-hidden="true" />{preview ? "Choose another file" : "Choose the filled sheet"}</Button>
          <input ref={input} className="hidden" type="file" accept=".xlsx,.csv" data-testid="places-file" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; void choose(f); }} />
        </div>
        <ErrorNote error={error} />
        {preview && (
          <div className="space-y-2" data-testid="import-preview">
            <p className="text-sm"><strong>{preview.filename}</strong>: {createOnly ? `${newN} new places to add` : `${newN} new, ${updN} to update`}{bad ? `, ${bad} with a problem (these are left out)` : ""}.</p>
            <div className="max-h-72 overflow-auto">
              <TableScroll>
                <Table>
                  <TableHeader><TableRow><TableHead>Row</TableHead><TableHead>Place</TableHead><TableHead>Where</TableHead><TableHead>What happens</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {preview.rows.map((r, i) => {
                      const st = STATUS[String(r.status)] ?? STATUS.rejected;
                      const lat = Number(r.center_lat), lon = Number(r.center_lon);
                      return (
                        <TableRow key={i}>
                          <TableCell className="tabular-nums text-muted-foreground">{String(r.row_number ?? i + 2)}</TableCell>
                          <TableCell className="font-medium">{String(r.location_name ?? "") || "—"}</TableCell>
                          <TableCell className="whitespace-nowrap text-muted-foreground">{Number.isFinite(lat) ? `${lat.toFixed(4)}, ${lon.toFixed(4)} · ${(Number(r.radius_m) / 1000).toFixed(1)} km` : "—"}</TableCell>
                          <TableCell><Badge tone={st.tone}>{st.label}</Badge>{r.error ? <span className="ml-2 text-xs text-destructive">{String(r.error)}</span> : null}</TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </TableScroll>
            </div>
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button type="button" onClick={() => setConfirming(true)} disabled={busy || !preview?.requires_commit} data-testid="places-commit">{busy ? "Working…" : preview ? `Add ${createOnly ? newN : newN + updN} place${(createOnly ? newN : newN + updN) === 1 ? "" : "s"}` : "Save"}</Button>
        </div>
      </DialogContent>
      {confirming && preview && (
        <PasswordConfirmDialog
          open
          title="Confirm adding places"
          description={`You are about to add ${createOnly ? newN : newN + updN} place${(createOnly ? newN : newN + updN) === 1 ? "" : "s"} to the database. Enter your password to confirm.`}
          confirmLabel={`Add ${createOnly ? newN : newN + updN} place${(createOnly ? newN : newN + updN) === 1 ? "" : "s"}`}
          onCancel={() => setConfirming(false)}
          onConfirm={(password) => commit(password)}
        />
      )}
    </Dialog>
  );
}
