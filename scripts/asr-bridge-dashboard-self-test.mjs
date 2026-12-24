#!/usr/bin/env node

import { readFileSync, readdirSync } from 'node:fs'
import { createServer } from 'vite'

globalThis.DOMParser = class {
  parseFromString(value) {
    return { body: { textContent: String(value).replace(/<[^>]*>/g, '') } }
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

const server = await createServer({
  appType: 'custom',
  logLevel: 'silent',
  server: { middlewareMode: true },
})

try {
  const activitySource = readFileSync('src/lib/allscanLive.ts', 'utf8')
  const bridgeCss = readFileSync('src/styles/asr/04-bridge-cards.css', 'utf8')
  assert(activitySource.includes("String(record.direction || '').toLowerCase() !== 'incoming'"), 'Recent Activity must exclude outgoing and unknown-direction relay events')
  assert(bridgeCss.includes('.allscan-bridge-grid .allscan-bridge-recent > .allscan-bridge-detail-box') && bridgeCss.includes('max-height: min(360px, 45vh)') && bridgeCss.includes('overflow-y: auto'), 'Recent Activity panels must scroll without stretching bridge grid')

  const {
    bridgeConnectionIdentities,
    fetchBridgeCards,
    bridgeProtocolCardTitle,
    configuredUnifiedNetBridgeRow,
    bridgeCardShowsClientDetails,
    bridgeDashboardStatusLabel,
    bridgeCardWarningText,
    bridgeLastActivityEpoch,
    retainBridgeActivity,
    bridgeTalkerFeed,
    selectCurrentTalker,
    isNodeMessageAuthNotice,
    normalizedBridgeMode,
    netBridgeTalkerDestinationLabel,
    orderedVisibleBridgeCards,
    provisionedNetBridgeModes,
    resolveBridgeLastCaller,
    summarizeBridgeClientCounts,
    summarizeConnectionTotal,
    talkerInfoParts,
    projectWireTalker,
    talkerDisplayNode,
    talkerCardDescription,
    uniqueTalkerHistory,
  } = await server.ssrLoadModule('/src/lib/allscanLive.ts')

  const beaconOriginalFetch = globalThis.fetch
  try {
    const beaconConfig = { node: '674982', bridges: [{ id: 'beacon', mode: 'beacon', node: '1006', title: 'Beacon Bridge', detailTitle: 'Connected Clients', cardType: 'standard' }] }
    const now = Math.floor(Date.now() / 1000)
    globalThis.fetch = async () => ({ json: async () => ({
      bridge: { beacon: { role: 'source', online: true, linked: true, current_user: 'N0QA', last_source_user: 'N0QA', last_source_epoch: now, room_name: 'Test Room', roster_authoritative: true } },
      clients: { beacon: [{callsign: 'N0QA', connected_since_epoch: now - 15, connection_time_source: 'native'}] },
      clientCounts: { beacon: 1 }, clientMeta: { beacon: {kind: 'current'} }
    }) })
    const card = (await fetchBridgeCards(beaconConfig)).cards[0]
    assert(card.mode === 'beacon' && card.title === 'Beacon Bridge' && card.status === 'Source/TX' && card.currentDestinationLabel === 'Test Room', 'Beacon card not rendered correctly')
    assert(card.detailAvailable && card.detailRows[0].connectedSince === now-15 && card.connectedClientCount === 1, 'Beacon roster unavailable or lost join time')
    globalThis.fetch = async () => ({ json: async () => ({ bridge: { beacon: { online: false, roster_authoritative: false } } }) })
    const offline = (await fetchBridgeCards(beaconConfig)).cards[0]
    assert(!offline.detailAvailable && offline.runtimeOnline === false && offline.detailRows[0].label === 'Unavailable', 'Unknown Beacon roster displayed as empty current roster')
  } finally {
    globalThis.fetch = beaconOriginalFetch
  }

  // VU values must originate in backend audio telemetry, never PTT/role.
  // The same schema applies to every bridge type, including future backends.
  const priorFetch = globalThis.fetch
  try {
    const testBridges = ['dmr', 'p25', 'nxdn', 'ysf', 'm17', 'zello'].map((mode) => ({
      id: `vu_${mode}`, mode, node: '1999', title: mode, detailTitle: 'Clients', cardType: 'standard',
    }))
    globalThis.fetch = async () => ({
      json: async () => ({ bridge: Object.fromEntries(testBridges.map((b) => [b.id, {
        role: 'source',
        ...(b.mode === 'ysf' ? {} : { audio_meter: {
          inboundpeak: 0.8, inboundrms: 0.25, outboundpeak: 1.5, outboundrms: -2,
        } }),
      }])) }),
    })
    const { cards } = await fetchBridgeCards({ node: '1999', bridges: testBridges })
    for (const card of cards) {
      if (card.mode === 'ysf') {
        assert(card.status === 'Source/TX' && card.audioMeter === null,
          'PTT activity incorrectly synthesized a VU meter')
      } else {
        assert(card.audioMeter?.inboundPeak === 0.8 && card.audioMeter?.inboundRms === 0.25
          && card.audioMeter?.outboundPeak === 1 && card.audioMeter?.outboundRms === 0,
        `${card.mode} audio telemetry was not normalized or was suppressed`)
      }
    }
    // Normalized relay role can synthesize a start for duration display, but
    // the module activity label must not treat that as a real event.
    globalThis.fetch = async () => ({ json: async () => ({
      bridge: { dmr: { role: 'source' }, zello: { role: 'idle' }, updated_epoch: Date.now() / 1000 },
    }) })
    const noHistory = await fetchBridgeCards({ node: '1999', bridges: ['dmr', 'zello'].map(mode => ({
      id: mode, mode, node: '1999', title: mode, detailTitle: 'Clients', cardType: 'standard',
    })) })
    assert(noHistory.activityEpoch === 0 && noHistory.updatedLabel === '--:--:--',
      'synthetic relay or collector refresh time was presented as real activity')
    // Invalid backend values, silence and independently missing directions
    // cannot produce nonzero bars or affect the other direction.
    globalThis.fetch = async () => ({ json: async () => ({ bridge: {
      vu_m17: { role: 'relay', audio_meter: {
        inboundpeak: Number.NaN, inboundrms: Infinity,
        outboundpeak: 0.125, outboundrms: 0.0625,
      } },
    } }) })
    const malformed = await fetchBridgeCards({ node: '1999', bridges: [testBridges[4]] })
    assert(malformed.cards[0].audioMeter?.inboundPeak === 0
      && malformed.cards[0].audioMeter?.inboundRms === 0
      && malformed.cards[0].audioMeter?.outboundPeak === 0.125
      && malformed.cards[0].audioMeter?.outboundRms === 0.0625,
      'invalid inbound telemetry corrupted the independently valid outbound meter')
    globalThis.fetch = async () => ({ json: async () => ({ bridge: {
      vu_m17: { role: 'relay', audio_meter: {
        inboundpeak: 0, inboundrms: 0, outboundpeak: 0, outboundrms: 0,
      } },
    } }) })
    const silent = await fetchBridgeCards({ node: '1999', bridges: [testBridges[4]] })
    assert(silent.cards[0].status === 'Relay'
      && Object.values(silent.cards[0].audioMeter ?? {}).every((value) => value === 0),
      'PTT activity incorrectly generated audio while backend samples were silent')
  } finally {
    globalThis.fetch = priorFetch
  }

  assert(isNodeMessageAuthNotice('Login required.'), 'plain login notice was not recognized')
  assert(isNodeMessageAuthNotice('ERROR: Error: Insufficient user permission to retrieve data.'), 'ASTAPI permission notice was not recognized')
  assert(isNodeMessageAuthNotice('Login required for TGIF client tracking.'), 'scoped login notice was not recognized')
  assert(!isNodeMessageAuthNotice('Login with node-control permission required.'), 'an actionable role notice was mistaken for stale login state')

  const echo = talkerInfoParts('*HAM* [EchoLink 69556]', '3069556')
  assert(echo.callsign === '*HAM*' && echo.sourceOverride === 'EchoLink' && echo.description === 'EchoLink 69556', 'EchoLink conference attribution failed')
  assert(talkerInfoParts('WRONG [EchoLink 123]', '3069556').callsign === 'Unknown EchoLink', 'unverified EchoLink identity accepted')
  // #308: the server stores a verified EchoLink callsign bare; the card must keep it.
  const serverEcho = talkerInfoParts('N0TEST', '3123456', true)
  assert(serverEcho.callsign === 'N0TEST' && serverEcho.sourceOverride === 'EchoLink' && serverEcho.description === 'EchoLink 123456', 'server-verified EchoLink callsign was dropped')
  assert(talkerInfoParts('*HAM*', '3069556', true).callsign === '*HAM*', 'server-verified EchoLink conference was dropped')
  assert(talkerInfoParts('N0TEST', '3123456').callsign === 'Unknown EchoLink', 'unverified bare EchoLink label accepted')
  assert(talkerInfoParts('Unknown EchoLink', '3123456', true).callsign === 'Unknown EchoLink', 'EchoLink fallback text promoted to a callsign')
  assert(talkerInfoParts('3123456', '3123456', true).callsign === 'Unknown EchoLink', 'EchoLink transport ID promoted to a callsign')
  assert(activitySource.includes("entry.identity_authority === 'asr_echolink_session_v1'") && activitySource.includes("String(entry.callsign || '')"), 'server talker cards must honor explicit session authority')
  for (const marker of ['OUTBOUND','INBOUND','UNKNOWN','RELAY']) {
    assert(talkerInfoParts(marker, '3123456', true).callsign === 'Unknown EchoLink', 'bare direction marker accepted')
    assert(talkerInfoParts(marker + ' [EchoLink 123456]', '3123456').callsign === 'Unknown EchoLink', 'directory direction marker accepted')
  }
  const nativeM17 = projectWireTalker({node:'1004', source:'M17', identity_authority:'asr_m17_ingress_v1',
    info:'RELAY', callsign:'N0REAL', started_epoch:2000, event_epoch:2005}, true)
  for (const historical of [false, true]) {
    const metadata = { description: '  Verified station  ', location: '  Phoenix, AZ  ' }
    const m17 = projectWireTalker({node:'1004',source:'M17',identity_authority:'asr_m17_ingress_v1',callsign:'N0REAL',info:'RELAY transport',...metadata}, historical)
    const ordinary = projectWireTalker({node:'53430',source:'AllStar',info:'N0REAL Transport',...metadata}, historical)
    const echo = projectWireTalker({node:'3123456',source:'EchoLink',identity_authority:'asr_echolink_session_v1',identity_provenance:'asr_echolink_session',callsign:'N0REAL',...metadata}, historical)
    for (const result of [m17,ordinary,echo]) {
      assert(result.description==='Verified station' && result.location==='Phoenix, AZ','persisted talker metadata lost')
    }
    const missing = projectWireTalker({node:'1004',source:'M17',identity_authority:'asr_m17_ingress_v1',callsign:'N0REAL',info:'N0RELAY Transport'}, historical)
    assert(missing.description==='M17 Bridge' && missing.location==='', 'M17 inherited transport metadata')
  }
  const localGuess = {...nativeM17, identityAuthority:undefined, info:'N0GUESS', eventEpoch:2006}
  assert(nativeM17.info==='N0REAL' && selectCurrentTalker(nativeM17,localGuess)===nativeM17, 'local bridge guess replaced ASR authority')
  assert(uniqueTalkerHistory(null,[localGuess,nativeM17])[0]===nativeM17 && uniqueTalkerHistory(null,[localGuess,nativeM17]).length===1, 'authoritative history duplicated')
  const rekey = {...nativeM17, startedEpoch:2002, eventEpoch:2006}
  assert(uniqueTalkerHistory(null,[rekey,nativeM17]).length===2, 'nearby native re-key collapsed')
  const externalM17 = projectWireTalker({node:'53430',source:'M17',identity_authority:'asr_m17_external_v1',
    origin_node:'641890',origin_bridge:'1005',callsign:'N0ORIG',started_epoch:2000,event_epoch:2005}, true)
  assert(externalM17.node==='53430' && talkerDisplayNode(externalM17)==='641890/1005' && externalM17.info==='N0ORIG','external M17 origin lost')
  assert(uniqueTalkerHistory(null,[externalM17,nativeM17]).length===2,'unrelated M17 ingress collapsed')
  const unknownEcho = projectWireTalker({node:'3123456',source:'EchoLink',identity_authority:'asr_echolink_session_v1',info:'N0GUESS',identity_provenance:'echolink_label'})
  assert(unknownEcho.info==='Unknown EchoLink' && selectCurrentTalker(unknownEcho,localGuess)===unknownEcho,'unknown authoritative EchoLink overridden')
  for (const historical of [false,true]) {
    const echo = projectWireTalker({node:'3872568', network_node:'872568', source:'EchoLink', identity_authority:'asr_echolink_session_v1', identity_provenance:'asr_echolink_session_final', callsign:'KE7WIL', description:'EchoLink 872568'}, historical)
    assert(talkerDisplayNode(echo)==='872568' && talkerCardDescription(echo)==='', 'duplicate EchoLink card metadata')
    assert(talkerCardDescription({...echo,description:'Verified station'})==='Verified station', 'real EchoLink description removed')
    assert(talkerCardDescription({...echo,source:'AllStar'})==='EchoLink 872568', 'non-EchoLink description removed')
  }
  // Real node 641893 wire shape: Zello username is not an AllStar call.
  for (const name of ['JOSH_KE7WIL', 'TAURUS 78', '@NET OP', 'USER+ONE:2']) {
    for (const historical of [false, true]) {
      const row = projectWireTalker({node:'1010', info:name, source:'ZELLO',
        identity_provenance:'bridge_runtime', description:'ZELLO Bridge',
        started_epoch:1797175005, event_epoch:1797175007, duration:2}, historical)
      assert(row.info===name && row.source==='ZELLO' && row.description==='ZELLO Bridge', 'Zello username lost: '+name)
      assert(row.startedEpoch===1797175005 && row.eventEpoch===(historical?1797175007:0), 'Zello timing changed')
      if (historical) {
        const bridgeRow = {...row, source:'Zello', duration:'2'}
        assert(uniqueTalkerHistory(null,[row,bridgeRow]).length===1,'duplicate Zello identity survived merge')
      }
    }
  }
  for (const info of ['1010', 'RELAY', '', '<script>']) {
    const row = projectWireTalker({node:'1010',info,source:'ZELLO',identity_provenance:'bridge_runtime'})
    assert(row.info==='Unknown Zello','invalid Zello identity promoted')
  }
  assert(projectWireTalker({node:'1010',info:'JOSH_KE7WIL',source:'AllStar'}).info==='1010','AllStar parsing changed')
  const iaxTalker = talkerInfoParts('IaxRpt / Web Transceiver client\u00a0\u00a0Goodyear, AZ', 'KM7GHS')
  assert(iaxTalker.callsign === 'KM7GHS', 'IaxRpt transport label replaced the Web Transceiver callsign')
  assert(iaxTalker.sourceOverride === 'VoIP App', 'Web Transceiver source label was not normalized')
  assert(
    iaxTalker.description === 'Web Transceiver client' && iaxTalker.location === 'Goodyear, AZ',
    'Web Transceiver description or location ordering regressed',
  )
  const allstarTalker = talkerInfoParts('NY7S Full-Duplex 4 Life\u00a0\u00a0Phoenix, Arizona', '53430')
  assert(
    allstarTalker.callsign === 'NY7S'
      && allstarTalker.description === 'Full-Duplex 4 Life'
      && allstarTalker.location === 'Phoenix, Arizona'
      && allstarTalker.sourceOverride === '',
    'ordinary AllStar talker identity regressed',
  )
  for (const suffixedCallsign of ['W3QV/R', 'N0CALL/P', 'K7ABC/M']) {
    const suffixedTalker = talkerInfoParts(
      `${suffixedCallsign} Repeater station\u00a0\u00a0Phoenix, Arizona`,
      '47970',
    )
    assert(
      suffixedTalker.callsign === suffixedCallsign
        && suffixedTalker.description === 'Repeater station'
        && suffixedTalker.location === 'Phoenix, Arizona',
      `${suffixedCallsign} suffix was replaced by the numeric AllStar node`,
    )
  }

  const netBridgeTypes = ['dmr_net', 'ysf_net', 'p25_net', 'nxdn_net', 'm17_net']
  const netBridges = netBridgeTypes.map((cardType, index) => ({
    id: `qa_${cardType}`,
    node: String(1101 + index),
    linkAlias: String(999100001 + index),
    title: `${cardType} bridge`,
    detailTitle: 'Connected Clients',
    cardType,
  }))
  const identities = bridgeConnectionIdentities(netBridges)
  for (const bridge of netBridges) {
    assert(identities.get(bridge.node)?.id === bridge.id, `${bridge.cardType} physical node identity was not mapped`)
    assert(identities.get(bridge.linkAlias)?.id === bridge.id, `${bridge.cardType} link alias identity was not mapped`)
  }

  const unifiedModes = provisionedNetBridgeModes(netBridgeTypes.map((cardType) => ({
    id: `qa_${cardType}`,
    mode: 'display metadata is not the provisioning authority',
    node: '1999',
    title: cardType,
    detailTitle: 'Connected Clients',
    cardType,
  })))
  assert(
    ['dmr', 'ysf', 'p25', 'nxdn', 'm17'].every((mode) => unifiedModes.has(mode)),
    'the unified mode inventory did not expose all five provisioned Net Bridge card types',
  )
  assert(
    provisionedNetBridgeModes([{ ...netBridges[0], node: '1004' }]).size === 0,
    'a bridge outside the unified node 1999 transport was treated as a unified mode',
  )
  const orderConfig = [
    { id: 'dmr_net', node: '1999', cardType: 'dmr_net', mode: 'dmr' },
    { id: 'p25_net', node: '1999', cardType: 'p25_net', mode: 'p25' },
    { id: 'zello', node: '1002', cardType: 'standard', mode: 'zello' },
    { id: 'ysf_net', node: '1999', cardType: 'ysf_net', mode: 'ysf' },
    { id: 'nxdn_net', node: '1999', cardType: 'nxdn_net', mode: 'nxdn' },
    { id: 'm17_net', node: '1999', cardType: 'm17_net', mode: 'm17' },
  ]
  const orderCards = orderConfig.map((bridge) => ({ ...bridge }))
  for (const mode of ['dmr', 'ysf', 'p25', 'nxdn', 'm17']) {
    const orderedIds = orderedVisibleBridgeCards(orderConfig, orderCards, mode).map((card) => card.id)
    assert(
      orderedIds.join(',') === `zello,${mode}_net`,
      `${mode.toUpperCase()} mode moved the shared Net Bridge ahead of Zello`,
    )
  }
  const savedNetFirst = orderedVisibleBridgeCards(orderConfig, orderCards, 'ysf', 2).map((card) => card.id)
  assert(
    savedNetFirst.join(',') === 'zello,ysf_net',
    'the saved unified bridge slot did not remain at its final mode record',
  )
  const savedStandardLastConfig = [
    ...orderConfig.filter((bridge) => bridge.id !== 'zello'),
    orderConfig.find((bridge) => bridge.id === 'zello'),
  ]
  const savedStandardLast = orderedVisibleBridgeCards(savedStandardLastConfig, orderCards, 'ysf', 2).map((card) => card.id)
  assert(
    savedStandardLast.join(',') === 'ysf_net,zello',
    'an explicit v2 Net Bridge-before-Zello order was not preserved',
  )
  const standaloneZello = {
    id: 'zello', mode: 'zello', node: '1002', title: 'Zello Bridge',
    detailTitle: 'Connected Clients', cardType: 'standard',
  }
  assert(bridgeProtocolCardTitle(standaloneZello) === 'Zello Bridge', 'standalone Zello title changed')
  const kentuckyCards = ['dmr', 'ysf', 'p25', 'm17', 'nxdn', 'zello'].map((mode, index) => ({
    id: mode === 'ysf' ? 'ysf_net' : mode,
    mode,
    node: String(1001 + index),
    title: `${mode.toUpperCase()} Bridge`,
    detailTitle: 'Recent Talkers',
    cardType: 'standard',
    backendMode: mode === 'ysf' ? 'managed' : 'display_only',
  }))
  assert(
    orderedVisibleBridgeCards(kentuckyCards, kentuckyCards, 'ysf', 2).map((card) => card.id).join(',')
      === 'dmr,ysf_net,p25,m17,nxdn,zello',
    'six standalone bridge cards were split into a special group or reordered',
  )
  const dashboardOrder = orderedVisibleBridgeCards([standaloneZello], [standaloneZello], 'dmr')
  assert(dashboardOrder.length === 1 && dashboardOrder[0].id === 'zello', 'standalone Zello was hidden')

  const sharedTransports = ['p25', 'ysf'].map((mode) => ({
    ...netBridges[0], id: `${mode}_net`, mode, node: '1999', cardType: `${mode}_net`,
  }))
  assert(
    bridgeConnectionIdentities(sharedTransports, 'p25').get('1999')?.id === 'p25_net',
    'node 1999 was not bound exclusively to the active Unified Net Bridge mode',
  )
  const configuredTransportRow = configuredUnifiedNetBridgeRow(sharedTransports[0])
  assert(
    configuredTransportRow.node === '1999'
      && configuredTransportRow.configuredTransport === true
      && configuredTransportRow.connected === '',
    'disconnected Unified Net Bridge transport row was not presentation-only',
  )

  const modeFixtures = {
    dmr_home: 'dmr',
    ysf_netbridge: 'ysf',
    zello_primary: 'zello',
    p25_main: 'p25',
    nxdn_main: 'nxdn',
    m17_main: 'm17',
    custom_shared: 'custom',
  }
  for (const [id, expected] of Object.entries(modeFixtures)) {
    assert(normalizedBridgeMode(undefined, id) === expected, `${id} mode was not normalized`)
  }

  const counts = summarizeBridgeClientCounts([
    { mode: 'dmr', connectedClientCount: 1 },
    { mode: 'dmr', connectedClientCount: 1 },
    { mode: 'ysf', connectedClientCount: 3 },
    { mode: 'zello', connectedClientCount: 0 },
    { mode: 'p25', connectedClientCount: 0 },
    { mode: 'nxdn', connectedClientCount: 0 },
    { mode: 'm17', connectedClientCount: 0 },
    { mode: 'custom', connectedClientCount: 0 },
  ])
  assert(JSON.stringify(counts) === JSON.stringify([
    { mode: 'dmr', label: 'DMR', count: 2 },
    { mode: 'ysf', label: 'YSF', count: 3 },
  ]), 'bridge instance aggregation or zero-category omission failed')
  const linkedNetBridgeCounts = summarizeBridgeClientCounts([
    { mode: 'ysf', connectedClientCount: 6, cardType: 'standard' },
    {
      mode: 'ysf', connectedClientCount: 0, cardType: 'ysf_net',
      controlLinked: true, digitalLinked: true,
    },
    {
      mode: 'ysf', connectedClientCount: 0, cardType: 'ysf_net',
      controlLinked: false, digitalLinked: false,
    },
    { mode: 'dmr', connectedClientCount: 2, cardType: 'standard' },
    {
      mode: 'dmr', connectedClientCount: 0, cardType: 'dmr_net',
      controlLinked: false, digitalLinked: false,
    },
    {
      mode: 'p25', connectedClientCount: 0, cardType: 'p25_net',
      controlLinked: false, digitalLinked: false, allstarLinked: true,
      currentDestination: '10200',
    },
    {
      mode: 'm17', connectedClientCount: 0, cardType: 'm17_net',
      controlLinked: true, digitalLinked: true,
    },
  ])
  assert(JSON.stringify(linkedNetBridgeCounts) === JSON.stringify([
    { mode: 'ysf', label: 'YSF', count: 7 },
    { mode: 'dmr', label: 'DMR', count: 2 },
    { mode: 'p25', label: 'P25', count: 1 },
    { mode: 'm17', label: 'M17', count: 1 },
  ]), 'connected Net Bridge links were not included once in their mode totals')
  const summary = summarizeConnectionTotal(3, 2, [
    { mode: 'dmr', connectedClientCount: 2 },
    { mode: 'ysf', connectedClientCount: 3 },
  ])
  assert(summary.total === 10, 'combined ASL/DMR/YSF/adjacent total failed')
  assert(
    summary.parts.join(', ') === '3 ASL, 2 DMR, 3 YSF, 2 adjacent',
    'combined ASL/bridge/adjacent label failed',
  )
  const reclassifiedNetSummary = summarizeConnectionTotal(3, 0, [
    { mode: 'ysf', connectedClientCount: 6, cardType: 'standard' },
    {
      mode: 'ysf', connectedClientCount: 0, cardType: 'ysf_net',
      controlLinked: true, digitalLinked: true,
    },
  ])
  assert(reclassifiedNetSummary.total === 9, 'Net Bridge transport was double-counted')
  assert(
    reclassifiedNetSummary.parts.join(', ') === '2 ASL, 7 YSF, 0 adjacent',
    'Net Bridge transport was not reclassified from ASL into its digital mode',
  )

  const config = { node: '100000' }
  assert(resolveBridgeLastCaller(
    { current_user: 'SOURCE', last_user: 'OLD' }, 'Source/TX', config,
  ) === 'SOURCE', 'active source caller was not shown')
  assert(resolveBridgeLastCaller(
    { current_user: '', caller: '', last_user: 'OLD' }, 'Source/TX', config,
  ) === '-', 'timestamp-free generic last_user was revived for Source/TX')
  assert(resolveBridgeLastCaller(
    { last_source_user: 'COMPLETED', last_source_epoch: 2_000_000_000 }, 'Idle', config,
  ) === '-', 'idle bridge retained a completed caller')
  assert(resolveBridgeLastCaller(
    { current_user: 'OUTBOUND', last_source_user: 'SOURCE' }, 'Relay', config,
  ) === '-', 'relay displayed a source caller')
  assert(
    bridgeLastActivityEpoch({ activity_epoch: 2_000_000_123, last_source_epoch: 0 }, 2_000_000_200) === 2_000_000_123,
    'real outbound activity was discarded when no inbound talker existed',
  )
  assert(
    bridgeLastActivityEpoch({ last_time_epoch: 2_000_000_124 }, 2_000_000_200) === 2_000_000_124,
    'collector-persisted last activity was not consumed by the production UI path',
  )
  assert(bridgeLastActivityEpoch({ activity_epoch: 'bad', last_time_epoch: 100, active_start_epoch: Infinity,
    tx_events: [null, {epoch: 'bad', event_epoch: 105}, {epoch: 9999}], client_events: [{epoch: 106}] }, 200) === 106,
    'invalid event fields poisoned valid history or a future event was accepted')
  const snapshot = (activityScope, activityEpoch) => ({activityScope, activityEpoch, updatedLabel: String(activityEpoch), cards: []})
  const verified = snapshot('node-a', 100)
  assert(retainBridgeActivity(verified, snapshot('node-a', 0)).activityEpoch === 100, 'missing snapshot erased valid history')
  assert(retainBridgeActivity(verified, snapshot('node-a', 90)).activityEpoch === 100, 'older response regressed history')
  assert(retainBridgeActivity(verified, snapshot('node-a', 110)).activityEpoch === 110, 'newer activity was not accepted')
  assert(retainBridgeActivity(verified, snapshot('node-b', 0)).activityEpoch === 0, 'history leaked across configuration scope')
  assert(bridgeCardShowsClientDetails('standard'), 'standard bridge client details were hidden')
  for (const runtimeOnline of [null, true, false]) {
    assert(
      bridgeDashboardStatusLabel({ cardType: 'standard', status: 'Idle', runtimeOnline }) === 'IDLE',
      'Beta 8.2 idle presentation was replaced by a protocol connectivity label',
    )
  }
  assert(
    bridgeDashboardStatusLabel({ cardType: 'standard', status: 'Source/TX', runtimeOnline: null }) === 'TX ACTIVE'
      && bridgeDashboardStatusLabel({ cardType: 'standard', status: 'Relay', runtimeOnline: null }) === 'RELAY',
    'active voice state did not take precedence over idle connectivity',
  )
  assert(
    bridgeDashboardStatusLabel({ cardType: 'dmr_net', status: 'Idle', runtimeOnline: null }) === 'IDLE',
    'Net Bridge idle status was changed by Standard Bridge connectivity handling',
  )
  const standardModes = ['dmr', 'ysf', 'p25', 'nxdn', 'm17', 'zello']
  const originalFetch = globalThis.fetch
  try {
    globalThis.fetch = async () => ({
      json: async () => ({
        bridge: Object.fromEntries(standardModes.map((mode) => [
          `${mode}_johnny2`,
          { role: 'idle', online: mode === 'm17' ? true : mode === 'zello' ? false : null },
        ])),
        controls: Object.fromEntries(standardModes.map((mode) => [
          `${mode}_johnny2`, { allstarLinked: true },
        ])),
      }),
    })
    const liveCards = (await fetchBridgeCards({
      node: '623123',
      bridges: standardModes.map((mode, index) => ({
        id: `${mode}_johnny2`, mode, node: String(1001 + index), cardType: 'standard',
        title: `${mode.toUpperCase()} Bridge`, detailTitle: 'Connected Clients',
      })),
    })).cards
    assert(liveCards.length === 6, 'the API/frontend handoff dropped one of the six Standard Bridge cards')
    assert(
      liveCards.filter((card) => !['m17', 'zello'].includes(card.mode)).every((card) => card.runtimeOnline === null),
      'unknown Standard Bridge connectivity was coerced during frontend normalization',
    )
    assert(
      liveCards.every((card) => card.allstarLinked === true),
      'established AllStar transport state did not reach all six bridge cards',
    )
    assert(
      liveCards.find((card) => card.mode === 'zello')?.runtimeOnline === false,
      'external Zello connectivity was conflated with its established AllStar transport',
    )
    const m17Card = liveCards.find((card) => card.mode === 'm17')
    assert(
      m17Card?.runtimeOnline === true && bridgeDashboardStatusLabel(m17Card) === 'IDLE',
      'M17 connectivity evidence was lost or replaced the Beta 8.2 idle activity label',
    )
  } finally {
    globalThis.fetch = originalFetch
  }
  assert(!bridgeCardShowsClientDetails('dmr_net'), 'DMR Net Bridge client details were shown')
  assert(!bridgeCardShowsClientDetails('ysf_net'), 'YSF Net Bridge client details were shown')
  assert(!bridgeCardShowsClientDetails('p25_net'), 'P25 Net Bridge client details were shown')
  assert(!bridgeCardShowsClientDetails('nxdn_net'), 'NXDN Net Bridge client details were shown')
  assert(!bridgeCardShowsClientDetails('m17_net'), 'M17 Net Bridge client details were shown')
  assert(
    netBridgeTalkerDestinationLabel('p25_net', '707') === 'Talkgroup 707',
    'P25 Talker Card destination was not labeled as a talkgroup',
  )
  assert(
    netBridgeTalkerDestinationLabel('p25_net', 'Talkgroup 707') === 'Talkgroup 707',
    'P25 Talker Card duplicated its talkgroup label',
  )
  const dmrTalkers = bridgeTalkerFeed([{
    id: 'dmr', mode: 'dmr', node: '1883', title: 'DMR Bridge', cardType: 'standard',
    status: 'Source/TX', lastCaller: 'KB2MPX', warning: '-', healthSeverity: null,
    talkerLocations: { KB2MPX: 'Example City, AZ' },
    healthIssues: [], currentTg: '91', currentDestination: '91',
    currentDestinationLabel: 'Talkgroup 91', controlLinked: true, digitalLinked: true,
    allstarLinked: true, detailTitle: 'Connected Clients', detailRows: [], detailCount: 0,
    detailAvailable: true, connectedClientCount: 19, runtimeOnline: true, reflector: '',
    module: '', linkProtocol: '', lastTransmitter: 'KB2MPX', lastTxEpoch: 2_000_000_003,
    activeStartEpoch: 2_000_000_000,
    recentTalkers: [{ callsign: 'KB2MPX', startEpoch: 2_000_000_000, eventEpoch: 2_000_000_003, duration: 3 }],
    recentRows: [],
  }])
  assert(
    dmrTalkers.currentTalker?.info === 'KB2MPX'
      && dmrTalkers.currentTalker?.source === 'DMR'
      && dmrTalkers.currentTalker?.location === 'Example City, AZ'
      && dmrTalkers.currentTalker?.node === '1883'
      && dmrTalkers.currentTalker?.description === 'Talkgroup 91',
    'bridge-only DMR caller was not promoted into the main Talkers feed',
  )
  assert(dmrTalkers.recentTalkers.length === 0, 'active DMR caller was duplicated in Talkers history')
  const relay53430 = { ...dmrTalkers.currentTalker, node: '53430', source: 'AllStar' }
  assert(selectCurrentTalker(relay53430, dmrTalkers.currentTalker) === dmrTalkers.currentTalker,
    'AllStar relay displaced confirmed DMR source')
  assert(selectCurrentTalker(relay53430, null) === relay53430,
    'genuine AllStar-only source was suppressed')
  assert(selectCurrentTalker(null, dmrTalkers.currentTalker) === dmrTalkers.currentTalker,
    'digital-only talker disappeared')
  // #473: a delayed bridge-status update must not replace ASR's station
  // description/location with the reflector/talkgroup of the same over.
  for (const [source,node,destination] of [['DMR','1001','91'],['YSF','1002','64189'],['P25','1003','64189'],['NXDN','1004','15846'],['M17','1005','M17-WIL'],['Beacon','1006','Test Room'],['Zello','1007','Channel']]) {
    const server = {node,source,info:'N0REAL',description:source+' Bridge',location:'Phoenix, Arizona',startedEpoch:2000,eventEpoch:0,duration:'4'}
    const bridge = {...server,description:destination,location:'',eventEpoch:2004,duration:'0'}
    const selected = selectCurrentTalker(server,bridge)
    assert(selected.description===server.description && selected.location===server.location, source+' lost ASR card metadata after bridge poll')
    assert(selected.info===bridge.info && selected.startedEpoch===bridge.startedEpoch && selected.eventEpoch===bridge.eventEpoch, source+' identity or timing changed')
    assert(selectCurrentTalker({...server,info:'N0OTHER'},bridge)===bridge, 'different caller metadata leaked')
    assert(selectCurrentTalker({...server,node:'9999'},bridge)===bridge, 'different bridge metadata leaked')
    assert(selectCurrentTalker({...server,startedEpoch:1999},bridge)===bridge, 'different transmission metadata leaked')
    assert(selectCurrentTalker({...server,startedEpoch:0},bridge)===bridge, 'unscoped metadata leaked')
  }

  // A transport-side AllStar/EchoLink event matching a digital outgoing relay
  // must not replace the originating digital callsign in dashboard talkers.
  const relayEpochs = [2_000_000_467]
  const allstarRelayEcho = { source: 'AllStar', eventEpoch: 2_000_000_467 }
  const genuineAllstarTalker = { source: 'AllStar', eventEpoch: 2_000_000_480 }
  const isRelayEcho = (entry) => entry.source.toUpperCase() === 'ALLSTAR'
    && relayEpochs.some((epoch) => Math.abs(epoch - entry.eventEpoch) <= 3)
  assert(isRelayEcho(allstarRelayEcho), 'digital relay echo was not recognized')
  assert(!isRelayEcho(genuineAllstarTalker), 'unrelated genuine AllStar talker was suppressed')
  // Relay edges come from digital-originated (incoming) bridge events only;
  // AllStar audio relayed out to the bridges is "outgoing" and must not hide
  // the AllStar talker who sent it (#168).
  {
    const live = readFileSync(new URL('../src/lib/allscanLive.ts', import.meta.url), 'utf8')
    const relayBlock = live.slice(live.indexOf('relayEventEpochs: (Array.isArray'), live.indexOf('relayEventEpochs: (Array.isArray') + 200)
    assert(relayBlock.includes('=== "incoming"') && !relayBlock.includes('"outgoing"'),
      'relay echo edges must come from incoming digital transmissions only')
    const talkersBlock = live.slice(live.indexOf('recentTalkers: (Array.isArray(entry?.tx_events)'), live.indexOf('recentRows: formatBridgeRecentRows(entry, mode)'))
    assert(talkersBlock.indexOf('Boolean(record.callsign)') < talkersBlock.indexOf('.slice(0, 5)')
      && talkersBlock.includes('.sort((left, right) => right.eventEpoch - left.eventEpoch)'),
      'callsign-less relay events can push digital talkers out of the Talkers panel')
    const appText = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
    assert(appText.includes("serverSource !== '' && serverSource !== 'ALLSTAR'")
      && appText.indexOf('const serverCallsign') < appText.indexOf("if (!identity && transportNode === '1001')"),
      'bridge talker history must use the server-resolved identity after a page refresh')
  }
  // A private transport identity must never become a blank/generic Talker Card.
  const privateTransport = {
    id: 'dmr_transport', mode: 'dmr', node: '1001', title: 'Private Transport', cardType: 'standard',
    status: 'Source/TX', lastCaller: '1001', lastTransmitter: '1001',
    lastTxEpoch: 2_000_000_010, activeStartEpoch: 2_000_000_005,
    recentTalkers: [{ callsign: '1999', startEpoch: 2_000_000_000, eventEpoch: 2_000_000_010, duration: 10 }],
  }
  const placeholders = bridgeTalkerFeed([privateTransport])
  assert(placeholders.currentTalker === null && placeholders.recentTalkers.length === 0,
    'private transport number leaked into digital talker cards')
  const realCaller = bridgeTalkerFeed([{ ...privateTransport, lastCaller: 'N1YKT', recentTalkers: [] }])
  assert(realCaller.currentTalker?.info === 'N1YKT', 'valid digital callsign was suppressed')

  assert(
    bridgeCardWarningText('-') === '-',
    'healthy backend readiness text was shown as a warning',
  )
  assert(
    bridgeCardWarningText('') === '-',
    'empty warning was not normalized',
  )
  assert(
    bridgeCardWarningText('Bridge status needs attention. Review Bridge Settings.')
      === 'Bridge status needs attention. Review Bridge Settings.',
    'generic Net Bridge warning was hidden',
  )
  assert(
    bridgeCardWarningText('Audio path unavailable.') === 'Audio path unavailable.',
    'live bridge warning was hidden',
  )
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert(
    (appSource.match(/isNodeMessageAuthNotice\(/g) || []).length >= 2,
    'authentication notices can still be restored or persisted as live node messages',
  )
  assert(
    appSource.includes("href={asrPath('cfg/')}") && appSource.includes('>Manage Favorites</a>'),
    'the administrator menu no longer links to Favorites file upload and download management',
  )
  const mainSource = readFileSync(new URL('../src/main.tsx', import.meta.url), 'utf8')
  const runtimeBootstrapSource = readFileSync(new URL('../src/RuntimeBootstrap.tsx', import.meta.url), 'utf8')
  const indexCssSource = readdirSync(new URL('../src/styles/asr/', import.meta.url)).filter((name) => name.endsWith('.css')).sort().map((name) => readFileSync(new URL('../src/styles/asr/' + name, import.meta.url), 'utf8')).join('\n')
  const allscanLiveSource = readFileSync(new URL('../src/lib/allscanLive.ts', import.meta.url), 'utf8')
  assert(
    allscanLiveSource.includes("remoteNodes.some((row) => row.keyed === 'unknown')")
      && allscanLiveSource.includes("info: 'Status Unknown'")
      && appSource.includes("item.state === 'unknown'")
      && appSource.includes("? 'unknown'"),
    'AMI-unavailable connection status must never be displayed as idle or keyed',
  )
  const asrApiSource = readFileSync(new URL('../asr-api.php', import.meta.url), 'utf8')
  const runtimeV102 = readFileSync(new URL('../compat/allscan-v1.02/include/asrRuntime.php', import.meta.url), 'utf8')
  const runtimeV103 = readFileSync(new URL('../compat/allscan-v1.03/include/asrRuntime.php', import.meta.url), 'utf8')
  assert(
    appSource.includes('reduceBrowserActivity?: boolean')
      && appSource.includes('dataset.asrReduceActivity = normalized.reduceBrowserActivity')
      && appSource.includes('role="menuitemcheckbox"')
      && appSource.includes('Reduce browser activity')
      && !appSource.includes("lowPowerMode && (theme === 'deep-ocean-animated' || theme === 'matrix')"),
    'node Low-Power Mode still overrides every viewer instead of using a browser-local animation preference',
  )
  assert(
    indexCssSource.includes('html[data-asr-theme="deep-ocean-animated"][data-asr-reduce-activity="true"]::before')
      && indexCssSource.includes('html[data-asr-theme="matrix"][data-asr-reduce-activity="true"]::before')
      && appSource.includes('effectiveThemeSettings.reduceBrowserActivity ? 120000 : 60000')
      && appSource.includes('effectiveThemeSettings.reduceBrowserActivity ? 5000 : BRIDGE_REFRESH_MS'),
    'browser-local reduced activity does not provide static themes and slower browser refreshes',
  )
  assert(
    appSource.includes('className="allscan-action-button allscan-custom-commands-button"'),
    'Commands button no longer inherits the same theme palette as the neighboring action buttons',
  )
  assert(
    !/@media \(min-width: 1200px\)[\s\S]{0,300}\.allscan-controls-shell > \.allscan-controls-row:first-child[\s\S]{0,200}padding-right:\s*0\s*!important/.test(indexCssSource),
    'desktop Node Controls remove the space reserved for Commands and overlap Disconnect',
  )
  assert(
    /\.allscan-node-messages-summary\s*>\s*\.allscan-node-messages-text\s*\{[^}]*flex:\s*1 1 0;[^}]*min-width:\s*0;[^}]*max-width:\s*100%;[^}]*\}/s.test(indexCssSource),
    'Node Messages text can force the Node Controls panel wider than its container',
  )
  assert(
    asrApiSource.includes("['connected', 'selected-unverified', 'connected-unverified', 'partial-digital-only']"),
    'Protocol-confirmed P25/NXDN connections must remain linked in the production API',
  )
  assert(
    asrApiSource.includes("$digitalLinked = $currentTg !== ''")
      && asrApiSource.includes("$linked = $digitalLinked;"),
    'DMR canonical link state still treats node 1999 transport as a selected digital destination',
  )
  assert(
    asrApiSource.includes('$zelloConfigured')
      && asrApiSource.includes("'activity_epoch' => $activityEpoch")
      && asrApiSource.includes("$role === 'relay' ? 'RELAY'"),
    'Zello USRP relay/EOT state is absent from the production bridge-status payload',
  )
  assert(
    !allscanLiveSource.includes("healthSeverity: entry?.health_severity\n        || (entry?.online === false"),
    'unknown DMR/YSF link state still creates a false bridge warning',
  )
  assert(
    asrApiSource.includes("'health_severity' => $ready ? null : 'offline'")
      && asrApiSource.includes(". ' is not active.'"),
    'authoritative P25, NXDN, or M17 readiness failures are not exposed as card health',
  )
  const dmrControls = appSource.match(
    /\{card\.cardType === 'dmr_net' && authStatus\.canModify[\s\S]+?\{card\.cardType !== 'standard'/,
  )?.[0] || ''
  assert(dmrControls.includes('<input'), 'DMR Net talkgroup is not a typeable input')
  assert(dmrControls.includes('inputMode="numeric"'), 'DMR Net talkgroup lost its numeric keyboard hint')
  assert(dmrControls.includes('placeholder=""'), 'empty DMR Net input shows placeholder text')
  assert(dmrControls.includes('id={`net-mode-${card.id}`}'), 'unified Net Bridge mode selector is missing')
  for (const key of ['dmr-tgif', 'dmr-freedmr', 'dmr-dmrplus', 'dmr-systemx', 'dmr-amcomm', 'dmr-vkdmr', 'dmr-custom'].map((item) => item.slice(4))) {
    assert(allscanLiveSource.includes(`key: '${key}'`), `Net Bridge Mode box is missing DMR network ${key}`)
  }
  assert(allscanLiveSource.includes('`dmr-${network.key}`') && appSource.includes('dmrSetupChoice'),
    'DMR networks must be separate Net Bridge mode keys and open setup when not set up')
  assert(
    appSource.includes('netBridgeModeChoices.map((option) =>') && allscanLiveSource.includes('provisionedNetBridgeModes(bridges)')
      && appSource.includes('orderedVisibleBridgeCards(config.bridges, bridgeState.cards, netBridgeMode, config.bridgeOrderVersion).map'),
    'the dashboard does not constrain installed modes to one visible Net Bridge card',
  )
  assert(
    appSource.includes('void selectNetBridgeMode(event.target.value)')
      && appSource.includes("const owner = 'net-bridge-mode'")
      && appSource.includes("if (bridgeControlBusyRef.current === owner)")
      && appSource.includes('pendingNetBridgeModeRef.current = mode')
      && appSource.includes('await activateNetBridgeMode(targetMode)')
      && appSource.includes('setNetBridgeMode(selected)')
      && appSource.includes('await waitForNetBridgeOwner(card)')
      && appSource.includes("connectPending ? (modeSwitchBusy ? 'Waiting…' : 'Connecting…') : 'Connect'")
      && !appSource.includes('Connect when ready')
      && !appSource.includes('netBridgeQueuedModeRef')
      && !appSource.includes('on private node 1999'),
    'mode selection does not use the unified lifecycle or exposes its private node',
  )
  assert(
    appSource.includes("if (card.cardType !== 'standard' && !card.controlLinked)")
      && !appSource.includes("card.cardType !== 'dmr_net' && !card.controlLinked"),
    'a disconnected DMR Net Bridge can still inherit false Relay state from node 1999',
  )
  assert(
    appSource.match(/const bridgeLinked = card\.cardType !== 'standard'\s*\? card\.controlLinked\s*: allstarTransportLinked/)
      && appSource.includes("const allstarTransportLinked = card.cardType === 'standard'")
      && appSource.includes('card.allstarLinked || rows.some('),
    'Net Bridge and Standard Bridge transport linkage are not independently modeled',
  )
  const bridgeLinkedSource = appSource.slice(appSource.indexOf('const allstarTransportLinked ='), appSource.indexOf('const standardLinkMissing ='))
  assert(
    bridgeLinkedSource.includes("row.state !== 'message'") && !bridgeLinkedSource.includes("row.direction.toUpperCase() === 'OUT'"),
    'standard bridge link detection rejects an established inbound private-node link',
  )
  assert(!dmrControls.includes('<select id={`dmr-net-tg-${card.id}`}'), 'DMR Net talkgroup regressed to a dropdown')
  assert(!dmrControls.includes('approvedDestinations.length'), 'DMR Net input still depends on an approved list')
  assert(
    dmrControls.includes("event.target.value.replace(/\\D/g, '').slice(0, 8)"),
    'DMR Net talkgroup input is not restricted to eight digits',
  )
  assert(
    appSource.includes("card.cardType === 'ysf_net' || card.cardType === 'm17_net' ? (")
      && appSource.match(/card\.cardType === 'ysf_net' \|\| card\.cardType === 'm17_net' \? \([\s\S]+?placeholder=""/)
      && appSource.includes('event.target.value.slice(0, 80)'),
    'YSF/M17 Net reflector is not a typeable bounded input',
  )
  assert(
    appSource.includes('id={`m17-net-module-${card.id}`}')
      && appSource.includes("Enter an M17 reflector as XXX or M17-XXX and a module A-Z.")
      && appSource.includes("? `M17-${reflectorInput}`")
      && appSource.includes("/^M17-[A-Z0-9]{3}$/.test(reflector)")
      && appSource.includes("event.target.value.toUpperCase().replace(/[^A-Z]/g, '').slice(0, 1)"),
    'M17 Net reflector/module controls are missing or insufficiently validated',
  )
  assert(
    allscanLiveSource.includes('action=m17-qualification')
      && allscanLiveSource.includes("credentials: 'same-origin'")
      && allscanLiveSource.includes("'X-ASR-Requested-With': 'bridge-control'")
      && appSource.includes("manageM17Qualification(card.id, 'start')")
      && appSource.includes("manageM17Qualification(card.id, 'complete')")
      && appSource.includes("manageM17Qualification(card.id, 'cancel')")
      && appSource.includes("await manageM17Qualification(m17NetConfig.id, 'start')")
      && appSource.includes('Qualify M17 Net')
      && appSource.includes("card.mode.toLowerCase() === 'm17' && bridgeConfig?.backendMode === 'managed' && !bridgeConfig.m17AudioQualified ? ("),
    'M17 qualification controls are missing the guarded browser workflow',
  )
  assert(
    asrApiSource.includes("$action === 'm17-qualification'")
      && asrApiSource.includes('asr_require_post();')
      && asrApiSource.includes('asr_require_same_origin();')
      && asrApiSource.includes('asr_require_modify();')
      && asrApiSource.includes("!== 'bridge-control'"),
    'M17 qualification API route is missing request authorization guards',
  )
  assert(
    !appSource.match(/card\.cardType === 'm17_net'[\s\S]{0,300}approvedDestinations\.map/),
    'M17 Net destination is still restricted to the provisioned dropdown',
  )
  assert(
    appSource.includes("card.cardType === 'nxdn_net' ? 'Current TG' : 'Current Reflector'")
      && appSource.includes("<span>Current TG</span>")
      && !appSource.includes("Current Destination")
      && appSource.includes("card.currentDestination || '–'")
      && !appSource.includes("card.currentTg || '-'"),
    'Net Bridge destination labels or idle en dashes are not standardized',
  )
  assert(
    (appSource.match(/allscan-bridge-row allscan-bridge-status-row/g) || []).length >= 5
      && (appSource.match(/allscan-bridge-current-row/g) || []).length === 2
      && indexCssSource.includes('.allscan-bridge-current-row > span:first-child')
      && indexCssSource.includes('white-space: nowrap;'),
    'Net Bridge current destination rows do not share standard alignment or nowrap behavior',
  )
  assert(
    indexCssSource.includes('justify-content:space-evenly;')
      && !indexCssSource.includes('column-gap:calc((100% - 24px) / 10)'),
    'desktop bridge grid does not preserve uniform spacing',
  )
  assert(
    indexCssSource.includes('@media (min-width: 1201px)')
      && indexCssSource.includes('.allscan-bridge-grid .allscan-bridge-controls')
      && indexCssSource.includes('grid-template-columns: 130px minmax(0, 1fr);')
      && indexCssSource.includes('min-height: 38px;')
      && indexCssSource.includes('height: 38px;')
      && indexCssSource.includes('border-top: 1px solid rgba(255, 255, 255, 0.16);')
      && indexCssSource.includes('min-height: 28px;')
      && indexCssSource.includes('font-size: 13px;')
      && indexCssSource.includes('font-weight: 700;')
      && indexCssSource.includes('font-size: 12px;'),
    'desktop Net Bridge controls do not use equal fields and the compact standard type scale',
  )
  assert(
  (appSource.match(/allscan-bridge-controls allscan-net-bridge-controls/g) || []).length === 2
      && (appSource.match(/allscan-bridge-tune allscan-net-bridge-mode-row/g) || []).length === 2
      && (appSource.match(/allscan-net-bridge-destination-row/g) || []).length === 2
      && indexCssSource.includes('grid-template-columns: auto minmax(52px, .72fr) auto minmax(62px, 1.28fr) auto 30px;')
      && indexCssSource.includes('grid-column: 1 / -1;')
      && indexCssSource.includes('grid-row: 2;')
      && indexCssSource.includes('flex: 1 1 0;'),
    'unified Net Bridge controls do not keep mode/destination on top and actions on the bottom row',
  )
  // #384 retired the row-actions popup in favor of direct Disconnect/Ban.
  // The responsive browser qualification exercises both direct buttons.
  assert(
    !appSource.includes('{rowActions ? createPortal(')
      && !appSource.includes('allscan-connection-more'),
    'Retired connection actions popup returned',
  )
  for (const api of ['asr-api.php', 'server/asr-api.php']) {
    const apiSource = readFileSync(new URL(`../${api}`, import.meta.url), 'utf8')
    assert(apiSource.includes("array_filter($storedBridges, 'asr_is_supported_bridge')"),
      `${api} displays retired URF reflector cards`)
  }
  assert(
    !appSource.includes('data-dashboard-module="controls"')
      && appSource.includes('allscan-connection-secondary-toolbar')
      && appSource.includes('Manage Kicks & Bans')
      && indexCssSource.includes('.allscan-connection-secondary-toolbar'),
    'integrated Connection Status management layout regressed',
  )
  assert(
    !appSource.includes('fetchBridgeDestinations')
      && !appSource.includes('approvedDestinations')
      && !appSource.includes('approvedDestinationInput'),
    'Net Bridge controls still depend on approved destination lists',
  )
  assert(
    appSource.includes('inputMode="numeric"')
      && !appSource.includes('Choose approved destination'),
    'P25/NXDN Net Bridge destinations are not free numeric entry fields',
  )
  assert(
    appSource.includes("const dmrTalkgroupCandidate = dmrTalkgroupInputs[card.id] || ''")
      && !appSource.includes('bridgeLinked ? card.currentTg')
      && !appSource.includes('next[card.id] = card.currentDestination'),
    'a Net Bridge destination field is still prefilled from the current connection',
  )
  assert(
    !appSource.includes('[card.id]: canonicalId')
      && !appSource.includes('[card.id]: canonical.currentDestination'),
    'a Net Bridge destination field is not cleared after connecting',
  )
  assert(
    (appSource.match(/\[card\.id\]: ''/g) || []).length >= 5,
    'a Net Bridge destination field is not cleared after connect and disconnect actions',
  )
  assert(
    appSource.includes('allscan-menu-proxy-row allscan-menu-logout-row'),
    'the theme-independent Logout action was removed',
  )
  assert(
    (appSource.match(/onClick=\{\(\) => void logoutAllScan\(\)\}/g) || []).length === 1,
    'Logout must have exactly one shared render site',
  )
  assert(
    appSource.includes('bridgeLastTalker(card)')
      && appSource.includes('relativeBridgeTime(card.lastTxEpoch)')
      && !appSource.includes("new Date(card.lastTxEpoch * 1000).toLocaleTimeString"),
    'Last Talker is not using the standard relative-time presentation',
  )
  const seedConfigSource = readFileSync(new URL('../personalization/config.seed.json', import.meta.url), 'utf8')
  assert(
    seedConfigSource.includes('"id": "zello"') && seedConfigSource.includes('"detailTitle": "Recent Talkers"')
      && (seedConfigSource.match(/"detailTitle": "Connected Clients"/g) || []).length >= 5,
    'seed bridge labels do not follow semantic roster/talker capabilities',
  )
  assert(
    allscanLiveSource.includes("bridgeConfig.id === 'zello' ? liveZelloRecentTalkers(bridge.zello) : []")
      && allscanLiveSource.includes("detailAvailable")
      && allscanLiveSource.includes("clientMeta")
      && allscanLiveSource.includes("detailKind === 'current' ? 'Connected Clients'")
      && allscanLiveSource.includes("record.identity_available === false ? 'Unidentified talker'"),
    'bridge detail semantics do not preserve Zello talker history and roster provenance',
  )
  assert(
    allscanLiveSource.includes('const BRIDGE_RECENT_ACTIVITY_MAX_AGE = 24 * 60 * 60'),
    'frontend Recent Activity retention no longer matches the 24-hour backend contract',
  )
  assert(
    !appSource.includes('allscan-urf-')
      && appSource.includes('Recent Activity<'),
    'URF card markup remains or bridge activity section is missing',

  )
  assert(
    appSource.includes('allscan-connection-secondary-toolbar')
      && appSource.includes('Manage Kicks & Bans'),
    'Node Controls lost centralized client administration access',
  )
  assert(
    appSource.includes("useState<ConnectionCommand>('connect')")
      && appSource.includes("const PERMANENT_PREFERENCE_KEY = 'asrPermanentConnection.v1'")
      && appSource.includes('useState(readPermanentPreference)')
      && appSource.includes('writePermanentPreference(event.target.checked)'),
    'Connection Status default action or Permanent preference regressed',
  )
  assert(
    !appSource.includes('allscan-urf-mode-stack')
      && !appSource.includes('allscan-urf-mode-dropdown'),
    'legacy bespoke URF mode-card rendering is still active',
  )
  assert(
    !appSource.includes('allscan-bridge-warning-row')
      && !appSource.includes('<span>Warning / Error</span>'),
    'permanent warning/error body row returned instead of header warning treatment',
  )

  const settingsSource = readFileSync('compat/allscan-v1.02/asr-settings/index.php', 'utf8') + '\n' + readFileSync('compat/allscan-v1.02/asr-settings/settings-controller.php', 'utf8')
  assert(
    (settingsSource.match(/<option value="net_bridge">Net Bridge<\/option>/g) || []).length === 1
      && !settingsSource.includes('<option value="net">Net Bridge</option>'),
    'Settings does not expose exactly one unified Net Bridge setup choice',
  )
  for (const mode of ['DMR', 'YSF', 'P25', 'NXDN', 'M17']) {
    assert(settingsSource.includes(`>${mode}`) || settingsSource.includes(`'${mode.toLowerCase()}'`), `Settings unified setup is missing ${mode}`)
  }
  assert(
    settingsSource.includes('asrSettingsUnifiedNetBridgePanel')
      && settingsSource.includes("'net-bridge-plan'")
      && settingsSource.includes("'net-bridge-install'")
      && !settingsSource.includes('m17.example.net'),
    'Settings unified rendering/provisioning wiring is incomplete or retains the fake M17 host',
  )
  const instructionsSource = readFileSync('compat/allscan-v1.02/asr-instructions/index.php', 'utf8')
  assert(
    settingsSource.includes('Secured (recommended; hotspot key)')
      && settingsSource.includes('TGIF Hotspot Security Key')
      && settingsSource.includes("document.querySelectorAll('.asr-net-mode-settings-row')")
      && settingsSource.includes('Static TG API token')
      && instructionsSource.includes('TGIF DMR Security — Standard and Net Bridges')
      && instructionsSource.includes('Settings → Bridges → + Add Bridge')
      && instructionsSource.includes('Legacy connection:')
      && instructionsSource.includes('Static talkgroups:'),
    'Settings and instructions must explain TGIF security for Standard and Net Bridges without terminal work',
  )

  assert(
    appSource.includes('const relayActive = zelloFastRelayReadyRef.current')
      && appSource.includes('? zelloFastRelayRef.current')
      && appSource.includes(': Boolean(row && localIsTransmitting)'),
    'Zello relay must use the fast producer when present and retain legacy Asterisk fallback when absent',
  )
  assert(
    appSource.includes("const activeRelaySource = activeTalkerNode !== '' && connectionRowsRef.current.some")
      && appSource.includes("const activeTalkerNode = currentTalkerRef.current?.node || ''")
      && appSource.includes('candidate.node !== config.node')
      && appSource.includes('candidate.node === activeTalkerNode')
      && appSource.includes('if (row && activeRelaySource)')
      && appSource.includes("return withStatus(card, 'Relay')")
      && appSource.includes('Never promote that node-wide bit into')
      && appSource.includes("if (row) {\n          // A pseudo hub can report RPT_TXKEYED continuously"),
    'ordinary bridge cards must use concrete remote activity for Relay without trusting the pseudo hub bit',
  )
  assert(
    appSource.includes('const wasReady = zelloFastRelayReadyRef.current')
      && appSource.includes('zelloFastRelayReadyRef.current = true')
      && appSource.includes('active === previous && wasReady'),
    'Zello fast relay readiness must be established before equal idle samples may suppress the legacy fallback',
  )
  assert(
    appSource.includes('const edgeAgeMs = Date.now() - relay.updatedEpochMs')
      && appSource.includes('relay.active && (asteriskRelayActive || (edgeAgeMs >= 0 && edgeAgeMs <= 3000))'),
    'A stale Zello Relay producer file must yield to current Asterisk idle evidence after the edge grace period',
  )
  assert(
    appSource.includes("!bridgeStatusLoaded ? '…' : card.detailAvailable ? card.detailCount : '–'"),
    'Bridge client counts must not display a false zero before the first live bridge response',
  )
  assert(allscanLiveSource.includes('action=zello-fast-relay'), 'Zello fast relay endpoint fetch missing')
  assert(
    asrApiSource.includes("'updatedEpochMs' => max(0, (int) ($payload['updated_epoch_ms'] ?? 0))"),
    'Zello fast relay endpoint must preserve the producer event timestamp',
  )
  assert(
    asrApiSource.includes('&& (int) (microtime(true) * 1000) - $relayEpochMs <= 30000')
      && asrApiSource.includes("!empty($relayPayload['active']) && $relayFresh")
      && asrApiSource.includes("'last_time_epoch' => $activityEpoch"),
    'Zello aggregate status must expire stale RELAY without erasing Last Activity',
  )
  assert(
    runtimeV102.includes("'zello-relay.json'") && runtimeV103.includes("'zello-relay.json'"),
    'Zello fast relay runtime file must be allowed by every supported ASTAPI runtime',
  )
  assert(
    allscanLiveSource.includes('action=fast-next-mode-activity')
      && asrApiSource.includes('function asr_fast_next_mode_activity_payload()')
      && asrApiSource.includes("$action === 'fast-next-mode-activity'"),
    'P25/NXDN fast activity producer and API route must be deployed together',
  )
  assert(
    allscanLiveSource.includes('updatedEpochMs')
      && appSource.includes('relay.updatedEpochMs < appliedEpochMs'),
    'Zello fast relay polling must reject responses older than the producer event',
  )
  const fastCardPollSource = readFileSync('src/lib/fastCardPoll.ts', 'utf8')
  assert(
    appSource.includes('const FAST_ACTIVITY_POLL_MS = 250')
      && (appSource.match(/startFastCardPoll\(/g) || []).length === 3
      && ['NextMode', 'YsfNet', 'Standard'].every((mode) => appSource.includes('startFastCardPoll(\n    fetchFast' + mode + 'Activity,'))
      && fastCardPollSource.includes('if (!cancelled && !document.hidden) timer = window.setTimeout(() => void tick(), Math.max(0, delayMs(started)))')
      && fastCardPollSource.includes('if (!cancelled && !document.hidden && !inFlight && timer === undefined) void tick()')
      && fastCardPollSource.includes("document.removeEventListener('visibilitychange', resume)")
      && fastCardPollSource.includes('}, (started) => pollMs - (performance.now() - started))')
      && fastCardPollSource.includes('if (cancelled || sequence < appliedSequence) return')
      && fastCardPollSource.includes('if (timer !== undefined) window.clearTimeout(timer)')
      && (appSource.match(/\}, \(started\) => FAST_ACTIVITY_POLL_MS - \(performance\.now\(\) - started\)\)/g) || []).length === 1
      && !appSource.includes('document.hidden ? 1000')
      && !appSource.includes('window.setInterval(tick, 100)'),
    'All four fast feeds must remain independent, single-flight, cancellable, at the visible cadence, and stop while the tab is hidden (#591)',
  )
  assert(
    asrApiSource.includes("function asr_m17_runtime_status(string $bridgeId): array")
      && asrApiSource.includes("'/run/allscan-reimagined-m17'")
      && asrApiSource.includes('? asr_m17_runtime_status($id)')
      && !asrApiSource.includes("? asr_next_mode_helper($mode, $id, ['status']"),
    'M17 dashboard status must use the secure runtime state instead of a blocking helper process',
  )
  assert(
    appSource.includes('netBridgeModeError')
      && appSource.includes('Mode change failed.')
      && appSource.includes('The previous mode remains active.'),
    'Net Bridge mode failures are not persistent beside the mode control',
  )
  assert(
    mainSource.includes("import RuntimeBootstrap from './RuntimeBootstrap.tsx'")
      && runtimeBootstrapSource.includes("window.addEventListener('focus'")
      && runtimeBootstrapSource.includes("window.addEventListener('pageshow'")
      && runtimeBootstrapSource.includes("document.addEventListener('visibilitychange'")
      && runtimeBootstrapSource.includes('installedVersion !== ASR_BUILD_VERSION_LABEL')
      && runtimeBootstrapSource.includes('Refresh now')
      && allscanLiveSource.includes("versionLabel: 'Version temporarily unavailable'"),
    'Restored browser tabs do not recheck the installed version or clearly request a refresh',
  )

  console.log('bridge dashboard self-test: ok')
} finally {
  await server.close()
}
