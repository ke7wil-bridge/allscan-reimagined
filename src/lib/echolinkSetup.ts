import { asrPath } from './allscanLive'

// #160: EchoLink setup client. The password only ever travels in a POST body
// to echolink-control; status responses never contain it (passwordSet only).

const ASR_API = asrPath('asr-api.php')

export type EchoLinkFields = {
  call: string; name: string; qth: string; email: string; node: string; astnode: string
  maxstns: string; lat: string; lon: string; freq: string; tone: string
  power: string; height: string; gain: string; dir: string
}

export type EchoLinkGain = { db: number; source: 'node' | 'template' | 'default'; valid: boolean }
export type EchoLinkCheck = { id: string; ok: boolean | null; label: string; help?: string }
export type EchoLinkBackup = { id: string; reason: string; epoch: number; files: string[] }

export type EchoLinkStatus = {
  ok: true
  state: 'missing' | 'needs-setup' | 'disabled' | 'asterisk-down' | 'not-loaded' | 'running'
  reason: string
  installed: boolean
  configState: 'enabled' | 'disabled' | 'automatic-or-unspecified' | 'unknown'
  loaded: boolean
  asteriskRunning: boolean
  activeSessions?: number | null
  noChange?: boolean
  config: { present: boolean; fields: Partial<EchoLinkFields>; passwordSet: boolean; configured: boolean; missing: string[]; port?: string; origin?: 'hand-made' }
  localNodes: string[]
  gainNode: string | null
  gains: { rx?: EchoLinkGain; tx?: EchoLinkGain }
  gainLimits: { min: number; max: number; step: number; defaultRx: number; defaultTx: number; clipWarn: number }
  warnings: string[]
  backups: EchoLinkBackup[]
  checks?: EchoLinkCheck[]
  recentErrors?: string[]
  message?: string
  backup?: string
}

async function parse(response: Response, fallback: string): Promise<EchoLinkStatus> {
  let payload: (EchoLinkStatus & { error?: string }) | { ok?: false; error?: string }
  try {
    payload = await response.json()
  } catch {
    throw new Error(fallback)
  }
  if (!response.ok || payload.ok !== true) throw new Error(payload.error || fallback)
  return payload as EchoLinkStatus
}

export async function fetchEchoLinkStatus(verb: 'status' | 'diagnose' = 'status'): Promise<EchoLinkStatus> {
  const response = await fetch(`${ASR_API}?action=echolink-setup&verb=${verb}`, { credentials: 'same-origin', cache: 'no-store' })
  return parse(response, 'EchoLink status could not be loaded.')
}

export type EchoLinkControlVerb = 'apply' | 'gain' | 'enable' | 'disable' | 'rollback'

export async function echoLinkControl(verb: EchoLinkControlVerb, body: Record<string, string | number | boolean>): Promise<EchoLinkStatus> {
  const response = await fetch(`${ASR_API}?action=echolink-control&verb=${verb}`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-ASR-Requested-With': 'echolink-control' },
    body: JSON.stringify(body),
  })
  return parse(response, 'EchoLink change failed.')
}

export function formatDb(value: number) {
  return `${value > 0 ? '+' : ''}${value.toFixed(1)} dB`
}

function hasControl(text: string) {
  return Array.from(text).some((ch) => { const code = ch.charCodeAt(0); return code < 32 || code === 127 })
}

// Plain-language checks that mirror the helper, so most mistakes are caught
// before anything is sent. The helper re-validates everything.
export function validateEchoLinkForm(fields: EchoLinkFields, password: string, passwordSet: boolean, nodes: string[]): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!/^(?=[A-Z0-9]*\d)[A-Z0-9]{3,8}-[LR]$/.test(fields.call.trim().toUpperCase())) {
    errors.call = 'Use your callsign with -L (link) or -R (repeater), for example N0CALL-L.'
  }
  if (!password && !passwordSet) errors.pwd = 'Enter the password you use for EchoLink.'
  if (password && (password.length > 64 || password !== password.trim() || /;/.test(password) || hasControl(password))) {
    errors.pwd = 'Up to 64 characters, no semicolons and no spaces at the start or end.'
  }
  for (const key of ['name', 'qth'] as const) {
    const text = fields[key].trim()
    if (text.length < 1 || text.length > 40 || /[;[\]\\]/.test(text) || hasControl(text)) errors[key] = '1-40 characters, without ; [ ] or \\.'
  }
  if (!/^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}$/.test(fields.email.trim())) errors.email = 'Enter the email registered with EchoLink.'
  if (!/^[1-9]\d{0,6}$/.test(fields.node.trim())) errors.node = 'The node number EchoLink assigned to you (digits only).'
  if (!nodes.includes(fields.astnode)) errors.astnode = 'Choose the AllStar node EchoLink should connect to.'
  const max = Number(fields.maxstns)
  if (!Number.isInteger(max) || max < 1 || max > 50) errors.maxstns = 'A whole number from 1 to 50.'
  return errors
}

export function sessionText(count: number | null | undefined): string {
  if (typeof count !== 'number') return 'they may be interrupted'
  return count === 0 ? 'none are active now' : `${count} active now`
}
