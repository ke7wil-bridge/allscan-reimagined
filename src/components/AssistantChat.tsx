import { useEffect, useRef, useState } from 'react'
import { askAssistant, modeLabel } from '../lib/assistant'

type Line = { who: 'you' | 'assistant' | 'error'; text: string }

export default function AssistantChat({ mode }: { mode: string }) {
  const [open, setOpen] = useState(false)
  const [lines, setLines] = useState<Line[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => { endRef.current?.scrollIntoView?.({ block: 'end' }) }, [lines, busy])
  useEffect(() => { if (open) inputRef.current?.focus() }, [open])
  async function send() {
    const question = text.trim()
    if (!question || busy) return
    setText(''); setBusy(true); setLines(prev => [...prev, { who: 'you', text: question }])
    try {
      const answer = await askAssistant(question)
      setLines(prev => [...prev, { who: 'assistant', text: answer.text }])
    } catch (error) { setLines(prev => [...prev, { who: 'error', text: error instanceof Error ? error.message : 'That did not work.' }]) }
    finally { setBusy(false) }
  }
  if (!open) return <button type="button" className="asr-assistant-launch" onClick={() => setOpen(true)}>Ask the assistant</button>
  return <section className="asr-assistant-chat" aria-label="Assistant">
    <header className="asr-assistant-header">
      <h2>Assistant <small>{modeLabel(mode)}</small></h2>
      <button type="button" aria-label="Close assistant" onClick={() => setOpen(false)}>×</button>
    </header>
    <div className="asr-assistant-log" role="log" aria-live="polite">
      {lines.length === 0 ? <p className="asr-assistant-help">Ask about this node, for example “Who is connected?” or “Is the DMR bridge up?”</p> : null}
      {lines.map((line, index) => <p key={index} data-who={line.who}>{line.text}</p>)}
      {busy ? <p data-who="assistant" className="asr-assistant-help">Thinking…</p> : null}
      <div ref={endRef} />
    </div>
    <form className="asr-assistant-input" onSubmit={event => { event.preventDefault(); void send() }}>
      <input ref={inputRef} type="text" value={text} maxLength={500} onChange={event => setText(event.target.value)} aria-label="Your question" placeholder="Type a question" autoComplete="off" />
      <button type="submit" disabled={busy || !text.trim()}>Send</button>
    </form>
  </section>
}
