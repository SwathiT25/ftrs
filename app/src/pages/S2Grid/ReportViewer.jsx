import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { isAbort, s2Get, s2Query } from './api'
import { formatDateTime } from '../../lib/dateFormat'
import { configRows, countLabel, linkCitations, refMeta, sourceLabel } from './lib/reportViewer'
import styles from './S2Grid.module.css'

/**
 * Side panel for one Report Generator alert: the whole summary (citations are links), then the references it was written
 * from, then what the alert watches. It scrolls on its own, sits beside the notification centre, and closes with Esc.
 */
export default function ReportViewer({ endpoint, source, runId, name, onClose }) {
  const [state, setState] = useState({ status: 'loading', run: null })
  const bodyRef = useRef(null)

  useEffect(() => {
    const ctl = new AbortController()
    setState({ status: 'loading', run: null })
    s2Get(`${endpoint}${s2Query({ source, id: runId })}`, { signal: ctl.signal })
      .then(r => setState({ status: 'done', run: r.run }))
      .catch(err => { if (!isAbort(err)) setState({ status: 'error', run: null }) })
    return () => ctl.abort()
  }, [endpoint, source, runId])

  useEffect(() => {
    const onKey = e => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const { run } = state
  const jump = id => {
    const el = bodyRef.current?.querySelector(`#${id}`)
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.dataset.flash = 'on'
    window.setTimeout(() => { el.dataset.flash = 'off' }, 1400)
  }
  const refs = run?.references || []
  const rows = configRows(run?.config)

  return (
    <aside className={styles.reportViewer} role="dialog" aria-label="Report alert" data-testid="report-viewer">
      <header className={styles.viewerHead}>
        <div className={styles.viewerTitles}>
          <strong>{run?.name || name || 'Report alert'}</strong>
          <span>
            <i className={styles.viewerKind} data-source={source}>{sourceLabel(source)} report</i>
            {run && <> · {countLabel(source, run.count)}</>}
            {run?.status === 'partial' && <> · partly delivered</>}
          </span>
        </div>
        <button type="button" className={styles.alertPopupClose} onClick={onClose} aria-label="Close report alert">×</button>
      </header>

      {state.status === 'loading' && <p className={styles.viewerNote}>Loading the report…</p>}
      {state.status === 'error' && <p className={styles.viewerNote} role="alert">Could not load this report. It may have been removed, or the service is busy. Try again in a moment.</p>}

      {run && (
        <div className={styles.viewerBody} ref={bodyRef} data-testid="report-viewer-body">
          <p className={styles.viewerMeta}>
            Alert time {formatDateTime(run.run_at)}
            {run.window_start && run.window_end && <><br />Covers {formatDateTime(run.window_start)} → {formatDateTime(run.window_end)}</>}
          </p>
          <nav className={styles.viewerJump} aria-label="Sections">
            <button type="button" onClick={() => jump('rv-summary')}>Summary</button>
            <button type="button" onClick={() => jump('rv-refs')}>References ({refs.length})</button>
            {rows.length > 0 && <button type="button" onClick={() => jump('rv-config')}>What it watches</button>}
          </nav>

          <section id="rv-summary" className={styles.viewerSection}>
            <h4>Summary</h4>
            {run.summary
              ? (
                <div className={styles.reportMd} data-testid="report-summary">
                  <ReactMarkdown
                    components={{
                      a: ({ href, children }) => (href && href.startsWith('#ref-')
                        ? <a href={href} className={styles.citation} onClick={e => { e.preventDefault(); jump(href.slice(1)) }}>{children}</a>
                        : <a href={href} target="_blank" rel="noreferrer">{children}</a>),
                    }}
                  >
                    {linkCitations(run.summary)}
                  </ReactMarkdown>
                </div>
              )
              : <p className={styles.viewerNote}>This alert has no summary text.</p>}
          </section>

          <section id="rv-refs" className={styles.viewerSection}>
            <h4>References ({refs.length})</h4>
            {refs.length === 0 && <p className={styles.viewerNote}>No references were stored for this alert.</p>}
            <ol className={styles.refList}>
              {refs.map((r, i) => (
                <li key={`${r.url}-${i}`} id={`ref-${i + 1}`} data-flash="off" data-testid="report-ref">
                  <span className={styles.refNo}>{i + 1}</span>
                  <div>
                    {r.url
                      ? <a href={r.url} target="_blank" rel="noreferrer" className={styles.refTitle}>{r.headline || r.url}</a>
                      : <span className={styles.refTitle}>{r.headline}</span>}
                    <div className={styles.refMeta}>{refMeta(r)}{r.published_at ? ` · ${formatDateTime(r.published_at)}` : ''}</div>
                  </div>
                </li>
              ))}
            </ol>
          </section>

          {rows.length > 0 && (
            <section id="rv-config" className={styles.viewerSection}>
              <h4>What this alert watches</h4>
              <dl className={styles.viewerConfig}>
                {rows.map(r => <div key={r.label}><dt>{r.label}</dt><dd>{r.value}</dd></div>)}
              </dl>
            </section>
          )}
        </div>
      )}
    </aside>
  )
}
