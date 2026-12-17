#!/usr/bin/env node
import { readFileSync } from 'node:fs'

// Source assertions describe logical lines, independent of checkout EOL style.
const readSource = path => readFileSync(new URL(path, import.meta.url), 'utf8').replace(/\r\n/g, '\n')
const source = readSource('../src/components/UpdateAsrDialog.tsx')
const jobSource = readSource('../src/lib/browserUpdateJob.ts')
const appSource = readSource('../src/App.tsx')
const liveSource = readSource('../src/lib/allscanLive.ts')
const whatsNewSource = readSource('../src/config/whatsNew.ts')
const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const check = (condition, message) => { if (!condition) throw new Error(message) }

check(
  source.includes('const [available, setAvailable] = useState<UpdateCheck | null>(null)'),
  'Update dialog trusts cached release data before completing a live check.',
)

const automaticCheck = source.slice(
  source.indexOf('useEffect(() => {\n    if (jobId) return'),
  source.indexOf('\n\n  const run = async'),
)
check(
  automaticCheck.includes('void checkAsrUpdate()') && automaticCheck.includes('}, [jobId, onChecked])') && automaticCheck.includes('onChecked?.(next)'),
  'Opening the update dialog does not perform a live release check.',
)

const manualCheck = source.slice(
  source.indexOf('const check = () => {'),
  source.indexOf('  const apply ='),
)
check(
  manualCheck.indexOf('setAvailable(null)') >= 0
    && manualCheck.indexOf('setAvailable(null)') < manualCheck.indexOf('checkAsrUpdate()'),
  'Manual update check does not clear stale release data before refreshing.',
)
check(
  source.includes("{busy ? 'Checking…' : (available?.availableVersion || '—')}")
    && !source.includes('initialUpdate?.availableVersion'),
  'Update dialog can present a cached available release as current.',
)
check(
  source.includes('supported AllScan and ASR updates')
    && source.includes('install them here in the browser')
    && source.includes('verifies pinned release files'),
  'Update dialog does not clearly identify the verified browser installation path.',
)
check(
  liveSource.includes("action === 'update-job-status'")
    && liveSource.includes("state === 'failed'")
    && liveSource.includes('jobId === jobId')
    && liveSource.includes('payload.ok === false && !failedJobStatus'),
  'A valid failed-job response is still rejected as a generic API error.',
)
check(
  jobSource.includes("job.state === 'complete' || job.state === 'failed'")
    && jobSource.includes("if (readJobId() === jobId) writeJobId('')")
    && jobSource.includes("setJobId('')")
    && source.includes("job.state === 'failed'"),
  'Terminal update jobs keep polling or do not render the safe failure message.',
)
const failedView = source.slice(
  source.indexOf("{job.state === 'failed' && !running ? <>"),
  source.indexOf('{connectionMessage ?', source.indexOf("{job.state === 'failed' && !running ? <>")),
)
check(
  failedView.includes('job.failureReason')
    && failedView.includes("job.restoration === 'succeeded'")
    && failedView.includes("job.restoration === 'failed'")
    && failedView.includes('job.manualInterventionRequired')
    && failedView.includes('Download Error Log')
    && failedView.includes('updateJobReportUrl(job.jobId)')
    && liveSource.includes("url.searchParams.set('action', 'update-job-report')"),
  'Failed updates do not show the safe reason, restoration result, intervention status, and report download.',
)
check(
  appSource.includes("const UPDATE_NOTICE_DISMISS_KEY = 'asrUpdateNoticeDismissedVersion.v1'")
    && appSource.includes('noticeVersion !== dismissedUpdateVersion') && appSource.includes('const noticeVersion = liveUpdate')
    && appSource.includes('writeDismissedUpdateVersion(version)') && source.includes('onRemind(available.availableVersion)')
    && source.includes('Remind me with the next version') && appSource.includes('onRemind='),
  'Update notice cannot be dismissed for only the currently offered version.',
)
check(
  source.includes('If you’re using AllScan Reimagined')
    && source.includes('mailto:ke7wil@gmail.com')
    && source.includes('KE7WIL'),
  'What’s New does not invite ASR users to email KE7WIL.',
)
check(
  source.includes("initialView = 'update'")
    && source.includes('>What’s New</button>')
    && source.includes('notes.categories.map') && source.includes('resolveOfferedNotes(available)'),
  'Update ASR does not contain a reusable What’s New option.',
)
check(
  appSource.includes("const WHATS_NEW_SEEN_KEY = 'asrWhatsNewSeenVersion.v1'")
    && appSource.includes("setUpdateDialogView('whats-new')")
    && appSource.includes('writeWhatsNewSeenVersion(ASR_WHATS_NEW.version)')
    && appSource.includes('updateAsrParamHandled.current ||\n      readWhatsNewSeenVersion()'),
  'What’s New does not open once for each newly installed version.',
)
check(
  whatsNewSource.includes(`version: '${version}'`)
    && whatsNewSource.includes(`v${version}.md?raw`)
    && whatsNewSource.includes('parseReleaseCategories(releaseNotes)')
    && !whatsNewSource.includes('items: ['),
  'What’s New must use every documented change from the installed release, not a highlights list.',
)
check(
  source.includes('tabIndex={0}')
    && source.includes('notes.categories.reduce')
    && source.includes('asr-update-dialog--whats-new'),
  'Release notes need a keyboard-scrollable region that announces the complete list.',
)

await import('./asr-update-refresh-browser-self-test.mjs')
console.log('ASR update dialog self-test passed')

await import('./asr-update-notice-browser-self-test.mjs')
await import('./asr-release-notes-self-test.mjs')
await import('./asr-release-notes-browser-self-test.mjs')
