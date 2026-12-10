import { useCallback, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { jsPDF } from 'jspdf'
import styles from './SocialReportGenerator.module.css'
import PlatformHandlePicker from './PlatformHandlePicker'
import { ENDPOINTS } from './socialApiConfig'
import { authFetch } from '../../../auth/api'
import DateInput from '../../../components/DateInput'
import { IST_TZ, formatDate as formatDay, formatDateTime, isoDayIn } from '../../../lib/dateFormat'

/*
 * Social Media Insights Report Generator, laid out and styled to match the reference deployment
 * (http://10.10.116.215:8085/) this was ported from: one "Keywords & Handles" field (the backend
 * already splits @-prefixed comma items into handles vs. plain keyword text -- see
 * services/summarizer_service.py -- so typing "@anshu217, nepal floods" needs no client-side
 * parsing), a flat Platforms checkbox grid, and always-visible Start/End date fields rather than
 * a Single/Range toggle. Styled on S2Grid's filter-rail conventions
 * (PlatformHandlePicker.module.css's own header has the specifics), not ReportGenerator.module.css's
 * mono-heavy look the first version of this page carried over from the News side.
 */

function looksLikeEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.trim())
}

function parseEmailList(value) {
  const seen = new Set()
  const out = []
  for (const raw of value.split(/[,;]+/)) {
    const email = raw.trim()
    if (!email) continue
    const key = email.toLowerCase()
    if (!seen.has(key)) { seen.add(key); out.push(email) }
  }
  return out
}

function todayISO() {
  return isoDayIn(new Date(), IST_TZ)
}

// The LLM cites sources as "#3" / "[#3]" / "(see [#3])" -- turn every "#N" into a markdown link
// to that source card's anchor.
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

function pdfSafeUrl(url) {
  if (!url) return ''
  try { return new URL(url).href } catch { return encodeURI(url) }
}

// Markdown-to-PDF text layout -- generic, not News-specific: headings/**bold**/bullets only.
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

