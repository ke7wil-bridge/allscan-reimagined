import { useEffect, useRef, useState } from 'react'
import { asrPath } from '../lib/allscanLive'
import './SystemHealthPanel.css'

type Check = { name?: string; unit?: string; kind?: string; mode?: string; node?: string; ok?: boolean; state?: string; detail?: string; action?: string; warning?: boolean }
type Report = { available: boolean; stale: boolean; ok: boolean; checkedEpoch?: number; checks: Check[]; error?: string }
const endpoints = ['post-reboot-health', 'version-drift'] as const
const labels = ['Runtime health', 'Installation integrity']
function reportStatus(report: Report | null): string {
  if (!report?.available) return 'Unavailable'
  if (report.stale !== false) return 'Stale'
  if (report.ok !== true || report.checks.some(c => c.ok !== true)) return 'Needs attention'
  if (!report.checks.length || report.checks.some(c => c.state === 'configured-not-connectivity-verified')) return 'Not fully verified'
  if (report.checks.some(c => c.warning)) return 'Warning'
  return 'Healthy'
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

export default function SystemHealthPanel({ onClose }: { onClose: () => void }) {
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
  const [reports, setReports] = useState<(Report | null)[]>([null, null])
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let active = true
    let pending = false
    const controller = new AbortController()
    async function refresh() {
      if (pending) return
      pending = true
      const results = await Promise.all(endpoints.map(async action => {
        try {
          const response = await fetch(`${asrPath('asr-api.php')}?action=${action}`, { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]) })
          if (!response.ok) return null
          const data = await response.json()
          if (!data || typeof data !== 'object' || !Array.isArray(data.checks) || data.checks.some((c: unknown) => !c || typeof c !== 'object')) return null
          return data as Report
        } catch { return null }
      }))
      pending = false
      if (active) { setReports(results); setLoading(false) }
    }
    void refresh()
    const timer = window.setInterval(() => { if (!document.hidden) void refresh() }, 60000)
    return () => { active = false; controller.abort(); window.clearInterval(timer) }
  }, [])
  const [alertAvailable, setAlertAvailable] = useState(false)
  const [alertEnabled, setAlertEnabled] = useState(false)
  const [alertRecipient, setAlertRecipient] = useState('')
  const [alertBusy, setAlertBusy] = useState(true)
  const [alertMessage, setAlertMessage] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    async function loadAlerts() {
      try {
        const response = await fetch(`${asrPath('asr-api.php')}?action=health-alert-settings`, {
          credentials: 'same-origin', cache: 'no-store',
          headers: { 'X-ASR-Requested-With': 'settings-admin' },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])
        })
        const data = await response.json()
        if (!response.ok || data.ok !== true || typeof data.enabled !== 'boolean' || typeof data.recipient !== 'string') throw new Error()
        if (!controller.signal.aborted) {
          setAlertEnabled(data.enabled)
          setAlertRecipient(data.recipient)
          setAlertAvailable(true)
        }
      } catch {
        if (!controller.signal.aborted) setAlertMessage('Email settings unavailable on this installation.')
      } finally {
        if (!controller.signal.aborted) setAlertBusy(false)
      }
    }
    void loadAlerts()
    return () => controller.abort()
  }, [])
  async function saveAlerts() {
    setAlertBusy(true)
    setAlertMessage('')
    try {
      const response = await fetch(`${asrPath('asr-api.php')}?action=health-alert-save`, {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'X-ASR-Requested-With': 'settings-admin' },
        body: new URLSearchParams({ enabled: alertEnabled ? '1' : '0', recipient: alertEnabled ? alertRecipient.trim() : '' }),
        signal: AbortSignal.timeout(15000)
      })
      const data = await response.json()
      if (!response.ok || data.ok !== true || typeof data.enabled !== 'boolean' || typeof data.recipient !== 'string') {
        throw new Error(typeof data.error === 'string' ? data.error : 'Unable to save email settings.')
      }
      setAlertEnabled(data.enabled)
      setAlertRecipient(data.recipient)
      setAlertMessage('Email alert settings saved.')
    } catch (error) {
      setAlertMessage(error instanceof Error ? error.message : 'Unable to save email settings.')
    } finally { setAlertBusy(false) }
  }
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
          <span className="asr-health-check-status" data-status={report.stale !== false ? 'Stale' : check.ok !== true ? 'Fail' : check.state === 'configured-not-connectivity-verified' ? 'Not fully verified' : check.warning ? 'Warning' : 'Pass'}>{check.ok !== true ? 'Fail' : check.state === 'manual-disconnect' ? 'Intentionally disconnected' : check.state === 'configured-not-connectivity-verified' ? 'Connectivity not verified' : check.warning ? 'Warning' : 'Pass'}{check.state ? ` · ${check.state}` : ''}</span>
          {check.detail && <span>{check.detail}</span>}{check.action && <span>{check.action}</span>}
          </div>)}
        </li>)}</ul> : null}
      </details>
    })}</div>
    <section className="asr-health-alerts" aria-labelledby="asr-health-alerts-title">
      <h3 id="asr-health-alerts-title">System Health Email Alerts</h3>
      <p>Optional alerts for this node after two failed health checks, followed by a recovery notice. A working local SMTP relay is required.</p>
      <form onSubmit={event => { event.preventDefault(); void saveAlerts() }}>
        <label className="asr-health-toggle"><input type="checkbox" checked={alertEnabled}
          disabled={alertBusy || !alertAvailable} onChange={event => setAlertEnabled(event.target.checked)} />
          Enable System Health Email Alerts</label>
        <label htmlFor="asr-health-recipient">Recipient email</label>
        <input id="asr-health-recipient" type="email" autoComplete="email" maxLength={254} required={alertEnabled}
          value={alertRecipient} disabled={alertBusy || !alertAvailable || !alertEnabled}
          onChange={event => setAlertRecipient(event.target.value)} />
        <button type="submit" disabled={alertBusy || !alertAvailable}>Save email settings</button>
      </form>
      <p role="status" aria-live="polite">{alertMessage || (alertBusy ? 'Loading email settings…' : '')}</p>
    </section>
  </dialog>
}
