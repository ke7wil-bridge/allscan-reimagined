import { useEffect, useState } from 'react'

import { UPDATE_STEPS, formatElapsed, jobStartedAt, updateStepIndex } from '../lib/updateProgress'

function useElapsed(jobId: string, active: boolean) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [active])
  const started = jobStartedAt(jobId)
  if (started === null) return ''
  const elapsed = now - started
  // Hide the clock when the node and browser clocks disagree badly.
  return elapsed >= 0 && elapsed < 6 * 60 * 60 * 1000 ? formatElapsed(elapsed) : ''
}

export default function UpdateProgress({ jobId, state, running }: { jobId: string; state: string; running: boolean }) {
  // Remember the furthest step reached so a failure can point at it.
  const index = updateStepIndex(state)
  const [reached, setReached] = useState({ jobId, index })
  if (reached.jobId !== jobId || index > reached.index) setReached({ jobId, index })
  const furthest = reached.jobId === jobId ? Math.max(reached.index, index) : index
  const failed = state === 'failed'
  const restoring = state === 'restoring'
  const complete = state === 'complete'
  const current = complete ? UPDATE_STEPS.length : index >= 0 ? index : furthest
  const doneCount = complete ? UPDATE_STEPS.length : Math.max(0, current)
  const percent = Math.round((doneCount / UPDATE_STEPS.length) * 100)
  const elapsed = useElapsed(jobId, running)
  const stepLabel = complete
    ? 'All steps done'
    : failed
      ? 'Stopped'
      : restoring
        ? 'Recovering'
        : current >= 0 ? `Step ${current + 1} of ${UPDATE_STEPS.length}` : 'Starting'

  return (
    <div className={`asr-update-progress${failed ? ' is-failed' : ''}${restoring ? ' is-restoring' : ''}${complete ? ' is-complete' : ''}`}>
      <div className="asr-update-progress-summary">
        <span>{stepLabel}</span>
        {elapsed ? <span>Time: {elapsed}</span> : null}
      </div>
      <div className="asr-update-progress-bar" role="progressbar" aria-label="Update progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
        <span style={{ width: `${percent}%` }} />
      </div>
      <ol className="asr-update-steps">
        {UPDATE_STEPS.map((step, stepIndex) => {
          const status = complete || stepIndex < current
            ? 'done'
            : stepIndex === current
              ? (failed || restoring ? 'stopped' : 'current')
              : 'waiting'
          const mark = status === 'done' ? '✓' : status === 'stopped' ? '✕' : status === 'current' ? '' : String(stepIndex + 1)
          const said = status === 'done' ? 'done' : status === 'stopped' ? 'stopped here' : status === 'current' ? 'in progress' : 'waiting'
          return (
            <li key={step.label} className={`is-${status}`} aria-current={status === 'current' ? 'step' : undefined}>
              <span className="asr-update-step-mark" aria-hidden="true">{mark}</span>
              <span>{step.label}</span>
              <span className="asr-update-step-said"> ({said})</span>
            </li>
          )
        })}
        {restoring ? <li className="is-current asr-update-step-undo" aria-current="step"><span className="asr-update-step-mark" aria-hidden="true" /><span>Undo: restoring the previous version</span></li> : null}
      </ol>
    </div>
  )
}
