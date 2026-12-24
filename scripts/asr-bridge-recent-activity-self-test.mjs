#!/usr/bin/env node
// Bridge card Recent Activity shows CONN / DISC / TX (#134, live-accepted on
// Netoholics 674982, Nov 23 2026). Runs the real dashboard code against a
// bridge-status payload; never weaken these checks to make a change pass.

import { createServer } from 'vite'

// The dashboard module expects a browser DOMParser (as in the dashboard self-test).
globalThis.DOMParser = class {
  parseFromString(value) {
    return { body: { textContent: String(value).replace(/<[^>]*>/g, '') } }
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

const server = await createServer({ appType: 'custom', configLoader: 'runner', logLevel: 'silent', server: { middlewareMode: true } })
const priorFetch = globalThis.fetch
try {
  const { fetchBridgeCards, bridgeTalkerFeed, uniqueTalkerHistory } = await server.ssrLoadModule('/src/lib/allscanLive.ts')
  const now = Math.floor(Date.now() / 1000)
  const modes = ['dmr', 'ysf', 'p25', 'nxdn', 'm17', 'zello']
  const bridges = modes.map((mode, index) => ({
    id: `${mode}_audit`, mode, node: String(1001 + index), title: mode.toUpperCase(),
    detailTitle: 'Clients', cardType: 'standard',
  }))
  const entries = Object.fromEntries(modes.map((mode, index) => {
    const identity = mode === 'm17' ? 'N5M17-02' : mode === 'zello' ? 'ZelloUser' : `${mode.toUpperCase()}-USER`
    return [`${mode}_audit`, {
      role: 'idle',
      client_events: [
        { callsign: identity, event: 'connect', epoch: now - 300 - index },
        { callsign: identity, event: 'disconnect', epoch: now - 120 - index },
        { callsign: 'N0NOISE', event: 'refresh', epoch: now - 50 },
        { callsign: 'OLD1', event: 'connect', epoch: now - 86401 },
      ],
      tx_events: [
        { callsign: identity, epoch: now - 200 - index, duration_seconds: mode === 'zello' ? 0.4 : 12.4, direction: 'incoming', source_protocol: mode.toUpperCase() },
        { callsign: 'CROSS-BRIDGE', epoch: now - 40, duration_seconds: 8, direction: 'incoming', source_protocol: mode === 'dmr' ? 'YSF' : 'DMR' },
        { callsign: identity, epoch: now - 30, duration_seconds: 30, direction: 'outgoing', source_protocol: mode.toUpperCase() },
        { callsign: identity, epoch: now - 20, duration_seconds: 8, direction: '', source_protocol: mode.toUpperCase() },
      ],
    }]
  }))
  // Only DMR's sub-second registration/keepalive frame is false activity.
  entries.dmr_audit.tx_events.push({ callsign: 'DMR-NOISE', epoch: now - 10, duration_seconds: 0.2, direction: 'incoming', source_protocol: 'DMR' })
  // An authentic event near the 24-hour edge remains visible. Keep 60 seconds
  // of headroom because fetchBridgeCards runs after payload assembly; this
  // tests the retention window without making the test wall-clock flaky.
  entries.ysf_audit.client_events.push({ callsign: 'YSF-24H', event: 'connect', epoch: now - 86340 })

  globalThis.fetch = async () => ({ json: async () => ({ bridge: entries }) })
  const { cards } = await fetchBridgeCards({ node: '674982', bridges })
  for (const card of cards) {
    const rows = card.recentRows
    const actions = rows.map((row) => row.meta.split(' · ')[0])
    assert(actions.every((action) => ['CONN', 'DISC', 'TX'].includes(action)), `${card.mode} has an invalid activity label: ${JSON.stringify(actions)}`)
    assert(rows.every((row) => !/\bCON\b|\bDIS\b/.test(row.meta)), `${card.mode} restored abbreviated labels`)
    assert(rows.every((row) => row.label !== 'CROSS-BRIDGE' && row.label !== 'OLD1'), `${card.mode} leaked false or stale activity`)
    assert(actions.filter((action) => action === 'TX').length === 1, `${card.mode} did not retain exactly its authentic TX`)
    assert(rows.some((row) => row.label === (card.mode === 'm17' ? 'N5M17' : card.mode === 'zello' ? 'ZELLOUSER' : `${card.mode.toUpperCase()}-USER`)), `${card.mode} identity is wrong`)
    if (card.mode === 'zello') assert(actions.includes('CONN') && actions.includes('DISC'), 'Zello Recent Activity must show connect and disconnect (#777)')
  }
  assert(cards.find((card) => card.mode === 'ysf').recentRows.some((row) => row.label === 'YSF-24H'), '24-hour activity retention regressed')
  // Recent Activity is 24 hours at most on every card, so rows show the clock only (no date, no wrapping).
  for (const card of cards) {
    assert(card.recentRows.every((row) => /^\d{2}:\d{2}:\d{2}$/.test(row.activityTime)), `${card.mode} Recent Activity must show the time only: ${JSON.stringify(card.recentRows.map((row) => row.activityTime))}`)
    assert(card.recentRows.every((row) => row.label !== 'OLD1'), `${card.mode} kept a row older than 24 hours`)
  }
  assert(/^TX · .+ · 12s$/.test(cards.find((card) => card.mode === 'p25').recentRows.find((row) => row.meta.startsWith('TX')).meta), 'TX row must show its duration')

  globalThis.fetch = async () => ({ json: async () => ({ bridge: { ysf_audit: { role: 'idle', tx_events: [], client_events: [] } } }) })
  const empty = (await fetchBridgeCards({ node: '674982', bridges: [bridges[1]] })).cards[0].recentRows
  assert(empty.length === 1 && empty[0].empty, 'an idle card must show the empty Recent Activity placeholder')
  // A TGIF card whose connect/disconnect feed is not signed in says so in plain English.
  const notice = "TGIF connect/disconnect events need the TGIF feed; it isn't signed in."
  globalThis.fetch = async () => ({ json: async () => ({ bridge: { dmr_audit: { role: 'idle', client_feed_notice: notice, tx_events: [
    { callsign: 'DMR-USER', epoch: now - 200, duration_seconds: 12, direction: 'incoming', source_protocol: 'DMR' },
  ], client_events: [] } } }) })
  const noticeRows = (await fetchBridgeCards({ node: '674982', bridges: [bridges[0]] })).cards[0].recentRows
  assert(noticeRows.some((row) => row.activityType === 'TX'), 'feed notice must not hide real TX rows')
  assert(noticeRows.at(-1).empty && noticeRows.at(-1).label === notice, 'missing TGIF feed notice')
  globalThis.fetch = async () => ({ json: async () => ({ bridge: { dmr_audit: { role: 'idle', client_feed_notice: '', tx_events: [], client_events: [] } } }) })
  const quietRows = (await fetchBridgeCards({ node: '674982', bridges: [bridges[0]] })).cards[0].recentRows
  assert(quietRows.length === 1 && !/TGIF feed/.test(quietRows[0].label), 'feed notice shown while the feed is healthy')
  // #308: Zello reports mixed-case names ("Kn4ewt"). The ASR server stores
  // bridge identities upper-case, so the Zello card and talker cards must too.
  const zelloBridge = { id: 'zello', mode: 'zello', node: '1006', title: 'Zello', detailTitle: 'Recent Talkers', cardType: 'standard' }
  globalThis.fetch = async () => ({ json: async () => ({ bridge: {
    zello: {
      role: 'source', active: true, current_user: 'Kn4ewt', last_user: 'Kn4ewt', last_source_user: 'Kn4ewt', last_source_epoch: now - 5,
      active_start_epoch: now - 5,
      recent_users: [{ name: 'Kn4ewt', last_tx_epoch: now - 5 }, { name: 'Taurus 78', last_tx_epoch: now - 60 }],
      tx_events: [{ name: 'Kn4ewt', callsign: 'Kn4ewt', epoch: now - 30, start_epoch: now - 33, duration_seconds: 3, direction: 'incoming', source_protocol: 'ZELLO' }],
    },
  } }) })
  const zelloCard = (await fetchBridgeCards({ node: '674982', bridges: [zelloBridge] })).cards[0]
  assert(zelloCard.lastTransmitter === 'KN4EWT', `Zello card Last line kept mixed case: ${zelloCard.lastTransmitter}`)
  assert(zelloCard.recentTalkers.every((row) => row.callsign === row.callsign.toUpperCase()) && zelloCard.recentTalkers[0]?.callsign === 'KN4EWT', 'Zello recent talkers kept mixed case')
  const zelloLabels = zelloCard.detailRows.filter((row) => !row.empty).map((row) => row.label)
  assert(zelloLabels.includes('KN4EWT') && zelloLabels.includes('TAURUS 78') && zelloLabels.every((label) => label === label.toUpperCase()), `Zello Recent Talkers list kept mixed case: ${JSON.stringify(zelloLabels)}`)
  assert(zelloCard.recentRows.filter((row) => !row.empty).every((row) => row.label === row.label.toUpperCase()), 'Zello Recent Activity kept mixed case')
  const zelloFeed = bridgeTalkerFeed([zelloCard])
  const zelloFeedNames = [zelloFeed.currentTalker, ...zelloFeed.recentTalkers].filter(Boolean).map((entry) => entry.info)
  assert(zelloFeedNames.length > 0 && zelloFeedNames.every((name) => name === name.toUpperCase()), `Zello talker cards kept mixed case: ${JSON.stringify(zelloFeedNames)}`)
  // #308: the same Zello TX from server history and live bridge activity must
  // show once, even when name/source case differ; distinct TXs must remain.
  const serverRow = { node: '1006', info: 'KN4EWT', description: 'Zello', location: '', source: 'ZELLO', duration: '3', eventEpoch: now - 30, startedEpoch: now - 33 }
  const bridgeRow = { ...serverRow, node: '1006', info: 'Kn4ewt', source: 'Zello' }
  const otherTx = { ...serverRow, eventEpoch: now - 90, startedEpoch: now - 93 }
  const otherUser = { ...serverRow, info: 'TAURUS 78' }
  const otherMode = { ...serverRow, source: 'DMR' }
  const merged = uniqueTalkerHistory(null, [serverRow, bridgeRow, otherTx, otherUser, otherMode])
  assert(merged.length === 4 && merged[0] === serverRow, `duplicate Zello transmission not merged: ${JSON.stringify(merged.map((row) => row.info + '/' + row.source))}`)
  assert(uniqueTalkerHistory({ ...bridgeRow }, [serverRow, otherTx]).length === 1, 'active Zello talker duplicated in history')
  console.log('bridge Recent Activity CONN/DISC/TX self-test: ok')
} finally {
  globalThis.fetch = priorFetch
  await server.close()
}
