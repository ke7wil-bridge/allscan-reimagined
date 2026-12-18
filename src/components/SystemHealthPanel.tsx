import { useEffect, useRef } from 'react'
import { endpoints, reportStatus, unverified, type Check, type Report } from '../lib/systemHealth'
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
function groupedChecks(checks: Check[]) {
  const groups: { title: string; bridge: boolean; checks: Check[] }[] = []
  const bridges = new Map<string, (typeof groups)[number]>()
  for (const check of checks) {
    const bridge = !!(check.kind && Object.hasOwn(bridgeCheckLabels, check.kind) && check.mode && check.node)
    const title = ownerTitle(check)
    if (bridge) {
      const key = JSON.stringify([check.mode!.toLowerCase(), check.node])
      const existing = bridges.get(key)
      if (existing) { existing.checks.push(check); continue }
      const group = { title: `${check.mode!.toUpperCase()} ${check.node}`, bridge, checks: [check] }
      bridges.set(key, group)
      groups.push(group)
    } else groups.push({ title, bridge, checks: [check] })
  }
  return groups
}

export default function SystemHealthPanel({ onClose, reports, loading }: { onClose: () => void; reports: (Report | null)[]; loading: boolean }) {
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
  return <dialog ref={dialogRef} className="asr-system-health" aria-labelledby="asr-system-health-title"
    onCancel={event => { event.preventDefault(); onClose() }}>
    <header className="asr-health-header">
      <h2 id="asr-system-health-title">System Health &amp; Integrity</h2>
      <button type="button" autoFocus aria-label="Close System Health &amp; Integrity" onClick={onClose}>×</button>
    </header>
    <p role="status" className="asr-health-operation">{operatingSummary(reports[0], loading)}</p>
    <p>These checks do not test live audio. A red or yellow alert does not always mean the radio is offline. Open a report to see the problem and what to do.</p>
    <div className="asr-health-grid">{reports.map((report, index) => {
      const status = loading ? 'Checking…' : reportStatus(report)
      return <details key={endpoints[index]} className="asr-health-report">
        <summary><strong>{labels[index]}</strong><span data-status={status}>{status}</span></summary>
        {report?.containerReportUnavailable === true && !report.available ? null : <><p>{loading ? 'Checking…' : report?.checkedEpoch ? `Last checked: ${new Date(report.checkedEpoch * 1000).toLocaleString()}` : 'No confirmed check time.'}</p>
        {report?.stale && <p>These results are historical, not current health. Check again after the next automatic report.</p>}</>}
        {report?.error && <div>ASR could not complete this report. <details><summary>Technical details</summary>{report.error}</details></div>}
        {!loading && !report?.available && (report?.containerReportUnavailable === true ? <p>This container installation does not have a host health report available in ASR. Use your host administrator’s monitoring tools to check the radio and services. Missing host reports do not mean the node is offline.</p> : <p>No report is available. This does not mean the node is offline. If it remains unavailable, ask your administrator to check the automatic reports.</p>)}
        {report?.checks.length ? <ul>{groupedChecks(report.checks).map((group, i) => <li key={i}>
          <strong>{group.title}</strong>
          {group.checks.map((check, j) => <div className="asr-health-check-detail" key={j}>
          {group.bridge && <span className="asr-health-check-label">{bridgeCheckLabels[check.kind!]}</span>}
          <span className="asr-health-check-status" data-status={report.stale !== false ? 'Stale' : unverified(check) ? 'Not fully verified' : check.ok !== true ? 'Fail' : check.warning ? 'Warning' : 'Pass'}>{report.stale !== false ? 'Stale' : unverified(check) ? 'Not fully verified' : check.ok !== true ? 'Fail' : check.state === 'manual-disconnect' ? 'Intentionally disconnected' : check.warning ? 'Warning' : 'Pass'}</span>
          {report.stale !== false ? <span>Previous result only. Wait for a current report before taking action.</span> : <>
          <span>{ownerCopy(check).explanation}</span><span><strong>What to do:</strong> {ownerCopy(check).action}</span>
          </>}
          {(check.name === 'managed-config' && check.ok !== true && report.stale === false && (check.state === 'not-enrolled' || check.detail === 'configuration differs from reviewed baseline')) && (report.settingsReviewAvailable === false ? <p>Review and approval are not available on this installation. Review saved settings in Settings and ask your host administrator to verify them. No settings have been approved.</p> : <HealthSettingsReview />)}
          <details className="asr-health-technical"><summary>Technical details</summary>
            {[check.name, check.unit, check.kind, check.state, check.detail, check.action].filter(Boolean).map((value, index) => <div key={index}>{value}</div>)}
          </details>
          </div>)}
        </li>)}</ul> : null}
      </details>
    })}</div>
  </dialog>
}
