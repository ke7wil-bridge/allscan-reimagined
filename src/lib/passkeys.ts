// Optional WebAuthn passkey sign-in (issue #434). Uses the browser's native
// WebAuthn API only; all verification happens on the node.
import { asrPath } from './allscanLive'

const API = asrPath('asr-api.php')
const USED_KEY = 'asr.passkey.used'
const TAB_KEY = 'asr.passkey.tab'

export type PasskeyCredential = {
  id: string
  label: string
  created: number
  lastUsed: number
  current: boolean
}

export type PasskeyStatus = {
  enabled: boolean
  credentials?: PasskeyCredential[]
}

type ApiResult<T> = T & { ok: boolean; error?: string }

function toBase64Url(buffer: ArrayBuffer | null): string {
  if (!buffer) return ''
  const bytes = new Uint8Array(buffer)
  let binary = ''
  for (const byte of bytes) binary += String.fromCharCode(byte)
  const base64 = btoa(binary)
  let end = base64.length
  while (end > 0 && base64[end - 1] === '=') end--
  return base64.slice(0, end).replace(/\+/g, '-').replace(/\//g, '_')
}

function fromBase64Url(value: string): ArrayBuffer {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((value.length + 3) % 4)
  const binary = atob(padded)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index)
  return bytes.buffer
}

function storageGet(storage: () => Storage, key: string): string | null {
  try { return storage().getItem(key) } catch { return null }
}

function storageSet(storage: () => Storage, key: string, value: string | null) {
  try {
    if (value === null) storage().removeItem(key)
    else storage().setItem(key, value)
  } catch {
    // Private windows may block storage; passkeys still work without it.
  }
}

/** True when this browser can attempt WebAuthn at all. */
export function passkeysSupported(): boolean {
  return typeof window !== 'undefined' && window.isSecureContext === true
    && typeof window.PublicKeyCredential === 'function' && typeof navigator.credentials?.get === 'function'
}

/** This device has signed in with a passkey before: offer it first. */
export function passkeyPreferred(): boolean {
  return storageGet(() => window.localStorage, USED_KEY) === '1'
}

/**
 * Passkey sessions belong to the tab that signed in. sessionStorage survives
 * reloads and browser tab restore, but a genuinely new tab starts empty.
 * This is a dashboard policy, not a security boundary: see docs/passkeys.md.
 */
export function passkeyTabActive(): boolean {
  return storageGet(() => window.sessionStorage, TAB_KEY) === '1'
}

export function clearPasskeyTab() {
  storageSet(() => window.sessionStorage, TAB_KEY, null)
}

async function post<T>(action: string, body: unknown): Promise<ApiResult<T>> {
  const response = await fetch(`${API}?action=${action}`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-ASR-Requested-With': 'passkey' },
    body: JSON.stringify(body),
  })
  let payload: ApiResult<T>
  try {
    payload = (await response.json()) as ApiResult<T>
  } catch {
    throw new Error('Passkey service did not respond. Sign in with your password.')
  }
  if (!response.ok || payload.ok !== true) throw new Error(payload.error || 'Passkey request failed.')
  return payload
}

function describeBrowserError(error: unknown): Error {
  if (error instanceof DOMException) {
    if (error.name === 'NotAllowedError') return new Error('Passkey request was cancelled or timed out.')
    if (error.name === 'InvalidStateError') return new Error('This device already has a passkey for this account.')
    if (error.name === 'SecurityError') return new Error('Passkeys are not available at this address. Use the configured HTTPS address or your password.')
  }
  return error instanceof Error ? error : new Error('Passkey request failed.')
}

