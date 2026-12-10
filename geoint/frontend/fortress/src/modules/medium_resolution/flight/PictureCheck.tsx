import { useEffect, useState } from "react";
import { Button, Input } from "@geoint/ui";
import { Upload } from "lucide-react";
import { Badge, ErrorNote, Field, TableScroll, useAction } from "@app/admin/ui";
import { analysePicture, boxStyle, confidenceText, visibleText, type Analysis } from "./flight";

/** Count aircraft in a picture you upload. Temporary: nothing is saved; the boxes are drawn over your own picture. */
export function PictureCheck({ defaultConfidence }: { defaultConfidence: number }) {
  const [file, setFile] = useState<File | null>(null);
  const [pgw, setPgw] = useState<File | null>(null);
  const [conf, setConf] = useState(String(defaultConfidence));
  const [url, setUrl] = useState("");
  const [result, setResult] = useState<Analysis | null>(null);
  const act = useAction();
  useEffect(() => { if (!file) { setUrl(""); return; } const u = URL.createObjectURL(file); setUrl(u); return () => URL.revokeObjectURL(u); }, [file]);
  const c = Number(conf);
  const confOk = conf.trim() !== "" && Number.isFinite(c) && c >= 0 && c <= 1;
  const run = async () => { if (!file) return; setResult(null); const r = await act.run(() => analysePicture(file, pgw, confOk ? c : undefined)); if (r.ok) setResult(r.value); };
  const coarse = result?.resolution_m != null && result.resolution_m > 2;

  return (
    <div className="space-y-4" role="tabpanel" aria-label="Count aircraft in a picture">
      <p className="text-sm text-muted-foreground">Upload a PNG, JPEG or GeoTIFF. Positions are shown when the picture has them (a GeoTIFF, or add its world file). Nothing is saved.</p>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Picture">{(id) => <Input id={id} type="file" accept=".png,.jpg,.jpeg,.tif,.tiff" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setResult(null); }} />}</Field>
        <Field label="World file (optional)">{(id) => <Input id={id} type="file" accept=".pgw,.pngw,.jgw,.wld,.tfw" onChange={(e) => setPgw(e.target.files?.[0] ?? null)} />}</Field>
        <Field label="Smallest confidence (0 to 1)" error={confOk ? undefined : "A number from 0 to 1."}>{(id) => <Input id={id} inputMode="decimal" value={conf} onChange={(e) => setConf(e.target.value)} />}</Field>
      </div>
      <Button onClick={() => void run()} disabled={!file || act.busy || !confOk}><Upload className="me-2 h-4 w-4" aria-hidden="true" />{act.busy ? "Counting…" : "Count aircraft"}</Button>
      <ErrorNote error={act.error} />
      {result && (
        <div className="space-y-3" aria-live="polite">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={result.count ? "bad" : "ok"}>{result.count === 0 ? "No aircraft found" : `${result.count} aircraft`}</Badge>
            <span className="text-muted-foreground">{visibleText(result.visible_percent)} · {result.model} {result.model_version} · {result.seconds}s{result.resolution_m ? ` · ${result.resolution_m} m per pixel` : ""}</span>
          </div>
          {coarse && <p role="note" className="rounded-md border border-amber-400/50 bg-amber-50 p-2 text-sm text-amber-950 dark:bg-amber-950 dark:text-amber-100">This picture is coarse ({result.resolution_m} m per pixel). Small aircraft may be missed, so "none found" is weaker evidence here.</p>}
          {url && (
            <div className="relative max-w-full overflow-auto rounded-md border bg-muted">
              <div className="relative inline-block max-w-full">
                <img src={url} alt="The uploaded picture" className="block max-w-full" />
                {result.detections.filter((d) => d.box).map((d, i) => (
                  <div key={i} title={`${d.label} ${confidenceText(d.confidence)}`} className={`pointer-events-none absolute border-2 ${d.in_cloud ? "border-amber-400" : "border-red-500"}`} style={boxStyle(d.box as [number, number, number, number], result.width, result.height)} />
                ))}
              </div>
            </div>
          )}
          {result.detections.length > 0 && (
            <TableScroll>
              <table className="w-full text-sm"><thead><tr><th className="px-3 text-start">#</th><th className="px-3 text-start">Confidence</th><th className="px-3 text-start">Position</th><th className="px-3 text-start">State</th></tr></thead>
                <tbody>{result.detections.map((d, i) => <tr key={i}><td className="px-3 py-2">{i + 1}</td><td className="px-3 py-2">{confidenceText(d.confidence)}</td><td className="px-3 py-2 text-xs">{d.lat != null && d.lon != null ? `${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}` : "no position"}</td><td className="px-3 py-2">{d.in_cloud ? "under cloud" : "clear"}</td></tr>)}</tbody></table>
            </TableScroll>
          )}
        </div>
      )}
    </div>
  );
}
