#!/usr/bin/env node
// Every bridge card shows the same things on every node (#708): who is
// connected, the last talker, and CONN / DISC / TX activity. Zello shows its
// talkers and TX only (#134). D-Star reflectors share no roster and announce
// no station leaving, so its card lists stations heard in the last 30 minutes
// and its own reflector link. Runs the real dashboard code; Kick/Ban per card
// is checked by asr-bridge-card-parity-self-test.py. Never weaken to pass.

import { createServer } from 'vite'

globalThis.DOMParser = class {
  parseFromString(value) {
    // Test inputs carry no markup; this stub only needs the text.
    return { body: { textContent: String(value) } }
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

const MODES = ['dmr', 'ysf', 'p25', 'nxdn', 'm17', 'dstar', 'zello']
const PROTOCOL = { dmr: 'DMR', ysf: 'YSF', p25: 'P25', nxdn: 'NXDN', m17: 'M17', dstar: 'D-STAR', zello: 'ZELLO' }

const server = await createServer({ appType: 'custom', configLoader: 'runner', logLevel: 'silent', server: { middlewareMode: true } })
const priorFetch = globalThis.fetch
try {
  const { fetchBridgeCards } = await server.ssrLoadModule('/src/lib/allscanLive.ts')
  const now = Math.floor(Date.now() / 1000)
  const bridges = MODES.map((mode, index) => ({
    id: mode, mode, node: String(2001 + index), title: mode.toUpperCase(), detailTitle: 'Connected Clients', cardType: 'standard',
  }))
  const station = (mode) => `K${mode.toUpperCase().replace(/[^A-Z0-9]/g, '')}1`
  const bridge = {}
  const clients = {}
  const clientCounts = {}
  const clientMeta = {}
  for (const mode of MODES) {
    const call = station(mode)
    const leaver = `W${mode.toUpperCase().replace(/[^A-Z0-9]/g, '')}9`
    const events = mode === 'dstar'
      ? [{ callsign: 'REF001 C', event: 'connect', epoch: now - 600 }]
      : [
          { callsign: call, event: 'connect', epoch: now - 400 },
          { callsign: leaver, event: 'connect', epoch: now - 380 },
          { callsign: leaver, event: 'disconnect', epoch: now - 200 },
        ]
    bridge[mode] = {
      role: 'idle', online: true, linked: true,
      last_source_user: call, last_source_epoch: now - 60,
      client_events: events,
      tx_events: [{ callsign: call, epoch: now - 60, start_epoch: now - 72, duration_seconds: 12, direction: 'incoming', source_protocol: PROTOCOL[mode] }],
      ...(mode === 'zello' ? { recent_users: [{ name: call, last_tx_epoch: now - 60 }] } : {}),
    }
    if (mode !== 'zello') {
      clients[mode] = [{ callsign: call, name: mode === 'dstar' ? `${call} via REF001 C` : call, connected: '00:06:40' }]
      clientCounts[mode] = mode === 'dstar' ? 0 : 1
      clientMeta[mode] = { kind: mode === 'dstar' ? 'recent' : 'current', mode }
    }
  }
  globalThis.fetch = async () => ({ json: async () => ({ ok: true, bridge, clients, clientCounts, clientMeta }) })
  const { cards } = await fetchBridgeCards({ node: '674982', bridges })
  assert(cards.length === MODES.length, 'a bridge card is missing')
  for (const card of cards) {
    const call = station(card.mode)
    const listed = card.detailRows.filter((row) => !row.empty).map((row) => row.label)
    assert(listed.includes(call), `${card.mode} card does not list its station: ${JSON.stringify(listed)}`)
    const expectedTitle = ['zello', 'dstar'].includes(card.mode) ? 'Recent Talkers' : 'Connected Clients'
    assert(card.detailTitle === expectedTitle, `${card.mode} card list is titled ${card.detailTitle}`)
    if (expectedTitle === 'Connected Clients') assert(card.connectedClientCount === 1, `${card.mode} connected count is wrong`)
    assert(card.lastTransmitter === call, `${card.mode} card has no last talker: ${card.lastTransmitter}`)
    const actions = card.recentRows.filter((row) => !row.empty).map((row) => `${row.activityType}:${row.label}`)
    assert(actions.includes(`TX:${call}`), `${card.mode} card shows no TX: ${JSON.stringify(actions)}`)
    if (card.mode === 'zello') {
      assert(actions.every((action) => action.startsWith('TX:')), 'Zello Recent Activity must stay TX-only')
    } else if (card.mode === 'dstar') {
      assert(actions.includes('CONN:REF001 C'), `D-Star card hides its reflector link: ${JSON.stringify(actions)}`)
    } else {
      const leaver = `W${card.mode.toUpperCase().replace(/[^A-Z0-9]/g, '')}9`
      assert(actions.includes(`CONN:${call}`), `${card.mode} card shows no connect: ${JSON.stringify(actions)}`)
      assert(actions.includes(`DISC:${leaver}`), `${card.mode} card shows no disconnect: ${JSON.stringify(actions)}`)
    }
  }
  console.log('bridge card clients / last talker / activity parity self-test: ok')
} finally {
  globalThis.fetch = priorFetch
  await server.close()
}
