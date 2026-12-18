import { useEffect, useState } from 'react'
import { asrPath } from './allscanLive'

export type Check = { name?: string; unit?: string; kind?: string; mode?: string; node?: string; ok?: boolean; state?: string; detail?: string; action?: string; warning?: boolean }
export type Report = { available: boolean; stale: boolean; ok: boolean; checkedEpoch?: number; checks: Check[]; error?: string; containerReportUnavailable?: boolean; settingsReviewAvailable?: boolean }
export const endpoints = ['post-reboot-health', 'version-drift'] as const
export function unverified(check: Check) {
  return ['configured-not-connectivity-verified', 'transport-unverified', 'not-enrolled',
    'remote-ingest-unverified', 'remote-registration-unavailable', 'remote-status-stale',
    'remote-status-unavailable', 'link-state-unavailable', 'settings-save-in-progress'].includes(check.state || '')
}
export const NOT_APPLICABLE_DOCKER = 'Not applicable on Docker'
export function reportStatus(report: Report | null): string {
  if (report && !report.available && report.containerReportUnavailable === true) return NOT_APPLICABLE_DOCKER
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
  return statuses.includes('Needs attention') ? 'red' : statuses.some(s => s !== 'Healthy' && s !== NOT_APPLICABLE_DOCKER) ? 'yellow' : null
}
export function useSystemHealth(admin: boolean, username: string) {
  const identity = admin ? username : null
  const [owner, setOwner] = useState(identity)
  const [snapshot, setSnapshot] = useState<{ username: string; reports: (Report | null)[] } | null>(null)
  if (owner !== identity) {
    setOwner(identity)
    setSnapshot(null)
  }
  useEffect(() => {
    if (!admin) return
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
  const current = admin && owner === identity && snapshot?.username === username ? snapshot : null
  return { reports: current?.reports ?? [null, null], loading: !current }
}
