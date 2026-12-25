import { useEffect, useRef, useState } from 'react'
import { askAssistant, modeLabel, type AssistantAction } from '../lib/assistant'

type Recognition = { lang: string; interimResults: boolean; onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null; onend: (() => void) | null; onerror: (() => void) | null; start: () => void; stop: () => void }
const speechCtor = (): (new () => Recognition) | null => { const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition }; return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null }
const VOICE_KEY = 'asr-assistant-voice'
type Line = { who: 'you' | 'assistant' | 'error'; text: string }

export default function AssistantChat({ mode, onAction }: { mode: string; onAction?: (action: AssistantAction['action'], node: string) => Promise<void> }) {
  const [open, setOpen] = useState(false)
  const [lines, setLines] = useState<Line[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [voice, setVoice] = useState(() => { try { return localStorage.getItem(VOICE_KEY) === '1' } catch { return false } })
  const [listening, setListening] = useState(false)
  const recRef = useRef<Recognition | null>(null)
  const canListen = speechCtor() !== null, canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'end' }) }, [lines, busy])
  useEffect(() => { if (open) inputRef.current?.focus() }, [open])
  function toggleVoice(on: boolean) { setVoice(on); try { localStorage.setItem(VOICE_KEY, on ? '1' : '0') } catch { /* private mode */ } if (!on) window.speechSynthesis?.cancel() }
  function listen() {
    const Ctor = speechCtor(); if (!Ctor || listening) return
    const rec = new Ctor(); rec.lang = navigator.language || 'en-US'; rec.interimResults = false
    let said = ''
    rec.onresult = e => { said = Array.from(e.results).map(r => r[0]?.transcript ?? '').join(' ').trim().slice(0, 500); setText(said) }
    // Speech ended: send what was heard (the text box shows it and the Send button stays available for typing).
    rec.onend = () => { setListening(false); if (said) void send(said) }; rec.onerror = () => setListening(false)
    recRef.current = rec; setListening(true); try { rec.start() } catch { setListening(false) }
  }
  async function send(spoken?: string) {
    const question = (spoken ?? text).trim()
    if (!question || busy) return
    setText(''); setBusy(true); setLines(prev => [...prev, { who: 'you', text: question }])
    try {
      const answer = await askAssistant(question)
      setLines(prev => [...prev, { who: 'assistant', text: answer.text }])
      if (voice && canSpeak && answer.text) { window.speechSynthesis.cancel(); window.speechSynthesis.speak(new SpeechSynthesisUtterance(answer.text)) }
      // Runs now under the signed-in user's own permissions (no confirm tap, by owner ruling); App re-checks permission and logs it as ASR Assist.
      if (onAction) for (const item of answer.actions) {
        try { await onAction(item.action, item.node) } catch { setLines(prev => [...prev, { who: 'error', text: 'That action did not run.' }]) }
      }
    } catch (error) { setLines(prev => [...prev, { who: 'error', text: error instanceof Error ? error.message : 'That did not work.' }]) }
    finally { setBusy(false) }
  }
  if (!open) return <button type="button" className="asr-assistant-launch" onClick={() => setOpen(true)}>ASR Assist</button>
  return <section className="asr-assistant-chat" aria-label="ASR Assist">
    <header className="asr-assistant-header">
      <h2>ASR Assist <small>{modeLabel(mode)}</small></h2>
      <button type="button" aria-label="Minimize ASR Assist" title="Minimize" onClick={() => setOpen(false)}>−</button>
    </header>
    <div className="asr-assistant-log" role="log" aria-live="polite">
      {lines.length === 0 ? <p className="asr-assistant-help">Ask about this node, for example “Who is connected?” or “Is the DMR bridge up?”</p> : null}
      {lines.map((line, index) => <p key={index} data-who={line.who}>{line.text}</p>)}
      {busy ? <p data-who="assistant" className="asr-assistant-help">Thinking…</p> : null}
      <div ref={endRef} />
    </div>
    {canListen || canSpeak ? <label className="asr-assistant-help asr-assistant-voice"><input type="checkbox" checked={voice} onChange={e => toggleVoice(e.target.checked)} /> Use voice on this device. Your browser may send your speech to its maker (Google or Apple) to turn it into text. Nothing goes through this node.</label> : null}
    <form className="asr-assistant-input" onSubmit={event => { event.preventDefault(); void send() }}>
      <input ref={inputRef} type="text" value={text} maxLength={500} onChange={event => setText(event.target.value)} aria-label="Your question" placeholder="Type a question" autoComplete="off" />
      {voice && canListen ? <button type="button" aria-pressed={listening} aria-label="Talk: tap, speak, and it sends when you stop" onClick={listen} disabled={busy || listening}>{listening ? 'Listening…' : 'Talk'}</button> : null}
      <button type="submit" disabled={busy || !text.trim()}>{busy ? 'Sending…' : 'Send'}</button>
    </form>
  </section>
}
