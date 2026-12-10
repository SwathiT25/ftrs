import { PageHeader, Card } from '../components/Primitives'
import { StatusBadge } from '../components/Status'
import { SOURCE_CONFIG } from '../sourceConfig'

const PLACEHOLDER_PIPELINES = {
  'website-scraper': ['Site Crawl', 'Keyword Matching', 'Article Extraction'],
}

export default function NotIntegrated({ sourceKey }) {
  const cfg = SOURCE_CONFIG[sourceKey]
  const pipelines = PLACEHOLDER_PIPELINES[sourceKey] || []

  return (
    <div>
      <PageHeader
        title={`${cfg.name} Overview`}
        subtitle={cfg.description}
        right={<StatusBadge status="NOT_INTEGRATED" />}
      />

      <Card className="mb-6">
        <div className="text-[13.5px]" style={{ color: 'var(--text-secondary)' }}>
          {cfg.name} monitoring hasn't been built yet. This screen will populate automatically
          once its ingestion pipeline is connected — no rebuild needed.
        </div>
      </Card>

      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
        {pipelines.map((label) => (
          <div
            key={label}
            className="rounded-xl p-4"
            style={{ background: 'var(--surface)', border: '1px dashed var(--border)', opacity: 0.6 }}
          >
            <div className="flex items-center justify-between mb-2">
              <div className="text-[14px] font-semibold" style={{ color: 'var(--text-muted)' }}>{label}</div>
              <StatusBadge status="NOT_INTEGRATED" />
            </div>
            <div className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
              Not integrated yet
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
