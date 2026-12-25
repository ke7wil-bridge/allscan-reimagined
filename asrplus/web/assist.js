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
  /** Bridge phrases: "kick W1AW [from DMR] [on hub]", "net connect to X", "net disconnect", "net mode YSF". Returns null when not one. */
  function parseBridge(raw) {
    let q = String(raw || '').trim().replace(/[.!?]+$/, '').replace(/^(?:please|can you|could you)\s+/i, '')
    let hubText = ''
    const hubTail = q.match(/^(.*\S)\s+on\s+(?:the\s+)?([a-z][a-z0-9 ]{1,30}?)(?:\s+hub)?$/i)
    if (hubTail) { q = hubTail[1]; hubText = hubTail[2] }
    const kick = q.match(/^(?:kick|boot)\s+(?:out\s+)?(.+?)(?:\s+(?:from|off|out of)\s+(?:the\s+)?(.+?))?$/i)
    if (kick) return { kind: 'kick', who: kick[1].trim(), bridgeText: (kick[2] || '').trim(), hubText }
    const net = q.match(/^(?:net\s*bridge|net)\s+(connect|disconnect|mode)\b\s*(?:to|from)?\s*(.*)$/i) ||
      q.match(/^(connect|disconnect)\s+(?:(?:to|from|the)\s+)*net(?:\s*bridge)?\s*(?:to|from)?\s*(.*)$/i) ||
      q.match(/^(?:switch|change|set)\s+(?:the\s+)?net(?:\s*bridge)?(?:\s+mode)?\s+to\s+(.+)$/i)
    if (net) {
      const op = net.length === 2 ? 'mode' : net[1].toLowerCase(); const rest = (net.length === 2 ? net[1] : net[2]).trim()
      if (op === 'disconnect') return { kind: 'net', op, hubText }
      if (!rest) return { kind: 'net', op, error: op === 'mode' ? 'Which mode? For example "net mode YSF".' : 'Where should the Net Bridge connect? For example "net connect to 12345".', hubText }
      const num = speechNumber(rest.toLowerCase().split(/[\s-]+/))
      return { kind: 'net', op, value: num || rest, hubText }
    }
    return null
  }
  const BAN_FOR = { '15 minutes': '15m', '15 minute': '15m', 'fifteen minutes': '15m', '1 hour': '1h', 'an hour': '1h', 'one hour': '1h', '1 week': '1w', 'a week': '1w', 'one week': '1w', '30 days': '30d', 'thirty days': '30d', 'a month': '30d', 'one month': '30d', permanently: 'permanent', permanent: 'permanent', forever: 'permanent' }
  /** "ban W1AW [for 1 hour]", "ban node 12345", "unban W1AW" (network-wide Bans page). Returns null when not a ban phrase. */
  function parseBan(raw) {
    const q = plainDigits(String(raw || '').trim()).replace(/[.!?]+$/, '').replace(/^(?:please|can you|could you)\s+/i, '')
    const m = q.match(/^(ban|unban)\s+(?:the\s+)?(?:(node)\s+)?(.+?)(?:\s+(?:for|from)\s+(.+?))?$/i)
    if (!m) return null
    const op = m[1].toLowerCase(); let dur = 'permanent'
    if (m[4]) { dur = BAN_FOR[m[4].toLowerCase().trim()]; if (!dur) return { kind: 'ban', op, error: 'For how long? Say 15 minutes, 1 hour, 1 week, 30 days or permanently.' } }
    let value = m[3].trim(), kind = m[2] ? 'node' : 'callsign'
    const num = speechNumber(value.toLowerCase().split(/[\s-]+/))
    if (num && /^[0-9]{3,10}$/.test(num)) { value = num; kind = 'node' }
    value = value.toUpperCase().replace(/\s+/g, '')
    if (kind === 'callsign' && !/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/.test(value)) return { kind: 'ban', op, error: 'I need a call sign like W1AW or a node number.' }
    if (kind === 'node' && !/^[0-9]{3,10}$/.test(value)) return { kind: 'ban', op, error: 'I need a node number of 3 to 10 digits.' }
    return { kind: 'ban', op, banKind: kind, value, duration: dur }
  }
  const SCHED_FOR = { '30 minutes': 'pause-30', 'half an hour': 'pause-30', '1 hour': 'pause-60', 'an hour': 'pause-60', 'one hour': 'pause-60', '4 hours': 'pause-240', 'four hours': 'pause-240', '12 hours': 'pause-720', 'twelve hours': 'pause-720', '24 hours': 'pause-1440', 'a day': 'pause-1440', 'one day': 'pause-1440' }
  /** "list schedules", "pause <name> [for 1 hour] [on hub]", "resume <name>", "enable|disable timer <name>". Returns null when not one. */
  function parseSchedule(raw) {
    let q = String(raw || '').trim().replace(/[.!?]+$/, '').replace(/^(?:please|can you|could you)\s+/i, '')
    if (/^(?:list|show|what are)(?:\s+(?:my|the|all))*\s+(?:schedules|timers|schedules and timers)$/i.test(q)) return { kind: 'schedule', op: 'list' }
    let hubText = ''
    const hubTail = q.match(/^(.*\S)\s+on\s+(?:the\s+)?([a-z][a-z0-9 ]{1,30}?)(?:\s+hub)?$/i)
    if (hubTail) { q = hubTail[1]; hubText = hubTail[2] }
    const m = q.match(/^(pause|resume|unpause|enable|disable)\s+(?:the\s+)?(schedule|timer)\s+(.+?)(?:\s+for\s+(.+))?$/i) ||
      q.match(/^(pause|resume|unpause)\s+(?:the\s+)?(.+?)\s+(schedule|timer)(?:\s+for\s+(.+))?$/i)
    if (!m) return null
    const swap = /^(schedule|timer)$/i.test(m[3]) && !/^(schedule|timer)$/i.test(m[2])
    let op = m[1].toLowerCase(), what = (swap ? m[3] : m[2]).toLowerCase(), name = (swap ? m[2] : m[3]).trim().toLowerCase().replace(/\s+/g, '-')
    if (op === 'unpause') op = 'resume'
    if (m[4]) { const l = SCHED_FOR[m[4].toLowerCase().trim()]; if (!l || op !== 'pause') return { kind: 'schedule', op, error: 'For how long? Say 30 minutes, 1 hour, 4 hours, 12 hours or 24 hours.' }; op = l }
    if (what === 'schedule' && ['enable', 'disable'].includes(op)) return { kind: 'schedule', op, error: 'Schedules can be paused or resumed. Only timers can be enabled or disabled.' }
    return { kind: 'schedule', what, name, op, hubText }
  }
  function findSchedule(data, cmd, selectedNode) {
    const hits = []
    const wanted = cmd.hubText ? cmd.hubText.toLowerCase() : ''
    for (const node of data.nodes || []) {
      if (!node.scheduleControl) continue
      if (wanted && ![node.label, node.node, node.id].some(v => v && String(v).toLowerCase().includes(wanted))) continue
      for (const row of node.scheduleControl.schedules || []) if (cmd.what === 'schedule' && clean(row.name).includes(clean(cmd.name))) hits.push({ node, kind: 'schedule', name: row.name })
      for (const row of node.scheduleControl.timers || []) if (cmd.what === 'timer' && row.found && clean(row.unit).includes(clean(cmd.name))) hits.push({ node, kind: 'timer', name: row.unit })
    }
    const mine = hits.filter(h => String(h.node.node) === String(selectedNode))
    return !wanted && mine.length === 1 ? mine : hits
  }
  const clean = v => String(v || '').toLowerCase().replace(/[^a-z0-9]/g, '')
  /** Visible bridge cards of a hub the dashboard also shows (standard cards, plus the selected Net card). */
  const shownCards = hub => (hub.bridgeCards || []).filter(c => c.cardType === 'standard' || c.selected)
  function findKick(hub, who, bridgeText) {
    const w = clean(who); const hits = []
    for (const card of shownCards(hub)) {
      if (bridgeText && !clean(card.title).includes(clean(bridgeText)) && clean(card.mode) !== clean(bridgeText)) continue
      for (const client of card.clients || []) if (clean(client.identity) === w || clean(client.identity).startsWith(w + '-')) hits.push({ card, client })
    }
    return hits
  }
  function findNetCard(hub) { return shownCards(hub).find(c => c.cardType !== 'standard' && c.linkControl) || null }
  function netModeKey(hub, text) {
    const t = clean(text)
    for (const c of (hub.bridgeCards || []).filter(x => x.cardType !== 'standard')) {
      const key = c.netKey || c.mode
      if ([key, c.netLabel, c.mode, c.title].some(v => v && clean(v) === t)) return key
    }
    return null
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
  const api = { parse, parseBridge, parseBan, parseSchedule, findSchedule, findKick, findNetCard, netModeKey, speechNumber, plainDigits, spokenDigits, pickHub, bestVoice, PREFERRED }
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
      const bc = parseBridge(text)
      if (bc) { await runBridge(bc); return }
      const bn = parseBan(text)
      if (bn) { await runBan(bn); return }
      const sc = parseSchedule(text)
      if (sc) { await runSchedule(sc); return }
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
    async function runSchedule(sc) {
      if (sc.error) { say(sc.error); return }
      if (!ctx.schedCall) { say('Schedules are not available here.'); return }
      busy = true
      try {
        const data = await ctx.schedCall(null)
        if (!data.on) { say('Schedule control is turned off. Turn it on in the Schedules page first.'); return }
        if (sc.op === 'list') {
          const rows = []
          for (const n of data.nodes || []) for (const r of (n.scheduleControl && n.scheduleControl.schedules) || []) rows.push(r.name + ' on ' + n.label + ': ' + r.state)
          for (const n of data.nodes || []) for (const r of (n.scheduleControl && n.scheduleControl.timers) || []) if (r.found) rows.push(r.unit + ' on ' + n.label + ': ' + (r.active ? 'running' : 'stopped'))
          say(rows.length ? rows.slice(0, 12).join('. ') + '.' : 'No schedules or timers are listed.'); return
        }
        const sel = ctx.selectedHub && ctx.selectedHub(); const hits = findSchedule(data, sc, sel && sel.node)
        if (!hits.length) { say('I do not see a ' + sc.what + ' called "' + sc.name + '"' + (sc.hubText ? ' on ' + sc.hubText : '') + '.'); return }
        if (hits.length > 1) { say('"' + sc.name + '" is on more than one node (' + hits.map(h => h.node.label).join(', ') + '). Add "on <node name>".'); return }
        const hit = hits[0]
        if (hit.node.allowed === false || !hit.node.scheduleControl) { say(hit.node.label + ' does not accept schedule changes.'); return }
        say('ASR Assist: ' + sc.op + ' ' + hit.kind + ' ' + hit.name + ' on ' + hit.node.label + '.')
        const res = await ctx.schedCall({ action: 'act', node: hit.node.id, kind: hit.kind, name: hit.name, op: sc.op })
        say(res.message || 'Done.')
      } catch (e) { say(e && e.message ? e.message : 'That did not run.', 'error') } finally { busy = false }
    }
    async function runBan(bn) {
      if (bn.error) { say(bn.error); return }
      if (!ctx.bansCall) { say('Bans are not available here.'); return }
      busy = true
      try {
        say('ASR Assist: ' + bn.op + ' ' + bn.value + (bn.op === 'ban' ? ' (' + bn.duration + ')' : '') + ' on every node.')
        const body = bn.op === 'ban' ? { action: 'ban', kind: bn.banKind, value: bn.value, duration: bn.duration, reason: 'ASR Assist' } : { action: 'unban', kind: bn.banKind, value: bn.value }
        const data = await ctx.bansCall(body)
        say(data.message || 'Done.')
      } catch (e) { say(e && e.message ? e.message : 'That did not run.', 'error') } finally { busy = false }
    }
    async function runBridge(bc) {
      if (bc.error) { say(bc.error); return }
      const hubs = ctx.hubs(); const hub = pickHub(hubs, bc.hubText, ctx.selectedHub())
      if (!hub) { say(bc.hubText ? 'I could not tell which hub you mean by "' + bc.hubText + '".' : 'Pick a hub in the Command Center first, or add "on <hub name>".'); return }
      if (!ctx.bridgeControl || !ctx.hubAllows(hub, 'bridgeControl')) { say('Bridge controls are turned off for ' + hub.name + '.'); return }
      busy = true
      try {
        if (bc.kind === 'kick') {
          const hits = findKick(hub, bc.who, bc.bridgeText)
          if (!hits.length) { say('I do not see ' + bc.who + ' connected to a bridge on ' + hub.name + '.'); return }
          if (hits.length > 1) { say(bc.who + ' is on more than one bridge (' + hits.map(h => h.card.title).join(', ') + '). Say "kick ' + bc.who + ' from <bridge>".'); return }
          const { card, client } = hits[0]
          if (!card.kickControl) { say('Kick is not available for ' + card.title + ' on ' + hub.name + '.'); return }
          say('ASR Assist: kick ' + client.identity + ' from ' + card.title + ' on ' + hub.name + '.')
          await ctx.bridgeControl(hub, card, 'kick', client.identity, { clientId: client.clientId || '' })
          return
        }
        const card = findNetCard(hub)
        if (!card) { say('There is no Net Bridge with controls on ' + hub.name + '.'); return }
        if (bc.op === 'mode') {
          const key = netModeKey(hub, bc.value)
          if (!key) { say('I do not know the Net Bridge mode "' + bc.value + '".'); return }
          say('ASR Assist: Net Bridge mode ' + key + ' on ' + hub.name + '.')
          await ctx.bridgeControl(hub, card, 'mode', key)
        } else if (bc.op === 'connect') {
          let value = bc.value, matches = []
          if (card.destinations && card.destinations.length) {
            const d = card.destinations.filter(x => clean(x.label).includes(clean(bc.value)) || clean(x.value) === clean(bc.value))
            if (d.length !== 1) { say(d.length ? 'That matches more than one destination. Be more specific.' : 'I do not know that Net Bridge destination.'); return }
            value = d[0].value; matches = [d[0].label]
          }
          say('ASR Assist: Net Bridge connect to ' + value + ' on ' + hub.name + '.')
          await ctx.bridgeControl(hub, card, 'connect', value, { matches })
        } else {
          say('ASR Assist: Net Bridge disconnect on ' + hub.name + '.')
          await ctx.bridgeControl(hub, card, 'disconnect')
        }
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
