import { useState, useEffect } from 'react'
import ReactMarkdown from 'react-markdown'
import { jsPDF } from 'jspdf'
import styles from './Summarizer.module.css'
import { ENDPOINTS } from '../../apiConfig'

function formatDate(iso) {
  if (!iso) return null
  const date = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso.replace(' ', 'T'))
  if (Number.isNaN(date.getTime())) return null
  return date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
}

// `event.dateline` (when the backend could extract one from the article's
// own wire-style opening, e.g. "New Delhi, July 3 :") is the article's real
// date -- it can be weeks earlier than `scraped_at` (when our pipeline
// happened to pick it up), which is all that's left when no dateline could
// be found. Labeled differently so it's never presented as if it were the
// real date when it isn't.
function eventDateLabel(event) {
  const dateline = formatDate(event.dateline)
  if (dateline) return { text: dateline, isReal: true }
  const scraped = formatDate(event.scraped_at)
  return { text: scraped ? `Scraped ${scraped}` : null, isReal: false }
}

// The LLM cites sources inline as "#3", "#12" (see _SUMMARY_SYSTEM_PROMPT on
// the backend) -- these numbers are 1-based positions in `events`, the same
// list the prompt was built from. Turn each into a markdown link to that
// card's anchor so react-markdown renders a real, clickable jump link
// instead of inert text.
function linkifyReferences(markdown) {
  return markdown.replace(/#(\d+)/g, (match, num) => `[#${num}](#source-${num})`)
}

function sourceRefRenderer({ href, children }) {
  if (!href || !href.startsWith('#source-')) {
    return <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
  }
  return (
    <a
      href={href}
      onClick={(e) => {
        e.preventDefault()
        const target = document.getElementById(href.slice(1))
        if (!target) return
        target.scrollIntoView({ behavior: 'smooth', block: 'center' })
        target.classList.add('summarizer-source-flash')
        window.setTimeout(() => target.classList.remove('summarizer-source-flash'), 1200)
      }}
    >
      {children}
    </a>
  )
}

function downloadReportAsPdf({ keyword, dateFrom, dateTo, summary, events }) {
  const doc = new jsPDF({ unit: 'pt', format: 'a4' })
  const pageWidth = doc.internal.pageSize.getWidth()
  const pageHeight = doc.internal.pageSize.getHeight()
  const margin = 48
  const maxWidth = pageWidth - margin * 2
  let y = margin

  const ensureSpace = (needed) => {
    if (y + needed > pageHeight - margin) {
      doc.addPage()
      y = margin
    }
  }

  doc.setFont('helvetica', 'bold')
  doc.setFontSize(18)
  doc.text('Event Summary Report', margin, y)
  y += 22

  doc.setFont('helvetica', 'normal')
  doc.setFontSize(10)
  doc.setTextColor(90)
  doc.text(`Keyword: "${keyword}"  |  Date range: ${dateFrom} to ${dateTo}  |  Generated: ${new Date().toLocaleString()}`, margin, y)
  y += 24
  doc.setTextColor(0)

  doc.setFont('helvetica', 'bold')
  doc.setFontSize(13)
  ensureSpace(20)
  doc.text('Summary', margin, y)
  y += 18

  doc.setFont('helvetica', 'normal')
  doc.setFontSize(10.5)
  const summaryLines = doc.splitTextToSize(summary, maxWidth)
  for (const line of summaryLines) {
    ensureSpace(14)
    doc.text(line, margin, y)
    y += 14
  }
  y += 12

  doc.setFont('helvetica', 'bold')
  doc.setFontSize(13)
  ensureSpace(20)
  doc.text(`Sources (${events.length})`, margin, y)
  y += 18

  events.forEach((event, index) => {
    ensureSpace(40)
    doc.setFont('helvetica', 'bold')
    doc.setFontSize(10.5)
    const headlineLines = doc.splitTextToSize(`${index + 1}. ${event.headline}`, maxWidth)
    for (const line of headlineLines) {
      ensureSpace(14)
      doc.text(line, margin, y)
      y += 14
    }

    doc.setFont('helvetica', 'normal')
    doc.setFontSize(9)
    doc.setTextColor(90)
    ensureSpace(12)
    const dateLabel = eventDateLabel(event)
    doc.text(`${event.source || 'unknown source'} — ${dateLabel.text ? dateLabel.text.toLowerCase() : 'unknown date'}`, margin, y)
    y += 12

    doc.setTextColor(37, 99, 235)
    ensureSpace(12)
    const urlLines = doc.splitTextToSize(event.url, maxWidth)
    for (const line of urlLines) {
      ensureSpace(12)
      doc.textWithLink(line, margin, y, { url: event.url })
      y += 12
    }
    doc.setTextColor(0)
    y += 8
  })

  const safeKeyword = keyword.replace(/[^a-z0-9]+/gi, '-').toLowerCase() || 'report'
  doc.save(`event-summary-${safeKeyword}.pdf`)
}

export default function Summarizer() {
  const [dateBounds, setDateBounds] = useState(null)
  const [keyword, setKeyword] = useState('')
  const [dateMode, setDateMode] = useState('single')
  const [singleDate, setSingleDate] = useState('')
  const [rangeFrom, setRangeFrom] = useState('')
  const [rangeTo, setRangeTo] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const [lastQuery, setLastQuery] = useState(null)

  useEffect(() => {
    let cancelled = false
    fetch(ENDPOINTS.newsDateBounds)
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (cancelled || !data) return
        setDateBounds(data)
        if (data.max_date) {
          setSingleDate(data.max_date)
          setRangeFrom(data.max_date)
          setRangeTo(data.max_date)
        }
      })
      .catch(err => console.error('Failed to fetch date bounds:', err))
    return () => { cancelled = true }
  }, [])

  const handleGenerate = async () => {
    const trimmed = keyword.trim()
    if (!trimmed) {
      setError('Enter a keyword to search for.')
      return
    }
    const dateFrom = dateMode === 'single' ? singleDate : rangeFrom
    const dateTo = dateMode === 'single' ? singleDate : rangeTo
    if (!dateFrom || !dateTo) {
      setError('Pick a date.')
      return
    }
    if (dateFrom > dateTo) {
      setError('Start date must not be after the end date.')
      return
    }

    setLoading(true)
    setError(null)
    setResult(null)
    try {
      const res = await fetch(ENDPOINTS.newsSummarize, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ keyword: trimmed, date_from: dateFrom, date_to: dateTo, limit: 20 }),
      })
      const data = await res.json()
      if (!res.ok) {
        throw new Error(data?.detail?.detail || data?.detail || 'Report generation failed.')
      }
      setResult(data)
      setLastQuery({ keyword: trimmed, dateFrom, dateTo })
    } catch (err) {
      console.error('Failed to generate report:', err)
      setError(err.message || 'Report generation failed.')
    } finally {
      setLoading(false)
    }
  }

  const handleDownload = () => {
    if (!result || !lastQuery) return
    downloadReportAsPdf({
      keyword: lastQuery.keyword,
      dateFrom: lastQuery.dateFrom,
      dateTo: lastQuery.dateTo,
      summary: result.summary,
      events: result.events,
    })
  }

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div>
          <div className={styles.title}>EVENT SUMMARIZER</div>
          <div className={styles.subtitle}>Keyword search across scraped news, summarized into a report</div>
        </div>
      </div>

      <div className={styles.controls}>
        <div className={styles.controlGroup}>
          <label className={styles.label}>Keyword</label>
          <input
            className={styles.input}
            type="text"
            placeholder="e.g. Myanmar, port project, election"
            value={keyword}
            onChange={e => setKeyword(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && handleGenerate()}
          />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Date</label>
          <div className={styles.dateModeToggle}>
            <button
              type="button"
              className={`${styles.modeBtn} ${dateMode === 'single' ? styles.modeBtnActive : ''}`}
              onClick={() => setDateMode('single')}
            >
              Single Date
            </button>
            <button
              type="button"
              className={`${styles.modeBtn} ${dateMode === 'range' ? styles.modeBtnActive : ''}`}
              onClick={() => setDateMode('range')}
            >
              Date Range
            </button>
          </div>
          {dateMode === 'single' ? (
            <input
              className={styles.input}
              type="date"
              value={singleDate}
              min={dateBounds?.min_date}
              max={dateBounds?.max_date}
              onChange={e => setSingleDate(e.target.value)}
            />
          ) : (
            <div className={styles.dateRangeRow}>
              <input
                className={styles.input}
                type="date"
                value={rangeFrom}
                min={dateBounds?.min_date}
                max={dateBounds?.max_date}
                onChange={e => setRangeFrom(e.target.value)}
              />
              <span className={styles.rangeSep}>to</span>
              <input
                className={styles.input}
                type="date"
                value={rangeTo}
                min={dateBounds?.min_date}
                max={dateBounds?.max_date}
                onChange={e => setRangeTo(e.target.value)}
              />
            </div>
          )}
          <div className={styles.hint}>
            Date reflects when an article was scraped into the database, not necessarily when it was originally published.
          </div>
        </div>

        <button type="button" className={styles.generateBtn} onClick={handleGenerate} disabled={loading}>
          {loading ? 'Generating…' : 'Generate Report'}
        </button>
      </div>

      {error && <div className={styles.error}>{error}</div>}

      {loading && (
        <div className={styles.loading}>Searching the database and generating your report…</div>
      )}

      {result && !loading && (
        <div className={styles.results}>
          <div className={styles.reportCard}>
            <div className={styles.reportHeader}>
              <span className={styles.reportTitle}>Report</span>
              <button type="button" className={styles.downloadBtn} onClick={handleDownload}>
                ⬇ Download PDF
              </button>
            </div>
            <div className={styles.reportBody}>
              <ReactMarkdown components={{ a: sourceRefRenderer }}>{linkifyReferences(result.summary)}</ReactMarkdown>
            </div>
          </div>

          <div className={styles.eventsHeader}>SOURCES ({result.count})</div>
          <div className={styles.eventsList}>
            {result.events.map((event, index) => {
              const dateLabel = eventDateLabel(event)
              return (
                <div key={event.id} id={`source-${index + 1}`} className={styles.eventCard}>
                  <div className={styles.eventNumber}>#{index + 1}</div>
                  {dateLabel.text && (
                    <div className={`${styles.eventDate} ${dateLabel.isReal ? '' : styles.eventDateScraped}`}>
                      {dateLabel.text}
                    </div>
                  )}
                  <div className={styles.eventTitle}>{event.headline}</div>
                  <div className={styles.eventSnippet}>{event.snippet}</div>
                  <a href={event.url} target="_blank" rel="noopener noreferrer" className={styles.eventLink}>
                    {event.source || 'READ SOURCE'} ↗
                  </a>
                </div>
              )
            })}
            {result.events.length === 0 && (
              <div className={styles.empty}>No matching articles found for this keyword and date range.</div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
