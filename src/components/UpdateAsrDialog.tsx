import { useEffect, useState } from 'react'
import {
  asrPath, checkAsrUpdate, updateJobReportUrl,
  type UpdateCheck, type ReleaseStatus,
} from '../lib/allscanLive'
import { ASR_WHATS_NEW } from '../config/whatsNew'
import { resolveOfferedNotes } from '../lib/releaseNotes'

import { useBrowserUpdateJob } from '../lib/browserUpdateJob'
import UpdateProgress from './UpdateProgress'
const LABELS: Record<string, string> = {
  queued: 'Getting ready…', preflight: 'Making sure this update can be installed…',
  downloading: 'Downloading the update…', verifying: 'Checking the download is genuine…',
  staging: 'Preparing the install…', backup: 'Backing up your current setup…',
  building: 'Preparing the new container…', 'authority-stopping': 'Pausing services for the backup…',
  installing: 'Installing the update…', 'authority-restoring': 'Starting services again…',
  restoring: 'Undoing the update…',
  health: 'Testing that everything works…', complete: 'Update complete',
  failed: 'Update needs attention',
}

const STAGE_DETAILS: Record<string, string> = {
  queued: 'The update will start in a moment.',
  preflight: 'ASR is checking that this node can take the update safely.',
  downloading: 'ASR is downloading the new version.',
  verifying: 'ASR is making sure the download is complete and has not been changed.',
  staging: 'ASR is getting the new files ready to install.',
  backup: 'ASR is saving a backup so your current version can be put back if anything goes wrong.',
  building: 'ASR is building the new container.',
  'authority-stopping': 'Some services pause briefly so the backup is complete.',
  installing: 'ASR is installing the update. The page may lose its connection for a moment.',
  'authority-restoring': 'Paused services are starting again.',
  restoring: 'Something went wrong, so ASR is putting your previous version back.',
  health: 'ASR is checking that the node and its services are working.',
}

function ActiveUpdateNotice() {
  return <>
    <p className="asr-update-warning">Updating, don’t refresh. Keep this window open; it reloads itself when done.</p>
    <p>This usually takes a few minutes. Don’t restart the node. If the page loses its connection while services restart, it reconnects on its own and shows the result when it is confirmed.</p>
  </>
}

// Release entries use a topic followed by an em dash and its explanation.
// Keep the original text intact and render it as React text, not HTML.
function ReleaseNoteItem({ item }: { item: string }) {
  const separator = item.indexOf(' — ')
  return <li>{separator > 0 ? <><strong className="asr-whats-new-topic">{item.slice(0, separator)}</strong>{item.slice(separator)}</> : item}</li>
}

type UpdateDialogView = 'update' | 'whats-new'

