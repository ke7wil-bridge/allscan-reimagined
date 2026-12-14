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
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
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
  const { publicKey } = await post<{ publicKey: { challenge: string; rpId: string; timeout: number; userVerification: UserVerificationRequirement } }>('passkey-login-options', {})
  let credential: PublicKeyCredential | null
  try {
    credential = (await navigator.credentials.get({
      publicKey: {
        challenge: fromBase64Url(publicKey.challenge),
        rpId: publicKey.rpId,
        timeout: publicKey.timeout,
        userVerification: publicKey.userVerification,
        allowCredentials: [],
      },
    })) as PublicKeyCredential | null
  } catch (error) {
    throw describeBrowserError(error)
  }
  if (!credential) throw new Error('Passkey request was cancelled.')
  const response = credential.response as AuthenticatorAssertionResponse
  const result = await post<{ username: string }>('passkey-login', {
    id: credential.id,
    response: {
      clientDataJSON: toBase64Url(response.clientDataJSON),
      authenticatorData: toBase64Url(response.authenticatorData),
      signature: toBase64Url(response.signature),
      userHandle: toBase64Url(response.userHandle),
    },
  })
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

export async function addPasskey(password: string, label: string): Promise<PasskeyCredential[]> {
  const { publicKey } = await post<{ publicKey: CreationOptions }>('passkey-register-options', { password })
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
  return result.credentials
}

export async function removePasskey(password: string, credentialId: string): Promise<PasskeyCredential[]> {
  const result = await post<{ credentials: PasskeyCredential[] }>('passkey-revoke', { password, credentialId })
  return result.credentials
}
