import { useEffect, useRef } from 'react'
import { endpoints, reportStatus, unverified, type Check, type Report } from '../lib/systemHealth'
import './SystemHealthPanel.css'

const labels = ['Runtime health', 'Installation integrity']
export function HealthMenuDot({ attention }: { attention: 'red' | 'yellow' | null }) {
  if (!attention) return null
  const label = attention === 'red' ? 'System health failure' : 'System health warning'
  return <span className="asr-health-menu-dot" data-attention={attention} role="img" aria-label={label} title={label} />
}
const bridgeCheckLabels: Record<string, string> = {
  'bridge-config': 'Configuration',
  'bridge-link': 'Local AllStar link',
  'bridge-transport': 'Network transport',
}
function groupedChecks(checks: Check[]) {
  const groups: { title: string; bridge: boolean; checks: Check[] }[] = []
  const bridges = new Map<string, (typeof groups)[number]>()
  for (const check of checks) {
    const bridge = !!(check.kind && Object.hasOwn(bridgeCheckLabels, check.kind) && check.mode && check.node)
    const title = check.name || check.unit || [check.mode?.toUpperCase(), check.node].filter(Boolean).join(' ') || check.kind || 'Check'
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
    <div className="asr-health-grid">{reports.map((report, index) => {
      const status = loading ? 'Checking…' : reportStatus(report)
      return <details key={endpoints[index]} className="asr-health-report">
        <summary><strong>{labels[index]}</strong><span data-status={status}>{status}</span></summary>
        <p>{report?.checkedEpoch ? `Last checked: ${new Date(report.checkedEpoch * 1000).toLocaleString()}` : 'No verified report timestamp.'}</p>
        {report?.stale && <p>Report is stale; listed results are historical, not current health.</p>}
        {report?.error && <p>{report.error}</p>}
        {!report?.available && <p>Health report unavailable. Check the corresponding ASR reporting timer.</p>}
        {report?.checks.length ? <ul>{groupedChecks(report.checks).map((group, i) => <li key={i}>
          <strong>{group.title}</strong>
          {group.checks.map((check, j) => <div className="asr-health-check-detail" key={j}>
          {group.bridge && <span className="asr-health-check-label">{bridgeCheckLabels[check.kind!]}</span>}
          <span className="asr-health-check-status" data-status={report.stale !== false ? 'Stale' : unverified(check) ? 'Not fully verified' : check.ok !== true ? 'Fail' : check.warning ? 'Warning' : 'Pass'}>{unverified(check) ? 'Not fully verified' : check.ok !== true ? 'Fail' : check.state === 'manual-disconnect' ? 'Intentionally disconnected' : check.warning ? 'Warning' : 'Pass'}{check.state ? ` · ${check.state}` : ''}</span>
          {check.detail && <span>{check.detail}</span>}{check.action && <span>{check.action}</span>}
          </div>)}
        </li>)}</ul> : null}
      </details>
    })}</div>
  </dialog>
}
