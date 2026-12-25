import { asrPath } from './allscanLive'

export type AssistantItem = { key: string; group: string; label: string; private: boolean }
export type AssistantSettings = {
  provider: 'quick' | 'local' | 'cloud'; localUrl: string; cloudUrl: string; model: string
  share: string[]; items: AssistantItem[]; keySaved: boolean
  capabilities?: { label: string; ok: boolean; detail: string }[]
}
export type AssistantStatus = {
  ok: boolean; enabled: boolean; mode: 'quick' | 'local' | 'cloud'
  canUse: boolean; canAct?: boolean; canConfigure: boolean; settings?: AssistantSettings
}

const api = (action: string) => `${asrPath('asr-api.php')}?action=${action}`

export async function fetchAssistantStatus(): Promise<AssistantStatus | null> {
  try {
    const response = await fetch(api('assistant-status'), { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(10000) })
    const data = await response.json()
    return response.ok && data?.ok === true ? data as AssistantStatus : null
  } catch { return null }
}

async function post(action: string, header: string, body: URLSearchParams): Promise<Record<string, unknown>> {
  let response: Response
  try {
    response = await fetch(api(action), {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': header },
      body, signal: AbortSignal.timeout(40000),
    })
  } catch { throw new Error('Could not reach this node. Check your connection and try again.') }
  const data = await response.json().catch(() => null)
  if (!response.ok || data?.ok !== true) throw new Error(typeof data?.error === 'string' ? data.error : typeof data?.message === 'string' ? data.message : 'That did not work. Try again.')
  return data
}

export async function saveAssistantSettings(value: {
  enabled: boolean; provider: string; localUrl: string; cloudUrl: string; model: string
  share: string[]; apiKey: string; clearKey: boolean
}): Promise<AssistantStatus> {
  const body = new URLSearchParams({
    enabled: value.enabled ? '1' : '0', provider: value.provider, localUrl: value.localUrl, cloudUrl: value.cloudUrl,
    model: value.model, shareJson: JSON.stringify(value.share), apiKey: value.apiKey, clearKey: value.clearKey ? '1' : '0',
  })
  return await post('assistant-settings-save', 'assistant-settings', body) as unknown as AssistantStatus
}

export type AssistantAction = { action: 'connect' | 'disconnect' | 'monitor' | 'localmonitor'; node: string }
const ACTIONS = ['connect', 'disconnect', 'monitor', 'localmonitor']

export async function askAssistant(text: string): Promise<{ text: string; mode: string; actions: AssistantAction[] }> {
  const data = await post('assistant-ask', 'assistant', new URLSearchParams({ text }))
  const actions = (Array.isArray(data.actions) ? data.actions : []).filter((a): a is AssistantAction => !!a && typeof a === 'object' && ACTIONS.includes((a as AssistantAction).action) && /^[0-9]{1,7}$/.test(String((a as AssistantAction).node))).slice(0, 1)
  return { text: String(data.text ?? ''), mode: String(data.mode ?? 'quick'), actions }
}

export const modeLabel = (mode: string) => mode === 'local' ? 'Model on your computer' : mode === 'cloud' ? 'Cloud model' : 'Quick answers'
