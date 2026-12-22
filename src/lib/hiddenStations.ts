import type { LiveConnectionRow, TalkerFeedEntry } from './allscanLive'
import { connectionCallsign, namedDisconnectIdentity } from './participantIdentity.ts'

// Display-only filter (#608). The API sends the identities only while
// "Hide service, probe, and filtered stations" is on. Matching is exact:
// a node number, a callsign, or a named IAX identity. Never a word in a
// description, so a short entry can't hide unrelated stations. An entry
// ending in "*" (built-in only, e.g. SRVPROB*) matches identities that start
// with it; the prefix must be at least four characters.
type HiddenMatcher = { exact: Set<string>, prefixes: string[], size: number }

function identitySet(identities: readonly string[] | undefined): HiddenMatcher {
  const exact = new Set<string>()
  const prefixes: string[] = []
  for (const raw of identities || []) {
    const value = String(raw).trim().toUpperCase()
    if (!value) continue
    if (value.endsWith('*')) {
      const prefix = value.slice(0, -1)
      if (prefix.length >= 4 && !prefix.includes('*')) prefixes.push(prefix)
    } else exact.add(value)
  }
  return { exact, prefixes, size: exact.size + prefixes.length }
}

function matches(hidden: HiddenMatcher, value: string) {
  return Boolean(value) && (hidden.exact.has(value) || hidden.prefixes.some((prefix) => value.startsWith(prefix)))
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
    .some((value) => matches(hidden, value))
}

export function isHiddenTalker(entry: TalkerFeedEntry | null | undefined, identities: readonly string[] | undefined, localNode: string) {
  const hidden = identitySet(identities)
  if (!entry || !hidden.size || entry.node === localNode) return false
  return [entry.node.trim().toUpperCase(), leadingIdentity(entry.node, entry.info)]
    .some((value) => matches(hidden, value))
}
