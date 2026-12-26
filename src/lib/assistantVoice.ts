// Spoken replies for ASR Assist: browser voices only (free, nothing leaves the device unless the browser's own voice does).
export const MIC_KEY = 'asr-assistant-mic'
export const SPEAK_KEY = 'asr-assistant-speak'
export const VOICE_NAME_KEY = 'asr-assistant-voice-name'
export const RATE_KEY = 'asr-assistant-rate'

export function readFlag(key: string): boolean { try { return localStorage.getItem(key) === '1' } catch { return false } }
export function writeValue(key: string, value: string) { try { localStorage.setItem(key, value) } catch { /* private mode */ } }
export function readValue(key: string): string { try { return localStorage.getItem(key) ?? '' } catch { return '' } }

/** Higher is more natural-sounding. Neural/"Natural" voices (Edge, Chrome on Windows), Apple Enhanced/Premium, then Google. */
export function voiceScore(v: { name: string; lang: string; localService?: boolean }, wantLang = 'en-US'): number {
  const n = v.name.toLowerCase(); let score = 0
  if (/natural|neural|online \(natural\)/.test(n)) score += 100
  if (/premium|enhanced|siri/.test(n)) score += 85
  if (/google/.test(n)) score += 40
  if (v.localService) score += 8
  if (/espeak|compact|novelty|bad news|bahh|bells|boing|bubbles|cellos|good news|jester|organ|superstar|trinoids|whisper|wobble|zarvox|albert|fred|junior|kathy|ralph/.test(n)) score -= 100
  const lang = v.lang.replace('_', '-').toLowerCase(), want = wantLang.toLowerCase()
  if (lang === want) score += 20
  else if (lang.split('-')[0] === want.split('-')[0]) score += 10
  else score -= 50
  return score
}

export function rankVoices<T extends { name: string; lang: string; localService?: boolean }>(voices: T[], wantLang = 'en-US'): T[] {
  return [...voices].sort((a, b) => voiceScore(b, wantLang) - voiceScore(a, wantLang) || a.name.localeCompare(b.name))
}

/** The only voices offered when present (Chrome's Google voices), best first. Other browsers fall back to the best-ranked voices. */
export const PREFERRED_VOICES = ['Google UK English Female', 'Google US English', 'Google UK English Male']
export function pickVoices<T extends { name: string; lang: string; localService?: boolean }>(voices: T[], wantLang = 'en-US'): { list: T[]; preferred: boolean } {
  const chosen = PREFERRED_VOICES.map(n => voices.find(v => v.name === n)).filter((v): v is T => Boolean(v))
  return chosen.length ? { list: chosen, preferred: true } : { list: rankVoices(voices, wantLang), preferred: false }
}

/** Split into sentences so long replies stay smooth (browsers cut off or stutter on long utterances). */
export function speechChunks(text: string): string[] {
  const parts = text.replace(/\s+/g, ' ').trim().match(/[^.!?;:]+[.!?;:]*\s*/g) ?? []
  const out: string[] = []
  for (const part of parts) { const p = part.trim(); if (!p) continue; const last = out[out.length - 1]; if (last && last.length + p.length < 60) out[out.length - 1] = `${last} ${p}`; else out.push(p) }
  return out
}

export function speakReply(text: string, voiceName: string, rate: number) {
  if (typeof window === 'undefined' || !('speechSynthesis' in window) || !text) return
  const synth = window.speechSynthesis; synth.cancel()
  const voices = synth.getVoices()
  const voice = voices.find(v => v.name === voiceName) ?? pickVoices(voices, navigator.language || 'en-US').list[0]
  for (const chunk of speechChunks(spokenDigits(text))) {
    const u = new SpeechSynthesisUtterance(chunk)
    if (voice) { u.voice = voice; u.lang = voice.lang }
    u.rate = Math.min(1.4, Math.max(0.7, rate || 1)); u.pitch = 1
    synth.speak(u)
  }
}

const DIGIT_WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine']
/** Node and talkgroup numbers are never shown with thousands separators ("641,890" becomes "641890"). */
export function plainDigits(text: string): string { return text.replace(/(?<=\d),(?=\d{3}(?!\d))/g, '') }
/** For speech only: node, talkgroup and other long numbers are read digit by digit ("2000" becomes "two zero zero zero"), never as whole numbers. */
export function spokenDigits(text: string): string {
  const spell = (d: string) => d.split('').map(c => DIGIT_WORDS[Number(c)]).join(' ')
  return plainDigits(text)
    .replace(/\b(node|nodes|tg|talkgroup|reflector|schedule|number)(\s+)(\d+)\b/gi, (_m, w: string, sp: string, d: string) => `${w}${sp}${spell(d)}`)
    .replace(/\b\d{3,}\b/g, d => spell(d))
}

export const VOICE_EVENT = 'asr-assistant-voice-changed'
export function announceVoiceChange() { try { window.dispatchEvent(new Event(VOICE_EVENT)) } catch { /* no window */ } }
/** Current voice preferences for this browser, read when needed (the settings page changes them). */
export function readVoicePrefs() { return { mic: readFlag(MIC_KEY) || readFlag('asr-assistant-voice'), speak: readFlag(SPEAK_KEY), voiceName: readValue(VOICE_NAME_KEY), rate: Number(readValue(RATE_KEY)) || 1 } }