export default function UpdateAsrDialog({
  onClose,
  initialUpdate = null,
  initialView = 'update',
  releaseStatus = null,
  onRemind,
  onChecked,
}: {
  onClose: () => void
  initialUpdate?: UpdateCheck | null
  initialView?: UpdateDialogView
  releaseStatus?: ReleaseStatus | null
  onRemind?: (version: string) => void
  onChecked?: (status: UpdateCheck) => void
}) {
  const [view, setView] = useState<UpdateDialogView>(initialView)
  const [installedNotes, setInstalledNotes] = useState(initialView === 'whats-new')
  const [available, setAvailable] = useState<UpdateCheck | null>(null)
  const { job, jobId, running, connectionMessage, start, clearFinished } = useBrowserUpdateJob()
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [confirmRollback, setConfirmRollback] = useState(false)
  const activeView = running ? 'update' : view

  useEffect(() => {
    // A job started in another tab must not return to release notes at completion.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (running) setView('update')
  }, [running])
  const close = () => { if (!running) { clearFinished(); onClose() } }

  useEffect(() => {
    const closeOnEscape = (event: KeyboardEvent) => { if (event.key === 'Escape' && !running) { clearFinished(); onClose() } }
    document.addEventListener('keydown', closeOnEscape)
    return () => document.removeEventListener('keydown', closeOnEscape)
  }, [onClose, clearFinished, running])

  useEffect(() => {
    if (jobId) return
    let cancelled = false
    void checkAsrUpdate()
      .then((next) => { if (!cancelled) { setAvailable(next); onChecked?.(next) } })
      .catch((cause) => {
        if (!cancelled) setError(cause instanceof Error ? cause.message : 'ASR update request failed.')
      })
      .finally(() => { if (!cancelled) setBusy(false) })
    return () => { cancelled = true }
  }, [jobId, onChecked])

  const finished = !running && job?.state === 'complete'
  useEffect(() => {
    if (!finished) return
    // Long enough to read the result, then load the new interface.
    const timer = window.setTimeout(() => window.location.reload(), 5_000)
    return () => window.clearTimeout(timer)
  }, [finished])

  const run = async (request: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try { await request() }
    catch (cause) { setError(cause instanceof Error ? cause.message : 'ASR update request failed.') }
    finally { setBusy(false) }
  }
  const check = () => {
    setAvailable(null)
    setInstalledNotes(false)
    void run(async () => {
      const next = await checkAsrUpdate()
      setAvailable(next)
      onChecked?.(next)
    })
  }
  const targetNotes = resolveOfferedNotes(available)
  const rollback = () => { setConfirmRollback(false); void run(() => start('rollback')) }
  const apply = () => { if (targetNotes) void run(() => start(targetNotes.offer)) }
  const notes = installedNotes || (available && !available.updateAvailable && available.checkStatus !== 'pending' && !busy)
    ? ASR_WHATS_NEW : targetNotes
  const hasUpdate = available?.updateAvailable === true
  const externallyManaged = available?.updateMode === 'external'
  const containerManaged = available?.updateMode === 'container'
  const offeredRelease = releaseStatus?.updateAvailable ? releaseStatus : null
  const matchingRelease = offeredRelease && available?.updateAvailable && available.availableVersion === offeredRelease.availableVersion && available.offer?.version === offeredRelease.availableVersion && available.offer.sha256 === offeredRelease.package.sha256 ? offeredRelease : null

  return (
    <div className="asr-update-overlay" role="presentation" onMouseDown={(event) => {
      if (event.target === event.currentTarget) close()
    }}>
      <section className={`asr-update-dialog${activeView === 'whats-new' ? ' asr-update-dialog--whats-new' : ''}`} role="dialog" aria-modal="true" aria-labelledby="asr-update-title">
        <header className="asr-update-head">
          <h2 id="asr-update-title">Update ASR</h2>
          {!running && <button type="button" aria-label="Close Update ASR" onClick={close}>×</button>}
        </header>
        <div className="asr-update-view-tabs" role="tablist" aria-label="Update ASR options">
          <button type="button" role="tab" aria-selected={activeView === 'update'} onClick={() => setView('update')}>Update</button>
          <button type="button" role="tab" disabled={running} aria-selected={activeView === 'whats-new'} onClick={() => { if (available?.updateAvailable || initialView !== 'whats-new') setInstalledNotes(false); setView('whats-new') }}>What’s New</button>
        </div>
        {activeView === 'whats-new' ? (
          <section className="asr-whats-new" role="tabpanel" tabIndex={0} aria-label={notes ? `All ${notes.categories.reduce((total, category) => total + category.items.length, 0)} changes in ${notes.label}; scroll for the full list` : "Release notes status"}>
            <aside className="asr-whats-new-callout asr-donate-callout" aria-label="Donate to ASR">
              <h4>💛 Help Keep ASR Growing</h4>
              <p>ASR is developed independently by Josh (KE7WIL). His overhead is only about $100 a month, so a donation of any size goes a long way toward ASR's continued development.</p>
              <p>Donations are optional and never required to use any ASR feature.</p>
              <ul>
                <li><strong>PayPal:</strong> ke7wil@gmail.com</li>
                <li><strong>Zelle:</strong> ke7wil@gmail.com</li>
              </ul>
            </aside>
            <aside className="asr-whats-new-callout asr-contributors-callout" aria-label="Thank you to our beta testers">
              <h4>💙 Thank You, Beta Testers</h4>
              <p>Thank you to everyone who tested ASR and reported problems. Special thanks to Thomas (KN4EWT) and Doug (KF8DRJ) for helping with continued development and beta testing. You guys are the best!</p>
            </aside>
            <aside className="asr-whats-new-callout asr-feedback-callout" aria-label="Report issues, ideas, or feedback">
              <h4>🐞 Report Issues, Ideas, or Feedback</h4>
              <p>This is RC.1.1, so there may still be bugs. Found a problem, have an idea, or want to share feedback? Open the menu and choose <strong>Support &amp; Feedback</strong>.</p>
            </aside>
            <aside className="asr-whats-new-callout asr-asrplus-callout" aria-label="ASR Plus is coming">
              <h4>📡 Stay Tuned for ASR Plus</h4>
              <p>ASR Plus is an optional add-on in the works for running several ASR nodes together as one network, with shared status, settings and alerts. It is not part of this release.</p>
              <img src={asrPath('img/asrplus-preview.webp')} alt="Preview of an ASR Plus network monitor showing talkers, digital bridges and hub connections across several nodes" loading="lazy" style={{ display: 'block', width: '100%', height: 'auto', borderRadius: 6, marginTop: 8 }} />
              <p>Planned features, all optional and off by default:</p>
              <ul style={{ listStyleType: 'disc', paddingLeft: '1.5em', margin: '0.4em 0 0' }}>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Shared network status, with a light for every node</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Remote settings and commands that are signed, so only your network can use them</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Update Manager: updates all your nodes in the order you choose, including ASR Plus itself</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Network alerts</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Shared bans and kick controls</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Shared favorites and shared DTMF buttons</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Automatic settings backups</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>Your own network name and logo</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>One-click bridge controls</li>
                <li style={{ display: 'list-item', listStyleType: 'disc' }}>...and much, much more!</li>
              </ul>
            </aside>
            {notes ? <>
            <h3>What’s New in {notes.label}</h3>
            <p>{notes.summary}</p>
            {notes.categories.map((category) => <div key={category.title} className="asr-whats-new-category"><h4>{category.title}</h4><ul>{category.items.map((item, index) => <ReleaseNoteItem key={index} item={item} />)}</ul></div>)}
            {notes.upgradeNotes.length > 0 && <div className="asr-whats-new-category asr-whats-new-advisories"><h4>Upgrade Notes</h4><ul>{notes.upgradeNotes.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
            {notes === targetNotes && targetNotes && <details className="asr-whats-new-category asr-whats-new-full-document"><summary>Complete release document (including installation instructions)</summary><pre>{targetNotes.markdown}</pre></details>}
            </> : <><h3>{available?.updateAvailable ? `What’s New in ASR ${available.availableVersion}` : 'What’s New'}</h3><p role="status">{busy ? 'Checking the offered release…' : 'Verified notes for the offered package are unavailable. Check for Update again; installed release notes will not be substituted.'}</p></>}
            <p>If you’re using AllScan Reimagined, Josh (KE7WIL) would appreciate a quick email letting him know you’re running it. <a href="mailto:ke7wil@gmail.com">ke7wil@gmail.com</a>.</p>
          </section>
        ) : <>
        <p>{externallyManaged
          ? 'Check for supported AllScan and ASR updates here. This container is configured for host-managed updates, so installation is intentionally unavailable in ASR.'
          : containerManaged
            ? 'Check for supported AllScan and ASR updates, then install them here. The authenticated host broker verifies the release, backs up persistent volumes, replaces the container, and runs health checks.'
            : 'Check for supported AllScan and ASR updates, then install them here in the browser. ASR verifies pinned release files and creates a rollback backup automatically.'}</p>
        {job ? <div className="asr-update-job" role="status" aria-live="polite">
          <strong className={job.state === 'complete' && !running ? 'asr-update-success' : undefined}>{job.state === 'complete' && !running ? (job.rollback ? 'Rollback Successful' : 'Update Successful') : running && (connectionMessage || job.state === 'complete' || job.state === 'failed') ? 'Checking update status…' : LABELS[job.state] || 'Checking update status…'}</strong>
          <UpdateProgress jobId={job.jobId} state={job.state} running={running} />
          {running && <p>{connectionMessage ? 'Waiting to reconnect and confirm the latest update status.' : STAGE_DETAILS[job.state] || 'Waiting for confirmed update status.'}</p>}
          {!connectionMessage && job.message && job.state !== 'complete' && job.state !== 'failed' ? <p>{job.message}</p> : null}
          {running ? <ActiveUpdateNotice /> : null}
          {job.state === 'complete' && !running ? <>
            <p>{job.rollback ? `ASR went back to ${job.rollback.toVersion}. Your settings from before the last update were restored; a copy of the newer settings was kept.` : job.availableVersion ? `ASR ${job.availableVersion} was installed successfully.` : 'ASR reported a successful installation.'}</p>
            <p>This page reloads by itself in a few seconds.</p>
            <button type="button" onClick={() => window.location.reload()}>Reload ASR</button>
          </> : null}
          {job.state === 'failed' && !running ? <>
            <p><strong>{job.rollback ? 'Rollback not completed.' : 'Update not installed.'}</strong></p>
            <p><strong>Failure:</strong> {job.failureReason || 'The safety checks or installation did not complete.'}</p>
            <p><strong>Restoration:</strong> {job.restoration === 'succeeded'
              ? 'The previous installation was restored successfully.'
              : job.restoration === 'failed'
                ? 'Automatic restoration did not complete.'
                : 'No restoration was required.'}</p>
            <p>{job.manualInterventionRequired
              ? 'Manual intervention is required. Open System & Recovery before retrying.'
              : 'Manual intervention is not required.'}</p>
            <p>The update attempt has ended. You may close this window. Review the error log and System &amp; Recovery before retrying.</p>
            <button type="button" onClick={() => { window.location.href = updateJobReportUrl(job.jobId) }}>Download Error Log</button>
          </> : null}
          {connectionMessage ? <p>{connectionMessage}</p> : null}
        </div> : null}
        {!job && running ? <div role="status" className="asr-update-job"><strong>Checking update status…</strong><p>Waiting for ASR to confirm the update status.</p><ActiveUpdateNotice /></div> : null}
        {!job && !running ? <>
          <dl className="asr-update-versions">
            <div><dt>Current</dt><dd>{available?.installedVersion || initialUpdate?.installedVersion || 'Checking…'}</dd></div>
            <div><dt>Available</dt><dd>{busy ? 'Checking…' : (available?.availableVersion || '—')}</dd></div>
          </dl>
          <div className="asr-update-actions">
            <button type="button" disabled={busy} onClick={check}>Check for Update</button>
            {hasUpdate && !externallyManaged ? <button type="button" disabled={busy || !targetNotes} onClick={apply}>Update Now</button> : null}
          </div>
          {hasUpdate && !targetNotes ? <p role="status">Verified release notes are unavailable for this package. Check for Update again before installing.</p> : null}
          {hasUpdate && !busy ? <section className="asr-release-details" aria-label="Release information">
            <h3>Release information</h3>
            <p className="asr-release-version-transition"><span>{matchingRelease?.installedLabel || available.installedVersion}</span> <span aria-label="to">→</span> <strong>{matchingRelease?.availableLabel || available.availableVersion}</strong></p>
            {!matchingRelease && <p>The scheduled release details do not match this checked update. Archive links are hidden until the version and checksum match.</p>}
            {matchingRelease && <>
              {matchingRelease.package.name ? <details className="asr-release-package"><summary>Package and SHA-256</summary><p>{matchingRelease.package.name}</p>{matchingRelease.package.sha256 && <code>{matchingRelease.package.sha256}</code>}</details> : null}
              <div className="asr-release-detail-actions">
                {matchingRelease.releaseUrl && <a href={matchingRelease.releaseUrl} target="_blank" rel="noreferrer">Release details</a>}
                {matchingRelease.package.url && <a href={matchingRelease.package.url}>Download archive (advanced)</a>}
              </div>
            </>}
            {onRemind && <button type="button" onClick={() => onRemind(available.availableVersion)}>Remind me with the next version</button>}
          </section> : null}
          {hasUpdate && externallyManaged ? <p><strong>Update available.</strong> Ask the container host administrator to apply the verified release using the documented Compose workflow.</p> : null}
          {available && !hasUpdate && available.checkStatus !== 'pending' ? <p>ASR is up to date.</p> : null}
          {available?.checkStatus === 'pending' ? <p>Release information is not available yet. Try checking again shortly.</p> : null}
        </> : null}
        {!job && !running && containerManaged && available?.rollback ? <section className="asr-release-details" aria-label="Go back to the previous version">
          <h3>Go back to the previous version</h3>
          {available.rollback.available ? <>
            <p>The last update changed ASR from <strong>{available.rollback.toVersion}</strong> to <strong>{available.rollback.fromVersion}</strong>. If something is not working, you can go back. ASR will be briefly unavailable and settings changed since that update will be set back (a copy is kept).</p>
            {confirmRollback
              ? <div className="asr-update-actions">
                  <button type="button" disabled={busy} onClick={rollback}>Yes, go back to {available.rollback.toVersion}</button>
                  <button type="button" disabled={busy} onClick={() => setConfirmRollback(false)}>Cancel</button>
                </div>
              : <div className="asr-update-actions"><button type="button" disabled={busy} onClick={() => setConfirmRollback(true)}>Roll Back…</button></div>}
          </> : <p>Going back is not available: {available.rollback.reason || 'no earlier version is saved.'}</p>}
        </section> : null}
        {!job && connectionMessage ? <p role="status">{connectionMessage}</p> : null}
        {error ? <p className="asr-update-error" role="alert">{error}</p> : null}
        </>}
        <footer><a href={asrPath('asr-settings/?section=system')} target={running ? '_blank' : undefined} rel={running ? 'noopener noreferrer' : undefined}>System &amp; Recovery{running ? ' (new tab)' : ''}</a><span>Safety checks and rollback protection run automatically.</span></footer>
      </section>
    </div>
  )
}
