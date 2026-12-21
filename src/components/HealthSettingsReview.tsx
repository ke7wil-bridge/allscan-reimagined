import { useState } from 'react'
import { asrPath } from '../lib/allscanLive'

type Preview = { ticket: string; firstApproval: boolean; node: string; bridges: {mode: string; node: string; managed: boolean; disconnected: boolean}[]; options: Record<string, boolean> }
async function request(action: string, body: object) {
  const response = await fetch(`${asrPath('asr-api.php')}?action=${action}`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-ASR-Requested-With': 'health-settings-review' },
    body: JSON.stringify(body), signal: AbortSignal.timeout(15000),
  })
  const data = await response.json()
  if (!response.ok || data?.ok !== true) throw new Error('Settings review could not be completed. Open a new review. If the problem continues, contact your administrator.')
  return data
}

export default function HealthSettingsReview({ onApproved }: { onApproved?: () => Promise<void> }) {
  const [preview, setPreview] = useState<Preview | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  async function openReview() {
    setBusy(true); setMessage(''); setConfirmed(false); setPreview(null)
    try {
      const data = await request('health-settings-preview', {})
      if (data.alreadyApproved === true) { setMessage('These settings are already approved.'); void onApproved?.() }
      else if (typeof data.ticket === 'string' && /^[a-f0-9]{64}$/.test(data.ticket) && Array.isArray(data.bridges) && typeof data.options === 'object') setPreview(data as Preview)
      else throw new Error('Invalid review')
    } catch { setMessage('Settings review is unavailable. Try again or contact your administrator. Nothing was approved.') }
    finally { setBusy(false) }
  }
  async function approve() {
    if (!preview || !confirmed || busy) return
    setBusy(true); setMessage('')
    try {
      const data = await request('health-settings-approve', { ticket: preview.ticket, confirm: true })
      if (data.approved !== true) throw new Error('Approval not confirmed')
      setMessage(data.refreshed === true
        ? 'Settings approved and checked again. No settings were changed and no services were restarted.'
        : 'Settings approved. No settings were changed and no services were restarted. The health report will update at its next automatic check.')
      void onApproved?.()
    } catch { setMessage('Approval could not be confirmed. Settings may have changed or the review expired. Open a new review to check the current status.') }
    finally { setPreview(null); setConfirmed(false); setBusy(false) }
  }
  return <details className="asr-health-review"><summary>Review and approve settings</summary>
    <p>First review your node settings in Settings. Approval records that the current saved settings are intentional; it does not repair the node or change any setting.</p>
    <p>For unexpected changes, use a known-good backup and its recovery preview instead of approving.</p>
    <button type="button" disabled={busy} onClick={() => void openReview()}>Open settings review</button>
    {preview && <div className="asr-health-review-content">
      <h3>{preview.firstApproval ? 'First approval' : 'Review changed settings'}</h3>
      <p>Node number: <strong>{preview.node}</strong></p>
      <p>{preview.bridges.length} configured bridges</p>
      <ul>{preview.bridges.map((bridge, i) => <li key={i}>{bridge.mode} {bridge.node} — {bridge.managed ? 'Managed connection' : 'Display only'}{bridge.disconnected ? ', intentionally disconnected' : ''}</li>)}</ul>
      {Object.entries(preview.options).map(([label, enabled]) => <div key={label}>{label}: {enabled ? 'On' : 'Off'}</div>)}
      <p>Passwords and advanced settings are not displayed here. Review them separately in Settings. Previous values cannot be reconstructed from the approval record.</p>
      <label className="asr-health-confirm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={event => setConfirmed(event.target.checked)} /> I reviewed all saved settings and confirm the changes are intentional.</label>
      <div className="asr-health-review-actions">
        <button type="button" disabled={busy || !confirmed} onClick={() => void approve()}>Approve reviewed settings</button>
        <button type="button" disabled={busy} onClick={() => { setPreview(null); setConfirmed(false); setMessage('Review cancelled. Nothing was approved.') }}>Cancel review</button>
      </div>
    </div>}
    {busy && <p role="status">Working…</p>}
    {message && <p role="status">{message}</p>}
  </details>
}
