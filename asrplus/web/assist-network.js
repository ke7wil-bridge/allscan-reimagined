// ASR Assist, the network part: which node a phrase means, which node should do the connecting, and commands for
// every node at once. Pure functions only: nothing here talks to the page or the network. assist.js runs the plan.
(function (root) {
  'use strict'
  const clean = v => String(v || '').toLowerCase().replace(/[^a-z0-9]/g, '')
  const WORDS = { zero: '0', one: '1', two: '2', three: '3', four: '4', five: '5', six: '6', seven: '7', eight: '8', nine: '9' }
  // "d twelve" stays as said; "hub two" and "hub 2" are the same name.
  const nameKey = v => clean(String(v || '').toLowerCase().split(/[\s-]+/).map(w => WORDS[w] || w).join(' '))
  const ALL = /^(?:(?:all|every|each)(?:\s+(?:of\s+)?(?:the|my|our))?(?:\s+other)?(?:\s+(?:asr|connected))?(?:\s+(?:nodes?|hubs?|members?))?(?:\s+(?:on|in|of)\s+(?:the|my|our)\s+network)?|every(?:one|where)|(?:the\s+)?(?:whole|entire)\s+network)$/
  const HERE = /^(?:this|here|this\s+(?:node|hub)|(?:the\s+)?selected\s+(?:node|hub))$/

  /** What a few words mean: { all }, { here }, { set: [hubs] }, { hub, node }, { node }, { many: [hubs] } or null. */
  function resolve(text, hubs, speechNumber) {
    const said = String(text || '').toLowerCase().trim().replace(/^the\s+/, '')
    const t = said.replace(/^(?:nodes?|hubs?)\s+(?=\S)/, '')
    if (!t) return null
    if (ALL.test(said) || said === 'nodes' || said === 'hubs') return { all: true }
    if (HERE.test(said)) return { here: true }
    const number = /\b(?:to|too|for)\b.*\d{3}|\d{3}.*\b(?:to|too|for)\b/.test(t) ? null : speechNumber(t.split(/[\s-]+/))
    if (number && /^[0-9]{3,10}$/.test(number)) {
      const hub = hubs.find(h => String(h.node) === number)
      return hub ? { hub, node: number } : { node: number }
    }
    const names = h => [h.name, h.label, h.id].filter(Boolean).map(nameKey)
    let many = null
    for (const want of new Set([said, t].flatMap(v => [v, v.replace(/\s+(?:node|hub)$/, '')]).map(nameKey))) {
      if (!want) continue
      const exact = hubs.filter(h => names(h).includes(want))
      const found = exact.length ? exact : want.length < 2 ? [] : hubs.filter(h => names(h).some(v => v.includes(want)))
      if (found.length === 1) return { hub: found[0], node: String(found[0].node) }
      if (found.length && !many) many = { many: found }
    }
    if (many) return many
    if (/^(?:master|controller)$/.test(t)) { const hub = hubs.find(h => h.controller === true); if (hub) return { hub, node: String(hub.node) } }
    const parts = t.split(/\s*,\s*(?:and\s+)?|\s+and\s+/)
    if (parts.length > 1) {
      const set = parts.map(part => resolve(part, hubs, speechNumber))
      if (set.every(r => r && r.hub)) return { set: [...new Set(set.map(r => r.hub))] }
    }
    return null
  }

  const VERB = '(?:connect|link|join|dial|disconnect|drop|unlink|hang\\s*up|local\\s*monitor|monitor|listen)'
  const USING = '(?:by\\s+)?(?:using|via|through)'
  const verbOf = v => {
    v = v.replace(/\s+/g, '')
    if (['connect', 'link', 'join', 'dial'].includes(v)) return 'connect'
    if (v === 'localmonitor') return 'local-monitor'
    return v === 'monitor' || v === 'listen' ? 'monitor' : 'disconnect'
  }
  const polite = raw => String(raw || '').toLowerCase().trim().replace(/(?<=\d),(?=\d{3}(?!\d))/g, '').replace(/\s+/g, ' ')
    .replace(/[.!?]+$/, '').replace(/^(?:please|can you|could you|will you)\s+/, '').replace(/\s+please$/, '')

  /** Split a node phrase into words: { action, body, via, guess, together }, or null when it is not one. */
  function split(raw) {
    let q = polite(raw), via = '', guess = false, together = false
    let m = q.match(new RegExp('^(?:by\\s+)?(?:using|via|through|use|have|tell|on|at|from|for|in|with)\\s+(.+?),?\\s+(?:to\\s+)?(' + VERB + '\\b.*)$'))
    if (m) { via = m[1]; q = m[2] }
    else if ((m = q.match(new RegExp('^(?!' + VERB + '\\b)(.+?),?\\s+(' + VERB + '\\b.*)$')))) { via = m[1]; q = m[2]; guess = true }
    m = q.match(new RegExp('^(' + VERB + ')\\b\\s*(.*)$')); if (!m) return null
    const action = verbOf(m[1]); let body = m[2].replace(/^(?:me|up)\s+/, '')
    if (!via) {
      if ((m = body.match(new RegExp('^' + USING + '\\s+(.+?)\\s+(?:to|on|from)\\s+(.+)$')))) { via = m[1]; body = m[2] }
      else if ((m = body.match(new RegExp('^(.+?),?\\s+' + USING + '\\s+(.+)$')))) { body = m[1]; via = m[2] }
      else if ((m = body.match(/^(.+?)\s+everywhere$/))) { body = m[1]; via = 'everywhere' }
    }
    if ((m = body.match(/^(.+?)\s+(?:together|(?:to|with) each other)$/))) { body = m[1]; together = true }
    body = body.replace(/^(?:to|on|from)\s+/, '')
    return body ? { action, body, via, guess, together } : null
  }

  /** Understand one node phrase for this network: { action, a, b, via, together }, { error }, or null when it is not a
   *  node phrase this can read. b is what to connect (or drop), a the other end if one was said, via who does it. */
  function understand(raw, hubs, speechNumber) {
    const s = split(raw); if (!s) return null
    const find = text => resolve(text, hubs, speechNumber)
    const unknown = text => ({ error: 'I do not know a node called "' + text.trim() + '". Say its number, or a name from this network: ' + hubs.map(h => h.name).join(', ') + '.' })
    const pairOf = (text, words) => {
      let half = null
      // "to" splits first: "d12 and hub two to 54321".
      for (const cut of [...text.matchAll(words)].sort((x, y) => Number(y[0].trim() === 'to') - Number(x[0].trim() === 'to'))) {
        const left = text.slice(0, cut.index), right = text.slice(cut.index + cut[0].length), l = find(left), r = find(right)
        if (l && r) return { left: l, right: r, texts: [left, right] }
        if (!half && (l || r)) half = l ? right : left
      }
      return half === null ? null : { half }
    }
    let via = s.via ? find(s.via) : null
    if (s.guess && !(via && (via.hub || via.all || via.set || via.here))) return null
    if (s.via && !via) return unknown(s.via)
    let a = null, b = find(s.body), half = null
    const read = text => { // "12345", or for a connect "A to B"
      const whole = find(text), pair = s.action === 'connect' ? pairOf(text, /\s+(?:to|with|and)\s+/g) : null
      // "hub two to 54321" is two nodes, not the digits 2 2 5 4 3 2 1; "d12 and hub two" connects those two.
      const two = pair && pair.left && (!whole || (whole.set ? whole.set.length === 2 && !s.together : pair.left.hub || pair.left.all || pair.left.set || /\d{3}/.test(pair.texts[0] + pair.texts[1])))
      if (two) return { a: pair.left, b: pair.right }
      if (whole) return { b: whole }
      if (pair) half = half || pair.half
      return null
    }
    let got = read(s.body)
    if (!got && !s.via) for (const cut of s.body.matchAll(/\s+(?:on|at|from|for|in)\s+/g)) { // "12345 on <node>"
      const inner = read(s.body.slice(0, cut.index)), right = s.body.slice(cut.index + cut[0].length)
      if (!inner) continue
      const where = find(right)
      if (!where) { half = right; continue }
      got = inner; via = where
      if (s.action === 'disconnect' && !where.hub && where.node && got.b.hub) { got = { b: where }; via = inner.b }
      break
    }
    if (!got) return half !== null || s.via ? unknown(half !== null ? half : s.body) : null
    a = got.a || null; b = got.b
    for (const ref of [via, a, b]) if (ref && ref.many) return { error: 'That name matches more than one node (' + ref.many.map(h => h.name).join(', ') + '). Say the full name or the node number.' }
    if (via && via.node && !via.hub) return { error: 'Node ' + via.node + ' is not part of this network, so I cannot use it. Use one of: ' + hubs.map(h => h.name).join(', ') + '.' }
    return { action: s.action, a, b, via, together: s.together }
  }

  /** Which nodes already hear each other, from live links only. */
  function reach(hubs) {
    const up = new Map()
    const top = x => { while (up.has(x) && up.get(x) !== x) x = up.get(x); return x }
    const join = (x, y) => { const p = top(String(x)), q = top(String(y)); if (p !== q) up.set(p, q) }
    for (const h of hubs) for (const c of h.connections || []) {
      const node = String(c.node || '')
      // Numbers under 2000 are private (the same number on two nodes is not the same node), and a local monitor
      // link is heard on its own node only.
      // Two nodes of this network that both list each other are linked, whatever their numbers.
      const pair = hubs.filter(x => x !== h && String(x.node) === node), both = pair.length === 1 && linked(pair[0], h.node)
      if (/^[0-9]{4,10}$/.test(node) && (Number(node) >= 2000 || both) && !/local/i.test(String(c.mode || ''))) join(h.node, node)
    }
    return { same: (x, y) => top(String(x)) === top(String(y)), join }
  }
  const linked = (hub, node) => (hub.connections || []).some(c => String(c.node) === String(node))
  // Asked to connect, but the link is not up (yet).
  const trying = (hub, node) => (hub.pendingConnections || []).some(c => String(c.node) === String(node))

  /**
   * Turn an understood phrase into steps { hub, action, node, mode } and notes in plain words, or { error }.
   * blocked(hub, action, node): why that node cannot be told to do this now, or ''.
   * many is true when one phrase acts on, or connects, more than two nodes of the network.
   */
  function plan(cmd, hubs, selected, blocked) {
    const mode = cmd.action === 'monitor' || cmd.action === 'local-monitor' ? cmd.action : ''
    const action = cmd.action === 'disconnect' ? 'disconnect' : 'connect'
    const steps = [], notes = [], sample = hubs[0] ? hubs[0].name : 'my node'
    const refuse = error => ({ error, steps: [], notes: [], many: false })
    const done = many => ({ steps, notes, many })
    const need = phrase => refuse('Which node should do that? Add "using <node name>", for example "' + phrase + ' using ' + sample + '".')
    if ([cmd.a, cmd.b, cmd.via].some(r => r && r.here) && !selected) return refuse('Pick a node in the Command Center first, or say its name.')
    const real = r => r && r.here ? { hub: selected, node: String(selected.node) } : r
    const a = real(cmd.a), b = real(cmd.b), via = real(cmd.via)
    const group = r => r ? r.all ? hubs : r.set || null : null
    const add = (hub, node) => {
      const why = blocked(hub, action, String(node))
      if (why) notes.push(why); else steps.push({ hub, action, node: String(node), mode })
      return !why
    }
    const silent = h => { if (h.available && !h.stale) return false; notes.push(h.name + ' is not reporting, so I left it alone.'); return true }

    if (action === 'disconnect') {
      if (group(b)) return refuse('Say one node to disconnect, for example "disconnect 12345 from all nodes". I never drop every link at once.')
      const many = group(via)
      if (many) {
        for (const h of many) if (String(h.node) !== b.node && !silent(h) && (linked(h, b.node) || trying(h, b.node))) add(h, b.node)
        return steps.length || notes.length ? done(true) : refuse('None of those nodes is connected to ' + b.node + '.')
      }
      const hub = via ? via.hub : selected
      if (!hub) return need('disconnect ' + b.node)
      if (String(hub.node) === b.node) return refuse('That is the same node twice.')
      add(hub, b.node)
      return done(false)
    }

    // Two paths between the same nodes make a loop (echo, stuck audio). So when one phrase links several nodes, a node
    // that already hears the target is left as it is. A local monitor link is not passed on, so it cannot loop.
    const net = reach(hubs), loops = mode !== 'local-monitor'
    const star = (center, others) => { // one node links to each of the others
      for (const h of others) {
        if (h === center || silent(h)) continue
        if (loops && net.same(center.node, h.node)) notes.push(h.name + ' is already linked with ' + center.name + '.')
        else if (trying(center, h.node)) notes.push(center.name + ' is already trying to reach ' + h.name + '.')
        else if (add(center, h.node)) net.join(center.node, h.node)
      }
      return steps.length || notes.length ? done(true) : refuse('There is no other node to connect.')
    }
    const everyone = (from, node) => { // each of these nodes links to one place
      for (const h of [...from].sort((x, y) => Number(y.controller === true) - Number(x.controller === true))) {
        if (String(h.node) === node || silent(h)) continue
        if (linked(h, node)) notes.push(h.name + ' is already connected to ' + node + '.')
        else if (trying(h, node)) notes.push(h.name + ' is already trying to reach ' + node + '.')
        else if (loops && net.same(h.node, node)) notes.push(h.name + ' reaches ' + node + ' through another node, so I did not link it twice.')
        else if (add(h, node)) net.join(h.node, node)
      }
      return steps.length || notes.length ? done(true) : refuse('There is no other node to connect.')
    }
    const master = hubs.find(h => h.controller === true) || selected
    const crowd = group(b), from = group(a), users = group(via)

    if (users && (a || crowd)) return refuse('Say one node to use, for example "connect 12345 to 54321 using ' + sample + '".')
    if (users) return everyone(users, b.node)
    if (from && crowd) return star(via ? via.hub : master, crowd)
    if (from && !via) return everyone(from, b.node)
    if (from) { // "connect all nodes to 12345 using C": C holds every link
      const result = star(via.hub, from)
      if (!result.error && String(via.hub.node) !== b.node && !net.same(via.hub.node, b.node)) add(via.hub, b.node)
      return result
    }
    if (crowd) {
      const center = via ? via.hub : a ? a.hub : cmd.together ? (crowd.includes(master) ? master : crowd[0]) : selected
      return center ? star(center, crowd) : need(a ? 'connect all nodes' : 'connect to all nodes')
    }
    if (a && a.node === b.node) return refuse('That is the same node twice.')
    if (a && via) { // "connect A to B using C": C holds both links
      for (const end of [a, b]) {
        if (end.node === String(via.hub.node)) continue
        if (linked(via.hub, end.node)) notes.push(via.hub.name + ' is already connected to ' + end.node + '.')
        else if (loops && net.same(via.hub.node, end.node)) notes.push(via.hub.name + ' reaches ' + end.node + ' through another node, so I did not link it twice.')
        else if (add(via.hub, end.node)) net.join(via.hub.node, end.node)
      }
      return done(false)
    }
    if (a) {
      if (a.hub && (!b.hub || !blocked(a.hub, action))) add(a.hub, b.node)
      else if (b.hub) add(b.hub, a.node)
      else return need('connect ' + a.node + ' to ' + b.node)
      return done(false)
    }
    const hub = via ? via.hub : selected
    if (!hub) return need('connect ' + b.node)
    if (String(hub.node) === b.node) return refuse('That is ' + hub.name + ' itself. Say where to connect it, for example "connect ' + hub.name + ' to 12345".')
    add(hub, b.node)
    return done(false)
  }

  /** Take "on|using|from <node of this network, or all nodes>" off the end of a bridge phrase. */
  function takeWhere(raw, hubs, speechNumber) {
    const text = String(raw || '').trim().replace(/[.!?]+$/, '')
    let m = text.match(/^(.*\S)\s+everywhere$/i)
    if (m) return { text: m[1], where: { all: true } }
    const cuts = [...text.matchAll(/\s+(?:on|at|using|via|through|from)\s+/gi)].reverse()
    for (const c of cuts) {
      const words = text.slice(c.index + c[0].length), where = resolve(words, hubs, speechNumber)
      if (!where || !(where.all || where.set || where.hub)) continue
      // "from DMR" names a bridge unless it is exactly the name of a node.
      if (/from/i.test(c[0]) && where.hub && ![where.hub.name, where.hub.label, where.hub.id, where.hub.node].some(v => v && nameKey(v) === nameKey(words))) continue
      return { text: text.slice(0, c.index), where }
    }
    return { text, where: null }
  }

  const list = (items, most = 12) => items.length > most ? items.slice(0, most).join(', ') + ' and ' + (items.length - most) + ' more' : items.join(', ')
  /** Read-only questions, answered from the live status already on the page. Null when it is not one. */
  function answer(raw, hubs, talkers, selected, speechNumber) {
    const q = polite(raw).replace(/^(?:what's|whats)\b/, 'what is').replace(/^(?:who's|whos)\b/, 'who is')
    const up = hubs.filter(h => h.available && !h.stale)
    const title = c => { const own = hubs.find(h => String(h.node) === String(c.node)); const label = String((own && own.name) || c.label || '').trim(); return label && label !== String(c.node) ? label + (label.includes(String(c.node)) ? '' : ' (' + c.node + ')') : String(c.node) }
    const on = h => links(h) + (h.available && !h.stale && (h.pendingConnections || []).length ? ' ' + h.name + ' is still trying to reach ' + list(h.pendingConnections.map(title)) + '.' : '')
    const links = h => !h.available || h.stale ? h.name + ' is not reporting.' : (h.connections || []).length
      ? h.name + ' has ' + h.connections.length + (h.connections.length === 1 ? ' connection: ' : ' connections: ') + list(h.connections.map(title)) + '.' : h.name + ' has no connections.'
    let m
    if (/^(?:help|what can (?:you|i) (?:do|say|ask).*)$/.test(q)) return 'Try: connect 12345 using ' + (hubs[0] ? hubs[0].name : 'my node') + '; connect 12345 to 54321 using ' + (hubs[0] ? hubs[0].name : 'my node') + '; disconnect 12345 from all nodes; who is connected; who is talking; where is W1AW; network status.'
    if (/^(?:who|what|which nodes?)(?: is| are)? (?:talking|transmitting|keyed(?: up)?|on the air)(?: now| right now)?$/.test(q)) {
      const now = (talkers || []).filter(t => t.current)
      return now.length ? 'Talking now: ' + list(now.map(t => (t.callsign || t.node || 'someone') + (t.heardOn ? ' on ' + t.heardOn : ''))) + '.' : 'Nobody is talking right now.'
    }
    if (/^(?:network |node |hub )?(?:status|summary|overview)(?: of (?:the|my) network)?$|^(?:which|what|list|show)(?: me)?(?: all)?(?: the| my)? (?:nodes|hubs)(?: are)?(?: (?:online|offline|down|up|there))?$|^(?:is|are) (?:everything|all(?: the| my)? nodes) (?:ok|okay|up|online)$/.test(q)) {
      const down = hubs.filter(h => !up.includes(h))
      return up.length + ' of ' + hubs.length + ' nodes are online: ' + (list(up.map(h => h.name + ' (' + (h.connections || []).length + ' connected)')) || 'none') + '.' + (down.length ? ' Not reporting: ' + list(down.map(h => h.name)) + '.' : '')
    }
    if (/^(?:who|what|which nodes?)(?: is| are)? (?:connected|linked|on)(?: now| right now)?(?: (?:to |on )?(?:all nodes|every node|the (?:whole )?network|everywhere))?$/.test(q)) return hubs.map(on).join(' ')
    m = q.match(/^(?:who|what|which nodes?)(?: is| are)? (?:connected|linked|on)(?: (?:to|on|with))? (.+)$/) || q.match(/^(?:what|who) is (.+?) (?:connected|linked) to$/) || q.match(/^(?:show|list)(?: me)?(?: the)? connections (?:on|to|of) (.+)$/)
    if (m) {
      const r = resolve(m[1], hubs, speechNumber)
      if (r && r.all) return hubs.map(on).join(' ')
      if (r && r.here && selected) return on(selected)
      if (r && r.hub) return on(r.hub)
      if (r && r.many) return '"' + m[1] + '" matches more than one node (' + r.many.map(h => h.name).join(', ') + ').'
    }
    m = q.match(/^where is (?:node )?(.+)$/) || q.match(/^is (?:node )?(.+?) (?:connected|linked|on)(?: (?:to|on) (.+))?$/) || m
    if (m) {
      const r = resolve(m[1], hubs, speechNumber), want = r && r.node ? r.node : clean(m[1])
      const place = m[2] ? resolve(m[2], hubs, speechNumber) : null
      if (m[2] && !(place && (place.hub || place.all))) return 'I do not know a node called "' + m[2] + '" in this network.'
      const hits = (place && place.hub ? [place.hub] : hubs).filter(h => (h.connections || []).some(c => clean(c.node) === want || (/[a-z]/.test(want) && /[0-9]/.test(want) && new RegExp('(?:^|[^a-z0-9])' + want + '(?:[^a-z0-9]|$)').test(String(c.label || '').toLowerCase()))))
      const who = r && r.hub ? r.hub.name : m[1].toUpperCase()
      return hits.length ? who + ' is connected to ' + list(hits.map(h => h.name)) + '.' : 'I do not see ' + who + ' connected to ' + (place && place.hub ? place.hub.name : 'any node of this network') + ' right now.'
    }
    return null
  }

  const api = { resolve, split, understand, plan, reach, takeWhere, answer }
  if (typeof module !== 'undefined' && module.exports) module.exports = api
  root.asrplusAssistNetwork = api
})(typeof window !== 'undefined' ? window : globalThis)
