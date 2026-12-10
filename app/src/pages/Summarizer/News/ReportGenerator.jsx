import { useState, useEffect, useRef, useCallback } from 'react'
import ReactMarkdown from 'react-markdown'
import { jsPDF } from 'jspdf'
import styles from './ReportGenerator.module.css'
import TaxonomyPicker from './TaxonomyPicker'
import CountryPicker from './CountryPicker'
import SourcePicker from './SourcePicker'
import { kindLabel, normalizeSelection } from './sources'
import { ENDPOINTS } from './apiConfig'
import { authFetch } from '../../../auth/api'
import DateInput from '../../../components/DateInput'
import { IST_TZ, formatDate as formatDay, formatDateTime, isoDayIn } from '../../../lib/dateFormat'

// A loose check, not the backend's authority -- SendReportRequest validates
// the real format server-side. This only decides when the Send button should
// stop being clickable for an obviously-incomplete typed address.
function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

// The ad-hoc "Send To" field accepts a comma/semicolon-separated batch, not
// just one address -- split, trim, drop empties from trailing separators
// ("a@b.com, "), and dedupe case-insensitively so the same address typed
// twice (or matching an analyst-list pick) doesn't produce two sends.
function parseEmailList(value) {
  const seen = new Set()
  const out = []
  for (const raw of value.split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) {
      seen.add(key)
      out.push(email)
    }
  }
  return out
}

// "Today" as an IST calendar day, whatever zone the page displays times in: the backend reads every date string here as
// an IST day (SUMMARIZER_DAY_TZ, default Asia/Kolkata), so "today" must be the same day it means.
function todayISO() {
  return isoDayIn(new Date(), IST_TZ)
}

// Keeps a default inside the fetched [min_date, max_date] window (so it's
// still a selectable date once the <DateInput type="date"> gets its min/max)
// without ever using max_date itself as the default -- see the date-bounds
// effect below for why.
function clampToBounds(iso, bounds) {
  if (!bounds) return iso
  if (bounds.min_date && iso < bounds.min_date) return bounds.min_date
  if (bounds.max_date && iso > bounds.max_date) return bounds.max_date
  return iso
}

// dateBounds.max_date is a sampling ESTIMATE (fetch_date_bounds draws a
// random subset of articles every call, since there's no indexed date field
// to sort by for the true bound) -- it can land a day or more behind the
// real calendar today just because that day's articles weren't in the
// sample yet. Using it verbatim as the <input max=...> ceiling then made
// today itself unselectable (the browser's native date picker enforces max
// strictly) and silently clamped the default date down to whatever the
// stale estimate said. The real ceiling for what a user may pick is never
// earlier than today, regardless of what the estimate says.
function maxSelectableDate(bounds) {
  const today = todayISO()
  return bounds?.max_date && bounds.max_date > today ? bounds.max_date : today
}

function formatDate(iso) {
  if (!iso) return null
  const date = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso.replace(' ', 'T'))
  if (Number.isNaN(date.getTime())) return null
  return iso.length === 10 ? formatDay(iso) : formatDay(date)
}

// `event.dateline` (when the backend could extract one from the article's own wire-style
// opening, e.g. "New Delhi, July 3 :", or resolve one from GDELT's mention/event tables) is
// the article's real date -- it can be weeks earlier than when our pipeline scraped it.
// `event.published_time` (backend's _resolve_hit_time -- the same GDELT mention/event signals
// dateline itself is resolved from, kept at full clock-time precision) is what the fallback
// shows, in full IST -- never scraped_at, which the backend's own docs call actively
// misleading for a publish decision (a pipeline-ingestion timestamp, not when the article
// actually ran). Labeled differently so it's never presented as if it were the resolved date
// when it isn't.
function eventDateLabel(event) {
  const dateline = formatDate(event.dateline)
  if (dateline) return { text: dateline, isReal: true }
  const publishedIst = event.published_time ? formatDateTime(event.published_time) : null
  return { text: publishedIst ? `Published ${publishedIst}` : null, isReal: false }
}

