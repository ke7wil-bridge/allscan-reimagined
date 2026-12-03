import { useEffect, useState } from 'react'
import {
  asrPath, checkAsrUpdate, fetchAsrUpdateJob, queueAsrUpdate, updateJobReportUrl,
  type UpdateCheck, type UpdateJob,
} from '../lib/allscanLive'
import { ASR_WHATS_NEW } from '../config/whatsNew'

const STORED_JOB = 'asrUpdateJobId.v1'
const ACTIVE = new Set(['queued', 'preflight', 'downloading', 'verifying', 'staging', 'building', 'backup', 'installing', 'restoring', 'health'])
const LABELS: Record<string, string> = {
  queued: 'Waiting to start…', preflight: 'Checking update compatibility…',
  downloading: 'Downloading the release…', verifying: 'Verifying SHA-256…',
  staging: 'Staging the verified release…', backup: 'Creating a rollback backup…',
  building: 'Building the verified container image…',
  installing: 'Installing the verified AllScan and ASR update…', restoring: 'Restoring configuration…',
  health: 'Running health checks…', complete: 'Update complete',
  failed: 'Update needs attention',
}

type UpdateDialogView = 'update' | 'whats-new'

export default function UpdateAsrDialog({
  onClose,
  initialUpdate = null,
  initialView = 'update',
}: {
  onClose: () => void
  initialUpdate?: UpdateCheck | null
  initialView?: UpdateDialogView
}) {
  const [view, setView] = useState<UpdateDialogView>(initialView)
  const [available, setAvailable] = useState<UpdateCheck | null>(null)
  const [job, setJob] = useState<UpdateJob | null>(null)
  const [jobId, setJobId] = useState(() => window.localStorage.getItem(STORED_JOB) || '')
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [connectionMessage, setConnectionMessage] = useState('')

  useEffect(() => {
    const closeOnEscape = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose() }
    document.addEventListener('keydown', closeOnEscape)
    return () => document.removeEventListener('keydown', closeOnEscape)
  }, [onClose])

  useEffect(() => {
    if (!jobId) return
    let cancelled = false
    const poll = async () => {
      try {
        const next = await fetchAsrUpdateJob(jobId)
        if (cancelled) return
        setJob(next)
        setConnectionMessage('')
        if (next.state === 'complete' || next.state === 'failed') {
          window.localStorage.removeItem(STORED_JOB)
          setJobId('')
        }
      } catch (cause) {
        if (cancelled) return
        // A persisted job can outlive the server-side status file after a completed update.
        // If we have never observed this job as active, treat it as stale instead of
        // claiming that ASR is reconnecting forever.
        if (!job) {
          window.localStorage.removeItem(STORED_JOB)
          setJobId('')
          setConnectionMessage('')
          return
        }
        const detail = cause instanceof Error ? cause.message : ''
        setConnectionMessage(
          detail && detail !== 'ASR update request failed.'
            ? `Update status unavailable: ${detail}`
            : 'ASR is reconnecting. This update job continues on the server.',
        )
      }
    }
    void poll()
    const timer = window.setInterval(() => { if (!job || ACTIVE.has(job.state)) void poll() }, 2500)
    return () => { cancelled = true; window.clearInterval(timer) }
    // Polling intentionally keys off the job id/state; depending on the full job object would restart the timer on every poll.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, job?.state])

  useEffect(() => {
    if (jobId) return
    let cancelled = false
    void checkAsrUpdate()
      .then((next) => { if (!cancelled) setAvailable(next) })
      .catch((cause) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'ASR update request failed.')
      })
      .finally(() => { if (!cancelled) setBusy(false) })
    return () => { cancelled = true }
  }, [jobId])

  const run = async (request: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try { await request() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'ASR update request failed.') }
    finally { setBusy(false) }
  }
  const check = () => {
    setAvailable(null)
    void run(async () => {
      setAvailable(await checkAsrUpdate())
    })
  }
  const apply = () => void run(async () => {
    const next = await queueAsrUpdate()
    window.localStorage.setItem(STORED_JOB, next.jobId)
    setJobId(next.jobId)
    setJob(next)
  })
  const running = Boolean(job && ACTIVE.has(job.state))
  const hasUpdate = available?.updateAvailable === true
  const externallyManaged = available?.updateMode === 'external'
  const containerManaged = available?.updateMode === 'container'

  return (
    <div className="asr-update-overlay" role="presentation" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose()
    }}>
      <section className={`asr-update-dialog${view === 'whats-new' ? ' asr-update-dialog--whats-new' : ''}`} role="dialog" aria-modal="true" aria-labelledby="asr-update-title">
        <header className="asr-update-head">
          <h2 id="asr-update-title">Update ASR</h2>
          <button type="button" aria-label="Close Update ASR" onClick={onClose}>×</button>
        </header>
        <div className="asr-update-view-tabs" role="tablist" aria-label="Update ASR options">
          <button type="button" role="tab" aria-selected={view === 'update'} onClick={() => setView('update')}>Update</button>
          <button type="button" role="tab" aria-selected={view === 'whats-new'} onClick={() => setView('whats-new')}>What’s New</button>
        </div>
        {view === 'whats-new' ? (
          <section className="asr-whats-new" role="tabpanel" tabIndex={0} aria-label={`All ${ASR_WHATS_NEW.categories.reduce((total, category) => total + category.items.length, 0)} changes in ${ASR_WHATS_NEW.label}; scroll for the full list`}>
            <h3>What’s New in {ASR_WHATS_NEW.label}</h3>
            <p>{ASR_WHATS_NEW.summary}</p>
            {ASR_WHATS_NEW.categories.map((category) => <div key={category.title} className="asr-whats-new-category"><h4>{category.title}</h4><ul>{category.items.map((item, index) => <li key={index}>{item}</li>)}</ul></div>)}
            {ASR_WHATS_NEW.upgradeNotes.length > 0 && <div className="asr-whats-new-category asr-whats-new-advisories"><h4>Upgrade Notes</h4><ul>{ASR_WHATS_NEW.upgradeNotes.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
            <aside className="asr-contributors-callout" aria-label="Contribute to ASR">
              <h4>🚀 Developers &amp; Vibe Coders Wanted!</h4>
              <p>We're looking for additional developers and AI-assisted coders to help accelerate AllScan Reimagined (ASR). Whether you're an experienced developer or a vibe coder using Codex or Claude Code, we'd welcome your help!</p>
              <p>We're especially interested in PHP, JavaScript, Python, Linux, digital bridges, dashboards, and testing.</p>
              <p><strong>Interested in contributing?</strong> <a href="https://github.com/ke7wil-bridge/allscan-reimagined" target="_blank" rel="noopener noreferrer">Visit our GitHub project</a> and get involved!</p>
              <p>Together, we can make ASR better, faster, and more reliable.</p>
            </aside>
            <p>If you’re using AllScan Reimagined, Josh (KE7WIL) would appreciate a quick email letting him know you’re running it. <a href="mailto:ke7wil@gmail.com">ke7wil@gmail.com</a>.</p>
          </section>
        ) : <>
        <p>{externallyManaged
          ? 'Check for supported AllScan and ASR updates here. This container is configured for host-managed updates, so installation is intentionally unavailable in ASR.'
          : containerManaged
            ? 'Check for supported AllScan and ASR updates, then install them here. The authenticated host broker verifies the release, backs up persistent volumes, replaces the container, and runs health checks.'
            : 'Check for supported AllScan and ASR updates, then install them here in the browser. ASR verifies pinned release files and creates a rollback backup automatically.'}</p>
        {job ? <div className="asr-update-job" role="status" aria-live="polite">
          <strong>{LABELS[job.state] || 'Checking update status…'}</strong>
          {job.message && job.state !== 'complete' && job.state !== 'failed' ? <p>{job.message}</p> : null}
          {running ? <p>Please do not close this window while the update is in progress.</p> : null}
          {job.state === 'complete' ? <>
            <p><strong>ASR {job.availableVersion || 'update'} is installed successfully.</strong></p>
            <button type="button" onClick={() => window.location.reload()}>Reload ASR</button>
          </> : null}
          {job.state === 'failed' ? <>
            <p><strong>Update not installed.</strong></p>
            <p><strong>Failure:</strong> {job.failureReason || 'The safety checks or installation did not complete.'}</p>
            <p><strong>Restoration:</strong> {job.restoration === 'succeeded'
              ? 'The previous installation was restored successfully.'
              : job.restoration === 'failed'
                ? 'Automatic restoration did not complete.'
                : 'No restoration was required.'}</p>
            <p>{job.manualInterventionRequired
              ? 'Manual intervention is required. Open System & Recovery before retrying.'
              : 'Manual intervention is not required.'}</p>
            <button type="button" onClick={() => { window.location.href = updateJobReportUrl(job.jobId) }}>Download Error Log</button>
          </> : null}
          {connectionMessage ? <p>{connectionMessage}</p> : null}
        </div> : null}
        {!job && !running ? <>
          <dl className="asr-update-versions">
            <div><dt>Current</dt><dd>{available?.installedVersion || initialUpdate?.installedVersion || 'Checking…'}</dd></div>
            <div><dt>Available</dt><dd>{busy ? 'Checking…' : (available?.availableVersion || '—')}</dd></div>
          </dl>
          <div className="asr-update-actions">
            <button type="button" disabled={busy} onClick={check}>Check for Update</button>
            {hasUpdate && !externallyManaged ? <button type="button" disabled={busy} onClick={apply}>Update Now</button> : null}
          </div>
          {hasUpdate && externallyManaged ? <p><strong>Update available.</strong> Ask the container host administrator to apply the verified release using the documented Compose workflow.</p> : null}
          {available && !hasUpdate && available.checkStatus !== 'pending' ? <p>ASR is up to date.</p> : null}
          {available?.checkStatus === 'pending' ? <p>Release information is not available yet. Try checking again shortly.</p> : null}
        </> : null}
        {!job && connectionMessage ? <p role="status">{connectionMessage}</p> : null}
        {error ? <p className="asr-update-error" role="alert">{error}</p> : null}
        </>}
        <footer><a href={asrPath('asr-settings/?section=system')}>System &amp; Recovery</a><span>Safety checks and rollback protection run automatically.</span></footer>
      </section>
    </div>
  )
}
