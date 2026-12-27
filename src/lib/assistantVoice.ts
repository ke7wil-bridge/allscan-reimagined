// Spoken replies for ASR Assist: browser voices only (free, nothing leaves the device unless the browser's own voice does).
export const MIC_KEY = 'asr-assistant-mic'
export const SPEAK_KEY = 'asr-assistant-speak'
export const VOICE_NAME_KEY = 'asr-assistant-voice-name'
export const RATE_KEY = 'asr-assistant-rate'
export const VOICE_LANG_KEY = 'asr-assistant-voice-lang'

export function readFlag(key: string): boolean { try { return localStorage.getItem(key) === '1' } catch { return false } }
const WRITABLE_KEYS = new Set([MIC_KEY, SPEAK_KEY, VOICE_NAME_KEY, RATE_KEY, VOICE_LANG_KEY])
/** Only this feature's own keys are written, and the value is plain text of bounded length (voice names, language tags, numbers, flags). */
export function writeValue(key: string, value: string) {
  if (!WRITABLE_KEYS.has(key)) return
  const safe = Array.from(String(value)).filter(ch => ch.charCodeAt(0) >= 32 && ch.charCodeAt(0) !== 127 && ch !== '<' && ch !== '>').join('').slice(0, 200)
  try { localStorage.setItem(key, safe) } catch { /* private mode */ }
}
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

type VoiceLike = { name: string; lang: string; localService?: boolean }
const sameLang = (a: string, b: string) => a.replace('_', '-').toLowerCase() === b.replace('_', '-').toLowerCase()
/** The saved voice when it is installed. Otherwise a voice in the same language and region as the saved one (a British voice stays British), then the normal best choice. */
export function chooseVoice<T extends VoiceLike>(voices: T[], voiceName: string, voiceLang: string, wantLang = 'en-US'): T | undefined {
  const exact = voiceName ? voices.find(v => v.name === voiceName) : undefined
  if (exact) return exact
  const sameRegion = voiceLang ? voices.filter(v => sameLang(v.lang, voiceLang)) : []
  return pickVoices(sameRegion.length ? sameRegion : voices, sameRegion.length ? voiceLang : wantLang).list[0]
}

/** Browsers load voices a moment after the page opens: wait for them (up to 1.5 s) instead of speaking with the system default voice. */
export function whenVoicesReady(synth: SpeechSynthesis, then: (voices: SpeechSynthesisVoice[]) => void) {
  const now = synth.getVoices()
  if (now.length) { then(now); return }
  let done = false
  const go = () => { if (done) return; done = true; synth.removeEventListener?.('voiceschanged', go); then(synth.getVoices()) }
  synth.addEventListener?.('voiceschanged', go)
  setTimeout(go, 1500)
}

export function speakReply(text: string, voiceName: string, rate: number, voiceLang = '') {
  if (typeof window === 'undefined' || !('speechSynthesis' in window) || !text) return
  const synth = window.speechSynthesis; synth.cancel()
  whenVoicesReady(synth, voices => {
    const voice = chooseVoice(voices, voiceName, voiceLang, navigator.language || 'en-US')
    for (const chunk of speechChunks(spokenDigits(text))) {
      const u = new SpeechSynthesisUtterance(chunk)
      if (voice) { u.voice = voice; u.lang = voice.lang }
      u.rate = Math.min(1.4, Math.max(0.7, rate || 1)); u.pitch = 1
      synth.speak(u)
    }
  })
}

const DIGIT_WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine']
/** Node and talkgroup numbers are never shown with thousands separators ("641,890" becomes "641890"). */
export function plainDigits(text: string): string { return text.replace(/(?<=\d),(?=\d{3}(?!\d))/g, '') }
/** For speech only: node, talkgroup and other long numbers are read digit by digit ("2000" becomes "two zero zero zero"), never as whole numbers. ASR is spelled as separate letters ("A S R", "A S R Plus"); the shown text is unchanged. */
export function spokenDigits(text: string): string {
  const spell = (d: string) => d.split('').map(c => DIGIT_WORDS[Number(c)]).join(' ')
  return plainDigits(text)
    .replace(/\b(node|nodes|tg|talkgroup|reflector|schedule|number)(\s+)(\d+)\b/gi, (_m, w: string, sp: string, d: string) => `${w}${sp}${spell(d)}`)
    .replace(/\b\d{3,}\b/g, d => spell(d))
    .replace(/\bASRPlus\b/gi, 'A S R Plus')
    .replace(/\bASR\b/gi, 'A S R')
}

export const VOICE_EVENT = 'asr-assistant-voice-changed'
export function announceVoiceChange() { try { window.dispatchEvent(new Event(VOICE_EVENT)) } catch { /* no window */ } }
/** Current voice preferences for this browser, read when needed (the settings page changes them). */
export function readVoicePrefs() { return { mic: readFlag(MIC_KEY) || readFlag('asr-assistant-voice'), speak: readFlag(SPEAK_KEY), voiceName: readValue(VOICE_NAME_KEY), voiceLang: readValue(VOICE_LANG_KEY), rate: Number(readValue(RATE_KEY)) || 1 } }
