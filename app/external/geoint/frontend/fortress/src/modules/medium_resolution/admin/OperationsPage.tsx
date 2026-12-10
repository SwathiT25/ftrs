import { useState } from "react";
import { Button } from "@geoint/ui";
import { Map as MapIcon, Plus } from "lucide-react";
import { AutoScanSwitch } from "../../../components/AutoScanSwitch";
import { call } from "../../../lib/api";
import { OperationsManager } from "../borders/OperationsManager";
import { PageHeader, useLoad, useNotice } from "@app/admin/ui";

export default function OperationsPage() {
  const settings = useLoad(() => call<{ enabled: boolean }>("/fortress/settings"), []);
  const [creating, setCreating] = useState(false);
  const notice = useNotice();
  const [autoOn, setAutoOn] = useState<boolean | null>(null);
  const auto = autoOn ?? settings.data?.enabled ?? false;

  return (
    <div className="space-y-4">
      <PageHeader
        title="Border & region scans"
        description="Choose what to scan: a border, a region you draw, places from the list, or new coordinates. A scan runs when you start it, or by itself (every day, or on the days you choose) if you switch it to automatic with the clock button on its row. Each “target” is a small square of map (about 6 km) scanned as one piece."
        actions={<>
          <Button variant="outline" onClick={() => { window.location.hash = "#/border-map"; }}><MapIcon className="mr-1 h-4 w-4" aria-hidden="true" />Border map</Button>
          <Button onClick={() => setCreating(true)}><Plus className="mr-1 h-4 w-4" aria-hidden="true" />New scan</Button>
        </>}
      />
      {notice.node}
      <AutoScanSwitch enabled={auto} onChange={(v) => { setAutoOn(v); notice.show(v ? "Automatic scanning is ON." : "Automatic scanning is OFF."); }} />
      <OperationsManager creating={creating} onCloseCreate={() => setCreating(false)} />
    </div>
  );
}
