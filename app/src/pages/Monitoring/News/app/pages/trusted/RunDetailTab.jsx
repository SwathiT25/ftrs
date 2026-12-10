import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { RunTrackerView } from '../new/RunTracker'
import { RunLog } from '../../components/trusted/RunLog'
import { formatIST, istDateKey } from '../../components/RelativeTime'
import { dayTitle } from '../../dates'

const backToDay = (run) => ({ to: `/website-scraper/runs?date=${istDateKey(run.started_at)}`, label: `← Runs on ${dayTitle(istDateKey(run.started_at))}` })
const runLink = (_source, id) => `/website-scraper/runs/${id}`

export default function RunDetailTab() {
  const { runId } = useParams()
  const [log, setLog] = useState(false)
  return (
    <RunTrackerView source="trusted" runId={runId} backTo={backToDay} runLink={runLink}>
      <section className="mt-6">
        <button type="button" onClick={() => setLog((v) => !v)} aria-expanded={log} className="flex items-center gap-1.5 text-[14px] font-semibold">
          {log ? <ChevronDown size={16} /> : <ChevronRight size={16} />} Log lines
        </button>
        {log && <div className="mt-3"><RunLog runId={runId} /></div>}
      </section>
    </RunTrackerView>
  )
}
