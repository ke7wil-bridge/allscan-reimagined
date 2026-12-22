import { useEffect, useRef } from 'react'
import { checkLabel, checkTone, endpoints, reportStatus, statusTone, toneRank, type Check, type Report, type Tone } from '../lib/systemHealth'
import { operatingSummary, ownerCopy, ownerTitle } from '../lib/healthOwnerCopy'
import HealthSettingsReview from './HealthSettingsReview'
import './SystemHealthPanel.css'

const labels = ['Node operation', 'Installed files and settings']
export function HealthMenuDot({ attention }: { attention: 'red' | 'yellow' | null }) {
  if (!attention) return null
  const label = attention === 'red' ? 'System health failure' : 'System health warning'
  return <span className="asr-health-menu-dot" data-attention={attention} role="img" aria-label={label} title={label} />
}
const bridgeCheckLabels: Record<string, string> = {
  'bridge-config': 'Bridge setup',
  'bridge-link': 'Connection to your AllStar node',
  'bridge-transport': 'Connection to the outside network',
}
type Group = { title: string; bridge: boolean; checks: Check[]; tone: Tone }
type Refresh = (() => Promise<void>) | undefined
const worst = (tones: Tone[]): Tone => tones.reduce<Tone>((a, b) => toneRank[b] > toneRank[a] ? b : a, 'pass')
function groupedChecks(checks: Check[]): Group[] {
  const groups: Group[] = []
  const bridges = new Map<string, Group>()
  for (const check of checks) {
    const bridge = !!(check.kind && Object.hasOwn(bridgeCheckLabels, check.kind) && check.mode && check.node)
    if (bridge) {
      const key = JSON.stringify([check.mode!.toLowerCase(), check.node])
      const existing = bridges.get(key)
      if (existing) { existing.checks.push(check); continue }
      const group: Group = { title: `${check.mode!.toUpperCase()} ${check.node}`, bridge, checks: [check], tone: 'pass' }
      bridges.set(key, group)
      groups.push(group)
    } else groups.push({ title: ownerTitle(check), bridge, checks: [check], tone: 'pass' })
  }
  for (const group of groups) group.tone = worst(group.checks.map(checkTone))
  return groups
}
const headlines: Record<Tone, string> = {
  fail: 'Something needs attention',
  warning: 'Something should be reviewed',
  neutral: 'Some checks are not set up or not verified',
  pass: 'All checks passed',
}
const countLabels: [Tone, string, string][] = [
  ['fail', 'problem', 'problems'], ['warning', 'to review', 'to review'],
  ['neutral', 'not set up or not verified', 'not set up or not verified'], ['pass', 'passed', 'passed'],
]

function CheckDetail({ check, report, bridge, refresh }: { check: Check; report: Report; bridge: boolean; refresh: Refresh }) {
  const stale = report.stale !== false
  const tone: Tone = stale ? 'neutral' : checkTone(check)
  const status = stale ? 'Stale' : checkLabel(check)
  const copy = ownerCopy(check)
  const review = check.name === 'managed-config' && check.ok !== true && !stale
    && (check.state === 'not-enrolled' || check.detail === 'configuration differs from reviewed baseline')
  return <div className="asr-health-check-detail" data-tone={tone}>
    {bridge && <div className="asr-health-check-head"><span className="asr-health-check-label">{bridgeCheckLabels[check.kind!]}</span>
      <span className="asr-health-check-status" data-status={status} data-tone={tone}>{status}</span></div>}
    {stale ? <p className="asr-health-copy">Previous result only. Wait for a current report before taking action.</p>
      : tone !== 'pass' && <div className="asr-health-copy">
        <p>{copy.explanation}</p>
        <p><strong>What to do:</strong> {copy.action}</p>
      </div>}
    {review && (report.settingsReviewAvailable === false
      ? <p className="asr-health-copy">Review and approval are not available on this installation. Review saved settings in Settings and ask your host administrator to verify them. No settings have been approved.</p>
      : <HealthSettingsReview onApproved={refresh} />)}
    {tone !== 'pass' && <details className="asr-health-technical"><summary>Technical details</summary>
      {[check.name, check.unit, check.kind, check.state, check.detail, check.action].filter(Boolean).map((value, index) => <div key={index}>{value}</div>)}
    </details>}
  </div>
}

function GroupItem({ group, report, refresh }: { group: Group; report: Report; refresh: Refresh }) {
  const stale = report.stale !== false
  const single = !group.bridge ? group.checks[0] : null
  const status = single ? (stale ? 'Stale' : checkLabel(single)) : null
  const tone: Tone = stale ? 'neutral' : group.tone
  return <li className="asr-health-item" data-tone={tone}>
    <div className="asr-health-item-head">
      <span className="asr-health-dot" data-tone={tone} aria-hidden="true" />
      <strong>{group.title}</strong>
      {status && <span className="asr-health-check-status" data-status={status} data-tone={tone}>{status}</span>}
    </div>
    {group.checks.map((check, j) => <CheckDetail key={j} check={check} report={report} bridge={group.bridge} refresh={refresh} />)}
  </li>
}