export async function fetchPasskeyStatus(): Promise<PasskeyStatus> {
  const response = await fetch(`${API}?action=passkey-status`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = (await response.json()) as ApiResult<PasskeyStatus>
  if (!response.ok || payload.ok !== true) throw new Error(payload.error || 'Passkey status could not be loaded.')
  return payload
}

export async function signInWithPasskey(): Promise<string> {
  const { publicKey } = await post<{ publicKey: Omit<AssertionOptions, 'allowCredentials'> }>('passkey-login-options', {})
  const assertion = await assert({ ...publicKey, allowCredentials: [] })
  const result = await post<{ username: string }>('passkey-login', assertion)
  storageSet(() => window.localStorage, USED_KEY, '1')
  storageSet(() => window.sessionStorage, TAB_KEY, '1')
  return result.username
}

type CreationOptions = {
  challenge: string
  rp: { id: string; name: string }
  user: { id: string; name: string; displayName: string }
  pubKeyCredParams: { type: 'public-key'; alg: number }[]
  timeout: number
  attestation: AttestationConveyancePreference
  authenticatorSelection: AuthenticatorSelectionCriteria
  excludeCredentials: { type: 'public-key'; id: string }[]
}

type AssertionOptions = {
  challenge: string
  rpId: string
  timeout: number
  userVerification: UserVerificationRequirement
  allowCredentials: { type: 'public-key'; id: string }[]
}

async function assert(publicKey: AssertionOptions) {
  let credential: PublicKeyCredential | null
  try {
    credential = (await navigator.credentials.get({
      publicKey: {
        challenge: fromBase64Url(publicKey.challenge),
        rpId: publicKey.rpId,
        timeout: publicKey.timeout,
        userVerification: publicKey.userVerification,
        allowCredentials: publicKey.allowCredentials.map((item) => ({ type: item.type, id: fromBase64Url(item.id) })),
      },
    })) as PublicKeyCredential | null
  } catch (error) {
    throw describeBrowserError(error)
  }
  if (!credential) throw new Error('Passkey request was cancelled.')
  const response = credential.response as AuthenticatorAssertionResponse
  return {
    id: credential.id,
    response: {
      clientDataJSON: toBase64Url(response.clientDataJSON),
      authenticatorData: toBase64Url(response.authenticatorData),
      signature: toBase64Url(response.signature),
      userHandle: toBase64Url(response.userHandle),
    },
  }
}

/**
 * Adds a passkey. When the account already has one, the node first asks for
 * one of the existing passkeys (#594); onStep tells the user which prompt is next.
 */
export async function addPasskey(password: string, label: string, onStep?: (step: 'confirm' | 'create') => void): Promise<PasskeyCredential[]> {
  const stepUpOptions = await post<{ required: boolean; publicKey?: AssertionOptions }>('passkey-stepup-options', { password })
  let stepUp: Awaited<ReturnType<typeof assert>> | undefined
  if (stepUpOptions.required && stepUpOptions.publicKey) {
    onStep?.('confirm')
    stepUp = await assert(stepUpOptions.publicKey)
  }
  onStep?.('create')
  const { publicKey } = await post<{ publicKey: CreationOptions }>('passkey-register-options', { password, ...(stepUp ? { stepUp } : {}) })
  let credential: PublicKeyCredential | null
  try {
    credential = (await navigator.credentials.create({
      publicKey: {
        ...publicKey,
        challenge: fromBase64Url(publicKey.challenge),
        user: { ...publicKey.user, id: fromBase64Url(publicKey.user.id) },
        excludeCredentials: publicKey.excludeCredentials.map((item) => ({ type: item.type, id: fromBase64Url(item.id) })),
      },
    })) as PublicKeyCredential | null
  } catch (error) {
    throw describeBrowserError(error)
  }
  if (!credential) throw new Error('Passkey request was cancelled.')
  const response = credential.response as AuthenticatorAttestationResponse
  const result = await post<{ credentials: PasskeyCredential[] }>('passkey-register', {
    id: credential.id,
    label,
    response: {
      clientDataJSON: toBase64Url(response.clientDataJSON),
      attestationObject: toBase64Url(response.attestationObject),
    },
  })
  storageSet(() => window.localStorage, USED_KEY, '1')
  markPasskeysSeen(publicKey.user.name, result.credentials, credential.id)
  return result.credentials
}

const SEEN_KEY = 'asr.passkey.seen'

function seenKey(username: string) {
  return `${SEEN_KEY}:${username}`
}

function readSeen(username: string): Set<string> | null {
  const raw = storageGet(() => window.localStorage, seenKey(username))
  if (raw === null) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    return new Set(Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : [])
  } catch {
    return new Set()
  }
}

/**
 * Records passkeys this browser has been told about (#594). With `only`, just
 * that passkey is recorded, so one added elsewhere at the same time is still
 * announced. Stored per browser, so another device cannot silence the notice.
 */
export function markPasskeysSeen(username: string, credentials: PasskeyCredential[], only?: string) {
  const seen = readSeen(username) ?? new Set<string>()
  for (const credential of credentials) if (only === undefined || credential.id === only) seen.add(credential.id)
  const current = new Set(credentials.map((credential) => credential.id))
  storageSet(() => window.localStorage, seenKey(username), JSON.stringify([...seen].filter((id) => current.has(id))))
}

/**
 * Passkeys added to the account since this browser last looked (#594). The
 * first look on a browser records the existing passkeys without a notice.
 */
export function unseenPasskeys(username: string, credentials: PasskeyCredential[]): PasskeyCredential[] {
  const seen = readSeen(username)
  if (seen === null) {
    markPasskeysSeen(username, credentials)
    return []
  }
  return credentials.filter((credential) => !seen.has(credential.id))
}

export async function removePasskey(password: string, credentialId: string): Promise<PasskeyCredential[]> {
  const result = await post<{ credentials: PasskeyCredential[] }>('passkey-revoke', { password, credentialId })
  return result.credentials
}
