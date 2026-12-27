import { useEffect, useState } from 'react'
import { MIC_KEY, RATE_KEY, SPEAK_KEY, VOICE_LANG_KEY, VOICE_NAME_KEY, announceVoiceChange, pickVoices, readVoicePrefs, speakReply, writeValue } from '../lib/assistantVoice'

type Recognition = unknown
const hasMic = () => { const w = window as unknown as { SpeechRecognition?: Recognition; webkitSpeechRecognition?: Recognition }; return Boolean(w.SpeechRecognition ?? w.webkitSpeechRecognition) }

/** Voice settings for this browser only. They live here so the chat window stays small and clean. */
export default function AssistantVoiceSettings() {
  const [prefs, setPrefs] = useState(readVoicePrefs)
  const [voices, setVoices] = useState<{ name: string; lang: string; localService: boolean }[]>([])
  const [preferred, setPreferred] = useState(true)
  const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window
  const canListen = typeof window !== 'undefined' && hasMic()
  useEffect(() => {
    if (!canSpeak) return
    const load = () => { const picked = pickVoices(window.speechSynthesis.getVoices().map(v => ({ name: v.name, lang: v.lang, localService: v.localService })), navigator.language || 'en-US'); setVoices(picked.list); setPreferred(picked.preferred) }
    load(); window.speechSynthesis.addEventListener?.('voiceschanged', load)
    return () => window.speechSynthesis.removeEventListener?.('voiceschanged', load)
  }, [canSpeak])
  const chosen = prefs.voiceName && voices.some(v => v.name === prefs.voiceName) ? prefs.voiceName : voices[0]?.name ?? ''
  function change(key: string, value: string) { writeValue(key, value); if (key === VOICE_NAME_KEY) writeValue(VOICE_LANG_KEY, voices.find(v => v.name === value)?.lang ?? ''); if (key === MIC_KEY) writeValue('asr-assistant-voice', '0'); setPrefs(readVoicePrefs()); announceVoiceChange() }
  return <fieldset>
    <legend>Voice on this browser</legend>
    {canListen ? <label><input type="checkbox" checked={prefs.mic} onChange={e => change(MIC_KEY, e.target.checked ? '1' : '0')} /> Talk to ASR Assist. Your browser may send your speech to its maker (Google or Apple) to turn it into text. Nothing goes through this node.</label> : <p className="asr-assistant-help">This browser cannot listen. You can still type.</p>}
    {canSpeak ? <label><input type="checkbox" checked={prefs.speak} onChange={e => { change(SPEAK_KEY, e.target.checked ? '1' : '0'); if (!e.target.checked) window.speechSynthesis.cancel() }} /> Read replies aloud</label> : null}
    {canSpeak && prefs.speak ? <div>
      <label>Voice <select value={chosen} onChange={e => change(VOICE_NAME_KEY, e.target.value)}>{voices.map(v => <option key={v.name} value={v.name}>{v.name} ({v.lang})</option>)}</select></label>{' '}
      <label>Speed <input type="range" min="0.7" max="1.4" step="0.05" value={prefs.rate} onChange={e => change(RATE_KEY, e.target.value)} aria-label="Speaking speed" /></label>{' '}
      <button type="button" onClick={() => speakReply('This is how ASR Assist sounds. Node 5 3 4 3 0 is connected.', chosen, prefs.rate)}>Preview</button>
      {preferred ? null : <p className="asr-assistant-help">The best-sounding voices are Chrome’s Google voices (Google UK English Female, Google US English, Google UK English Male). This browser does not have them, so the best available voice is used.</p>}
    </div> : null}
  </fieldset>
}
