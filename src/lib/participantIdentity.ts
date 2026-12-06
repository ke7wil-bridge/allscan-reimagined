import type { DropClientEntry, LiveConnectionRow } from './allscanLive'

export type ParticipantIdentity = {
  network: 'allstar' | 'echolink' | 'iax'
  nodeNumber?: string
  callsign?: string
  presentedIdentity: string
  active: boolean
}

// EchoLink nodes arrive through app_rpt as 3 + six-digit EchoLink identifiers.
export function isEchoLinkConnection(row: LiveConnectionRow) {
  return /^3[0-9]{6}$/.test(row.node) && /\[EchoLink [0-9]+\]/i.test(row.info)
}

export function connectionCallsign(row: LiveConnectionRow) {
  const text = /^[0-9]+$/.test(row.node) ? row.info.trim() : row.node.trim()
  const match = /^([A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}(?:-[LR])?)(?:\s|$)/i.exec(text)
  return match ? match[1].replace(/-(?:L|R)$/i, '').toUpperCase() : ''
}

export function identityFromConnection(row: LiveConnectionRow): ParticipantIdentity {
  const network = isEchoLinkConnection(row) ? 'echolink'
    : /^[0-9]{3,10}$/.test(row.node) ? 'allstar' : 'iax'
  const callsign = connectionCallsign(row)
  return {
    network,
    nodeNumber: network === 'allstar' ? row.node : undefined,
    callsign: callsign || undefined,
    presentedIdentity: row.node,
    active: row.state !== 'message',
  }
}

// Named service channels lack a verified participant callsign or AllStar node.
// Keep them visible in status without offering client-management actions.
export function isBannableConnection(row: LiveConnectionRow) {
  const identity = identityFromConnection(row)
  return Boolean(identity.callsign || identity.nodeNumber)
}

// Match the installed helper's exact peer name or "<callsign> (Web Transceiver)".
// Never infer identity from a substring, IP, or a single unrelated channel.
export function exactNamedClientMatches(node: string, clients: DropClientEntry[]) {
  const target = node.trim().toUpperCase()
  if (!target || /^[0-9]+$/.test(target)) return []
  return clients.filter(client =>
    /^IAX2\/[A-Za-z0-9_.@:+-]+-[0-9]+(?![\s\S])/.test(client.channel) &&
    client.label.trim().replace(/\s+\(Web Transceiver\)$/i, '').toUpperCase() === target
  )
}
