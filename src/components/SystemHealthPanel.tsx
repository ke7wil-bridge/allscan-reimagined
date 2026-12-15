import { useEffect, useRef, useState } from 'react'
import { asrPath } from '../lib/allscanLive'
import './SystemHealthPanel.css'

type Check = { name?: string; unit?: string; kind?: string; mode?: string; node?: string; ok?: boolean; state?: string; detail?: string; action?: string; warning?: boolean }
export type Report = { available: boolean; stale: boolean; ok: boolean; checkedEpoch?: number; checks: Check[]; error?: string }
const endpoints = ['post-reboot-health', 'version-drift'] as const
const labels = ['Runtime health', 'Installation integrity']
function unverified(check: Check) {
  return ['configured-not-connectivity-verified', 'transport-unverified', 'not-enrolled'].includes(check.state || '')
}
function reportStatus(report: Report | null): string {
  if (!report?.available) return 'Unavailable'
  if (report.stale !== false) return 'Stale'
  if (report.checks.some(c => c.ok !== true && !unverified(c))) return 'Needs attention'
  if (!report.checks.length || report.checks.some(unverified)) return 'Not fully verified'
  if (report.ok !== true) return 'Needs attention'
  if (report.checks.some(c => c.warning)) return 'Warning'
  return 'Healthy'
}
export function healthAttention(reports: (Report | null)[], loading: boolean): 'red' | 'yellow' | null {
  if (loading) return null
  const statuses = reports.map(reportStatus)
  return statuses.includes('Needs attention') ? 'red' : statuses.some(s => s !== 'Healthy') ? 'yellow' : null
}
export function HealthMenuDot({ attention }: { attention: 'red' | 'yellow' | null }) {
  if (!attention) return null
  const label = attention === 'red' ? 'System health failure' : 'System health warning'
  return <span className="asr-health-menu-dot" data-attention={attention} role="img" aria-label={label} title={label} />
}
export function useSystemHealth(admin: boolean, username: string) {
  const [snapshot, setSnapshot] = useState<{ username: string; reports: (Report | null)[] } | null>(null)
  useEffect(() => {
    if (!admin) { setSnapshot(null); return }
    let active = true
    let pending = false
    const controller = new AbortController()
    async function refresh() {
      if (pending || document.hidden) return
      pending = true
      const reports = await Promise.all(endpoints.map(async action => {
        try {
          const response = await fetch(`${asrPath('asr-api.php')}?action=${action}`, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]) })
          if (!response.ok) return null
          const data = await response.json()
          if (!data || typeof data !== 'object' || !Array.isArray(data.checks) || data.checks.some((c: unknown) => !c || typeof c !== 'object')) return null
          return data as Report
        } catch { return null }
      }))
      pending = false
      if (active) setSnapshot({ username, reports })
    }
    void refresh()
    const timer = window.setInterval(refresh, 60000)
    document.addEventListener('visibilitychange', refresh)
    return () => { active = false; controller.abort(); window.clearInterval(timer); document.removeEventListener('visibilitychange', refresh) }
  }, [admin, username])
  const current = admin && snapshot?.username === username ? snapshot : null
  return { reports: current?.reports ?? [null, null], loading: !current }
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