// A small IST timestamp appended after the primary date label only when dateline was used as
// that label -- i.e. only when eventDateLabel's own published_time fallback did NOT already
// show one. Every article reference should carry an IST timestamp somewhere: dateline has no
// time-of-day to offer, so this is what supplies one even when dateline is the headline date.
function publishedBadge(event) {
  if (!event.dateline) return ''
  const ist = event.published_time ? formatDateTime(event.published_time) : null
  return ist ? ` · published ${ist}` : ''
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

// PDF link targets must be plain ASCII: jsPDF writes a non-ASCII URL (e.g. a Hindi path) as a
// UTF-16 string, which PDF viewers ignore. URL() percent-encodes the path and punycodes the host.
function pdfSafeUrl(url) {
  if (!url) return ''
  try {
    return new URL(url).href
  } catch {
    return encodeURI(url)
  }
}

// The summary is Markdown (headings, **bold**, bullets). jsPDF prints plain text, so render it:
// headings and **bold** spans in bold, "- " bullets as "•", words wrapped by measured width.
function drawMarkdown(doc, markdown, { x, width, y, pageHeight, margin, lineHeight = 14 }) {
  let cursorY = y
  const ensureSpace = needed => {
    if (cursorY + needed > pageHeight - margin) { doc.addPage(); cursorY = margin }
  }
  const drawRich = (text, { size, allBold = false, indent = 0, bullet = false }) => {
    const left = x + indent
    const segments = []
    text.split(/(\*\*[^*]+\*\*)/g).forEach(part => {
      if (!part) return
      const bold = allBold || (part.startsWith('**') && part.endsWith('**'))
      const clean = part.replace(/^\*\*|\*\*$/g, '')
      clean.split(/(\s+)/).forEach(word => { if (word) segments.push({ word, bold }) })
    })
    doc.setFontSize(size)
    let lineX = left
    ensureSpace(lineHeight)
    if (bullet) {
      doc.setFont('helvetica', 'normal')
      doc.text('•', left - 10, cursorY)
    }
    for (const { word, bold } of segments) {
      doc.setFont('helvetica', bold ? 'bold' : 'normal')
      const isSpace = /^\s+$/.test(word)
      const w = doc.getTextWidth(word)
      if (!isSpace && lineX + w > left + (width - indent) && lineX > left) {
        cursorY += lineHeight
        ensureSpace(lineHeight)
        lineX = left
      }
      if (isSpace && lineX === left) continue
      doc.text(word, lineX, cursorY)
      lineX += w
    }
    cursorY += lineHeight
  }
  for (const raw of markdown.split('\n')) {
    const line = raw.trim()
    if (!line) { cursorY += 5; continue }
    const heading = line.match(/^#{1,6}\s+(.*)$/)
    const bullet = line.match(/^[-*•]\s+(.*)$/)
    if (heading) { cursorY += 4; drawRich(heading[1], { size: 12, allBold: true }) }
    else if (/^\*\*[^*]+\*\*:?$/.test(line)) drawRich(line, { size: 11, allBold: true })
    else if (bullet) drawRich(bullet[1], { size: 10.5, indent: 14, bullet: true })
    else drawRich(line, { size: 10.5 })
  }
  doc.setFont('helvetica', 'normal')
  return cursorY
}

function downloadReportAsPdf({ keyword, dateFrom, dateTo, summary, events, alsoCovered, note }) {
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
  const header = [
    `Search: ${keyword}`,
    `Date range: ${formatDay(dateFrom)} to ${formatDay(dateTo)}   |   Generated: ${formatDateTime(new Date())}`,
    ...(note ? [note] : []),
  ]
  for (const line of header.flatMap(h => doc.splitTextToSize(h, maxWidth))) {
    doc.text(line, margin, y)
    y += 13
  }
  y += 11
  doc.setTextColor(0)

  doc.setFont('helvetica', 'bold')
  doc.setFontSize(13)
  ensureSpace(20)
  doc.text('Summary', margin, y)
  y += 18

  y = drawMarkdown(doc, summary, { x: margin, width: maxWidth, y, pageHeight, margin })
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
    doc.text(`${event.source || 'unknown source'}${kindLabel(event.source_kind) ? ` [${kindLabel(event.source_kind)}]` : ''} — ${dateLabel.text ? dateLabel.text.toLowerCase() : 'unknown date'}`, margin, y)
    y += 12

    doc.setTextColor(37, 99, 235)
    ensureSpace(12)
    const urlLines = doc.splitTextToSize(event.url, maxWidth)
    for (const line of urlLines) {
      ensureSpace(12)
      doc.textWithLink(line, margin, y, { url: pdfSafeUrl(event.url) })
      y += 12
    }
    doc.setTextColor(0)
    y += 8
  })

  // The rest of the articles the summary covers (#N continues from the Sources above), one
  // compact, clickable line each -- this list can run to hundreds.
  if (alsoCovered && alsoCovered.length > 0) {
    doc.addPage()
    y = margin
    doc.setFont('helvetica', 'bold')
    doc.setFontSize(13)
    doc.setTextColor(0)
    doc.text(`Also covered by the summary (#${events.length + 1}–#${events.length + alsoCovered.length})`, margin, y)
    y += 18
    doc.setFontSize(9)
    doc.setFont('helvetica', 'normal')
    alsoCovered.forEach((source, offset) => {
      const label = `#${events.length + offset + 1}  ${source.headline || source.url}${source.source ? `  (${source.source}${kindLabel(source.source_kind) ? ` · ${kindLabel(source.source_kind)}` : ''})` : ''}`
      const lines = doc.splitTextToSize(label, maxWidth)
      const target = pdfSafeUrl(source.url)
      doc.setTextColor(37, 99, 235)
      for (const line of lines) {
        ensureSpace(12)
        if (target) doc.textWithLink(line, margin, y, { url: target })
        else doc.text(line, margin, y)
        y += 12
      }
    })
    doc.setTextColor(0)
  }

  const safeKeyword = keyword.replace(/[^a-z0-9]+/gi, '-').toLowerCase() || 'report'
  doc.save(`event-summary-${safeKeyword}.pdf`)
}

