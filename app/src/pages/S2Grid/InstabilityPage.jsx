import { lazy, Suspense, useCallback, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import S2Grid from './S2Grid'
import SourceSwitch from './SourceSwitch'
import { useAlertNotifications } from './useAlertNotifications'
import { useS2Resource } from './useS2Data'
import { S2_ENDPOINTS } from './api'

const EvgPage = lazy(() => import('../EVG/EvgPage'))

/**
 * The dashboard at `/`: one page, two data sources. Classic GDELT (the GDELT-only map) is the default; `?source=evg` opens All sources
 * (events built from GDELT, Trusted and SATP articles). The choice lives in the URL only (nothing is remembered between visits),
 * so a bare `/` always opens the same view and a link always means what it says.
 *
 * The bell, the login popup and the notification centre belong to the page, not to either view, so they keep working when the
 * source changes. An alert that needs the Classic map (a GDELT alert clicked while EVG shows) is handed over through
 * `pendingAlert`: the source switches and the Classic view navigates once it has loaded.
 */
export default function InstabilityPage() {
  const [params, setParams] = useSearchParams()
  const source = params.get('source') === 'evg' ? 'evg' : 'gdelt'          // Classic GDELT is the default; All sources opens with ?source=evg
  const [pendingAlert, setPendingAlert] = useState(null)
  const [pendingEvgAlert, setPendingEvgAlert] = useState(null)

  // Which alert system applies is only known once the S2 meta has answered (same rule the Classic view always used).
  const { data: s2Meta } = useS2Resource(S2_ENDPOINTS.meta)
  const notif = useAlertNotifications({ v41: s2Meta?.source === 'v41' && s2Meta?.alerts_v41 === true, ready: Boolean(s2Meta) })

  const change = useCallback((next) => {
    const p = new URLSearchParams(params)
    if (next === 'evg') p.set('source', 'evg'); else p.delete('source')
    setParams(p, { replace: true })
  }, [params, setParams])
  const toClassic = useCallback((kind, target) => { setPendingAlert({ kind, target }); change('gdelt') }, [change])
  const toEvg = useCallback((kind, target) => { setPendingEvgAlert({ kind, target }); change('evg') }, [change])
  const consumed = useCallback(() => setPendingAlert(null), [])
  const consumedEvg = useCallback(() => setPendingEvgAlert(null), [])

  const sw = useMemo(() => <SourceSwitch source={source} onChange={change} />, [source, change])
  return source === 'evg'
    ? <Suspense fallback={null}><EvgPage sourceSwitch={sw} notif={notif} onAlertToClassic={toClassic} pendingAlert={pendingEvgAlert} onAlertConsumed={consumedEvg} /></Suspense>
    : <S2Grid sourceSwitch={sw} notif={notif} pendingAlert={pendingAlert} onAlertConsumed={consumed} onAlertToEvg={toEvg} />
}
