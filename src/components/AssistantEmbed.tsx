import { useEffect, useState } from 'react'
import AssistantSettingsDialog from './AssistantSettings'
import { fetchAssistantStatus, type AssistantStatus } from '../lib/assistant'
import './Assistant.css'

/** ASR Assist settings as a plain page section, shown inside Settings > My Account (no dashboard behind it). */
export default function AssistantEmbed() {
  const [status, setStatus] = useState<AssistantStatus | null>(null)
  const [loaded, setLoaded] = useState(false)
  useEffect(() => { void fetchAssistantStatus().then(next => { setStatus(next); setLoaded(true) }) }, [])
  if (!loaded) return <p role="status" style={{ padding: 12 }}>Loading…</p>
  if (!status?.canUse && !status?.canConfigure) return <p style={{ padding: 12 }}>ASR Assist is off, or you need to sign in. An admin can turn it on from this page.</p>
  return <AssistantSettingsDialog status={status} isAdmin={!!status.canConfigure} embedded onSaved={setStatus} onClose={() => {}} />
}
