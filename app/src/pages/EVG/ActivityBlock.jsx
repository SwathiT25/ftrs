import styles from './EvgPage.module.css'
import { divergingBars } from '../S2Grid/charts'
import { activityTrend } from './lib/evg'
import { busyChart, velocityChart, accelerationChart } from './trendCharts'
import { Chart } from './metricParts'

/** Activity of the hours: items per hour, velocity and acceleration as charts. The raw hour-to-hour charts stay under "technical". */
export function Activity({ rows: allRows, sub, dataEnd, extra }) {
  // when ingestion has stopped, the hours after the last arrival are empty because nothing came in, not because the story cooled: leave them out
  const rows = dataEnd ? allRows.filter(r => new Date(r.t).getTime() <= new Date(dataEnd).getTime()) : allRows
  const a = activityTrend(rows)
  return (
    <div data-testid="evg-activity">
      <Chart rows={rows} deps={[a.k]} draw={(h, r) => busyChart(h, r, { smooth: a.smooth, k: a.k, sub })} />
      <Chart rows={rows} deps={[a.k]} draw={(h, r) => velocityChart(h, r, { trend: a.trendSeries, k: a.k })} />
      <Chart rows={rows} deps={[a.k]} draw={(h, r) => accelerationChart(h, r, { accel: a.accelSeries, k: a.k })} />
      {extra?.(rows)}
      <details className={styles.help}>
        <summary>How to read this</summary>
        <ul>
          <li><b>Items per hour</b> counts the items of each hour, drawn at that hour.{a.k > 1 ? ` The white line smooths it over ${a.k} hours so one odd hour does not mislead.` : ''} A ringed blue dot is a burst: an unusually busy hour compared with the rest of the period.</li>
          <li><b>Velocity</b> is {a.k === 1 ? 'the items in this hour minus the items in the hour before' : `the ${a.k}-hour average now minus the ${a.k}-hour average ${a.k} hours earlier`}. A red bar (above the zero line) means more items per hour than before, a blue bar (below it) means fewer. Example: 0 items, then 2 items: velocity +2 in the busy hour, then −2 in the next quiet hour.</li>
          <li><b>Acceleration</b> is the velocity now minus the velocity {a.k === 1 ? 'in the hour before' : `${a.k} hours ago`}. A red bar means the change is speeding up, a blue bar that it is slowing down. Example: velocity +6 now after +2 before is acceleration +4: it is heating up and gaining speed. Because it compares two changes, it needs {2 * a.k + 1} hours of data.</li>
          <li>SATP records have a date but no time, so they are not in these hourly figures.</li>
        </ul>
      </details>
      <details className={styles.help}>
        <summary>Technical: raw hour-to-hour velocity and acceleration</summary>
        <p className={styles.muted}>Velocity is items minus the previous hour; acceleration is the change in velocity. They are noisy because a single hour is compared with a single hour.</p>
        <Chart rows={rows} draw={(h, r) => divergingBars(h, r, { key: 'vel', title: 'Raw velocity', sub: 'change in items vs previous hour', unit: 'items/h', bucketHours: 1 })} />
        <Chart rows={rows} draw={(h, r) => divergingBars(h, r, { key: 'acc', title: 'Raw acceleration', sub: 'change in velocity', unit: 'items/h²', bucketHours: 1 })} />
      </details>
    </div>
  )
}
