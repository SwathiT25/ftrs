import { useRef, useState } from "react";
import { formatDate } from "@app/lib/date-format";
import { Button } from "@geoint/ui";
import { Download, RotateCcw, Upload } from "lucide-react";
import { fmt, getReferenceLayers, restoreReferenceLayer, uploadReferenceLayer, type ReferenceLayer } from "../../../lib/borders";
import { Badge, Card, ConfirmDialog, ErrorNote, PageHeader, Spinner, useAction, useLoad, useNotice } from "@app/admin/ui";

const DOWNLOAD: Record<string, string> = { india_boundary: "/fortress/reference/india-boundary", border_atlas: "/fortress/reference/border-atlas" };
const HELP: Record<string, string> = {
  india_boundary: "Drawn on every user's map. Shown exactly as stored: nothing is simplified.",
  border_atlas: "The land borders (one line per neighbour: DATA_ROLE “country_border”, CODE, COUNTRY) and the India outline (one “india_mask” polygon). Scan corridors are cut from it.",
};
const megabytes = (n: number) => `${fmt(n / 1024 / 1024, 1)} MB`;

function LayerCard({ layer, onChanged }: { layer: ReferenceLayer; onChanged: (message: string) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<File | null>(null);
  const [restoring, setRestoring] = useState<{ version: number | null } | null>(null);
  const { busy, error, run } = useAction();
  const previous = layer.history.find((h) => !h.active);

  const upload = async () => {
    if (!pending) return;
    const r = await run(() => uploadReferenceLayer(layer.layer_id, pending));
    if (r.ok) { onChanged(`${layer.title} replaced with ${pending.name}. Reload the map to see it.`); setPending(null); }
  };

  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="text-base font-semibold">{layer.title}</h2>
          <p className="text-sm text-muted-foreground">{HELP[layer.layer_id]}</p>
        </div>
        <Badge tone={layer.source === "uploaded" ? "info" : "neutral"}>{layer.source === "uploaded" ? `Replaced (version ${layer.version})` : "Original"}</Badge>
      </div>
      <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
        <div><dt className="inline text-muted-foreground">File: </dt><dd className="inline">{layer.filename ?? "-"}</dd></div>
        <div><dt className="inline text-muted-foreground">Size: </dt><dd className="inline">{megabytes(layer.size_bytes)}{layer.feature_count != null ? ` · ${fmt(layer.feature_count)} features` : ""}</dd></div>
        {layer.source === "uploaded" && <div><dt className="inline text-muted-foreground">Uploaded: </dt><dd className="inline">{layer.uploaded_at ? formatDate(layer.uploaded_at) : "-"} by {layer.uploaded_by ?? "-"}</dd></div>}
        <div><dt className="inline text-muted-foreground">Checksum: </dt><dd className="inline font-mono text-xs">{layer.sha256.slice(0, 12)}…</dd></div>
      </dl>
      <input ref={input} type="file" accept=".geojson,.json,application/geo+json,application/json" className="sr-only" aria-label={`Choose a GeoJSON file for ${layer.title}`}
        onChange={(e) => { setPending(e.target.files?.[0] ?? null); e.target.value = ""; }} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" asChild><a href={DOWNLOAD[layer.layer_id]} download={`${layer.layer_id}.geojson`}><Download className="mr-1 h-4 w-4" aria-hidden="true" />Download current</a></Button>
        <Button size="sm" onClick={() => input.current?.click()} disabled={busy}><Upload className="mr-1 h-4 w-4" aria-hidden="true" />Replace with a file…</Button>
        {previous && <Button size="sm" variant="outline" onClick={() => setRestoring({ version: previous.version })}><RotateCcw className="mr-1 h-4 w-4" aria-hidden="true" />Back to version {previous.version}</Button>}
        {layer.source === "uploaded" && <Button size="sm" variant="outline" onClick={() => setRestoring({ version: null })}><RotateCcw className="mr-1 h-4 w-4" aria-hidden="true" />Back to the original</Button>}
      </div>
      <ErrorNote error={error} />
      {pending && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && !busy && setPending(null)}
          title={`Replace ${layer.title}?`}
          description={<>The file <strong>{pending.name}</strong> ({megabytes(pending.size)}) is checked first; if it is not valid nothing changes. The current version is kept so you can go back.</>}
          confirmLabel="Replace"
          onConfirm={upload}
        />
      )}
      {restoring && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setRestoring(null)}
          title="Go back?"
          description={restoring.version === null ? "The original file that ships with the product becomes active again." : `Version ${restoring.version} becomes active again.`}
          confirmLabel="Go back"
          onConfirm={async () => { await restoreReferenceLayer(layer.layer_id, restoring.version); onChanged(`${layer.title} restored.`); setRestoring(null); }}
        />
      )}
    </Card>
  );
}

export default function MapDataPage() {
  const data = useLoad(getReferenceLayers, []);
  const notice = useNotice();
  return (
    <div className="space-y-4">
      <PageHeader title="Map data" description="The GeoJSON files behind the India outline and the border scan corridors. Replace them when the boundary changes." />
      {notice.node}
      <ErrorNote error={data.error} onRetry={data.reload} />
      {data.loading && !data.data ? <Spinner /> : (data.data ?? []).map((l) => <LayerCard key={l.layer_id} layer={l} onChanged={(m) => { notice.show(m); data.reload(); }} />)}
    </div>
  );
}
