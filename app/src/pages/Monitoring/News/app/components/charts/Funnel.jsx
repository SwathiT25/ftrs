import { ChartCard, NoData, when } from './common'

/** Where items drop out in the latest GDELT run: URLs found, already scraped, to scrape, then scraped / waiting. */
export function Funnel({ funnel }) {
  if (!funnel) return <ChartCard title="Latest run funnel"><NoData /></ChartCard>
  const steps = [
    ['Unique URLs in this window', funnel.unique_urls, 'var(--accent)'],
    ['Already scraped before', funnel.already_scraped, 'var(--status-empty)'],
    ['To scrape now', funnel.to_scrape, 'var(--accent)'],
    ['Scraped OK', funnel.scraped, 'var(--status-healthy)'],
    ['Skipped', funnel.skipped, 'var(--status-empty)'],
    ['No usable text', funnel.remaining, 'var(--status-remaining)'],
  ]
  const max = Math.max(...steps.map((s) => s[1] || 0), 1)
  return (
    <ChartCard title="Latest run funnel" subtitle={`Where URLs went in the run started ${when(funnel.started_at)}.`}>
      <div className="flex flex-col gap-2">
        {steps.map(([label, v, color]) => (
          <div key={label} className="flex items-center gap-3 text-[12.5px]">
            <div className="w-[190px] shrink-0">{label}</div>
            <div className="flex-1 h-[14px] rounded-[3px]" style={{ background: 'var(--border-soft)' }}>
              <div className="h-full rounded-[3px]" style={{ width: `${((v || 0) / max) * 100}%`, background: color, minWidth: v ? 2 : 0 }} />
            </div>
            <div className="w-[60px] text-right font-mono-data">{v == null ? '—' : Number(v).toLocaleString()}</div>
          </div>
        ))}
      </div>
    </ChartCard>
  )
}
