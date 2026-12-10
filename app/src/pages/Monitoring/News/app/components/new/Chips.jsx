import { AlertTriangle, CheckCircle2, CircleDashed, Loader2, OctagonX, WifiOff, XCircle } from 'lucide-react'
import { RESULT, STATE, STEP } from '../../plain'

const ICONS = { check: CheckCircle2, alert: AlertTriangle, x: XCircle, run: Loader2, stop: OctagonX, off: WifiOff, wait: CircleDashed }

function Chip({ meta, label, size = 'md' }) {
  const Icon = ICONS[meta.icon] || CircleDashed
  const small = size === 'sm'
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-lg font-medium ${small ? 'px-2 py-0.5 text-[12px]' : 'px-2.5 py-1 text-[13px]'}`}
      style={{ color: meta.color, background: meta.bg || 'transparent', border: meta.bg ? 'none' : `1px solid color-mix(in srgb, ${meta.color} 33%, transparent)` }}>
      <Icon size={small ? 13 : 15} strokeWidth={2.2} className={meta.icon === 'run' ? 'animate-spin' : ''} />
      {label || meta.label}
    </span>
  )
}

export const StateChip = ({ state, size }) => <Chip meta={STATE[state] || STATE.NOT_REPORTING} size={size} />
export const ResultChip = ({ result, label, size }) => <Chip meta={RESULT[result] || RESULT.FAILED} label={label} size={size} />
export const StepIcon = ({ state, size = 18 }) => {
  const meta = STEP[state] || STEP.PENDING
  const Icon = ICONS[meta.icon] || CircleDashed
  return <Icon size={size} strokeWidth={2.2} style={{ color: meta.color }} className={meta.icon === 'run' ? 'animate-spin' : ''} />
}
