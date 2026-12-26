import { useEffect, useRef, useState } from 'react'
import AssistantVoiceSettings from './AssistantVoiceSettings'
import { fetchAssistantCapabilities, saveAssistantSettings, type AssistantSettings, type AssistantStatus } from '../lib/assistant'

// Local models are plain http on the user's own network by design (cloud URLs must be https).
const LOCAL_URL_EXAMPLE = ['http', '://192.168.1.20:11434/v1'].join('')

export default function AssistantSettingsDialog({ status, isAdmin = true, embedded = false, onSaved, onClose }: {
  status: AssistantStatus | null; isAdmin?: boolean; embedded?: boolean; onSaved: (status: AssistantStatus) => void; onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const pageRef = useRef<HTMLDivElement>(null)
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
  const [capabilities, setCapabilities] = useState<NonNullable<AssistantSettings['capabilities']>>([])
  useEffect(() => { let cancelled = false; void fetchAssistantCapabilities().then(list => { if (!cancelled) setCapabilities(list) }); return () => { cancelled = true } }, [])
  const loaded = useRef(!!settings)
  useEffect(() => {
    const dialog = dialogRef.current
    if (embedded || !dialog) return
    dialog.showModal()
    return () => {
      if (dialog.open) dialog.close()
      const buttons = document.querySelectorAll<HTMLButtonElement>('.allscan-lcars-access-admin, .allscan-menu-button')
      Array.from(buttons).find(button => button.getClientRects().length > 0)?.focus()
    }
  }, [embedded])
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
  const content = <>
    {embedded ? null : <header className="asr-assistant-header">
      <h2 id="asr-assistant-settings-title">ASR Assist</h2>
      <button type="button" aria-label="Close ASR Assist settings" onClick={onClose}>×</button>
    </header>}
    {!isAdmin ? <><p className="asr-assistant-note">Voice settings for this browser only.</p><AssistantVoiceSettings /></> : !settings ? <p role="status">Loading…</p> : <form onSubmit={event => { event.preventDefault(); void save() }}>
      <p className="asr-assistant-note">An optional helper that answers questions about this node. It is off until you turn it on. Signed-in users can ask questions and run the same actions as the buttons, under their own permissions. Each action is logged as “ASR Assist: …”.</p>
      <label className="asr-assistant-switch"><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />
        <span>Turn on ASR Assist for signed-in users</span></label>

      {capabilities.length ? <div className="asr-assistant-help" aria-label="What works on this node">
        <strong>What works on this node right now</strong>
        <ul>{capabilities.map(c => <li key={c.label}>{c.ok ? '✓' : '✗'} {c.label} &mdash; {c.detail}</li>)}</ul>
      </div> : null}

      <AssistantVoiceSettings />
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
        <p className="asr-assistant-help">This runs on your own computer, not on this node. Do not run a model on a small machine such as a Raspberry Pi: it will be very slow or fail. The model needs a few gigabytes of spare RAM on top of what the node itself uses, and a GPU makes answers much quicker. Free, no account. Use a model that can call tools, such as Llama 3.2 3B (about 2 GB download, about 3 GB of RAM or video memory) or Qwen 2.5 7B (about 4.7 GB download, about 8 GB RAM). The computer must be on and reachable from this node. Only the items ticked below are sent to it, over your own network.</p>
        <label>Address of your model<input type="url" value={localUrl} onChange={event => setLocalUrl(event.target.value)} placeholder={LOCAL_URL_EXAMPLE} autoComplete="off" /></label>
        <label>Model name<input type="text" value={model} maxLength={80} onChange={event => setModel(event.target.value)} placeholder="llama3.2" autoComplete="off" /></label>
      </div> : null}
      {provider === 'cloud' ? <div className="asr-assistant-fields">
        <p className="asr-assistant-help">How this works: this node sends your question and only the items ticked below to the AI company whose address you enter here, over the internet. It uses your own account and key, so the company may charge you (usually a few cents per hundred questions, set by them) and may keep what it receives under its own rules. ASR charges nothing and sees nothing. It is off until you choose it, and there is a daily limit of 200 questions to cap cost. Choose Quick answers or a model on your computer to keep everything private and free.</p>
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
        {embedded ? null : <button type="button" onClick={onClose}>Close</button>}
        {message ? <span role={message.tone === 'error' ? 'alert' : 'status'} data-tone={message.tone}>{message.text}</span> : null}
      </div>
    </form>}
  </>
  return embedded
    ? <div ref={pageRef} className="asr-assistant-settings asr-assistant-embedded">{content}</div>
    : <dialog ref={dialogRef} className="asr-assistant-settings" aria-labelledby="asr-assistant-settings-title"
      onCancel={event => { event.preventDefault(); onClose() }}>{content}</dialog>
}
