/** Administration page for the OSM basemap tile updater (TileSync). */
import { PageHeader, useNotice } from "@app/admin/ui";
import BasemapSyncTab from "./monitor/BasemapSyncTab";

export default function OsmUpdatePage() {
  const notice = useNotice();
  return (
    <div className="space-y-5">
      <PageHeader title="OSM basemap update" description="Check the OSM basemap tile build, its schedule and the last sync results." />
      {notice.node}
      <BasemapSyncTab onNotice={notice.show} />
    </div>
  );
}