function downloadReportAsPdf({ keyword, dateFrom, dateTo, summary, sources }) {
  const doc = new jsPDF({ unit: 'pt', format: 'a4' })
  const pageWidth = doc.internal.pageSize.getWidth()
  const pageHeight = doc.internal.pageSize.getHeight()
  const margin = 48
  const maxWidth = pageWidth - margin * 2
  let y = margin

  const ensureSpace = (needed) => {
    if (y + needed > pageHeight - margin) { doc.addPage(); y = margin }
  }

  doc.setFont('helvetica', 'bold')
  doc.setFontSize(18)
  doc.text('Social Media Event Summary Report', margin, y)
  y += 22

  doc.setFont('helvetica', 'normal')
  doc.setFontSize(10)
  doc.setTextColor(90)
  const header = [
    `Search: ${keyword}`,
    `Date range: ${formatDay(dateFrom)} to ${formatDay(dateTo)}   |   Generated: ${formatDateTime(new Date())}`,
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
  doc.text(`Sources (${sources.length})`, margin, y)
  y += 18

  sources.forEach((s, index) => {
    ensureSpace(40)
    doc.setFont('helvetica', 'bold')
    doc.setFontSize(10.5)
    const headlineLines = doc.splitTextToSize(`${index + 1}. @${s.author} (${(s.platform || '').toUpperCase()})`, maxWidth)
    for (const line of headlineLines) {
      ensureSpace(14)
      doc.text(line, margin, y)
      y += 14
    }

    doc.setFont('helvetica', 'normal')
    doc.setFontSize(9)
    doc.setTextColor(90)
    ensureSpace(12)
    doc.text(s.date ? s.date : 'unknown date', margin, y)
    y += 12
    if (s.snippet) {
      for (const line of doc.splitTextToSize(s.snippet, maxWidth)) {
        ensureSpace(12)
        doc.text(line, margin, y)
        y += 12
      }
    }

    if (s.url) {
      doc.setTextColor(37, 99, 235)
      ensureSpace(12)
      for (const line of doc.splitTextToSize(s.url, maxWidth)) {
        ensureSpace(12)
        doc.textWithLink(line, margin, y, { url: pdfSafeUrl(s.url) })
        y += 12
      }
    }
    doc.setTextColor(0)
    y += 8
  })

  const safeKeyword = keyword.replace(/[^a-z0-9]+/gi, '-').toLowerCase() || 'report'
  doc.save(`social-event-summary-${safeKeyword}.pdf`)
}

export default function SocialReportGenerator() {
  const [keyword, setKeyword] = useState('')
  const [depth, setDepth] = useState('summary')
  const [startDate, setStartDate] = useState(todayISO)
  const [endDate, setEndDate] = useState(todayISO)
  const [channels, setChannels] = useState([])
  const [handles, setHandles] = useState([])
  const [loading, setLoading] = useState(false)
  const [startedAt, setStartedAt] = useState(null)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const [lastQuery, setLastQuery] = useState(null)
  const [analysts, setAnalysts] = useState([])
  const [recipient, setRecipient] = useState('')
  const [useTempEmail, setUseTempEmail] = useState(false)
  const [sending, setSending] = useState(false)
  const [sendMessage, setSendMessage] = useState(null)

  const requestControllerRef = useRef(null)
  const userCancelledRef = useRef(false)
  const inFlightRef = useRef(false)

  useEffect(() => {
    let cancelled = false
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
    requestControllerRef.current?.abort()
    requestControllerRef.current = null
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
    if (!trimmed && !handles.length) {
      setError('Enter keywords/@handles, or pick a handle from "Browse saved handles".')
      return
    }
    if (!startDate || !endDate) { setError('Pick a start and end date.'); return }
    if (startDate > endDate) { setError('Start date must not be after the end date.'); return }

    inFlightRef.current = true
    const controller = new AbortController()
    requestControllerRef.current = controller
    userCancelledRef.current = false
    setStartedAt(Date.now())
    setElapsedSeconds(0)
    setLoading(true)
    setError(null)
    setResult(null)
    setSendMessage(null)
    try {
      const data = await authFetch(ENDPOINTS.generateReport, {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({
          keyword: trimmed,
          start_date: startDate,
          end_date: endDate,
          handles,
          channels,
          limit: depth === 'report' ? 30 : 20,
          depth,
        }),
      })
      setResult(data)
      const label = [trimmed, handles.length ? `+ ${handles.map(h => `@${h}`).join(', ')}` : ''].filter(Boolean).join(' ')
      setLastQuery({ keyword: label || 'Social Media Analysis', dateFrom: startDate, dateTo: endDate })
    } catch (err) {
      if (controller.signal.aborted) {
        setError(userCancelledRef.current ? 'Report generation cancelled.' : null)
        return
      }
      console.error('Failed to generate social report:', err)
      setError(err.message || 'Report generation failed.')
    } finally {
      inFlightRef.current = false
      setLoading(false)
      setStartedAt(null)
      if (requestControllerRef.current === controller) requestControllerRef.current = null
    }
  }

  const handleDownload = () => {
    if (!result || !lastQuery) return
    downloadReportAsPdf({
      keyword: lastQuery.keyword,
      dateFrom: lastQuery.dateFrom,
      dateTo: lastQuery.dateTo,
      summary: result.summary,
      sources: result.all_sources || [],
    })
  }

  const handleSendReport = async () => {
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
          events: [],
          all_sources: result.all_sources || [],
        }),
      })
      const labels = recipients.map(email => analysts.find(a => a.email === email)?.name || email)
      setSendMessage({ kind: 'success', text: `Sent to ${labels.join(', ')}.` })
    } catch (err) {
      console.error('Failed to send social report:', err)
      setSendMessage({ kind: 'error', text: err.message || 'Failed to send report.' })
    } finally {
      setSending(false)
    }
  }

  const sources = result?.all_sources || []

  return (
    <div className={styles.root}>
      <div className={styles.header}>
        <div className={styles.title}>EVENT SUMMARIZER</div>
        <div className={styles.subtitle}>Keywords and handles search across scraped posts, summarized into a report</div>
      </div>

      <div className={styles.panel}>
        <div className={styles.topRow}>
          <div className={styles.leftCol}>
            <div className={styles.fieldRow}>
              <div className={styles.field}>
                <label className={styles.label}>Keywords &amp; Handles</label>
                <input
                  className={styles.input}
                  type="text"
                  placeholder="@anshu217, @mfa_china, nepal floods"
                  value={keyword}
                  onChange={e => setKeyword(e.target.value)}
                  onKeyDown={e => e.key === 'Enter' && handleGenerate()}
                />
                <div className={styles.hint}>
                  Comma-separate multiple items. Prefix handles with @ (e.g. "@anshu217"). Everything else is treated as a keyword.
                </div>
              </div>
              <div className={styles.depthField}>
                <label className={styles.label}>Depth</label>
                <div className={styles.toggleGroup}>
                  <button type="button" className={`${styles.modeBtn} ${depth === 'summary' ? styles.modeBtnActive : ''}`} onClick={() => setDepth('summary')}>Summary</button>
                  <button type="button" className={`${styles.modeBtn} ${depth === 'report' ? styles.modeBtnActive : ''}`} onClick={() => setDepth('report')}>Report</button>
                </div>
              </div>
            </div>

            <div className={styles.bottomRow}>
              <div className={styles.dateField}>
                <label className={styles.label}>Start date</label>
                <DateInput className={styles.input} type="date" value={startDate} max={todayISO()} onChange={e => setStartDate(e.target.value)} />
              </div>
              <div className={styles.dateField}>
                <label className={styles.label}>End date</label>
                <DateInput className={styles.input} type="date" value={endDate} max={todayISO()} onChange={e => setEndDate(e.target.value)} />
              </div>
              <div className={styles.buttonGroup}>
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
          </div>

          <div className={styles.platformsCol}>
            <PlatformHandlePicker channels={channels} onChannelsChange={setChannels} handles={handles} onHandlesChange={setHandles} disabled={loading} />
          </div>
        </div>
      </div>

      {error && <div className={styles.error}>{error}</div>}

      {loading && (
        <div className={styles.loading}>
          Searching every relevant post for the date window and writing a summary over all of them — this can take a minute or more…
        </div>
      )}

      {result && !loading && (
        <div className={styles.results}>
          <div className={styles.reportCard}>
            <div className={styles.reportHeader}>
              <span className={styles.reportTitle}>Report</span>
              <div className={styles.reportActions}>
                <button type="button" className={styles.downloadBtn} onClick={handleDownload}>⬇ Download PDF</button>
              </div>
            </div>

            <div className={styles.sendRow}>
              <div className={styles.sendRowField}>
                <div className={styles.sendToHeader}>
                  <label className={styles.label} htmlFor="social-summarizer-send-to">Send To</label>
                  <button
                    type="button"
                    className={styles.tempEmailToggle}
                    onClick={() => { setUseTempEmail(v => !v); setRecipient(''); setSendMessage(null) }}
                  >
                    {useTempEmail ? '✕ Use analyst list' : '+ Temporary email'}
                  </button>
                </div>
                {useTempEmail ? (
                  <input
                    id="social-summarizer-send-to"
                    className={styles.input}
                    type="email"
                    multiple
                    placeholder="name@example.com, another@example.com"
                    value={recipient}
                    onChange={e => { setRecipient(e.target.value); setSendMessage(null) }}
                  />
                ) : (
                  <select
                    id="social-summarizer-send-to"
                    className={styles.input}
                    value={recipient}
                    onChange={e => { setRecipient(e.target.value); setSendMessage(null) }}
                  >
                    <option value="">{analysts.length ? 'select a user…' : 'loading analysts…'}</option>
                    {analysts.map(a => <option key={a.id} value={a.email}>{a.name} ({a.email})</option>)}
                  </select>
                )}
                {useTempEmail && (
                  <div className={styles.hint}>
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
                  (useTempEmail && parseEmailList(recipient).some(email => !looksLikeEmail(email))) ||
                  (useTempEmail && !parseEmailList(recipient).length)
                }
              >
                {sending ? 'Sending…' : '✉ Send'}
              </button>
            </div>
            {sendMessage && (
              <div className={sendMessage.kind === 'error' ? styles.sendError : styles.sendSuccess}>{sendMessage.text}</div>
            )}
            <div className={styles.reportBody}>
              <ReactMarkdown components={{ a: sourceRefRenderer }}>{linkifyReferences(result.summary)}</ReactMarkdown>
            </div>
          </div>

          <div className={styles.eventsHeader}>Sources ({result.count})</div>
          <div className={styles.eventsList}>
            {sources.map((s, index) => (
              <div key={`${s.platform}-${s.author}-${index}`} id={`source-${index + 1}`} className={styles.eventCard}>
                <div className={styles.eventNumber}>#{index + 1}</div>
                <div className={styles.eventDate}>{s.date || 'unknown date'} · {(s.platform || '').toUpperCase()}</div>
                <div className={styles.eventTitle}>@{s.author}</div>
                <div className={styles.eventSnippet}>{s.snippet}</div>
                {s.url && (
                  <a href={s.url} target="_blank" rel="noopener noreferrer" className={styles.eventLink}>
                    {(s.platform || 'READ SOURCE').toUpperCase()} ↗
                  </a>
                )}
              </div>
            ))}
            {sources.length === 0 && (
              <div className={styles.empty}>No matching social media posts found for this search and date range.</div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
