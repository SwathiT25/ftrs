import { useCallback, useEffect, useRef, useState } from 'react'
import { S2_VALIDATION, isAbort, validationRequest } from './api'

const CHUNK = 500

/**
 * Which of these article URLs the signed-in user has already validated: { [url]: { relevance, completed_step } }.
 * Purely cosmetic (the tick on a popup row), so a failure is ignored rather than shown. `markSaved` lets the drawer
 * update a row immediately after a save instead of waiting for the next fetch.
 */
export function useValidatedUrls(urls) {
  const [validated, setValidated] = useState({})
  const key = urls.join('\n')
  const lastKey = useRef('')

  useEffect(() => {
    if (!key || key === lastKey.current) return undefined
    lastKey.current = key
    const controller = new AbortController()
    const list = key.split('\n')
    ;(async () => {
      try {
        const found = {}
        for (let i = 0; i < list.length; i += CHUNK) {
          const data = await validationRequest(S2_VALIDATION.mine, {
            method: 'POST', body: { urls: list.slice(i, i + CHUNK) }, signal: controller.signal,
          })
          Object.assign(found, data.validated || {})
        }
        setValidated(prev => ({ ...prev, ...found }))
      } catch (e) {
        if (!isAbort(e)) lastKey.current = ''   // let the next change retry
      }
    })()
    return () => controller.abort()
  }, [key])

  const markSaved = useCallback((url, row) => {
    if (!url || !row) return
    setValidated(prev => ({ ...prev, [url]: { relevance: row.relevance, completed_step: row.completed_step } }))
  }, [])

  return { validated, markSaved }
}
