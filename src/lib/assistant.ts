import { asrPath } from './allscanLive'

export type AssistantItem = { key: string; group: string; label: string; private: boolean }
export type AssistantSettings = {
  provider: 'quick' | 'local' | 'cloud'; localUrl: string; cloudUrl: string; model: string
  share: string[]; items: AssistantItem[]; keySaved: boolean
  capabilities?: { label: string; ok: boolean; detail: string }[]
}
export type AssistantStatus = {
  ok: boolean; enabled: boolean; mode: 'quick' | 'local' | 'cloud'
  canUse: boolean; canAct?: boolean; canActAdmin?: boolean; canConfigure: boolean; settings?: AssistantSettings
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

const NODE_ACTIONS = ['connect', 'disconnect', 'monitor', 'localmonitor', 'addfav', 'delfav'] as const
const ADMIN_ACTIONS = ['restart_asterisk', 'bridge_connect', 'bridge_disconnect', 'bridge_repair', 'kick', 'net_connect', 'net_disconnect', 'net_mode', 'update_check', 'update_install', 'update_rollback', 'reboot_node', 'schedule', 'ban', 'unban'] as const
export type AssistantAction = { action: typeof NODE_ACTIONS[number] | typeof ADMIN_ACTIONS[number] | 'custom_command'; node?: string; target?: string; bridge?: string; op?: string; pos?: string; state?: string; time?: string; sact?: string; days?: string; duration?: string }
const NAME = /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$/
const CALL = /^[A-Za-z0-9/-]{3,16}$/

/** Keep only well-formed actions from the allowlist; the page re-checks permission before running any. */
function cleanAction(value: unknown): AssistantAction | null {
  if (!value || typeof value !== 'object') return null
  const a = value as Record<string, unknown>, action = String(a.action ?? '')
  const str = (v: unknown) => typeof v === 'string' ? v : ''
  if ((NODE_ACTIONS as readonly string[]).includes(action)) return /^[0-9]{1,7}$/.test(str(a.node)) ? { action: action as AssistantAction['action'], node: str(a.node) } : null
  if (action === 'custom_command') return NAME.test(str(a.target)) ? { action, target: str(a.target) } : null
  if (!(ADMIN_ACTIONS as readonly string[]).includes(action)) return null
  if (action === 'ban' || action === 'unban') {
    const kind = str(a.bridge), target = str(a.target)
    return ['node', 'allstar-call', 'echolink-call'].includes(kind) && (kind === 'node' ? /^[0-9]{3,8}$/.test(target) : CALL.test(target)) ? { action, target, bridge: kind } : null
  }
  if (action === 'schedule') {
    const op = str(a.op)
    if (!['list', 'add', 'edit', 'toggle', 'delete', 'master_on', 'master_off', 'master_status'].includes(op)) return null
    const out: AssistantAction = { action: 'schedule', op }
    for (const key of ['pos', 'state', 'time', 'sact', 'node', 'days', 'duration'] as const) {
      const v = str(a[key]); if (!v) continue
      if (!/^[A-Za-z0-9:,]{1,12}$/.test(v)) return null
      out[key] = v
    }
    return out
  }
  if (action === 'restart_asterisk' || action === 'net_disconnect' || action === 'update_check' || action === 'update_install' || action === 'update_rollback' || action === 'reboot_node') return { action }
  if (action === 'kick') return CALL.test(str(a.target)) && (!str(a.bridge) || NAME.test(str(a.bridge))) ? { action, target: str(a.target), ...(str(a.bridge) ? { bridge: str(a.bridge) } : {}) } : null
  return NAME.test(str(a.target)) ? { action: action as AssistantAction['action'], target: str(a.target) } : null
}

export async function fetchAssistantCapabilities(): Promise<NonNullable<AssistantSettings['capabilities']>> {
  try {
    const response = await fetch(api('assistant-capabilities'), { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(30000) })
    const data = await response.json()
    return response.ok && data?.ok === true && Array.isArray(data.capabilities) ? data.capabilities : []
  } catch { return [] }
}

export async function runSchedule(item: AssistantAction): Promise<string> {
  const body = new URLSearchParams()
  for (const key of ['op', 'pos', 'state', 'time', 'sact', 'node', 'days', 'duration'] as const) if (item[key]) body.set(key, item[key] as string)
  const data = await post('assistant-schedule', 'assistant', body)
  return String(data.message ?? 'Done.')
}

export async function rebootNode(): Promise<string> {
  const data = await post('assistant-reboot', 'assistant', new URLSearchParams())
  return String(data.message ?? 'Reboot scheduled.')
}

export async function rollbackAsr(): Promise<{ version: string; jobId: string }> {
  const data = await post('assistant-rollback', 'assistant', new URLSearchParams())
  return { version: String(data.version ?? ''), jobId: String(data.jobId ?? '') }
}

export async function askAssistant(text: string): Promise<{ text: string; mode: string; actions: AssistantAction[] }> {
  const data = await post('assistant-ask', 'assistant', new URLSearchParams({ text }))
  const actions = (Array.isArray(data.actions) ? data.actions : []).map(cleanAction).filter((a): a is AssistantAction => a !== null).slice(0, 1)
  return { text: String(data.text ?? ''), mode: String(data.mode ?? 'quick'), actions }
}

export const modeLabel = (mode: string) => mode === 'local' ? 'Model on your computer' : mode === 'cloud' ? 'Cloud model' : 'Quick answers'
