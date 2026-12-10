import { useState } from "react";
import { Button } from "@geoint/ui";
import { Radar, X } from "lucide-react";
import type { RailPanelProps } from "@app/modules/types";
import { Tabs, useLoad } from "@app/admin/ui";
import { AutoScanSwitch } from "../../../components/AutoScanSwitch";
import { call } from "../../../lib/api";
import { BorderExplorer, type CorridorSettings } from "./BorderExplorer";
import { OperationsManager } from "./OperationsManager";
import { useOperationTargets } from "./OperationsWithMap";
import { useMapInstance } from "./useMapInstance";

type Tab = "corridor" | "operations";

/**
 * The Border scan panel of the map screen: design a border corridor and see it on the map (tiles, chevrons, counts), then turn it
 * into a scan operation, run it and watch which targets were scanned. Everything the admin pages offer, next to the map.
 */
export default function BorderScanPanel({ mapControllerRef, onClose }: RailPanelProps) {
  const map = useMapInstance(mapControllerRef);
  const [tab, setTab] = useState<Tab>("corridor");
  const [creating, setCreating] = useState<CorridorSettings | null>(null);
  const { targets, active, show } = useOperationTargets(map);
  const settings = useLoad(() => call<{ enabled: boolean }>("/fortress/settings"), []);
  const [auto, setAuto] = useState<boolean | null>(null);

  return (
    <section aria-label="Border scan" className="flex h-full w-[min(26rem,92vw)] shrink-0 flex-col border-e bg-card" data-testid="border-scan-panel">
      <header className="flex items-center gap-2 border-b px-3 py-2">
        <Radar className="h-4 w-4 text-primary" aria-hidden="true" />
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">Border scan</h2>
        <Button size="icon" variant="ghost" className="h-7 w-7" onClick={onClose} aria-label="Close the border scan panel"><X className="h-4 w-4" /></Button>
      </header>
      <div className="px-3 pt-2"><Tabs<Tab> label="Border scan" value={tab} onChange={setTab} tabs={[{ id: "corridor", label: "Corridor" }, { id: "operations", label: "Scans" }]} /></div>
      <div className="min-h-0 flex-1 overflow-y-auto p-3">
        {/* both tabs stay mounted: the corridor keeps drawing while you look at the operations */}
        <div hidden={tab !== "corridor"}><BorderExplorer map={map} targets={targets} onCreate={(s) => { setCreating(s); setTab("operations"); }} /></div>
        <div hidden={tab !== "operations"} className="space-y-3">
          <AutoScanSwitch enabled={auto ?? settings.data?.enabled ?? false} onChange={setAuto} />
          <OperationsManager compact getMapBounds={() => { const b = map?.getBounds(); return b ? [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()] : null; }} activeId={active?.operation_id ?? null} onShowOnMap={show} creating={creating !== null} onCloseCreate={() => setCreating(null)} initial={creating ?? undefined} />
        </div>
      </div>
    </section>
  );
}
