import { useEffect, useState } from 'react'
import { translate, translatorHealth } from './api'
import { matchLangCodeFromDisplay, normalizeDetectedLangCode, SOURCE_LANGUAGES } from './languages'
import styles from './Translator.module.css'

const HISTORY_KEY = 'translator_history'
const HISTORY_LIMIT = 30

function loadHistory() {
  try {
    const saved = localStorage.getItem(HISTORY_KEY)
    return saved ? JSON.parse(saved) : []
  } catch {
    return []
  }
}

/**
 * initialText/initialLang: set by the Posts Feed's "Translate" button
 * (Translator.jsx owns that cross-tab handoff). onConsumedInitial clears it
 * once applied, so switching tabs again doesn't re-trigger the same load.
 */
export default function LiveTranslator({ initialText = '', initialLang = '', onConsumedInitial }) {
  const [text, setText] = useState('')
  const [sourceLang, setSourceLang] = useState('auto')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const [copied, setCopied] = useState(false)
  const [health, setHealth] = useState(null)
  const [history, setHistory] = useState(loadHistory)

  useEffect(() => {
    if (!initialText) return
    setText(initialText)
    setResult(null)
    setError('')
    const matched = matchLangCodeFromDisplay(initialLang)
    setSourceLang(matched || 'auto')
    onConsumedInitial?.()
  }, [initialText, initialLang, onConsumedInitial])

  useEffect(() => {
    try {
      localStorage.setItem(HISTORY_KEY, JSON.stringify(history.slice(0, HISTORY_LIMIT)))
    } catch {
      // Ignore quota errors -- history is a convenience, not durable state.
    }
  }, [history])

  useEffect(() => {
    let cancelled = false
    const check = () => {
      translatorHealth()
        .then((data) => { if (!cancelled) setHealth(data) })
        .catch(() => { if (!cancelled) setHealth({ status: 'unreachable', models: {} }) })
    }
    check()
    const id = setInterval(check, 20000)
    return () => { cancelled = true; clearInterval(id) }
  }, [])

  const handleTranslate = async () => {
    if (!text.trim() || loading) return
    setLoading(true)
    setError('')
    try {
      const data = await translate({ text: text.trim(), sourceLang })
      setResult(data)
      if (sourceLang === 'auto') {
        const detected = normalizeDetectedLangCode(data?.detected_language)
        if (detected) setSourceLang(detected)
      }
      setHistory((prev) => [
        { id: Date.now(), input: text.trim(), ...data },
        ...prev.filter((item) => item.input !== text.trim()),
      ].slice(0, HISTORY_LIMIT))
    } catch (err) {
      setError(err.message || 'Translation failed')
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  const handleClear = () => {
    setText('')
    setSourceLang('auto')
    setResult(null)
    setError('')
  }

  const handleCopy = () => {
    if (!result?.translated_text) return
    navigator.clipboard.writeText(result.translated_text)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const handleKeyDown = (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault()
      handleTranslate()
    }
  }

  const handleLoadHistory = (item) => {
    setText(item.input)
    setResult(item)
    setError('')
  }

  const handleClearHistory = () => {
    if (!window.confirm('Clear all translation history?')) return
    setHistory([])
    try { localStorage.removeItem(HISTORY_KEY) } catch { /* ignore */ }
  }

  return (
    <div className={styles.liveTranslator}>
      {health && health.status !== 'ok' && (
        <div className={styles.err}>
          Translation service is {health.status}. Results may be delayed or unavailable.
        </div>
      )}
      {error && <div className={styles.err}>{error}</div>}

      <div className={styles.layout}>
        <div className={styles.main}>
          <div className={styles.controlsBar}>
            <label className={styles.field}>
              <span className={styles.label}>From</span>
              <select
                className={styles.control}
                value={sourceLang}
                onChange={(e) => setSourceLang(e.target.value)}
              >
                {SOURCE_LANGUAGES.map(([code, name]) => (
                  <option key={code} value={code}>{name}</option>
                ))}
              </select>
            </label>
            <span className={styles.arrow}>→</span>
            <label className={styles.field}>
              <span className={styles.label}>To</span>
              <div className={`${styles.control} ${styles.locked}`}>English</div>
            </label>
            <div className={styles.spacer} />
            <button
              type="button"
              className={styles.btn}
              onClick={handleClear}
              disabled={!text && !result}
            >
              Clear
            </button>
          </div>

          <div className={styles.panels}>
            <section className={styles.panel}>
              <div className={styles.panelHead}>
                <span>Input Text</span>
              </div>
              <textarea
                className={styles.textarea}
                rows={10}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Paste or type text to translate..."
              />
              <div className={styles.panelFooter}>
                <button
                  type="button"
                  className={styles.submitBtn}
                  disabled={loading || !text.trim()}
                  onClick={handleTranslate}
                >
                  {loading ? 'Translating…' : 'Translate'}
                </button>
              </div>
            </section>

            <section className={styles.panel}>
              <div className={styles.panelHead}>
                <span>English Translation</span>
                {result?.translated_text && (
                  <button type="button" className={`${styles.linkBtn} ${copied ? styles.copied : ''}`} onClick={handleCopy}>
                    {copied ? '✓ Copied' : 'Copy'}
                  </button>
                )}
              </div>
              <div className={styles.outputBody}>
                {result?.translated_text ? (
                  <div className={styles.translatedBox}>{result.translated_text}</div>
                ) : (
                  <div className={styles.outputEmpty}>
                    {loading ? 'Translating…' : 'Translated English text will appear here.'}
                  </div>
                )}
              </div>
            </section>
          </div>
        </div>

        <aside className={styles.history}>
          <div className={styles.historyHead}>
            <span className={styles.historyTitle}>
              History
              {history.length > 0 && <span className={styles.historyBadge}>{history.length}</span>}
            </span>
            {history.length > 0 && (
              <button type="button" className={styles.linkBtn} onClick={handleClearHistory}>Clear</button>
            )}
          </div>
          {history.length === 0 ? (
            <div className={styles.historyEmpty}>No past translations yet. Recent translations will be saved here.</div>
          ) : (
            <div className={styles.historyList}>
              {history.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  className={styles.historyCard}
                  onClick={() => handleLoadHistory(item)}
                  title="Click to reload this translation"
                >
                  <div className={styles.historyInput}>{item.input}</div>
                  <div className={styles.historyOutput}>{item.translated_text}</div>
                  <div className={styles.historyFooter}>
                    <span>{item.model_used}</span>
                    <span>{Math.round(item.latency_ms)}ms</span>
                  </div>
                </button>
              ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}
