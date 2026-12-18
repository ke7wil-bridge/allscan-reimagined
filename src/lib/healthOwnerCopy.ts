import { unverified, type Check, type Report } from './systemHealth'

const names: Record<string, string> = {
  'asterisk.service': 'AllStar radio service', 'apache2.service': 'Web dashboard service',
  'allscan-reimagined-astapi.service': 'Radio status service',
  'allscan-reimagined-node-diagnostics.timer': 'Automatic node checks',
  'allscan-reimagined-release-check.timer': 'Automatic update checks',
  'asterisk-cli': 'AllStar radio response', 'asterisk-container': 'AllStar radio service',
  'dashboard-api': 'Dashboard response', 'echolink-module': 'EchoLink local service',
  'echolink-registration': 'EchoLink directory connection',
  'broadcastify-local': 'Broadcastify local stream', 'broadcastify-remote': 'Broadcastify online feed',
  'bridge-config': 'Bridge setup', 'bridge-link': 'Connection to your AllStar node',
  'bridge-transport': 'Connection to the outside network',
  'installed-manifest': 'Installed ASR version', 'master-api': 'ASR program version',
  'web-api': 'Dashboard program version', 'native-api-content': 'Dashboard program files',
  'managed-config': 'Approval of your saved settings', 'saved-runtime-nodes': 'Saved and active node assignments',
  'web-index': 'Dashboard page', 'asset-references': 'Dashboard file list', 'asset-path': 'Dashboard file location',
  'asset-content': 'Dashboard files', 'runtime-timer': 'Automatic ASR task',
  'asrplus-projection': 'ASR+ installation compatibility',
  'apache-log-storage': 'Web log storage',
}
const core = new Set(['asterisk.service','apache2.service','allscan-reimagined-astapi.service','asterisk-cli','asterisk-container','dashboard-api'])
const key = (c: Check) => c.unit || c.kind || c.name || ''
export function ownerTitle(c: Check): string {
  const feed = c.name?.match(/^Broadcastify ([A-Za-z0-9_-]{1,64}) (local stream|remote ingest)$/)
  if (feed) return 'Broadcastify ' + feed[1] + (feed[2] === 'local stream' ? ' local stream' : ' online feed')
  return names[key(c)] || names[c.name || ''] || (c.kind === 'timer' ? 'Automatic check' : c.kind === 'service' ? 'Background service' : 'Additional system check')
}
export function operatingSummary(report: Report | null, loading: boolean): string {
  if (loading) return 'Checking whether the node is responding…'
  if (report && !report.available && report.containerReportUnavailable === true) return 'Docker installations do not provide host health reports. Use your host monitoring tools; this does not mean the node is offline.'
  if (!report?.available || report.stale !== false) return 'Current node operation could not be verified. This does not mean the node is offline.'
  const checks = report.checks.filter(c => core.has(key(c)) || core.has(c.kind || ''))
  if (checks.some(c => c.ok !== true)) return 'A core node service is not responding. Radio or dashboard functions may be unavailable.'
  if (report.error || !checks.length) return 'Core node operation has not been verified by this report.'
  return 'The reported core services are responding. Individual connections may still need attention; audio has not been tested.'
}
export function ownerCopy(c: Check): { explanation: string; action: string } {
  const id = key(c), state = c.state || '', detail = c.detail || ''
  if (id === 'managed-config' || c.name === 'managed-config') {
    if (state === 'settings-save-in-progress') return { explanation: 'Settings are being saved. ASR has not yet checked the new settings.', action: 'Wait for the next automatic report before reviewing or approving settings.' }
    if (state === 'not-enrolled') return { explanation: 'Your saved settings have not yet been approved for comparison. This does not mean the node is broken.', action: 'Review your node settings before recording them as approved.' }
    if (c.ok === true) return { explanation: 'Your saved settings match the last approved settings.', action: 'No action required.' }
    if (detail === 'configuration differs from reviewed baseline') return { explanation: 'Your saved settings changed since the last approval. The node may still be operating normally.', action: 'Review the settings you changed. Approve them only if they are correct; otherwise use backup recovery.' }
    return { explanation: 'ASR could not validate the saved settings or their approval record. This alone does not establish whether the radio is working.', action: 'Do not approve these settings yet. Ask your administrator to check them or use a known-good backup.' }
  }
  if (id === 'apache-log-storage') {
    if (state === 'storage-critical') return { explanation: 'The space for web server logs is almost full. When it fills, log rotation fails and the dashboard may stop recording activity. The radio keeps working.', action: 'Ask your administrator to move old web server logs to permanent storage, then check log rotation. Closing dashboard tabs you are not using slows the growth.' }
    if (state === 'storage-low') return { explanation: 'The space for web server logs is filling up. The radio is not affected.', action: 'Ask your administrator to check web server log rotation before the space fills. Closing dashboard tabs you are not using slows the growth.' }
    if (state === 'storage-unverified') return { explanation: 'ASR could not check the space for web server logs. This does not mean anything is wrong.', action: 'No action required unless other checks also need attention.' }
  }
  if (state === 'manual-disconnect') return { explanation: 'You intentionally disconnected this connection.', action: 'No action required unless you want to reconnect.' }
  if (state === 'vendor-hold') return { explanation: 'The outside connection is intentionally on hold.', action: 'Review the bridge settings if the hold is unexpected.' }
  if (state === 'linked-despite-manual-disconnect') return { explanation: 'The connection is active even though it was previously marked disconnected.', action: 'Use Connect in the bridge controls if you want it to remain connected.' }
  if (state === 'configured-not-connectivity-verified' || state === 'link-state-unavailable') return { explanation: 'The bridge is configured, but ASR could not check whether it is connected to your AllStar node. This is not proof of an outage.', action: 'Look at the bridge controls and verify the connection. If the next report is still incomplete, ask your administrator for help.' }
  if (state === 'transport-unverified') return { explanation: 'ASR could not confirm the bridge’s connection to its outside network. A local AllStar connection alone does not establish outside connectivity.', action: 'Check the bridge’s connection status and network settings.' }
  if (state === 'remote-ingest-unverified') return { explanation: 'ASR has not confirmed that Broadcastify is receiving your stream. The local stream may still be working.', action: 'Check your feed on Broadcastify and review the feed’s monitoring setup if you want ASR to verify it.' }
  if (state === 'remote-status-stale') return { explanation: 'The outside provider has not returned a recent status. ASR cannot say whether this connection is currently working.', action: 'Check the connection with the provider and wait for a fresh report.' }
  if (state === 'remote-registration-unavailable' || state === 'remote-status-unavailable') return { explanation: 'ASR could not obtain the outside provider’s current connection status. This does not prove that the connection is down.', action: 'Check the connection with the provider. Try again after the next automatic report.' }
  if (state === 'remote-registration-missing') return { explanation: 'EchoLink is running locally, but your node was not found in the current EchoLink directory.', action: 'Check the EchoLink callsign, node number and connection settings.' }
  if (state === 'remote-ingest-offline') return { explanation: 'Broadcastify reports that it is not receiving this feed. The AllStar radio may still be working.', action: 'Check the feed on Broadcastify and the local streaming settings.' }
  if (state === 'not-linked') return { explanation: 'This bridge is not connected to your AllStar node. Other node functions may still work.', action: 'Open the bridge controls and connect it if you intended it to be connected.' }
  if (state === 'transport-disconnected') return { explanation: 'This bridge is not connected to its outside network. Its local AllStar link may still be active.', action: 'Check the bridge connection and network settings before reconnecting.' }
  if ((unverified(c) && id !== 'asrplus-projection') || state === 'probe-unavailable') return { explanation: 'ASR could not confirm this check. It is not proof of an outage.', action: 'Check the related connection or settings. If the next report still cannot confirm it, contact your administrator.' }
  if (c.ok === true && !c.warning) return { explanation: 'This check passed.', action: 'No action required.' }
  if (id.startsWith('bridge-')) return { explanation: 'This bridge connection needs attention. Other node functions may still work.', action: 'Open the bridge controls, check its connection and settings, and reconnect only if intended.' }
  if (id.startsWith('echolink-')) return { explanation: 'EchoLink could not be confirmed working. Other node functions may still work.', action: 'Check the EchoLink settings and connection before requesting help.' }
  if (id.startsWith('broadcastify-')) return { explanation: 'Broadcastify streaming needs attention. This does not mean the radio node is offline.', action: 'Check the feed and its settings in Broadcastify.' }
  if (id === 'saved-runtime-nodes' && detail.includes('invalid or conflicting')) return { explanation: 'One or more saved node numbers are invalid or conflict with another node assignment.', action: 'Review node and bridge assignments in Settings. Shared Net Bridge node 1999 is allowed.' }
  if (id === 'saved-runtime-nodes' && detail.includes('not loaded')) return { explanation: 'One or more saved managed bridge nodes are not active in the radio service.', action: 'Review the bridge assignments and connection status with your administrator. Do not restart solely to clear this warning.' }
  if (id === 'saved-runtime-nodes') return { explanation: 'ASR could not confirm that the saved node assignments match the active radio service.', action: 'Review node assignments in Settings. Do not restart or overwrite settings just to clear this warning.' }
  if (id === 'asrplus-projection' && state === 'not-enrolled') return { explanation: 'The ASR+ installation has not been recorded as reviewed. This alone does not establish an outage.', action: 'Ask your ASR+ administrator to verify compatibility. Do not bypass installation checks.' }
  if (id === 'asrplus-projection') return { explanation: 'ASR could not confirm that the ASR+ installation matches the installed ASR version.', action: 'Contact your ASR+ administrator before reinstalling or repairing ASR.' }
  if (id === 'runtime-timer' || c.kind === 'timer') return { explanation: 'An automatic ASR task may not be running. The radio may still work.', action: 'Ask your administrator to check the automatic task before using the supported reinstall option.' }
  if (core.has(id) || core.has(c.kind || '') || c.kind === 'service') return { explanation: 'This service did not pass its check. Some node functions may be unavailable.', action: 'Check whether the radio or dashboard responds and contact your administrator if it does not.' }
  if (['installed-manifest','master-api','web-api','native-api-content','web-index','asset-references','asset-path','asset-content'].includes(id)) return { explanation: 'ASR could not confirm that these installed program files match the release. This does not prove that the radio is offline.', action: 'Check the installed version and contact your administrator before using the supported reinstall or rollback option.' }
  return { explanation: 'This check needs review. Its effect on node operation is not yet known.', action: 'Review the technical details with your administrator before making changes.' }
}
