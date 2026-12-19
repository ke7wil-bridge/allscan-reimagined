import { useCallback, useEffect, useRef, useState } from 'react'
import {
  addPasskey,
  fetchPasskeyStatus,
  markPasskeysSeen,
  passkeyPreferred,
  passkeysSupported,
  removePasskey,
  signInWithPasskey,
  type PasskeyCredential,
} from '../lib/passkeys'

type PasskeySignInProps = {
  /** 'signin': nobody is signed in. 'confirm': a passkey session exists but this is a new tab. */
  mode: 'signin' | 'confirm'
  username?: string
  passwordHref: string
  onSignedIn: () => void
  onSignOut: () => void
  /** Return to a publicly readable dashboard without signing in. */
  onCancel?: () => void
}

/**
 * One sign-in screen with both choices. Passkey is offered first on devices
 * that have used one successfully; username and password are always shown.
 */
export function PasskeySignIn({ mode, username, passwordHref, onSignedIn, onSignOut, onCancel }: PasskeySignInProps) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const supported = passkeysSupported()
  const preferPasskey = supported && (mode === 'confirm' || passkeyPreferred())

  const start = async () => {
    setBusy(true)
    setMessage('')
    try {
      await signInWithPasskey()
      onSignedIn()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Passkey sign-in failed.')
    } finally {
      setBusy(false)
    }
  }

  const passkeyButton = supported ? (
    <button key="passkey" type="button" className={preferPasskey ? 'is-primary' : undefined} disabled={busy} onClick={() => void start()}>
      {busy ? 'Waiting for passkey…' : 'Sign in with passkey'}
    </button>
  ) : null
  const passwordLink = (
    <a key="password" href={passwordHref} className={preferPasskey ? undefined : 'is-primary'}>
      Sign in with username and password
    </a>
  )

  return (
    <main className="asr-passkey-signin min-h-screen bg-[#151515] text-[#eaf4f8] flex items-center justify-center px-6">
      <section className="asr-support-dialog asr-passkey-card" aria-labelledby="asr-passkey-signin-title">
        <h2 id="asr-passkey-signin-title">{mode === 'confirm' ? 'Confirm it’s you' : 'Sign in to AllScan Reimagined'}</h2>
        {mode === 'confirm' ? (
          <p>This is a new tab. Use your passkey{username ? ` for ${username}` : ''} to continue, or sign in another way.</p>
        ) : null}
        {!supported ? <p>Passkeys are not available in this browser or at this address.</p> : null}
        <div className="asr-passkey-choices">
          {preferPasskey ? [passkeyButton, passwordLink] : [passwordLink, passkeyButton]}
          {mode === 'confirm' ? <button type="button" disabled={busy} onClick={onSignOut}>Sign out</button> : null}
          {onCancel ? <button type="button" disabled={busy} onClick={onCancel}>Back to dashboard</button> : null}
        </div>
        <p className="asr-passkey-message" role="status" aria-live="polite">{message}</p>
      </section>
    </main>
  )
}

type PasskeyManagerDialogProps = {
  username: string
  onClose: () => void
}

function formatDate(seconds: number) {
  return seconds > 0 ? new Date(seconds * 1000).toLocaleString() : 'Never'
}

