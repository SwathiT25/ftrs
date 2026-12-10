function formatMinutes(mins) {
  const total = Math.round(mins)
  const h = Math.floor(total / 60)
  const m = total % 60
  if (h === 0) return `${m}m`
  return m === 0 ? `${h}h` : `${h}h ${m}m`
}

/**
 * DATE x MODULE time-spent table. `entries` is derived server-side from the
 * navigation log (backend/auth/session_store.py's module_time_breakdown) -- a
 * segment between consecutive navigations, not a stored duration -- so this
 * component only formats and sorts, it doesn't compute anything.
 */
export default function ModuleTimeTable({ entries }) {
  const sorted = [...entries].sort((a, b) => (
    a.date === b.date ? b.minutes - a.minutes : b.date.localeCompare(a.date)
  ))

  return (
    <section className="um-panel">
      <h2 className="um-panel-title">TIME SPENT PER MODULE PER DAY</h2>
      <div className="um-table-scroll">
        <table className="intel-table">
          <thead>
            <tr>
              <th>DATE</th>
              <th>MODULE</th>
              <th>TIME SPENT</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((e, i) => (
              <tr key={`${e.date}-${e.module}-${i}`}>
                <td className="um-cell-mono">{e.date}</td>
                <td><span className="badge badge-blue">{e.module}</span></td>
                <td className="um-cell-mono">{formatMinutes(e.minutes)}</td>
              </tr>
            ))}
            {sorted.length === 0 && (
              <tr><td colSpan={3} className="um-empty">No module activity in this range.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
