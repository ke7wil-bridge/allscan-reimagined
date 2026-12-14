#!/usr/bin/env python3
"""Deterministic source checks for bridge UI regression invariants."""
from pathlib import Path
import re, sys

root = Path(__file__).resolve().parents[1]
app = (root / "src/App.tsx").read_text()
live = (root / "src/lib/allscanLive.ts").read_text()
errors = []

recent_starts = [m.start() for m in re.finditer(r"card\.recentRows\.map", app)]
if not recent_starts:
    errors.append("Recent Activity rendering path missing")
for start in recent_starts:
    chunk = app[start:start + 1400]
    if any(token in chunk for token in ("Kick</button>", "globalBanDurationSelect(", "openBridgeBan(")):
        errors.append("Recent Activity contains a management action")

client_starts = [m.start() for m in re.finditer(r"card\.detailRows\.map", app)]
if not client_starts:
    errors.append("Connected Clients rendering path missing")
else:
    # Bound the check to the actual client renderer, not an arbitrary byte
    # window that shrinks as moderation validation/status UI grows.
    client_chunks = [app[start:app.find("card.recentRows.map", start) if app.find("card.recentRows.map", start) >= 0 else len(app)] for start in client_starts]
    if not any("supportsKick ?" in chunk and ">Kick</button>" in chunk
               and "const kickAvailable = supportsKick" in chunk
               and "disabled={banAdminBusy || !kickAvailable}" in chunk for chunk in client_chunks):
        errors.append("Connected Clients lost capability-gated Kick")

link_status_start = app.find("const allstarTransportLinked")
link_status = app[link_status_start:app.find("const dashboardStatusLabel", link_status_start)]
if "card.allstarLinked" not in link_status or "row.state !== 'message'" not in link_status:
    errors.append("standard cards no longer use explicit AllStar transport evidence")
if "row.direction.toUpperCase() === 'OUT'" in link_status:
    errors.append("inbound established AllStar transports are incorrectly treated as disconnected")

managed_clients = app[app.find('<b>Digital bridge clients</b>'):app.find('Recent Zello Talkers')]
if ("clientAdmin.includes('kickClient')" not in managed_clients
        or "clientAdmin.includes('banClient')" not in managed_clients
        or "detail.canBan && !banned" not in managed_clients):
    errors.append("Digital bridge client Disconnect/Ban actions are not independently capability-gated")

node_cell = app.find('className="allscan-connection-node-cell"')
actions_cell = app.find('className="allscan-connection-actions-cell"', node_cell)
if node_cell < 0 or actions_cell < 0 or 'allscan-connection-more' in app:
    errors.append("Connection Status direct actions are missing or still share the Node cell")
else:
    actions = app[actions_cell:app.find("</td>", actions_cell)]
    # The direct actions are constructed once per row before the JSX return.
    # Verify both their definitions and the permission-gated mounting site.
    row_start = app.rfind("const canManageRow =", 0, node_cell)
    row_definition = app[row_start:node_cell] if row_start >= 0 else ""
    ban_start = row_definition.find("const banButton = canManageRow ?")
    disconnect_start = row_definition.find("const disconnectButton = authStatus.isAdmin && !statusUnknown && canDisconnectConnection(row) ?")
    ban = row_definition[ban_start:disconnect_start] if 0 <= ban_start < disconnect_start else ""
    disconnect = row_definition[disconnect_start:] if disconnect_start >= 0 else ""
    if ("authStatus.isAdmin" not in row_definition
            or "isBannableConnection(row)" not in row_definition
            or "!isProtectedBanConnection(row)" not in row_definition
            or "!row.bridgeId" not in row_definition
            or "!config.bridges.some((bridge) => bridge.node === row.node)" not in row_definition
            or "{(banButton || disconnectButton) ?" not in actions
            or "compactConnections ? [banButton, disconnectButton] : [disconnectButton, banButton]" not in actions
            or "openParticipantBan(row)" not in ban
            or "runCommandForNode('disconnect', row.node)" not in disconnect
            or "dropNamedConnection(row)" not in disconnect
            or "disabled={busy || !authStatus.canModify}" not in disconnect):
        errors.append("Connection Status actions lost permission gating or original handlers")
    # Independent Disconnect eligibility must preserve admin permission and
    # explicitly reject stale, local, protected, and configured service rows.
    gate_start = app.find("function canDisconnectConnection(row: LiveConnectionRow)")
    gate_end = app.find("async function dropNamedConnection(", gate_start)
    gate = app[gate_start:gate_end] if 0 <= gate_start < gate_end else ""
    if not all(token in gate for token in (
            "row.state === 'message'", "row.state === 'unknown'",
            "row.node === config.node", "row.bridgeId || row.configuredTransport",
            "config.bridges.some(bridge => bridge.node === row.node)",
            "isProtectedDisconnectConnection(row)) return false",
            "return Boolean(namedDisconnectIdentity(row))")):
        errors.append("Independent Disconnect eligibility lost protected/live-row safeguards")
    policy_start = app.find("function isProtectedBanConnection(")
    policy_end = app.find("// A display-only name", policy_start)
    policy = app[policy_start:policy_end]
    if ("matchesProtectedConnection(row, config.protectedBanIdentities)" not in policy
            or "config.protectedDisconnectIdentities ?? config.protectedBanIdentities" not in policy
            or "isProtectedBanConnection(row)" in gate):
        errors.append("Disconnect must distinguish explicit service protection from owner Ban protection")
    drop_start = app.find("async function dropNamedConnection(")
    drop_end = app.find("async function runCommandForNode(", drop_start)
    drop = app[drop_start:drop_end] if 0 <= drop_start < drop_end else ""
    if not all(token in drop for token in (
            "!authStatus.isAdmin || !authStatus.canModify",
            "!canDisconnectConnection(row)", "currentBefore.length !== 1",
            "namedDisconnectMatches(row, clients)", "matches.length !== 1",
            "current.length !== 1", "!canDisconnectConnection(current[0])",
            "candidate.state === 'unknown'", "dropClientChannel(matches[0].channel)")):
        errors.append("Named Disconnect lost exact session, authorization or fresh-row checks")
    if "onClick=" in app[node_cell:app.find("</td>", node_cell)]:
        errors.append("Connection Status management action can propagate to Node cell")

