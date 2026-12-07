import { useEffect, useState } from 'react'
import { asrPath } from '../lib/allscanLive'
import './SystemHealthPanel.css'

type Check = { name?: string; unit?: string; kind?: string; mode?: string; node?: string; ok?: boolean; state?: string; detail?: string; action?: string; warning?: boolean }
type Report = { available: boolean; stale: boolean; ok: boolean; checkedEpoch?: number; checks: Check[]; error?: string }
const endpoints = ['post-reboot-health', 'version-drift'] as const
const labels = ['Runtime health', 'Installation integrity']
export function reportStatus(report: Report | null): string {
  if (!report?.available) return 'Unavailable'
  if (report.stale !== false) return 'Stale'
  if (report.ok !== true || report.checks.some(c => c.ok !== true)) return 'Needs attention'
  if (!report.checks.length || report.checks.some(c => c.state === 'configured-not-connectivity-verified')) return 'Not fully verified'
  if (report.checks.some(c => c.warning)) return 'Warning'
  return 'Healthy'
}
export default function SystemHealthPanel() {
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
  return <section className="asr-system-health" aria-label="System health and integrity">
    <h2>System health &amp; integrity</h2>
    <div className="asr-health-grid">{reports.map((report, index) => {
      const status = loading ? 'Checking…' : reportStatus(report)
      return <details key={endpoints[index]} className="asr-health-report">
        <summary><strong>{labels[index]}</strong><span data-status={status}>{status}</span></summary>
        <p>{report?.checkedEpoch ? `Last checked: ${new Date(report.checkedEpoch * 1000).toLocaleString()}` : 'No verified report timestamp.'}</p>
        {report?.stale && <p>Report is stale; listed results are historical, not current health.</p>}
        {report?.error && <p>{report.error}</p>}
        {!report?.available && <p>Health report unavailable. Check the corresponding ASR reporting timer.</p>}
        {report?.checks.length ? <ul>{report.checks.map((check, i) => <li key={i}>
          <strong>{check.name || check.unit || [check.mode?.toUpperCase(), check.node].filter(Boolean).join(' ') || check.kind || 'Check'}</strong>
          <span>{check.state === 'manual-disconnect' ? 'Intentionally disconnected' : check.state === 'configured-not-connectivity-verified' ? 'Connectivity not verified' : check.warning ? 'Warning' : check.ok === true ? 'Pass' : 'Fail'}{check.state ? ` · ${check.state}` : ''}</span>
          {check.detail && <span>{check.detail}</span>}{check.action && <span>{check.action}</span>}
        </li>)}</ul> : null}
      </details>
    })}</div>
  </section>
}
