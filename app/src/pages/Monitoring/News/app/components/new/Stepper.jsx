import { useState } from 'react'
import { STEP } from '../../plain'
import { StepIcon } from './Chips'
import { duration } from '../../plain'

/** The run as a journey: one step per stage, with what happened in it. A failed step explains itself in plain words. */
export function Stepper({ stages }) {
  return (
    <ol className="relative">
      {stages.map((s, i) => <Step key={s.key} s={s} last={i === stages.length - 1} />)}
    </ol>
  )
}

function Step({ s, last }) {
  const [raw, setRaw] = useState(false)
  const meta = STEP[s.state] || STEP.PENDING
  const bad = s.state === 'FAILED' || s.state === 'STOPPED'
  return (
    <li className="flex gap-4">
      <div className="flex flex-col items-center">
        <div className="w-9 h-9 rounded-full flex items-center justify-center shrink-0" style={{ background: 'var(--surface)', border: `2px solid ${meta.color}` }}><StepIcon state={s.state} /></div>
        {!last && <div className="w-[2px] flex-1 min-h-[22px]" style={{ background: bad ? meta.color : 'var(--border)', opacity: bad ? 0.6 : 1 }} />}
      </div>
      <div className="pb-6 flex-1 min-w-0">
        <div className="flex items-center gap-3 flex-wrap">
          <div className="text-[14.5px] font-semibold">{s.label}</div>
          <span className="text-[12px] font-medium" style={{ color: meta.color }}>{meta.label}</span>
          {s.seconds ? <span className="text-[12px] font-mono-data" style={{ color: 'var(--text-muted)' }}>{duration(s.seconds)}</span> : null}
        </div>
        {s.detail && <div className="text-[13px] mt-1" style={{ color: 'var(--text-secondary)' }}>{s.detail}</div>}
        {s.error && (
          <div className="mt-2 rounded-lg px-3 py-2 text-[13px]" style={{ background: 'var(--status-critical-bg)', border: '1px solid var(--status-critical)33' }}>
            {s.error}
            {s.error_raw && (
              <div className="mt-1.5">
                <button onClick={() => setRaw((v) => !v)} className="text-[11.5px] underline" style={{ color: 'var(--text-muted)' }}>{raw ? 'Hide technical details' : 'Show technical details'}</button>
                {raw && <pre className="mt-2 p-2.5 rounded-md text-[11.5px] font-mono-data whitespace-pre-wrap overflow-x-auto" style={{ background: 'var(--bg-sunken, var(--bg-elevated))', color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}>{s.error_raw}</pre>}
              </div>
            )}
          </div>
        )}
      </div>
    </li>
  )
}
