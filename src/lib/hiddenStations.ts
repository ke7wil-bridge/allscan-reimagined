import type { LiveConnectionRow, TalkerFeedEntry } from './allscanLive'
import { connectionCallsign, namedDisconnectIdentity } from './participantIdentity.ts'

// Display-only filter (#608). The API sends the identities only while
// "Hide service, probe, and filtered stations" is on. Matching is exact:
// a node number, a callsign, or a named IAX identity. Never a word in a
// description, so a short entry can't hide unrelated stations.
function identitySet(identities: readonly string[] | undefined) {
  return new Set((identities || []).map((value) => String(value).trim().toUpperCase()).filter(Boolean))
}

// The leading identity of a station: the first word of the description for a
// numbered node, else the presented name. Service identities such as SRVPROB
// or YSF-LIVE are not callsign-shaped, so this is looser than a callsign.
function leadingIdentity(node: string, info: string) {
  const text = /^[0-9]+$/.test(node) ? info.trim() : node.trim()
  const match = /^([A-Z0-9][A-Z0-9_./-]{0,31})(?:\s|$)/i.exec(text)
  return match ? match[1].replace(/-(?:L|R)$/i, '').toUpperCase() : ''
}

export function isHiddenConnectionRow(row: LiveConnectionRow, identities: readonly string[] | undefined, localNode: string) {
  const hidden = identitySet(identities)
  if (!hidden.size || row.node === localNode || row.state === 'message') return false
  const named = namedDisconnectIdentity(row)
  return [row.node.trim().toUpperCase(), connectionCallsign(row), leadingIdentity(row.node, row.info), named, named.replace(/-(?:L|R)$/, '')]
    .some((value) => Boolean(value) && hidden.has(value))
}

export function isHiddenTalker(entry: TalkerFeedEntry | null | undefined, identities: readonly string[] | undefined, localNode: string) {
  const hidden = identitySet(identities)
  if (!entry || !hidden.size || entry.node === localNode) return false
  return [entry.node.trim().toUpperCase(), leadingIdentity(entry.node, entry.info)]
    .some((value) => Boolean(value) && hidden.has(value))
}
