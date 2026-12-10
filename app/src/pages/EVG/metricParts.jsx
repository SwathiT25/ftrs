import { useEffect, useRef } from 'react'
import styles from './EvgPage.module.css'
import s2 from '../S2Grid/S2Grid.module.css'
import { DOMAIN_NAMES } from './lib/evg'

/** A chart host: `draw(host, rows)` paints into it (the S2 grid's hand-made SVG helpers) whenever the rows change. */
export function Chart({ rows, draw, deps }) {
  const host = useRef(null)
  useEffect(() => {
    if (!host.current) return
    host.current.innerHTML = ''
    if (rows?.length) draw(host.current, rows)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, ...(deps || [])])
  return <div ref={host} className={s2.chartCard} />
}

export function Tile({ label, value, sub }) {
  return <div className={styles.tile}><div className={styles.tileL}>{label}</div><div className={styles.tileV}>{value ?? '–'}</div>{sub && <div className={styles.tileS}>{sub}</div>}</div>
}

// one fixed colour per taxonomy domain, the same as the Classic panel's Domain mix
const DOMAIN_COLORS = { D01: '#4e79a7', D02: '#f28e2b', D03: '#e15759', D04: '#76b7b2', D05: '#59a14f', D06: '#edc948', D07: '#b07aa1', D08: '#ff9da7', D09: '#9c755f' }

/** Share of events per taxonomy domain (series.summary.domain_counts): the Classic panel's "Domain mix". */
export function DomainMix({ counts }) {
  const entries = Object.entries(counts || {}).filter(([c, n]) => n > 0 && DOMAIN_COLORS[c]).sort(([a], [b]) => a.localeCompare(b))
  const total = entries.reduce((sum, [, n]) => sum + n, 0)
  if (!total) return null
  return (
    <div className={s2.chartCard} data-testid="evg-domain-mix">
      <div className={s2.chartTitle}>Domain mix</div>
      <div className={s2.hint}>share of events by taxonomy domain</div>
      <div className={s2.domainMix} role="img" aria-label="Domain mix">
        {entries.map(([code, n]) => <span key={code} title={`${code} ${DOMAIN_NAMES[code] || ''} · ${n.toLocaleString()}`} style={{ width: `${(100 * n) / total}%`, background: DOMAIN_COLORS[code] }} />)}
      </div>
      <ul className={s2.domainLegend}>
        {entries.map(([code, n]) => (
          <li key={code} title={DOMAIN_NAMES[code] || code}><i style={{ background: DOMAIN_COLORS[code] }} /><span>{code} {DOMAIN_NAMES[code] || ''}</span><em>{((100 * n) / total).toFixed(0)}%</em></li>
        ))}
      </ul>
    </div>
  )
}
