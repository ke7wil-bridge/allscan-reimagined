import { useEffect, useRef, useState } from 'react'
import { askAssistant, modeLabel, type AssistantAction } from '../lib/assistant'
import { VOICE_EVENT, plainDigits, readVoicePrefs, speakReply } from '../lib/assistantVoice'

type Recognition = { lang: string; interimResults: boolean; onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null; onend: (() => void) | null; onerror: ((e?: { error?: string }) => void) | null; start: () => void; stop: () => void }
const speechCtor = (): (new () => Recognition) | null => { const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition }; return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null }
const micErrors: Record<string, string> = { 'not-allowed': 'The browser blocked the microphone. Allow it for this site, then tap Talk again.', 'service-not-allowed': 'The browser blocked speech recognition for this site.', 'no-speech': 'I did not hear anything. Tap Talk and try again.', 'audio-capture': 'No microphone was found.', network: 'Speech recognition needs an internet connection in this browser.' }
type Line = { who: 'you' | 'assistant' | 'error'; text: string }

export default function AssistantChat({ mode, onAction }: { mode: string; onAction?: (item: AssistantAction) => Promise<void> }) {
  const [open, setOpen] = useState(false)
  const [lines, setLines] = useState<Line[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  // Voice settings live in the ASR Assist settings window (Settings > My Account); the chat only reads them.
  const [mic, setMic] = useState(() => readVoicePrefs().mic)
  useEffect(() => { const sync = () => setMic(readVoicePrefs().mic); window.addEventListener(VOICE_EVENT, sync); return () => window.removeEventListener(VOICE_EVENT, sync) }, [])
  const [listening, setListening] = useState(false)
  const recRef = useRef<Recognition | null>(null)
  const canListen = speechCtor() !== null
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'end' }) }, [lines, busy])
  useEffect(() => { if (open) inputRef.current?.focus() }, [open])
  function listen() {
    const Ctor = speechCtor(); if (!Ctor || listening) return
    const rec = new Ctor(); rec.lang = navigator.language || 'en-US'; rec.interimResults = false
    let said = '', failed = false
    rec.onresult = e => { said = Array.from(e.results).map(r => r[0]?.transcript ?? '').join(' ').trim().slice(0, 500); setText(said) }
    // Speech ended: send what was heard (the text box shows it and the Send button stays available for typing).
    rec.onend = () => { setListening(false); if (said) void send(said); else if (!failed) setLines(prev => [...prev, { who: 'error', text: 'I did not hear anything. Tap Talk and try again.' }]) }
    rec.onerror = e => { failed = true; setListening(false); setLines(prev => [...prev, { who: 'error', text: micErrors[e?.error ?? ''] ?? 'The microphone did not work. You can type instead.' }]) }
    recRef.current = rec; setListening(true); try { rec.start() } catch { setListening(false); setLines(prev => [...prev, { who: 'error', text: 'The microphone could not start. You can type instead.' }]) }
  }
  async function send(spoken?: string) {
    const question = (spoken ?? text).trim()
    if (!question) return
    if (busy) { setLines(prev => [...prev, { who: 'error', text: 'Still working on the last request. Try again in a moment.' }]); return }
    setText(''); setBusy(true); setLines(prev => [...prev, { who: 'you', text: spoken ? `Heard: “${plainDigits(question)}”` : question }])
    try {
      const answer = await askAssistant(question)
      setLines(prev => [...prev, { who: 'assistant', text: plainDigits(answer.text) || 'I did not understand that. Try “connect to 2000” or “who is connected?”.' }])
      { const prefs = readVoicePrefs(); if (prefs.speak && answer.text) speakReply(answer.text, prefs.voiceName, prefs.rate, prefs.voiceLang) }
      // Runs now under the signed-in user's own permissions (no confirm tap, by owner ruling); App re-checks permission and logs it as ASR Assist.
      if (onAction) for (const item of answer.actions) {
        try { await onAction(item) } catch (e) { setLines(prev => [...prev, { who: 'error', text: e instanceof Error && e.message ? `That action did not run: ${e.message}` : 'That action did not run.' }]) }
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
    <form className="asr-assistant-input" onSubmit={event => { event.preventDefault(); void send() }}>
      <input ref={inputRef} type="text" value={text} maxLength={500} onChange={event => setText(event.target.value)} aria-label="Your question" placeholder="Type a question" autoComplete="off" />
      {mic && canListen ? <button type="button" aria-pressed={listening} aria-label="Talk: tap, speak, and it sends when you stop" onClick={listen} disabled={busy || listening}>{listening ? 'Listening…' : 'Talk'}</button> : null}
      <button type="submit" disabled={busy || !text.trim()}>{busy ? 'Sending…' : 'Send'}</button>
    </form>
  </section>
}