mapping_chunks = [app[m.start():m.start()+450] for m in re.finditer(r"byNode:\s*new Map", app)]
if len(mapping_chunks) < 2:
    errors.append("bridge friendly-name/state maps missing")
for chunk in mapping_chunks[:2]:
    if "!bridge.linkAlias" not in chunk:
        errors.append("bridge node mapping no longer excludes explicit link aliases")

talker_enrichment = app[app.find("const enrichBridgeTalker"):app.find("const talkerCards")]
talker_composition = app[app.find("const talkerCards"):app.find("const talkerLastHeard")]
if "info: 'Identifying…'" not in talker_enrichment or "node: 'Net Bridge'" not in talker_enrichment:
    errors.append("node 1999 can leak its generic AllStar identity before mode enrichment")
if "if (!isCurrentTalker) return null" not in talker_enrichment:
    errors.append("unmatched Net Bridge history can remain stuck on Identifying while idle")
if "fastNextModeActivityRef.current" not in talker_enrichment:
    errors.append("P25/NXDN fast identity is not used by Talker Card enrichment")
if "fast?.recentTalkers" not in talker_enrichment or "bridgeTalkerIdentityRef.current[cacheKey]" not in talker_enrichment:
    errors.append("completed P25/NXDN talkers no longer retain event-scoped fast identity")
if "liveMatchesTransmission" not in talker_enrichment or "Math.abs(fast.eventEpoch - talker.startedEpoch)" not in talker_enrichment:
    errors.append("live P25/NXDN identity can leak across transmissions")
if "isCurrentTalker && sourceCard && sourceCard.cardType !== 'p25_net' && sourceCard.cardType !== 'nxdn_net'" not in talker_enrichment:
    errors.append("generic node metadata can overwrite authoritative P25/NXDN identity")
if "URFWIL" in talker_enrichment or "persistedUrfIdentity" in talker_enrichment:
    errors.append("retired URF transport identity is still used by Talker Cards")
if "transportNode !== '1001' && transportNode !== '1999'" not in talker_enrichment:
    errors.append("Talker Cards no longer guard both private transport nodes 1001 and 1999")
if "bridgeTalkerFeed(bridgeState.cards)" not in talker_composition or "bridgeTalkers.currentTalker" not in talker_composition:
    errors.append("bridge-only digital callers are not promoted into the main Talkers cards")
# The shared wire projector selects a protocol-specific fallback before
# applying persisted metadata. Both fields must retain native priority.
projection = live[live.find("export function projectWireTalker("):live.find("export function hasNativeTalkerAuthority(")]
if ("String(entry.description || '').trim() || fallback.description" not in projection
        or "String(entry.location || '').trim() || fallback.location" not in projection
        or "const fallback = m17Authority ? { description: 'M17 Bridge', location: '' } : parts" not in projection):
    errors.append("persisted Talker Card description/location metadata is discarded")
if "if (!isCurrentTalker) return null" not in talker_enrichment or "info: 'Identifying…'" not in talker_enrichment:
    errors.append("generic transport identity can masquerade as the caller")
if "modeCard?.cardType === 'm17_net'" not in talker_enrichment or "modeCard.recentTalkers" not in talker_enrichment:
    errors.append("completed M17 talkers do not retain event-scoped identity")
if "selected Talkgroup ${canonicalId}." not in app:
    errors.append("P25 success message is not concise or lacks Talkgroup terminology")
if "TOUCH_MODULE_DRAG_DELAY_MS = 350" not in app or "TOUCH_MODULE_DRAG_CANCEL_DISTANCE_PX = 8" not in app:
    errors.append("responsive module dragging lacks a touch hold delay and scroll-cancel threshold")
if "event.pointerType === 'touch' && window.innerWidth < 1200" not in app or "clearPendingDashboardDrag()" not in app:
    errors.append("touch module drag delay is not limited to the responsive range or cannot be cancelled")
if "confirmed its AllStar transport" in app:
    errors.append("P25 success message exposes internal qualification language")
if ".filter((row) => !row.configuredTransport)" not in app:
    errors.append("configured node 1999 presentation row can leak into live activity arbitration")

if errors:
    print("FAIL: bridge UI regression checks")
    for error in errors:
        print(f" - {error}")
    sys.exit(1)
print("PASS: bridge UI regression checks")
