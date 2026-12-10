import { useLoad } from "../ui";
import { getMyQuota } from "../change-items";
import { ErrorNote } from "../ui";

function Meter({ label, used, limit, remaining }: { label: string; used: number; limit: number; remaining: number }) {
  const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 100;
  const low = remaining <= 0;
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="font-medium">{label}</span>
        <span className={low ? "text-destructive font-medium" : "text-muted-foreground"}>
          {remaining} left <span className="text-xs">({used}/{limit} used)</span>
        </span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-muted" role="progressbar" aria-label={`${label} quota`} aria-valuenow={used} aria-valuemin={0} aria-valuemax={limit}>
        <div className={`h-full rounded-full transition-all ${low ? "bg-destructive" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500"}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

/** The signed-in person's download quota (used / remaining / limit) for today. */
export default function QuotaCard() {
  const q = useLoad(() => getMyQuota(), []);
  return (
    <div className="space-y-3" aria-label="Download quota">
      <ErrorNote error={q.error} onRetry={() => q.reload()} />
      {q.loading && !q.data && <p className="text-sm text-muted-foreground">Loading your download quota…</p>}
      {q.data && (
        <>
          <Meter label="Your downloads" used={q.data.user.used} limit={q.data.user.limit} remaining={q.data.user.remaining} />
          <Meter label="Overall (everyone)" used={q.data.global.used} limit={q.data.global.limit} remaining={q.data.global.remaining} />
          <p className="text-xs text-muted-foreground">Resets daily (UTC). Date: {q.data.date}.</p>
        </>
      )}
    </div>
  );
}
