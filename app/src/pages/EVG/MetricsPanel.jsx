import { useState } from 'react'
import styles from './EvgPage.module.css'
import { useEvgResource } from './useEvg'
import { evgUrl } from './api'
import { stackedColumns, VIZ } from '../S2Grid/charts'
import { selectionLabel, laneLabel, domainLabel, sevText } from './lib/evg'
import { CHART_H } from './trendCharts'
import { useDateFormat } from '../../lib/timezone'
import { Chart, DomainMix, Tile } from './metricParts'
import { Activity } from './ActivityBlock'
import StoryTracker from './StoryTracker'
import EventTracker from './EventTracker'

/** Metrics of the selected cell/place only: tiles + hourly charts computed from the items of the events inside it (same tiles as the S2 grid panel). */
export function ScopedMetrics({ params, selection, story, dataEnd }) {
  const fmt = useDateFormat()
  const series = useEvgResource(evgUrl('series', params))
  const sm = series.data?.summary
  const rows = (series.data?.buckets || []).map(b => ({ ...b, vel: b.vel ?? 0, acc: b.acc ?? 0 }))
  if (series.error) return <p className={styles.err}>{series.error}</p>
  if (series.loading && !series.data) return <p className={styles.muted}>Loading…</p>
  const lanes = Object.entries(sm?.lane_items || {}).sort((a, b) => b[1] - a[1])
  return (
    <div data-testid="evg-scoped-metrics">
      <div className={styles.tiles}>
        <Tile label="Events" value={sm?.n_events} sub={`${sm?.n_articles ?? 0} articles`} />
        <Tile label="Mean severity" value={sm?.sev_mean != null ? sevText(sm.sev_mean) : null} sub={sm?.sev_max != null ? `max ${sevText(sm.sev_max)}` : 'not scored'} />
        <Tile label="Critical / elevated" value={`${sm?.red ?? 0} / ${sm?.yellow ?? 0}`} sub={`${sm?.green ?? 0} normal`} />
        <Tile label="Busiest hour" value={rows.length ? Math.max(...rows.map(r => r.n ?? 0)) : null} sub="items in one hour" />
        <Tile label="Burst hours" value={sm?.burst_hours} sub={`of ${sm?.n_buckets ?? 0} hours`} />
      </div>
      {!rows.length && <p className={styles.muted}>No timed items in this selection (items timed by SATP date only are not in hourly charts).</p>}
      {rows.length > 0 && (
        <Activity rows={rows} sub={`${selectionLabel(selection)}${story ? ' · storyline events only' : ''}`} dataEnd={dataEnd}
          extra={(r) => ( // the Classic panel's order: Domain mix, then Severity mix (share of events per hour)
            <>
              <DomainMix counts={sm?.domain_counts} />
              <Chart rows={r} draw={(h, rr) => stackedColumns(h, rr, { title: 'Severity mix', sub: 'share of events per bucket', share: true, bucketHours: 1, h: CHART_H,
                series: [{ key: 'green', label: 'Normal', color: VIZ.tierGreen }, { key: 'yellow', label: 'Elevated', color: VIZ.tierYellow }, { key: 'red', label: 'Critical', color: VIZ.tierRed }] })} />
            </>
          )} />
      )}
      {sm && <p className={styles.muted}>hours with burst z ≥ 2: {sm.burst_hours} of {sm.n_buckets}{sm.peak_bucket ? ` · busiest hour ${fmt.dateTime(sm.peak_bucket)}` : ''}</p>}
      <p className={styles.h3}>Items by lane</p>
      <table className={styles.table}><tbody>{lanes.map(([l, n]) => <tr key={l}><td>{laneLabel(l)}</td><td>{n}</td></tr>)}</tbody></table>
    </div>
  )
}

export default function MetricsPanel({ params, domains, selection, story, followedEvent, onStopFollowing, onFollowStory, dataEnd, onPickEvent }) {
  const fmt = useDateFormat()
  const [kind, setKind] = useState('global')
  const [domain, setDomain] = useState('')
  const [lane, setLane] = useState('all')
  const series = useEvgResource(evgUrl('series', { kind, id: kind === 'domain' ? domain : 'all', lane, hours: params.hours, date_from: params.date_from, date_to: params.date_to }), { enabled: !selection && !story && !followedEvent && (kind === 'global' || !!domain) })
  const movers = useEvgResource(evgUrl('movers', { kind: 'domain', metric: 'velocity' }))
  const rows = (series.data?.buckets || []).map(b => ({ ...b, vel: b.vel ?? 0, acc: b.acc ?? 0 }))
  const s = series.data?.summary
  if (selection) return <ScopedMetrics params={params} selection={selection} story={story} dataEnd={dataEnd} />
  if (followedEvent) return <EventTracker eventId={followedEvent.event_id} onBack={onStopFollowing} onFollowStory={onFollowStory} />
  if (story) {
    return <StoryTracker storyId={story.story_id} onPickEvent={onPickEvent} hourly={<ScopedMetrics params={params} selection={story} dataEnd={null} />} />
  }
  return (
    <div>
      <div className={styles.row}>
        <select className={styles.select} style={{ width: 'auto' }} value={kind} onChange={e => { setKind(e.target.value); if (e.target.value === 'domain' && !domain && domains[0]) setDomain(domains[0].code) }}>
          <option value="global">all items</option><option value="domain">by domain</option>
        </select>
        {kind === 'domain' && (
          <select className={styles.select} style={{ width: 'auto' }} value={domain} onChange={e => setDomain(e.target.value)}>
            {domains.map(d => <option key={d.code} value={d.code}>{domainLabel(d.code)}</option>)}
          </select>
        )}
        {kind === 'global' && (
          <select className={styles.select} style={{ width: 'auto' }} value={lane} onChange={e => setLane(e.target.value)}>
            <option value="all">all lanes</option><option value="gdelt">GDELT</option><option value="trusted">Trusted</option>
          </select>
        )}
      </div>
      {series.error && <p className={styles.err}>{series.error}</p>}
      {!rows.length && !series.loading && <p className={styles.muted}>No hourly data in this window yet.</p>}
      {rows.length > 0 && <Activity rows={rows} sub={kind === 'domain' ? domainLabel(domain) : 'all items'} dataEnd={dataEnd} />}
      {s && <p className={styles.muted}>hours with burst z ≥ 2: {s.burst_hours} of {s.n_buckets}</p>}

      <p className={styles.h3}>Top domain movers (last day, from TME daily metrics)</p>
      <table className={styles.table}>
        <thead><tr><th>Domain</th><th>Velocity</th><th>Acc.</th><th>Items</th><th>Burst z</th></tr></thead>
        <tbody>
          {(movers.data?.movers || []).map(m => (
            <tr key={m.entity_id}><td>{m.label || m.entity_id}</td><td>{m.value?.toFixed?.(2)}</td><td>{m.payload?.acceleration?.toFixed?.(2) ?? '–'}</td><td>{m.payload?.items_last_day ?? '–'}</td>
              <td>{m.payload?.burst_z != null ? m.payload.burst_z.toFixed(1) : '–'}{m.payload?.insufficient_history ? ' *' : ''}</td></tr>
          ))}
        </tbody>
      </table>
      <p className={styles.muted}>* too little history for a stable baseline. The last day may be partial ({fmt.label}).</p>
    </div>
  )
}
