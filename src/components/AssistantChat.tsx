import { useEffect, useRef, useState } from 'react'
import { askAssistant, modeLabel, type AssistantAction } from '../lib/assistant'
import { MIC_KEY, RATE_KEY, SPEAK_KEY, VOICE_NAME_KEY, pickVoices, plainDigits, readFlag, readValue, speakReply, writeValue } from '../lib/assistantVoice'

type Recognition = { lang: string; interimResults: boolean; onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null; onend: (() => void) | null; onerror: ((e?: { error?: string }) => void) | null; start: () => void; stop: () => void }
const speechCtor = (): (new () => Recognition) | null => { const w = window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition }; return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null }
const OLD_VOICE_KEY = 'asr-assistant-voice'
const micErrors: Record<string, string> = { 'not-allowed': 'The browser blocked the microphone. Allow it for this site, then tap Talk again.', 'service-not-allowed': 'The browser blocked speech recognition for this site.', 'no-speech': 'I did not hear anything. Tap Talk and try again.', 'audio-capture': 'No microphone was found.', network: 'Speech recognition needs an internet connection in this browser.' }
type Line = { who: 'you' | 'assistant' | 'error'; text: string }

export default function AssistantChat({ mode, onAction }: { mode: string; onAction?: (item: AssistantAction) => Promise<void> }) {
  const [open, setOpen] = useState(false)
  const [lines, setLines] = useState<Line[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  // Two separate opt-ins, both off by default: the microphone, and reading replies aloud. (The old single voice switch becomes mic-only.)
  const [mic, setMic] = useState(() => readFlag(MIC_KEY) || readFlag(OLD_VOICE_KEY))
  const [speak, setSpeak] = useState(() => readFlag(SPEAK_KEY))
  const [voiceName, setVoiceName] = useState(() => readValue(VOICE_NAME_KEY))
  const [rate, setRate] = useState(() => Number(readValue(RATE_KEY)) || 1)
  const [preferred, setPreferred] = useState(true)
  const [voices, setVoices] = useState<{ name: string; lang: string; localService: boolean }[]>([])
  const [listening, setListening] = useState(false)
  const recRef = useRef<Recognition | null>(null)
  const canListen = speechCtor() !== null, canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'end' }) }, [lines, busy])
  useEffect(() => { if (open) inputRef.current?.focus() }, [open])
  useEffect(() => {
    if (!canSpeak) return
    const load = () => { const picked = pickVoices(window.speechSynthesis.getVoices().map(v => ({ name: v.name, lang: v.lang, localService: v.localService })), navigator.language || 'en-US'); setVoices(picked.list); setPreferred(picked.preferred) }
    load(); window.speechSynthesis.addEventListener?.('voiceschanged', load)
    return () => window.speechSynthesis.removeEventListener?.('voiceschanged', load)
  }, [canSpeak])
  const chosenVoice = voiceName && voices.some(v => v.name === voiceName) ? voiceName : voices[0]?.name ?? ''
  function toggleMic(on: boolean) { setMic(on); writeValue(MIC_KEY, on ? '1' : '0'); writeValue(OLD_VOICE_KEY, '0') }
  function toggleSpeak(on: boolean) { setSpeak(on); writeValue(SPEAK_KEY, on ? '1' : '0'); if (!on) window.speechSynthesis?.cancel() }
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
      if (speak && canSpeak && answer.text) speakReply(answer.text, chosenVoice, rate)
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
    {canListen ? <label className="asr-assistant-help asr-assistant-voice"><input type="checkbox" checked={mic} onChange={e => toggleMic(e.target.checked)} /> Talk to ASR Assist. Your browser may send your speech to its maker (Google or Apple) to turn it into text. Nothing goes through this node.</label> : null}
    {canSpeak ? <label className="asr-assistant-help asr-assistant-voice"><input type="checkbox" checked={speak} onChange={e => toggleSpeak(e.target.checked)} /> Read replies aloud</label> : null}
    {canSpeak && speak ? <div className="asr-assistant-help asr-assistant-voice">
      <label>Voice <select value={chosenVoice} onChange={e => { setVoiceName(e.target.value); writeValue(VOICE_NAME_KEY, e.target.value) }}>{voices.map(v => <option key={v.name} value={v.name}>{v.name} ({v.lang})</option>)}</select></label>
      <label> Speed <input type="range" min="0.7" max="1.4" step="0.05" value={rate} onChange={e => { setRate(Number(e.target.value)); writeValue(RATE_KEY, e.target.value) }} aria-label="Speaking speed" /></label>
      <button type="button" onClick={() => speakReply('This is how ASR Assist sounds. Node 5 3 4 3 0 is connected.', chosenVoice, rate)}>Preview</button>
      {preferred ? null : <span> The best-sounding voices are Chrome’s Google voices (Google UK English Female, Google US English, Google UK English Male). This browser does not have them, so the best available voice is used.</span>}
    </div> : null}
    <form className="asr-assistant-input" onSubmit={event => { event.preventDefault(); void send() }}>
      <input ref={inputRef} type="text" value={text} maxLength={500} onChange={event => setText(event.target.value)} aria-label="Your question" placeholder="Type a question" autoComplete="off" />
      {mic && canListen ? <button type="button" aria-pressed={listening} aria-label="Talk: tap, speak, and it sends when you stop" onClick={listen} disabled={busy || listening}>{listening ? 'Listening…' : 'Talk'}</button> : null}
      <button type="submit" disabled={busy || !text.trim()}>{busy ? 'Sending…' : 'Send'}</button>
    </form>
  </section>
}
