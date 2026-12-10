import ConfirmAction from '../../components/ui/ConfirmAction'
import './factcheck.css'

/**
 * The chat's "Apply fact-check" switch and the warning shown before it is turned on.
 * `fc` is the object returned by useFactCheckSwitch. People without access to the module see it disabled, with the reason as its tooltip.
 */
export default function FactCheckSwitch({ fc, className = '' }) {
  if (!fc?.available) return null
  return (
    <>
      <button
        type="button"
        role="switch"
        aria-checked={fc.enabled}
        className={`fcx-switch ${fc.enabled ? 'fcx-switch-on' : ''} ${className}`}
        onClick={fc.toggle}
        disabled={!fc.allowed}
        title={fc.allowed ? 'Check each answer against published fact-checks and trusted news' : 'Needs access to the Fake News & Propaganda module. Ask an administrator to enable it for your account.'}
      >
        <span className="fcx-track" aria-hidden="true"><span className="fcx-thumb" /></span>
        <span className="fcx-switch-label">Apply fact-check</span>
      </button>
      <ConfirmAction
        open={fc.asking}
        title="Apply fact-check to chat answers?"
        confirmLabel="Yes, apply fact-check"
        onConfirm={fc.confirm}
        onCancel={fc.cancel}
      >
        <p style={{ margin: '0 0 10px' }}>
          Once this is on, every answer from the chatbot is checked against published fact-checks and trusted news reports.
        </p>
        <p style={{ margin: 0 }}>
          <strong>Responses may be delayed.</strong> The answer appears first, and the fact-check summary, with the fact-checks found and the trusted sources that reported on it, follows a few seconds later.
          You can turn this off at any time.
        </p>
      </ConfirmAction>
    </>
  )
}