function ReportSection({ report, index, loading, refresh }: { report: Report | null; index: number; loading: boolean; refresh: Refresh }) {
  const status = loading ? 'Checking…' : reportStatus(report)
  const tone: Tone = loading ? 'neutral' : statusTone(status)
  const groups = report?.checks.length ? groupedChecks(report.checks) : []
  const stale = report?.stale !== false
  const issues = groups.filter(g => stale || g.tone !== 'pass').sort((a, b) => toneRank[b.tone] - toneRank[a.tone])
  const passed = stale ? [] : groups.filter(g => g.tone === 'pass')
  const container = report?.containerReportUnavailable === true && !report.available
  const checked = loading ? '' : report?.checkedEpoch ? `Checked ${new Date(report.checkedEpoch * 1000).toLocaleString()}` : container ? '' : 'No confirmed check time'
  return <details className="asr-health-report" data-tone={tone} open={!loading && (tone === 'fail' || tone === 'warning') ? true : undefined}>
    <summary>
      <span className="asr-health-dot" data-tone={tone} aria-hidden="true" />
      <span className="asr-health-report-title"><strong>{labels[index]}</strong>{checked && <small>{checked}</small>}</span>
      <span className="asr-health-pill" data-status={status} data-tone={tone}>{status}</span>
    </summary>
    <div className="asr-health-report-body">
      {report?.available && report.stale && <p className="asr-health-note">These results are historical, not current health. Check again after the next automatic report.</p>}
      {report?.error && <div className="asr-health-note">ASR could not complete this report. <details><summary>Technical details</summary>{report.error}</details></div>}
      {!loading && !report?.available && (container
        ? <p className="asr-health-note">This container installation does not have a host health report available in ASR. Use your host administrator’s monitoring tools to check the radio and services. Missing host reports do not mean the node is offline.</p>
        : <p className="asr-health-note">No report is available. This does not mean the node is offline. If it remains unavailable, ask your administrator to check the automatic reports.</p>)}
      {report && issues.length > 0 && <ul className="asr-health-list">{issues.map((group, i) => <GroupItem key={i} group={group} report={report} refresh={refresh} />)}</ul>}
      {report && passed.length > 0 && <details className="asr-health-passed" open={!issues.length ? true : undefined}>
        <summary>{passed.reduce((n, g) => n + g.checks.length, 0)} passed</summary>
        <ul className="asr-health-list">{passed.map((group, i) => <GroupItem key={i} group={group} report={report} refresh={refresh} />)}</ul>
      </details>}
    </div>
  </details>
}

export default function SystemHealthPanel({ onClose, reports, loading, refresh }: { onClose: () => void; reports: (Report | null)[]; loading: boolean; refresh?: () => Promise<void> }) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
      const buttons = document.querySelectorAll<HTMLButtonElement>('.allscan-lcars-access-admin, .allscan-menu-button')
      Array.from(buttons).find(button => button.getClientRects().length > 0)?.focus()
    }
  }, [])
  const tones = reports.flatMap(r => r?.available && r.stale === false ? r.checks.map(checkTone) : [])
  const overall: Tone = loading ? 'neutral' : worst([...reports.map(r => statusTone(reportStatus(r))), ...tones])
  const counts = countLabels.flatMap(([tone, one, many]) => {
    const n = tones.filter(t => t === tone).length
    return n ? [{ tone, text: `${n} ${n === 1 ? one : many}` }] : []
  })
  return <dialog ref={dialogRef} className="asr-system-health" aria-labelledby="asr-system-health-title"
    onCancel={event => { event.preventDefault(); onClose() }}>
    <header className="asr-health-header">
      <h2 id="asr-system-health-title">System Health &amp; Integrity</h2>
      <button type="button" autoFocus aria-label="Close System Health &amp; Integrity" onClick={onClose}>×</button>
    </header>
    <section className="asr-health-summary" data-tone={overall}>
      <span className="asr-health-dot" data-tone={overall} aria-hidden="true" />
      <div>
        <strong>{loading ? 'Checking…' : headlines[overall]}</strong>
        <p role="status" className="asr-health-operation">{operatingSummary(reports[0], loading)}</p>
        {!loading && counts.length > 0 && <ul className="asr-health-counts" aria-label="Check summary">
          {counts.map(c => <li key={c.tone} data-tone={c.tone}>{c.text}</li>)}
        </ul>}
      </div>
    </section>
    <div className="asr-health-grid">{reports.map((report, index) => <ReportSection key={endpoints[index]} report={report} index={index} loading={loading} refresh={refresh} />)}</div>
    <p className="asr-health-footnote">These checks do not test live audio. Red means a check failed. Amber means something should be reviewed. Grey means a check is not set up or could not be verified, which does not mean the radio is offline.</p>
  </dialog>
}
