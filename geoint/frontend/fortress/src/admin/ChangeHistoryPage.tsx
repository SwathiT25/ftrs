/** Activity & review → Change history: every processing result, scan result and fix, with before/after review and downloads. */
import ChangeHistoryPanel from "@app/admin/components/ChangeHistoryPanel";
import { PageHeader } from "@app/admin/ui";

export default function ChangeHistoryPage() {
  return (
    <div className="space-y-5">
      <PageHeader
        title="Change history"
        description="Every recorded result and fix — scans, regions, borders and manually processed work. Open a result to see the before and after imagery, or download it."
      />
      <ChangeHistoryPanel owner="" onOwnerChange={() => undefined} />
    </div>
  );
}