export function PasskeyManagerDialog({ username, onClose }: PasskeyManagerDialogProps) {
  const [credentials, setCredentials] = useState<PasskeyCredential[] | null>(null)
  const [password, setPassword] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const closeButtonRef = useRef<HTMLButtonElement>(null)
  const supported = passkeysSupported()

  const load = useCallback(async () => {
    try {
      const status = await fetchPasskeyStatus()
      setCredentials(status.credentials ?? [])
      markPasskeysSeen(username, status.credentials ?? [])
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Passkeys could not be loaded.')
    }
  }, [username])

  // The parent passes a fresh onClose on every render. Keep it in a ref so the
  // dialog takes focus once on open and is not pulled back to the close button
  // each time the dashboard refreshes, which blanked the password box.
  const onCloseRef = useRef(onClose)
  useEffect(() => { onCloseRef.current = onClose })

  useEffect(() => {
    closeButtonRef.current?.focus()
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') onCloseRef.current() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0)
    return () => window.clearTimeout(timer)
  }, [load])

  const run = async (task: () => Promise<PasskeyCredential[]>, done: string, endsSession = false) => {
    if (!password) {
      setMessage('Enter your current account password first.')
      return
    }
    setBusy(true)
    setMessage('')
    try {
      setCredentials(await task())
      setPassword('')
      setLabel('')
      setMessage(done)
      if (endsSession) window.location.reload()
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Passkey change failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="asr-support-overlay" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <section className="asr-support-dialog asr-passkey-manager" role="dialog" aria-modal="true" aria-labelledby="asr-passkey-title">
        <header className="asr-support-head">
          <h2 id="asr-passkey-title">Passkeys for {username}</h2>
          <button ref={closeButtonRef} type="button" className="asr-support-close" aria-label="Close passkeys" onClick={onClose}>×</button>
        </header>
        <p>Passkeys are optional. Your username and password always keep working and are how you recover a lost passkey. To add another passkey, you confirm with one you already have.</p>
        {credentials === null ? <p>Loading…</p> : credentials.length === 0 ? <p>No passkeys yet.</p> : (
          <ul className="asr-passkey-list">
            {credentials.map((credential) => (
              <li key={credential.id}>
                <div>
                  <strong>{credential.label}</strong>{credential.current ? ' (this session)' : ''}
                  <small>Added {formatDate(credential.created)} · Last used {formatDate(credential.lastUsed)}</small>
                </div>
                <button type="button" disabled={busy} onClick={() => void run(() => removePasskey(password, credential.id), 'Passkey removed.', credential.current)}>
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
        <label className="asr-passkey-field">
          <span>Current password (required to add or remove)</span>
          <input type="password" autoComplete="current-password" value={password} maxLength={128} onChange={(event) => setPassword(event.target.value)} />
        </label>
        {supported ? (
          <label className="asr-passkey-field">
            <span>Name for a new passkey</span>
            <input type="text" value={label} maxLength={48} placeholder="e.g. Pixel phone" onChange={(event) => setLabel(event.target.value)} />
          </label>
        ) : <p>This browser or address cannot create passkeys. Use the configured HTTPS address.</p>}
        <p className="asr-passkey-message" role="status" aria-live="polite">{message}</p>
        <div className="asr-support-actions">
          {supported ? (
            <button type="button" disabled={busy} onClick={() => void run(() => addPasskey(password, label, (step) => setMessage(step === 'confirm'
              ? 'First confirm with one of your existing passkeys.'
              : 'Now create the new passkey on this device.')), 'Passkey added.')}>
              {busy ? 'Working…' : 'Add a passkey on this device'}
            </button>
          ) : null}
          <button type="button" onClick={onClose}>Close</button>
        </div>
      </section>
    </div>
  )
}

type NewPasskeyNoticeProps = {
  credentials: PasskeyCredential[]
  onReview: () => void
  onDismiss: () => void
}

/** Tells the account owner, once per browser, that a passkey was added (#594). */
export function NewPasskeyNotice({ credentials, onReview, onDismiss }: NewPasskeyNoticeProps) {
  const reviewRef = useRef<HTMLButtonElement>(null)
  useEffect(() => { reviewRef.current?.focus() }, [])
  const many = credentials.length > 1
  return (
    <div className="asr-support-overlay" role="presentation">
      <section className="asr-support-dialog asr-passkey-manager" role="alertdialog" aria-modal="true" aria-labelledby="asr-passkey-notice-title" aria-describedby="asr-passkey-notice-body">
        <header className="asr-support-head">
          <h2 id="asr-passkey-notice-title">{many ? 'New passkeys on your account' : 'New passkey on your account'}</h2>
        </header>
        <div id="asr-passkey-notice-body">
          <ul className="asr-passkey-list">
            {credentials.map((credential) => (
              <li key={credential.id}>
                <div>
                  <strong>{credential.label}</strong>
                  <small>Added {formatDate(credential.created)}</small>
                </div>
              </li>
            ))}
          </ul>
          <p>If you did not add {many ? 'these' : 'this'}, remove {many ? 'them' : 'it'} now and change your password.</p>
        </div>
        <div className="asr-support-actions">
          <button ref={reviewRef} type="button" onClick={onReview}>Review passkeys</button>
          <button type="button" onClick={onDismiss}>{many ? 'I added these' : 'I added this'}</button>
        </div>
      </section>
    </div>
  )
}
