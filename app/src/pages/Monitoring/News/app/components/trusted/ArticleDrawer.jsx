import { ExternalLink } from 'lucide-react'
import { useApi } from '../../useApi'
import { Drawer } from '../ui/Drawer'
import { Loading, ErrorState } from '../Primitives'
import { formatDay, formatIST } from '../RelativeTime'

function Field({ label, children }) {
  if (children == null || children === '') return null
  return (
    <div className="mb-3">
      <div className="text-[11px] uppercase tracking-wide mb-0.5" style={{ color: 'var(--text-muted)' }}>{label}</div>
      <div className="text-[13.5px] break-words">{children}</div>
    </div>
  )
}

function Body({ id, fetcher }) {
  const { data, loading, error } = useApi(() => fetcher(id), [id])
  if (loading) return <Loading />
  if (error) return <ErrorState message={error.message} />
  return (
    <div>
      <a href={data.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 text-[13px] mb-4 underline" style={{ color: 'var(--accent)' }}>Open original article <ExternalLink size={13} /></a>
      <Field label="Website">{data.source}</Field>
      <Field label="GDELT event">{data.event_id}</Field>
      <Field label="Link"><span className="font-mono-data text-[12px]">{data.url}</span></Field>
      <Field label="Published">{data.published_at ? formatDay(data.published_at) : null}</Field>
      <Field label="Scraped">{data.scraped_at ? formatIST(data.scraped_at) : null}</Field>
      <Field label="First saved">{data.first_saved_at && data.first_saved_at !== data.scraped_at ? formatIST(data.first_saved_at) : null}</Field>
      <Field label="Author">{data.author}</Field>
      <Field label="Language">{[data.language, data.country].filter(Boolean).join(' · ')}</Field>
      <Field label="Category">{data.category}</Field>
      <Field label="Summary">{data.summary}</Field>
      <Field label={data.content_length ? `Full text (${data.content_length.toLocaleString()} characters)` : 'Text'}>
        <div className="whitespace-pre-wrap text-[13px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{data.content || 'No text was stored for this article.'}</div>
      </Field>
    </div>
  )
}

/** Side panel with one stored article. Pass id=null to close it. */
export function ArticleDrawer({ id, title, fetcher, onClose }) {
  return (
    <Drawer open={id != null} onClose={onClose} title={title || 'Article'} width={760}>
      {id != null && <Body key={id} id={id} fetcher={fetcher} />}
    </Drawer>
  )
}
