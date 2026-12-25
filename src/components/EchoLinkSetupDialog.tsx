import { useCallback, useEffect, useRef, useState, type InputHTMLAttributes } from 'react'
import {
  echoLinkControl,
  fetchEchoLinkStatus,
  formatDb,
  sessionText,
  type EchoLinkControlVerb,
  type EchoLinkFields,
  type EchoLinkStatus,
  validateEchoLinkForm,
} from '../lib/echolinkSetup'
import './EchoLinkSetupDialog.css'

type Props = { onClose: () => void }

type Pending = { verb: EchoLinkControlVerb; body: Record<string, string | number | boolean>; message: string; action: string }

const EMPTY_FIELDS: EchoLinkFields = {
  call: '', name: '', qth: '', email: '', node: '', astnode: '', maxstns: '20',
  lat: '0.0', lon: '0.0', freq: '0.0', tone: '0.0', power: '0', height: '0', gain: '0', dir: '0',
}

const STATE_LABEL: Record<EchoLinkStatus['state'], string> = {
  missing: 'Driver missing',
  'needs-setup': 'Needs setup',
  disabled: 'Disabled',
  'asterisk-down': 'Asterisk stopped',
  'not-loaded': 'Not running',
  running: 'Running',
}

const FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

export default function EchoLinkSetupDialog({ onClose }: Props) {
  const dialogRef = useRef<HTMLElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const [status, setStatus] = useState<EchoLinkStatus | null>(null)
  const [fields, setFields] = useState<EchoLinkFields>(EMPTY_FIELDS)
  const [password, setPassword] = useState('')
  const [rx, setRx] = useState(-3)
  const [tx, setTx] = useState(3)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<string | null>('Loading EchoLink status…')
  const [notice, setNotice] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
  const [pending, setPending] = useState<Pending | null>(null)
  const [backupId, setBackupId] = useState('')

  const adopt = useCallback((next: EchoLinkStatus, resetForm: boolean) => {
    setStatus(next)
    if (resetForm) {
      const loaded = { ...EMPTY_FIELDS }
      for (const [key, value] of Object.entries(next.config.fields)) {
        if (typeof value === 'string' && value !== '' && key in loaded) loaded[key as keyof EchoLinkFields] = value
      }
      if (!next.localNodes.includes(loaded.astnode)) loaded.astnode = next.localNodes[0] ?? ''
      setFields(loaded)
    }
    if (next.gains.rx) setRx(next.gains.rx.db)
    if (next.gains.tx) setTx(next.gains.tx.db)
    setBackupId((current) => (next.backups.some((b) => b.id === current) ? current : next.backups[0]?.id ?? ''))
  }, [])

  const load = useCallback(async (verb: 'status' | 'diagnose', resetForm: boolean) => {
    setBusy(verb === 'diagnose' ? 'Running diagnostics…' : 'Loading EchoLink status…')
    try {
      adopt(await fetchEchoLinkStatus(verb), resetForm)
      if (verb === 'diagnose') setNotice(null)
    } catch (error) {
      setNotice({ tone: 'error', text: error instanceof Error ? error.message : 'EchoLink status could not be loaded.' })
    } finally {
      setBusy(null)
    }
  }, [adopt])

  useEffect(() => {
    let live = true
    fetchEchoLinkStatus('status')
      .then((next) => { if (live) adopt(next, true) })
      .catch((error: unknown) => { if (live) setNotice({ tone: 'error', text: error instanceof Error ? error.message : 'EchoLink status could not be loaded.' }) })
      .finally(() => { if (live) setBusy(null) })
    return () => { live = false }
  }, [adopt])

  // The dashboard passes a new onClose on every render (it polls often). Keep
  // it in a ref so the focus effect runs once; re-running it moved focus to
  // the close button and scrolled the dialog back to the top on every change.
  const onCloseRef = useRef(onClose)
  useEffect(() => { onCloseRef.current = onClose }, [onClose])

  useEffect(() => {
    const returnFocus = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCloseRef.current(); return }
      if (event.key !== 'Tab') return
      const items = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])
      if (!items.length) return
      const first = items[0]
      const last = items[items.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); if (returnFocus?.isConnected) returnFocus.focus() }
  }, [])

  async function run(verb: EchoLinkControlVerb, body: Record<string, string | number | boolean>, label: string) {
    setBusy(label)
    setNotice(null)
    try {
      const next = await echoLinkControl(verb, body)
      adopt(next, verb !== 'gain')
      if (verb === 'apply') setPassword('')
      setNotice({ tone: 'ok', text: next.message || 'Done.' })
    } catch (error) {
      setNotice({ tone: 'error', text: error instanceof Error ? error.message : 'EchoLink change failed.' })
    } finally {
      setBusy(null)
      setPending(null)
    }
  }

  // Changes that reload chan_echolink drop active EchoLink calls: ask first.
  function guarded(verb: EchoLinkControlVerb, body: Record<string, string | number | boolean>, label: string, action: string) {
    if (status?.loaded) {
      setPending({ verb, body, action, message: `This reloads EchoLink and drops any active EchoLink connections (${sessionText(status.activeSessions)}). AllStar links stay up.` })
      return
    }
    // Docker: EchoLink set up by hand before ASR. Never change it silently.
    if (verb === 'apply' && status?.config.origin === 'hand-made') {
      setPending({ verb, body, action, message: 'EchoLink was set up on this node outside ASR. ASR backs that setup up first and changes only the fields you edited.' })
      return
    }
    void run(verb, body, label)
  }

  function save() {
    if (!status) return
    const found = validateEchoLinkForm(fields, password, status.config.passwordSet, status.localNodes)
    setErrors(found)
    if (Object.keys(found).length) {
      setNotice({ tone: 'error', text: 'Check the highlighted fields.' })
      return
    }
    const body: Record<string, string | number | boolean> = { ...fields, call: fields.call.trim().toUpperCase(), enable: true }
    if (password) body.pwd = password
    guarded('apply', body, 'Saving EchoLink settings…', 'Save and reload EchoLink')
  }

  const limits = status?.gainLimits ?? { min: -20, max: 12, step: 0.5, defaultRx: -3, defaultTx: 3, clipWarn: 6 }
  const clamp = (value: number) => Math.min(limits.max, Math.max(limits.min, Math.round(value * 2) / 2))
  const field = (key: keyof EchoLinkFields, label: string, extra: Partial<InputHTMLAttributes<HTMLInputElement>> = {}, hint?: string) => (
    <label className="asr-echolink-field">
      <span>{label}</span>
      <input
        value={fields[key]}
        aria-invalid={errors[key] ? true : undefined}
        aria-describedby={errors[key] ? `asr-el-err-${key}` : hint ? `asr-el-hint-${key}` : undefined}
        onChange={(event) => setFields((current) => ({ ...current, [key]: event.target.value }))}
        {...extra}
      />
      {errors[key] ? <small id={`asr-el-err-${key}`} className="asr-echolink-error">{errors[key]}</small> : hint ? <small id={`asr-el-hint-${key}`}>{hint}</small> : null}
    </label>
  )
  const gainRow = (id: 'rx' | 'tx', label: string, direction: string, value: number, set: (v: number) => void) => (
    <div className="asr-echolink-gain">
      <label htmlFor={`asr-el-gain-${id}`}><strong>{label}</strong> <span>{direction}</span></label>
      <div className="asr-echolink-gain-controls">
        <input id={`asr-el-gain-${id}`} type="range" min={limits.min} max={limits.max} step={limits.step} value={value}
          aria-valuetext={formatDb(value)} onChange={(event) => set(clamp(Number(event.target.value)))} />
        <input type="number" aria-label={`${label} in dB`} min={limits.min} max={limits.max} step={limits.step} value={value}
          onChange={(event) => { const n = Number(event.target.value); if (Number.isFinite(n)) set(clamp(n)) }} />
        <span className="asr-echolink-db">{formatDb(value)}</span>
      </div>
      {status?.gains[id] ? <small>Saved: {formatDb(status.gains[id]!.db)}{status.gains[id]!.source !== 'node' ? ` (${status.gains[id]!.source === 'template' ? 'from node template' : 'ASL3 default'})` : ''}</small> : null}
      {value > limits.clipWarn ? <small className="asr-echolink-error" role="status">Above +{limits.clipWarn} dB may clip loud audio.</small> : null}
    </div>
  )

  const state = status?.state
  const isBusy = busy !== null

  return (
    <div className="asr-support-overlay" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <section ref={dialogRef} className="asr-support-dialog asr-echolink-dialog" role="dialog" aria-modal="true" aria-labelledby="asr-echolink-title" aria-busy={isBusy}>
        <header className="asr-support-head">
          <h2 id="asr-echolink-title">EchoLink Setup</h2>
          <button ref={closeRef} type="button" className="asr-support-close" aria-label="Close EchoLink Setup" onClick={onClose}>×</button>
        </header>

        <div className="asr-echolink-status" data-state={state ?? 'loading'} role="status" aria-live="polite">
          <strong>{state ? STATE_LABEL[state] : 'Loading'}</strong>
          <span>{busy ?? status?.reason ?? ''}</span>
        </div>
        {notice ? <p className={`asr-echolink-notice is-${notice.tone}`} role={notice.tone === 'error' ? 'alert' : 'status'}>{notice.text}</p> : null}
        {status?.warnings.map((warning) => <p key={warning} className="asr-echolink-notice is-warn">{warning}</p>)}

        {pending ? (
          <div className="asr-echolink-confirm" role="alertdialog" aria-labelledby="asr-echolink-confirm-text">
            <p id="asr-echolink-confirm-text">{pending.message}</p>
            <div className="asr-support-actions">
              <button type="button" onClick={() => setPending(null)}>Cancel</button>
              <button type="button" className="is-primary" onClick={() => void run(pending.verb, { ...pending.body, confirmDisrupt: true }, 'Applying…')}>{pending.action}</button>
            </div>
          </div>
        ) : null}

        {status ? (
          <>
            <form className="asr-echolink-section" onSubmit={(event) => { event.preventDefault(); save() }} noValidate>
              <h3>Station</h3>
              <p className="asr-echolink-help">Use the callsign, password and node number from your EchoLink registration. Existing settings are shown; nothing changes until you save, and a backup is taken first.</p>
              <div className="asr-echolink-grid">
                {field('call', 'EchoLink callsign', { autoComplete: 'off', autoCapitalize: 'characters', spellCheck: false, placeholder: 'N0CALL-L' })}
                <label className="asr-echolink-field">
                  <span>EchoLink password</span>
                  <input type="password" value={password} autoComplete="new-password" spellCheck={false}
                    placeholder={status.config.passwordSet ? 'Saved — leave blank to keep' : ''}
                    aria-invalid={errors.pwd ? true : undefined} aria-describedby={errors.pwd ? 'asr-el-err-pwd' : undefined}
                    onChange={(event) => setPassword(event.target.value)} />
                  {errors.pwd ? <small id="asr-el-err-pwd" className="asr-echolink-error">{errors.pwd}</small> : null}
                </label>
                {field('node', 'EchoLink node number', { inputMode: 'numeric', autoComplete: 'off' })}
                <label className="asr-echolink-field">
                  <span>AllStar node</span>
                  <select value={fields.astnode} aria-invalid={errors.astnode ? true : undefined} onChange={(event) => setFields((c) => ({ ...c, astnode: event.target.value }))}>
                    {status.localNodes.map((node) => <option key={node} value={node}>{node}</option>)}
                  </select>
                  {errors.astnode ? <small className="asr-echolink-error">{errors.astnode}</small> : null}
                </label>
                {field('name', 'Name', { autoComplete: 'name' })}
                {field('qth', 'Location (QTH)', { placeholder: 'City, State' })}
                {field('email', 'Email', { type: 'email', autoComplete: 'email' })}
                {field('maxstns', 'Max stations', { inputMode: 'numeric' }, '1-50 simultaneous EchoLink users')}
              </div>
              <details className="asr-echolink-advanced">
                <summary>Directory details (optional)</summary>
                <div className="asr-echolink-grid">
                  {field('lat', 'Latitude', { inputMode: 'decimal' })}
                  {field('lon', 'Longitude', { inputMode: 'decimal' })}
                  {field('freq', 'Frequency (MHz)', { inputMode: 'decimal' })}
                  {field('tone', 'CTCSS tone (Hz)', { inputMode: 'decimal' })}
                  {field('power', 'Power code (0-9)', { inputMode: 'numeric' })}
                  {field('height', 'Height code (0-9)', { inputMode: 'numeric' })}
                  {field('gain', 'Antenna gain (0-9 dB)', { inputMode: 'numeric' }, 'Directory listing only, not audio')}
                  {field('dir', 'Direction code (0-8)', { inputMode: 'numeric' })}
                </div>
              </details>
              <p className="asr-echolink-help">Network: forward UDP {status.config.port || '5198'}-{Number(status.config.port || 5198) + 1} to this node and allow outbound TCP 5200.</p>
              <div className="asr-support-actions">
                {status.loaded ? (
                  <button type="button" disabled={isBusy} onClick={() => guarded('disable', {}, 'Disabling EchoLink…', 'Disable EchoLink')}>Disable EchoLink</button>
                ) : status.config.configured && status.installed ? (
                  <button type="button" disabled={isBusy} onClick={() => void run('enable', {}, 'Enabling EchoLink…')}>Enable EchoLink</button>
                ) : null}
                <button type="submit" className="is-primary" disabled={isBusy || !status.installed}>{status.config.configured ? 'Save station details' : 'Install and enable'}</button>
              </div>
            </form>

            <section className="asr-echolink-section" aria-labelledby="asr-echolink-gain-title">
              <h3 id="asr-echolink-gain-title">Audio gain{status.gainNode ? ` (node ${status.gainNode})` : ''}</h3>
              <p className="asr-echolink-help">RX and TX are independent. Gain has its own Save gain button below (the Station button does not save it). Saving applies it live without dropping links. Range {limits.min} to +{limits.max} dB.</p>
              {gainRow('rx', 'RX', 'EchoLink → AllStar', rx, setRx)}
              {gainRow('tx', 'TX', 'AllStar → EchoLink', tx, setTx)}
              <div className="asr-support-actions">
                <button type="button" disabled={isBusy} onClick={() => { setRx(0); setTx(0) }}>Unity (0 dB)</button>
                <button type="button" disabled={isBusy} onClick={() => { setRx(limits.defaultRx); setTx(limits.defaultTx) }}>ASL3 default</button>
                <button type="button" className="is-primary" disabled={isBusy || !status.gainNode}
                  onClick={() => void run('gain', { node: status.gainNode ?? '', rx, tx }, 'Saving gain…')}>Save gain</button>
              </div>
            </section>

            <section className="asr-echolink-section" aria-labelledby="asr-echolink-diag-title">
              <h3 id="asr-echolink-diag-title">Diagnostics</h3>
              {status.checks ? (
                <ul className="asr-echolink-checks">
                  {status.checks.map((check) => (
                    <li key={check.id} data-ok={check.ok === null ? 'unknown' : String(check.ok)}>
                      <span aria-hidden="true">{check.ok === null ? '–' : check.ok ? '✓' : '✗'}</span>
                      <span>{check.label}{check.ok === false && check.help ? <small>{check.help}</small> : null}</span>
                      <span className="sr-only">{check.ok === null ? 'not checked' : check.ok ? 'passed' : 'failed'}</span>
                    </li>
                  ))}
                </ul>
              ) : <p className="asr-echolink-help">Checks the driver, ports, directory server and registration.</p>}
              {status.recentErrors?.length ? (
                <details><summary>Recent EchoLink log warnings ({status.recentErrors.length})</summary>
                  <pre className="asr-echolink-log">{status.recentErrors.join('\n')}</pre>
                </details>
              ) : null}
              <div className="asr-support-actions">
                <button type="button" disabled={isBusy} onClick={() => void load('status', false)}>Refresh</button>
                <button type="button" className="is-primary" disabled={isBusy} onClick={() => void load('diagnose', false)}>Run diagnostics</button>
              </div>
            </section>

            {status.backups.length ? (
              <section className="asr-echolink-section" aria-labelledby="asr-echolink-backup-title">
                <h3 id="asr-echolink-backup-title">Restore a backup</h3>
                <label className="asr-echolink-field">
                  <span>Backup</span>
                  <select value={backupId} onChange={(event) => setBackupId(event.target.value)}>
                    {status.backups.map((b) => <option key={b.id} value={b.id}>{new Date(b.epoch * 1000).toLocaleString()} — {b.reason}</option>)}
                  </select>
                </label>
                <div className="asr-support-actions">
                  <button type="button" disabled={isBusy || !backupId}
                    onClick={() => guarded('rollback', { backupId }, 'Restoring backup…', 'Restore backup')}>Restore</button>
                </div>
              </section>
            ) : null}
          </>
        ) : null}
      </section>
    </div>
  )
}
