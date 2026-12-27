import { lazy, Suspense, useEffect, useState } from 'react'
import { fetchAssistantStatus, type AssistantAction, type AssistantStatus } from '../lib/assistant'
import './Assistant.css'

const AssistantChat = lazy(() => import('./AssistantChat'))
const AssistantSettingsDialog = lazy(() => import('./AssistantSettings'))

/** Loads the assistant UI only when it is needed: the chat when it is on, the settings when an admin opens them. */
export default function AssistantHost({ loggedIn, isAdmin, username, settingsOpen, onCloseSettings, onAction }: {
  loggedIn: boolean; isAdmin: boolean; username: string; settingsOpen: boolean; onCloseSettings: () => void
  onAction?: (item: AssistantAction) => Promise<void>
}) {
  const [status, setStatus] = useState<AssistantStatus | null>(null)
  useEffect(() => {
    let cancelled = false
    if (loggedIn) void fetchAssistantStatus().then(next => { if (!cancelled) setStatus(next) })
    else void Promise.resolve().then(() => { if (!cancelled) setStatus(null) })
    return () => { cancelled = true }
  }, [loggedIn, username])
  return <>
    {status?.canUse ? <Suspense fallback={null}><AssistantChat mode={status.mode} key={username} onAction={status.canAct ? onAction : undefined} /></Suspense> : null}
    {settingsOpen && (isAdmin || status?.canUse) ? <Suspense fallback={null}>
      <AssistantSettingsDialog status={status} isAdmin={isAdmin} onSaved={next => setStatus(next)} onClose={onCloseSettings} />
    </Suspense> : null}
  </>
}
