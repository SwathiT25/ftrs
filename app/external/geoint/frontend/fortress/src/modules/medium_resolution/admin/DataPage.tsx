import { useState } from "react";
import { PageHeader, Tabs } from "@app/admin/ui";
import { ScanProgressCard, useScanStatus } from "../../../components/ScanProgress";
import { BorderTab } from "./data/BorderTab";
import { HealthTab } from "./data/HealthTab";
import { IngestTab } from "./data/IngestTab";
import { RegionTab } from "./data/RegionTab";

type Tab = "health" | "ingest" | "border" | "region";

/** Data: how healthy the pictures are, where they are missing (by place, by border, by region), and checking the Data Store for what is missing. */
export default function DataPage() {
  const [tab, setTab] = useState<Tab>("health");
  const scan = useScanStatus();
  return (
    <div className="space-y-4">
      <PageHeader title="Data" description="Are the satellite pictures there? See it by place, by border and by region, and pick up what is missing from the Data Store." />
      {scan?.current_run && <div className="space-y-1"><p className="text-sm font-medium">A scan is running now</p><ScanProgressCard status={scan} /></div>}
      <Tabs<Tab> label="Data" value={tab} onChange={setTab} tabs={[{ id: "health", label: "Health" }, { id: "ingest", label: "Picture check (Ingest)" }, { id: "border", label: "By border" }, { id: "region", label: "By region" }]} />
      <div className="pt-2">
        {tab === "health" && <HealthTab goIngest={() => setTab("ingest")} />}
        {tab === "ingest" && <IngestTab />}
        {tab === "border" && <BorderTab goIngest={() => setTab("ingest")} />}
        {tab === "region" && <RegionTab goIngest={() => setTab("ingest")} />}
      </div>
    </div>
  );
}