// Id the server registers the run under so Cancel can stop it. crypto.randomUUID exists only in
// secure contexts (https/localhost); the platform is also served over plain http on the LAN.
function newRequestId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID()
  const bytes = window.crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

export default function Summarizer() {
  const [dateBounds, setDateBounds] = useState(null)
  const [keyword, setKeyword] = useState('')
  const [depth, setDepth] = useState('summary')
  const [dateMode, setDateMode] = useState('single')
  const [singleDate, setSingleDate] = useState(todayISO)
  const [rangeFrom, setRangeFrom] = useState(todayISO)
  const [rangeTo, setRangeTo] = useState(todayISO)
  // A ref, not state: the date-bounds fetch below runs once on mount and only
  // reads this when the response lands, so it needs whatever the latest value
  // is at that moment rather than the value captured when the effect ran.
  const dateTouchedRef = useRef(false)
  const [loading, setLoading] = useState(false)
  // Guards against a second request while one is running -- the Enter key bypassed the
  // disabled button, and whichever response landed last overwrote the result.
  const inFlightRef = useRef(false)
  // Cancel: the browser request is aborted AND the server is told to stop (POST
  // /summarize/{request_id}/cancel), so a cancelled run stops searching instead of finishing
  // unseen. The server also cancels when the client disconnects.
  const requestControllerRef = useRef(null)
  const requestIdRef = useRef(null)
  const userCancelledRef = useRef(false)
  const [startedAt, setStartedAt] = useState(null)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const [lastQuery, setLastQuery] = useState(null)
  const [taxonomyCodes, setTaxonomyCodes] = useState([])
  const [countries, setCountries] = useState([])
  const [sources, setSources] = useState(['all'])   // News source filter: ['all'] or a subset of gdelt / satp / trusted
  const [analysts, setAnalysts] = useState([])
  const [recipient, setRecipient] = useState('')
  const [useTempEmail, setUseTempEmail] = useState(false)
  const [sending, setSending] = useState(false)
  const [sendMessage, setSendMessage] = useState(null)

  useEffect(() => {
    let cancelled = false
    authFetch(ENDPOINTS.newsDateBounds)
      .then(data => {
        if (cancelled || !data) return
        setDateBounds(data)
        // The default is always today, only nudged into the fetched window
        // if today falls outside it (min_date only -- see maxSelectableDate
        // for why max_date never pulls it backward), and only if the user
        // hasn't already picked a date before this response arrived.
        if (!dateTouchedRef.current) {
          const clamped = clampToBounds(todayISO(), { ...data, max_date: maxSelectableDate(data) })
          setSingleDate(clamped)
          setRangeFrom(clamped)
          setRangeTo(clamped)
        }
      })
      .catch(err => console.error('Failed to fetch date bounds:', err))

    authFetch(ENDPOINTS.alertUsers)
      .then(data => { if (!cancelled) setAnalysts(((data && data.users) || []).filter(u => u.email)) })
      .catch(err => console.error('Failed to load analyst roster:', err))

    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    if (!startedAt) return undefined
    const timer = window.setInterval(() => setElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000)), 1000)
    return () => window.clearInterval(timer)
  }, [startedAt])

  const cancelActiveRequest = useCallback(() => {
    const id = requestIdRef.current
    requestIdRef.current = null
    requestControllerRef.current?.abort()
    requestControllerRef.current = null
    if (id) authFetch(ENDPOINTS.newsSummarizeCancel(id), { method: 'POST' }).catch(() => {})
  }, [])

  // Leaving the page stops a running report too.
  useEffect(() => cancelActiveRequest, [cancelActiveRequest])

  const handleCancel = () => {
    userCancelledRef.current = true
    cancelActiveRequest()
  }

  const handleGenerate = async () => {
    if (inFlightRef.current) return
    const trimmed = keyword.trim()
    if (!trimmed && !taxonomyCodes.length) {
      setError('Enter a keyword or select a taxonomy topic.')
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

    inFlightRef.current = true
    const controller = new AbortController()
    const requestId = newRequestId()
    requestControllerRef.current = controller
    requestIdRef.current = requestId
    userCancelledRef.current = false
    setStartedAt(Date.now())
    setElapsedSeconds(0)
    setLoading(true)
    setError(null)
    setResult(null)
    setSendMessage(null)
    try {
      const data = await authFetch(ENDPOINTS.newsSummarize, {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({
          keyword: trimmed,
          taxonomy_codes: taxonomyCodes,
          countries,
          sources: normalizeSelection(sources),
          date_from: dateFrom,
          date_to: dateTo,
          limit: depth === 'report' ? 30 : 20,
          depth,
          request_id: requestId,
        }),
      })
      setResult(data)
      // Label for the PDF / emailed report: the keywords and/or the selected taxonomy codes.
      const label = [trimmed, taxonomyCodes.length ? `Taxonomy: ${taxonomyCodes.join(', ')}` : '']
        .filter(Boolean).join(' + ') + (countries.length ? ` — Countries: ${countries.join(', ')}` : '')
      setLastQuery({ keyword: data.query_label || label, dateFrom, dateTo })
    } catch (err) {
      if (controller.signal.aborted) {
        setError(userCancelledRef.current ? 'Report generation cancelled.' : null)
        return
      }
      console.error('Failed to generate report:', err)
      setError(err.message || 'Report generation failed.')
    } finally {
      inFlightRef.current = false
      setLoading(false)
      setStartedAt(null)
      if (requestControllerRef.current === controller) requestControllerRef.current = null
      if (requestIdRef.current === requestId) requestIdRef.current = null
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
      alsoCovered: (result.summary_sources || []).slice(result.events.length),
      note: result.taxonomy_truncated
        ? 'Note: many taxonomy sub-topics were selected; only the first ones (in taxonomy order) were searched.'
        : '',
    })
  }

  const handleSendReport = async () => {
    // The analyst-list <select> only ever holds one address; the temp-email
    // field can hold a comma/semicolon-separated batch -- parseEmailList
    // handles both (a single address parses to a one-item list).
    const recipients = useTempEmail ? parseEmailList(recipient) : (recipient ? [recipient] : [])
    if (!result || !lastQuery || !recipients.length) return
    setSending(true)
    setSendMessage(null)
    try {
      await authFetch(ENDPOINTS.sendReport, {
        method: 'POST',
        body: JSON.stringify({
          to_emails: recipients,
          keyword: lastQuery.keyword,
          date_from: lastQuery.dateFrom,
          date_to: lastQuery.dateTo,
          summary: result.summary,
          events: result.events,
          summary_sources: result.summary_sources || [],
        }),
      })
      const labels = recipients.map(email => analysts.find(a => a.email === email)?.name || email)
      setSendMessage({ kind: 'success', text: `Sent to ${labels.join(', ')}.` })
    } catch (err) {
      console.error('Failed to send report:', err)
      setSendMessage({ kind: 'error', text: err.message || 'Failed to send report.' })
    } finally {
      setSending(false)
    }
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
        <div className={styles.controlsRow}>
          <div className={styles.controlGroup}>
            <label className={styles.label}>Keyword (optional when a taxonomy topic is selected)</label>
            <input
              className={styles.input}
              type="text"
              placeholder="e.g. Myanmar, port project, election"
              value={keyword}
              onChange={e => setKeyword(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && handleGenerate()}
            />
            <div className={styles.hint}>
              Comma-separate multiple keywords (e.g. "India, China, Pakistan") to search each one
              individually — results from every keyword are merged, not treated as one combined phrase.
            </div>
          </div>

          <div className={styles.controlGroup}>
            <label className={styles.label}>Depth</label>
            <div className={styles.toggleGroup}>
              <button
                type="button"
                className={`${styles.modeBtn} ${depth === 'summary' ? styles.modeBtnActive : ''}`}
                onClick={() => setDepth('summary')}
              >
                Summary
              </button>
              <button
                type="button"
                className={`${styles.modeBtn} ${depth === 'report' ? styles.modeBtnActive : ''}`}
                onClick={() => setDepth('report')}
              >
                Report
              </button>
            </div>
          </div>

          <div className={styles.controlGroup}>
            <label className={styles.label}>Date</label>
            <div className={styles.toggleGroup}>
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
              <DateInput
                className={styles.input}
                type="date"
                value={singleDate}
                min={dateBounds?.min_date}
                max={maxSelectableDate(dateBounds)}
                onChange={e => { dateTouchedRef.current = true; setSingleDate(e.target.value) }}
              />
            ) : (
              <div className={styles.dateRangeRow}>
                <DateInput
                  className={styles.input}
                  type="date"
                  value={rangeFrom}
                  min={dateBounds?.min_date}
                  max={maxSelectableDate(dateBounds)}
                  onChange={e => { dateTouchedRef.current = true; setRangeFrom(e.target.value) }}
                />
                <span className={styles.rangeSep}>to</span>
                <DateInput
                  className={styles.input}
                  type="date"
                  value={rangeTo}
                  min={dateBounds?.min_date}
                  max={maxSelectableDate(dateBounds)}
                  onChange={e => { dateTouchedRef.current = true; setRangeTo(e.target.value) }}
                />
              </div>
            )}
          </div>

          <div className={`${styles.controlGroup} ${styles.buttonGroup}`}>
            <label className={`${styles.label} ${styles.invisible}`} aria-hidden="true">Generate</label>
            <button type="button" className={styles.generateBtn} onClick={handleGenerate} disabled={loading}>
              {loading ? 'Generating…' : 'Generate Report'}
            </button>
            {loading && (
              <div className={styles.runStatus}>
                <span className={styles.elapsed} role="status">
                  Elapsed {Math.floor(elapsedSeconds / 60)}:{String(elapsedSeconds % 60).padStart(2, '0')}
                </span>
                <button type="button" className={styles.cancelBtn} onClick={handleCancel}>Cancel</button>
              </div>
            )}
          </div>
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Country (optional)</label>
          <CountryPicker value={countries} onChange={setCountries} disabled={loading} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Source (optional)</label>
          <SourcePicker value={sources} onChange={setSources} disabled={loading} countries={countries} />
        </div>

        <div className={styles.controlGroup}>
          <label className={styles.label}>Taxonomy — Domain / Topic / Category / Sub-Topic (optional)</label>
          <TaxonomyPicker value={taxonomyCodes} onChange={setTaxonomyCodes} disabled={loading} />
        </div>

        <div className={styles.hint}>
          Date reflects when an article was originally published, not when it was scraped into the database -- an article can be ingested weeks after its publish date.
        </div>
      </div>

      {error && <div className={styles.error}>{error}</div>}

      {loading && (
        <div className={styles.loading}>
          Searching every relevant article for the date window and writing a summary over all of
          them — this can take a minute or more…
        </div>
      )}

      {result && !loading && (
        <div className={styles.results}>
          {result.taxonomy_truncated && (
            <div className={styles.hint}>
              Many taxonomy sub-topics were selected — only the first ones (in taxonomy order) were searched.
            </div>
          )}
          <div className={styles.reportCard}>
            <div className={styles.reportHeader}>
              <span className={styles.reportTitle}>Report</span>
              <div className={styles.reportActions}>
                <button type="button" className={styles.downloadBtn} onClick={handleDownload}>
                  ⬇ Download PDF
                </button>
              </div>
            </div>

            <div className={styles.sendRow}>
              <div className={styles.sendRowField}>
                <div className={styles.sendToHeader}>
                  <label className={styles.label} htmlFor="summarizer-send-to">Send To</label>
                  <button
                    type="button"
                    className={styles.tempEmailToggle}
                    onClick={() => {
                      setUseTempEmail(v => !v)
                      setRecipient('')
                      setSendMessage(null)
                    }}
                  >
                    {useTempEmail ? '✕ Use analyst list' : '+ Temporary email'}
                  </button>
                </div>
                {useTempEmail ? (
                  <input
                    id="summarizer-send-to"
                    className={styles.input}
                    type="email"
                    multiple
                    placeholder="name@example.com, another@example.com"
                    value={recipient}
                    onChange={e => { setRecipient(e.target.value); setSendMessage(null) }}
                  />
                ) : (
                  <select
                    id="summarizer-send-to"
                    className={styles.recipientSelect}
                    value={recipient}
                    onChange={e => { setRecipient(e.target.value); setSendMessage(null) }}
                  >
                    <option value="">
                      {analysts.length ? 'select a user…' : 'loading analysts…'}
                    </option>
                    {analysts.map(a => (
                      <option key={a.id} value={a.email}>{a.name} ({a.email})</option>
                    ))}
                  </select>
                )}
                {useTempEmail && (
                  <div className={styles.tempEmailHint}>
                    Comma-separate multiple addresses. Used once for this send only — not saved to the analyst list or the database.
                  </div>
                )}
              </div>
              <button
                type="button"
                className={styles.sendBtn}
                onClick={handleSendReport}
                disabled={
                  !recipient || sending ||
                  // Every comma/semicolon-separated entry has to look like an
                  // email, not just the first -- a good address followed by a
                  // typo'd one should still block Send rather than silently
                  // drop the bad one.
                  (useTempEmail && parseEmailList(recipient).some(email => !looksLikeEmail(email))) ||
                  (useTempEmail && !parseEmailList(recipient).length)
                }
              >
                {sending ? 'Sending…' : '✉ Send'}
              </button>
            </div>
            {sendMessage && (
              <div className={sendMessage.kind === 'error' ? styles.sendError : styles.sendSuccess}>
                {sendMessage.text}
              </div>
            )}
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
                      {dateLabel.text}{publishedBadge(event)}
                    </div>
                  )}
                  <div className={styles.eventTitle}>{event.headline}</div>
                  <div className={styles.eventSnippet}>{event.snippet}</div>
                  <a href={event.url} target="_blank" rel="noopener noreferrer" className={styles.eventLink}>
                    {event.source || 'READ SOURCE'} ↗
                  </a>
                  {kindLabel(event.source_kind) && (
                    <span className={styles.kindBadge} data-kind={event.source_kind}>{kindLabel(event.source_kind)}</span>
                  )}
                </div>
              )
            })}
            {result.events.length === 0 && (
              <div className={styles.empty}>No matching articles found for this keyword and date range.</div>
            )}
          </div>

          {(result.summary_sources || []).length > result.events.length && (
            <div className={styles.allSourcesSection}>
              <div className={styles.allSourcesToggle}>
                ALSO COVERED BY THE SUMMARY (#{result.events.length + 1}–#{result.summary_sources.length})
                {!result.all_sources_complete && (
                  <span className={styles.allSourcesPartialNote}>
                    — too many matches to relevance-check them all (or the range is over 7 days);
                    the most relevant ones were checked and summarized
                  </span>
                )}
              </div>
              {/* Always rendered (not collapsed): the summary's "#N" links scroll to these rows. */}
              <div className={styles.allSourcesList}>
                {result.summary_sources.slice(result.events.length).map((source, offset) => {
                  const number = result.events.length + offset + 1
                  return (
                    <div key={source.id || source.url} id={`source-${number}`} className={styles.allSourcesRow}>
                      <span className={styles.allSourcesIndex}>#{number}</span>
                      <a href={source.url} target="_blank" rel="noopener noreferrer" className={styles.allSourcesLink}>
                        {source.headline || source.url}
                      </a>
                      {source.source && <span className={styles.allSourcesDomain}>{source.source}</span>}
                      {kindLabel(source.source_kind) && (
                        <span className={styles.kindBadge} data-kind={source.source_kind}>{kindLabel(source.source_kind)}</span>
                      )}
                      {source.published_time && (
                        <span className={styles.allSourcesDomain}>{formatDateTime(source.published_time)}</span>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
