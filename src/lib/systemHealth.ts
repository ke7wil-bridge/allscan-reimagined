import { useCallback, useEffect, useRef, useState } from 'react'
import { asrPath } from './allscanLive'

export type Check = { name?: string; unit?: string; kind?: string; mode?: string; node?: string; ok?: boolean; state?: string; detail?: string; action?: string; warning?: boolean }
export type Report = { available: boolean; stale: boolean; ok: boolean; checkedEpoch?: number; checks: Check[]; error?: string; containerReportUnavailable?: boolean; settingsReviewAvailable?: boolean }
export const endpoints = ['post-reboot-health', 'version-drift'] as const
export function unverified(check: Check) {
  return ['configured-not-connectivity-verified', 'transport-unverified', 'not-enrolled',
    'remote-ingest-unverified', 'remote-registration-unavailable', 'remote-status-stale',
    'remote-status-unavailable', 'link-state-unavailable', 'settings-save-in-progress',
    'probe-unavailable', 'storage-unverified'].includes(check.state || '')
}
// Tone drives colour everywhere: red only for real failures, amber for things
// to review, neutral grey for checks that are not set up or not verified.
export type Tone = 'pass' | 'neutral' | 'warning' | 'fail'
export const toneRank: Record<Tone, number> = { fail: 3, warning: 2, neutral: 1, pass: 0 }
const settingsChanged = (c: Check) => (c.name === 'managed-config' || c.kind === 'managed-config') && c.detail === 'configuration differs from reviewed baseline'
export function checkTone(check: Check): Tone {
  if (unverified(check)) return 'neutral'
  if (check.ok !== true) return settingsChanged(check) ? 'warning' : 'fail'
  return check.warning ? 'warning' : 'pass'
}
export function checkLabel(check: Check): string {
  if (check.state === 'not-enrolled') return 'Not set up'
  if (check.state === 'settings-save-in-progress') return 'Saving'
  if (unverified(check)) return 'Not verified'
  if (check.ok !== true) return settingsChanged(check) ? 'Needs review' : 'Problem'
  if (check.warning) return 'Warning'
  return check.state === 'manual-disconnect' ? 'Intentionally disconnected' : 'Passed'
}
export const NOT_APPLICABLE_DOCKER = 'Not applicable on Docker'
export function reportStatus(report: Report | null): string {
  if (report && !report.available && report.containerReportUnavailable === true) return NOT_APPLICABLE_DOCKER
  if (!report?.available) return 'Unavailable'
  if (report.stale !== false) return 'Stale'
  const tones = report.checks.map(checkTone)
  if (tones.includes('fail')) return 'Needs attention'
  if (tones.includes('warning')) return 'Warning'
  // An overall "not ok" with no failing check is unexplained, not a failure.
  if (!report.checks.length || report.checks.some(unverified) || report.ok !== true) return 'Not fully verified'
  return 'Healthy'
}
export function statusTone(status: string): Tone {
  return status === 'Healthy' ? 'pass' : status === 'Needs attention' ? 'fail' : status === 'Warning' ? 'warning' : 'neutral'
}
export function healthAttention(reports: (Report | null)[], loading: boolean): 'red' | 'yellow' | null {
  if (loading) return null
  const tones = reports.map(report => statusTone(reportStatus(report)))
  return tones.includes('fail') ? 'red' : tones.includes('warning') ? 'yellow' : null
}
export function useSystemHealth(admin: boolean, username: string) {
  const identity = admin ? username : null
  const [owner, setOwner] = useState(identity)
  const [snapshot, setSnapshot] = useState<{ username: string; reports: (Report | null)[] } | null>(null)
  const refreshRef = useRef<(force?: boolean) => Promise<void>>(async () => {})
  if (owner !== identity) {
    setOwner(identity)
    setSnapshot(null)
  }
  useEffect(() => {
    if (!admin) return
    let active = true
    let pending = false
    let queued = false
    const controller = new AbortController()
    async function refresh(force = false) {
      if (pending) { queued ||= force; return }
      if (document.hidden && !force) return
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
      if (active && queued) { queued = false; await refresh(true) }
    }
    const tick = () => void refresh()
    refreshRef.current = refresh
    tick()
    const timer = window.setInterval(tick, 60000)
    document.addEventListener('visibilitychange', tick)
    return () => { active = false; refreshRef.current = async () => {}; controller.abort(); window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [admin, username])
  const current = admin && owner === identity && snapshot?.username === username ? snapshot : null
  const refresh = useCallback(() => refreshRef.current(true), [])
  return { reports: current?.reports ?? [null, null], loading: !current, refresh }
}
