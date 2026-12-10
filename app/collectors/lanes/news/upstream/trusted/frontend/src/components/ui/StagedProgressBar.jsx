import React from 'react'

const STAGES = [
  { key: 'discovery', label: 'Discovery', icon: 'fa-solid fa-magnifying-glass-location' },
  { key: 'crawling', label: 'Crawling', icon: 'fa-solid fa-spider' },
  { key: 'syncing', label: 'Extraction & Sync', icon: 'fa-solid fa-database' },
  { key: 'completed', label: 'Completed', icon: 'fa-solid fa-circle-check' }
]

/**
 * Renders a 4-stage pipeline indicator: Discovery -> Crawling -> Extraction & Sync -> Completed.
 * `currentPhase` should be one of the STAGES keys, or 'failed' / 'stopped' for terminal error states.
 */
export default function StagedProgressBar({ currentPhase }) {
  const isTerminalError = currentPhase === 'failed' || currentPhase === 'stopped'
  const currentIndex = isTerminalError
    ? STAGES.length - 1
    : STAGES.findIndex(s => s.key === currentPhase)
  const activeIndex = currentIndex === -1 ? 0 : currentIndex

  return (
    <div className={`staged-progress ${isTerminalError ? 'staged-progress-error' : ''}`}>
      {STAGES.map((stage, idx) => {
        let state = 'upcoming'
        if (isTerminalError && idx === STAGES.length - 1) {
          state = currentPhase === 'failed' ? 'error' : 'stopped'
        } else if (idx < activeIndex) {
          state = 'done'
        } else if (idx === activeIndex) {
          state = 'active'
        }

        return (
          <React.Fragment key={stage.key}>
            <div className={`staged-step staged-step-${state}`}>
              <div className="staged-step-icon">
                {state === 'done' ? (
                  <i className="fa-solid fa-check"></i>
                ) : state === 'error' ? (
                  <i className="fa-solid fa-xmark"></i>
                ) : (
                  <i className={stage.icon}></i>
                )}
              </div>
              <span className="staged-step-label">
                {isTerminalError && idx === STAGES.length - 1
                  ? (currentPhase === 'failed' ? 'Failed' : 'Stopped')
                  : stage.label}
              </span>
            </div>
            {idx < STAGES.length - 1 && (
              <div className={`staged-connector ${idx < activeIndex ? 'staged-connector-done' : ''}`}></div>
            )}
          </React.Fragment>
        )
      })}
    </div>
  )
}