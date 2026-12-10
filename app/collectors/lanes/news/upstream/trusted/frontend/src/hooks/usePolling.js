import { useEffect, useRef } from 'react'
import { api } from '../api/client'
import useAppStore from '../store/appStore'
import { computePhase, getPhaseMeta } from '../utils/crawlProgress'

const POLL_INTERVAL = 3000
const MAX_ERRORS = 5

export function usePolling() {
  const { activeSearchId, setSearchPollData, incPollingErrors,
          clearPollingErrors, addCrawlLog, addSpeedSample } = useAppStore()
  const ref = useRef(null)
  const prevMetaRef = useRef(null)
  const loggedStartRef = useRef(false)

  useEffect(() => {
    // Reset per-search tracking refs whenever the active search changes
    prevMetaRef.current = null
    loggedStartRef.current = false

    if (!activeSearchId) return

    const poll = async () => {
      try {
        const data = await api.getResults(activeSearchId)
        const meta = data.search_meta
        const prev = prevMetaRef.current

        if (!loggedStartRef.current) {
          addCrawlLog(`Crawl run #${activeSearchId} — tracking started.`)
          loggedStartRef.current = true
        }

        // Derive readable log lines from whatever actually changed between polls.
        if (!prev) {
          addCrawlLog(getPhaseMeta(computePhase(meta)).fallbackMessage(meta))
        } else {
          if (prev.status !== meta.status) {
            addCrawlLog(`Status changed: ${prev.status} → ${meta.status}`,
              meta.status === 'failed' ? 'error' : 'info')
          }
          const prevPhase = computePhase(prev)
          const nextPhase = computePhase(meta)
          if (prevPhase !== nextPhase) {
            addCrawlLog(`Entered ${getPhaseMeta(nextPhase).label} phase.`)
          }
          if (meta.total_urls_found > prev.total_urls_found) {
            addCrawlLog(`Discovered ${meta.total_urls_found - prev.total_urls_found} new URL(s) — ${meta.total_urls_found} total.`)
          }
          if (meta.total_urls_crawled > prev.total_urls_crawled) {
            addCrawlLog(`Crawled ${meta.total_urls_crawled - prev.total_urls_crawled} more page(s) — ${meta.total_urls_crawled}/${meta.total_urls_found}.`)
          }
          if (meta.total_urls_matched > prev.total_urls_matched) {
            addCrawlLog(`${meta.total_urls_matched - prev.total_urls_matched} new keyword match(es) found — ${meta.total_urls_matched} total.`)
          }
          if (meta.status_message && meta.status_message !== prev.status_message) {
            addCrawlLog(meta.status_message)
          }
          if (['completed', 'failed', 'stopped'].includes(meta.status) && prev.status !== meta.status) {
            addCrawlLog(getPhaseMeta(computePhase(meta)).fallbackMessage(meta),
              meta.status === 'failed' ? 'error' : 'success')
          }
        }

        addSpeedSample(meta.total_urls_crawled || 0)
        prevMetaRef.current = meta

        setSearchPollData(meta, data.results.items)
        clearPollingErrors()
        if (['completed', 'failed', 'stopped'].includes(meta.status)) {
          clearInterval(ref.current)
        }
      } catch (err) {
        incPollingErrors()
        const currentErrors = useAppStore.getState().pollingErrors
        if (currentErrors >= MAX_ERRORS) {
          addCrawlLog('Lost connection to the backend — stopped auto-refreshing.', 'error')
          clearInterval(ref.current)
        }
      }
    }
    poll()
    ref.current = setInterval(poll, POLL_INTERVAL)
    return () => clearInterval(ref.current)
  }, [activeSearchId])
}