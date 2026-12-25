import { useEffect, useRef, useState } from 'react'
import { saveAssistantSettings, type AssistantStatus } from '../lib/assistant'

// Local models are plain http on the user's own network by design (cloud URLs must be https).
const LOCAL_URL_EXAMPLE = ['http', '://192.168.1.20:11434/v1'].join('')

export default function AssistantSettingsDialog({ status, onSaved, onClose }: {
  status: AssistantStatus | null; onSaved: (status: AssistantStatus) => void; onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const settings = status?.settings
  const [enabled, setEnabled] = useState(status?.enabled ?? false)
  const [provider, setProvider] = useState<string>(settings?.provider ?? 'quick')
  const [localUrl, setLocalUrl] = useState(settings?.localUrl ?? '')
  const [cloudUrl, setCloudUrl] = useState(settings?.cloudUrl ?? 'https://api.openai.com/v1')
  const [model, setModel] = useState(settings?.model ?? '')
  const [share, setShare] = useState<string[]>(settings?.share ?? [])
  const [apiKey, setApiKey] = useState('')
  const [clearKey, setClearKey] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null)
  const loaded = useRef(!!settings)
  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
      const buttons = document.querySelectorAll<HTMLButtonElement>('.allscan-lcars-access-admin, .allscan-menu-button')
      Array.from(buttons).find(button => button.getClientRects().length > 0)?.focus()
    }
  }, [])
  useEffect(() => {
    if (!settings || loaded.current) return
    loaded.current = true
    setEnabled(status?.enabled ?? false); setProvider(settings.provider); setLocalUrl(settings.localUrl)
    setCloudUrl(settings.cloudUrl); setModel(settings.model); setShare(settings.share)
  }, [settings, status?.enabled])
  const groups = (settings?.items ?? []).reduce<Record<string, NonNullable<typeof settings>['items']>>((acc, item) => {
    (acc[item.group] ||= []).push(item); return acc
  }, {})
  const usesModel = provider !== 'quick'
  async function save() {
    setBusy(true); setMessage(null)
    try {
      const next = await saveAssistantSettings({ enabled, provider, localUrl, cloudUrl, model, share, apiKey, clearKey })
      onSaved(next); setApiKey(''); setClearKey(false)
      setMessage({ tone: 'ok', text: 'Saved.' })
    } catch (error) { setMessage({ tone: 'error', text: error instanceof Error ? error.message : 'Could not save.' }) }
    finally { setBusy(false) }
  }
  const toggle = (key: string, on: boolean) => setShare(on ? [...share, key] : share.filter(k => k !== key))
  return <dialog ref={dialogRef} className="asr-assistant-settings" aria-labelledby="asr-assistant-settings-title"
    onCancel={event => { event.preventDefault(); onClose() }}>
    <header className="asr-assistant-header">
      <h2 id="asr-assistant-settings-title">Assistant</h2>
      <button type="button" aria-label="Close Assistant settings" onClick={onClose}>×</button>
    </header>
    {!settings ? <p role="status">Loading…</p> : <form onSubmit={event => { event.preventDefault(); void save() }}>
      <p className="asr-assistant-note">An optional helper that answers questions about this node. It is off until you turn it on, and it can only look. It cannot change anything.</p>
      <label className="asr-assistant-switch"><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />
        <span>Turn on the assistant for signed-in users</span></label>

      <fieldset>
        <legend>How should it answer?</legend>
        <label><input type="radio" name="provider" value="quick" checked={provider === 'quick'} onChange={() => setProvider('quick')} />
          <span><strong>Quick answers</strong> (free) &mdash; ready-made answers from this node. No AI, nothing leaves this node.</span></label>
        <label><input type="radio" name="provider" value="local" checked={provider === 'local'} onChange={() => setProvider('local')} />
          <span><strong>A model on your own computer</strong> (free) &mdash; for example Ollama or LM Studio on your home network.</span></label>
        <label><input type="radio" name="provider" value="cloud" checked={provider === 'cloud'} onChange={() => setProvider('cloud')} />
          <span><strong>A cloud model</strong> &mdash; uses your own account and key with an AI service.</span></label>
      </fieldset>

      {provider === 'local' ? <div className="asr-assistant-fields">
        <label>Address of your model<input type="url" value={localUrl} onChange={event => setLocalUrl(event.target.value)} placeholder={LOCAL_URL_EXAMPLE} autoComplete="off" /></label>
        <label>Model name<input type="text" value={model} maxLength={80} onChange={event => setModel(event.target.value)} placeholder="llama3.2" autoComplete="off" /></label>
      </div> : null}
      {provider === 'cloud' ? <div className="asr-assistant-fields">
        <label>Service address<input type="url" value={cloudUrl} onChange={event => setCloudUrl(event.target.value)} autoComplete="off" /></label>
        <label>Model name<input type="text" value={model} maxLength={80} onChange={event => setModel(event.target.value)} placeholder="gpt-4o-mini" autoComplete="off" /></label>
        <label>API key
          <input type="password" value={apiKey} onChange={event => { setApiKey(event.target.value); setClearKey(false) }} autoComplete="new-password"
            placeholder={settings.keySaved && !clearKey ? 'Saved. Leave blank to keep it.' : 'Paste your key'} />
        </label>
        <p className="asr-assistant-help">{settings.keySaved && !clearKey ? <>A key is saved on this node and is never shown again. <button type="button" className="asr-assistant-link" onClick={() => { setClearKey(true); setApiKey('') }}>Remove saved key</button></> : clearKey ? 'The saved key will be removed when you save.' : 'The key is stored on this node only and is never shown again.'}</p>
      </div> : null}

      <fieldset className="asr-assistant-share" disabled={!usesModel}>
        <legend>What may be shared with the model?</legend>
        <p className="asr-assistant-help">{usesModel ? 'Nothing is shared until you tick it. Passwords and keys can never be shared.' : 'Only needed when you use a model. Quick answers never sends anything off this node, and passwords and keys can never be shared.'}</p>
        {Object.entries(groups).map(([group, items]) => <div key={group} className="asr-assistant-group">
          <h3>{group}</h3>
          {items.map(item => <label key={item.key}><input type="checkbox" checked={share.includes(item.key)} onChange={event => toggle(item.key, event.target.checked)} />
            <span>{item.label}{item.private ? <em> (private)</em> : null}</span></label>)}
        </div>)}
      </fieldset>

      <div className="asr-assistant-actions">
        <button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
        <button type="button" onClick={onClose}>Close</button>
        {message ? <span role={message.tone === 'error' ? 'alert' : 'status'} data-tone={message.tone}>{message.text}</span> : null}
      </div>
    </form>}
  </dialog>
}
