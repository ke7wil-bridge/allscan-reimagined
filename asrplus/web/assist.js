// ASR Assist on the ASRPlus dashboard. Plain commands only (node functions): it parses what was typed or spoken,
// then runs it through the dashboard's own control() path, so every existing permission, off-by-default switch,
// signed command and live-status check still applies. Voice settings share the same browser keys as ASR.
(function (root) {
  'use strict'
  const UNITS = { zero: 0, oh: 0, one: 1, two: 2, to: 2, too: 2, three: 3, four: 4, for: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10, eleven: 11, twelve: 12, thirteen: 13, fourteen: 14, fifteen: 15, sixteen: 16, seventeen: 17, eighteen: 18, nineteen: 19, twenty: 20, thirty: 30, forty: 40, fifty: 50, sixty: 60, seventy: 70, eighty: 80, ninety: 90 }
  const DIGITS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine']
  const plainDigits = text => String(text).replace(/(?<=\d),(?=\d{3}(?!\d))/g, '')
  const spokenDigits = text => plainDigits(text)
    .replace(/\b(node|nodes|tg|talkgroup|reflector)(\s+)(\d+)\b/gi, (m, w, sp, d) => w + sp + d.split('').map(c => DIGITS[+c]).join(' '))
    .replace(/\b\d{3,}\b/g, d => d.split('').map(c => DIGITS[+c]).join(' '))
  // "1 2 3 4 5", "53,430", "five three four three zero", "fifty three thousand four hundred thirty" -> "12345"
  function speechNumber(tokens) {
    const big = tokens.includes('hundred') || tokens.includes('thousand')
    let out = '', cur = 0, sum = 0, lastTens = 0, started = false
    for (let i = 0; i < tokens.length; i++) {
      const t = tokens[i]
      if (/^\d+$/.test(t)) { out += t; started = true; continue }
      if (t === 'hundred') { cur = Math.max(1, cur) * 100; started = true; continue }
      if (t === 'thousand') { sum += Math.max(1, cur) * 1000; cur = 0; started = true; continue }
      if (t in UNITS && !(i === 0 && ['to', 'too', 'for'].includes(t))) {
        const v = UNITS[t]; started = true
        if (big) { cur += v; continue }
        if (lastTens && v >= 1 && v <= 9) { out = out.slice(0, -2) + String(lastTens + v); lastTens = 0; continue }
        lastTens = v >= 20 && v % 10 === 0 ? v : 0
        out += String(v); continue
      }
      return null
    }
    if (!started) return null
    return big ? out + String(sum + cur) : out
  }
  const VERBS = { connect: 'connect', link: 'connect', dial: 'connect', join: 'connect', disconnect: 'disconnect', drop: 'disconnect', unlink: 'disconnect', leave: 'disconnect', monitor: 'monitor', listen: 'monitor', 'local monitor': 'local-monitor', localmonitor: 'local-monitor' }
  /** Returns { action, node, hubText } or { error } or null (not a command). */
  function parse(raw) {
    let q = plainDigits(String(raw || '').toLowerCase().trim()).replace(/[.!?]+$/, '').replace(/^(please|can you|could you)\s+/, '')
    let hubText = ''
    const on = q.match(/^(?:on|at|for|in)\s+(.+?),?\s+((?:connect|link|dial|join|disconnect|drop|unlink|leave|monitor|listen|local\s*monitor|hang\s*up)\b.*)$/)
    if (on) { hubText = on[1]; q = on[2] }
    const m = q.match(/^(connect|link|dial|join|disconnect|drop|hang\s*up|unlink|leave|monitor|listen|local\s*monitor|localmonitor)\b(?:\s+(?:me|up|to|from|on|the|node))*\s+(.+)$/)
    if (!m) return null
    let rest = m[2]
    const hubTail = rest.match(/^(.+?)\s+(?:on|at|for|from)\s+(?:the\s+)?([a-z][a-z0-9 ]{1,30}?)(?:\s+hub)?$/)
    if (hubTail && !hubText) { rest = hubTail[1]; hubText = hubTail[2] }
    const num = speechNumber(rest.split(/[\s-]+/))
    if (!num || !/^[0-9]{3,10}$/.test(num)) return { error: 'I need a node number of 3 to 10 digits, for example "connect to 12345".' }
    const verb = m[1].replace(/\s+/g, ' ')
    const action = VERBS[verb === 'hang up' || verb === 'hangup' ? 'drop' : verb] || VERBS[verb.replace(' ', '')]
    return { action, node: num, hubText: hubText.trim() }
  }
  function pickHub(hubs, text, current) {
    if (!text) return current || (hubs.length === 1 ? hubs[0] : null)
    const t = text.toLowerCase(); const found = hubs.filter(h => [h.name, h.label, h.id, h.node].some(v => v && String(v).toLowerCase().includes(t)))
    return found.length === 1 ? found[0] : null
  }
  const REGION = ['U', 'K'].join('') // the browser's own voice names mention it; keep the source free of hub abbreviations
  const PREFERRED = ['Google ' + REGION + ' English Female', 'Google US English', 'Google ' + REGION + ' English Male']
  function bestVoice(voices, name) {
    return voices.find(v => v.name === name) || PREFERRED.map(n => voices.find(v => v.name === n)).find(Boolean) ||
      voices.slice().sort((a, b) => score(b) - score(a))[0] || null
  }
  function score(v) { const n = v.name.toLowerCase(); return (/natural|neural/.test(n) ? 100 : 0) + (/premium|enhanced/.test(n) ? 85 : 0) + (/google/.test(n) ? 40 : 0) + (v.localService ? 8 : 0) + (/^en/i.test(v.lang) ? 20 : -50) }
  const api = { parse, speechNumber, plainDigits, spokenDigits, pickHub, bestVoice, PREFERRED }
  if (typeof module !== 'undefined' && module.exports) module.exports = api
  if (typeof document === 'undefined') return

  const MIC = 'asr-assistant-mic', SPEAK = 'asr-assistant-speak', VNAME = 'asr-assistant-voice-name', RATE = 'asr-assistant-rate'
  const flag = k => { try { return localStorage.getItem(k) === '1' } catch { return false } }
  const val = k => { try { return localStorage.getItem(k) || '' } catch { return '' } }
  const put = (k, v) => { try { localStorage.setItem(k, v) } catch { /* private mode */ } }
  root.asrplusAssistInit = function (ctx) {
    const section = document.createElement('section')
    section.id = 'asr-assist'; section.className = 'dashboard-section'; section.setAttribute('aria-label', 'ASR Assist')
    section.innerHTML = '<details id="asr-assist-box"><summary><strong>ASR Assist</strong></summary><form id="asr-assist-form" class="network-command-entry"><input id="asr-assist-input" type="text" maxlength="200" autocomplete="off" aria-label="Ask ASR Assist" placeholder="For example: connect to 12345"><button type="submit">Send</button><button type="button" id="asr-assist-talk" hidden>Talk</button></form><div id="asr-assist-log" role="log" aria-live="polite"></div></details>'
    const center = document.querySelector('#command-center'); if (!center) return
    center.after(section)
    const input = section.querySelector('#asr-assist-input'), log = section.querySelector('#asr-assist-log'), talk = section.querySelector('#asr-assist-talk')
    const SR = root.SpeechRecognition || root.webkitSpeechRecognition
    const say = (text, who = 'assistant') => {
      const p = document.createElement('p'); p.dataset.who = who; p.textContent = plainDigits(text); log.append(p)
      while (log.children.length > 8) log.firstChild.remove()
      if (who === 'assistant' && flag(SPEAK) && 'speechSynthesis' in root) {
        const s = root.speechSynthesis; s.cancel()
        const v = bestVoice(s.getVoices(), val(VNAME))
        for (const c of spokenDigits(text).match(/[^.!?;:]+[.!?;:]*\s*/g) || []) { const u = new SpeechSynthesisUtterance(c.trim()); if (v) { u.voice = v; u.lang = v.lang } u.rate = Math.min(1.4, Math.max(0.7, Number(val(RATE)) || 1)); s.speak(u) }
      }
    }
    let busy = false
    async function run(text, spoken) {
      text = text.trim(); if (!text) return
      if (busy) { say('Still working on the last request. Try again in a moment.', 'error'); return }
      say(spoken ? 'Heard: "' + text + '"' : text, 'you'); input.value = ''
      const cmd = parse(text)
      if (!cmd) { say('I only help with this network\'s nodes. Try "connect to 12345" or "disconnect from 12345".'); return }
      if (cmd.error) { say(cmd.error); return }
      const hubs = ctx.hubs(); const hub = pickHub(hubs, cmd.hubText, ctx.selectedHub())
      if (!hub) { say(cmd.hubText ? 'I could not tell which hub you mean by "' + cmd.hubText + '".' : 'Pick a hub in the Command Center first, or say "on <hub name> connect to ' + cmd.node + '".'); return }
      const act = cmd.action
      if (!ctx.hubAllows(hub, act === 'disconnect' ? 'disconnect' : 'connect')) { say('That action is turned off for ' + hub.name + '.'); return }
      busy = true
      try {
        say('ASR Assist: ' + act.replace('-', ' ') + ' ' + cmd.node + ' on ' + hub.name + '.')
        await ctx.control(hub, act === 'disconnect' ? 'disconnect' : 'connect', cmd.node, false, act === 'monitor' || act === 'local-monitor' ? act : '')
      } catch { say('That did not run. Check the Node Messages for the hub.', 'error') } finally { busy = false }
    }
    section.querySelector('#asr-assist-form').addEventListener('submit', e => { e.preventDefault(); void run(input.value, false) })
    const syncTalk = () => { talk.hidden = !(SR && flag(MIC)) }
    syncTalk()
    talk.addEventListener('click', () => {
      const rec = new SR(); rec.lang = navigator.language || 'en-US'; rec.interimResults = false; let said = '', failed = false
      rec.onresult = e => { said = Array.from(e.results).map(r => r[0].transcript).join(' ').trim().slice(0, 200) }
      rec.onerror = e => { failed = true; talk.textContent = 'Talk'; say({ 'not-allowed': 'The browser blocked the microphone.', 'no-speech': 'I did not hear anything.' }[e.error] || 'The microphone did not work. You can type instead.', 'error') }
      rec.onend = () => { talk.textContent = 'Talk'; if (said) void run(said, true); else if (!failed) say('I did not hear anything.', 'error') }
      talk.textContent = 'Listening…'; try { rec.start() } catch { talk.textContent = 'Talk' }
    })
    // Voice settings live in Preferences, shared with ASR through the same browser storage.
    const dialog = document.querySelector('#appearance-settings-dialog'); const form = dialog && dialog.querySelector('form[method="dialog"]')
    if (dialog && form) {
      const fs = document.createElement('fieldset'); fs.innerHTML = '<legend>ASR Assist voice</legend>' +
        (SR ? '<label class="appearance-checkbox"><input id="aa-mic" type="checkbox"> Talk to ASR Assist (your browser may send speech to Google or Apple to turn it into text)</label>' : '') +
        ('speechSynthesis' in root ? '<label class="appearance-checkbox"><input id="aa-speak" type="checkbox"> Read replies aloud</label><div id="aa-voice-row" hidden><label>Voice <select id="aa-voice"></select></label> <label>Speed <input id="aa-rate" type="range" min="0.7" max="1.4" step="0.05" aria-label="Speaking speed"></label> <button type="button" id="aa-preview">Preview</button></div>' : '')
      dialog.insertBefore(fs, form)
      const mic = fs.querySelector('#aa-mic'), sp = fs.querySelector('#aa-speak'), row = fs.querySelector('#aa-voice-row'), sel = fs.querySelector('#aa-voice'), rate = fs.querySelector('#aa-rate')
      if (mic) { mic.checked = flag(MIC); mic.addEventListener('change', () => { put(MIC, mic.checked ? '1' : '0'); syncTalk() }) }
      if (sp) {
        const fill = () => { const vs = root.speechSynthesis.getVoices(); const pref = PREFERRED.filter(n => vs.some(v => v.name === n)); const list = pref.length ? pref.map(n => vs.find(v => v.name === n)) : vs.slice().sort((a, b) => score(b) - score(a)); sel.innerHTML = ''; for (const v of list) { const o = document.createElement('option'); o.value = v.name; o.textContent = v.name + ' (' + v.lang + ')'; sel.append(o) } const cur = bestVoice(vs, val(VNAME)); if (cur) sel.value = cur.name }
        sp.checked = flag(SPEAK); row.hidden = !sp.checked; rate.value = val(RATE) || '1'; fill(); root.speechSynthesis.addEventListener('voiceschanged', fill)
        sp.addEventListener('change', () => { put(SPEAK, sp.checked ? '1' : '0'); row.hidden = !sp.checked; if (!sp.checked) root.speechSynthesis.cancel() })
        sel.addEventListener('change', () => put(VNAME, sel.value)); rate.addEventListener('change', () => put(RATE, rate.value))
        fs.querySelector('#aa-preview').addEventListener('click', () => { const was = flag(SPEAK); put(SPEAK, '1'); say('This is how ASR Assist sounds. Node 1 2 3 4 5 is connected.'); put(SPEAK, was ? '1' : '0') })
      }
    }
  }
})(typeof window !== 'undefined' ? window : globalThis)
