export const ASR_BASE_PATH = import.meta.env.BASE_URL.replace(/\/+$/, '')

export function asrPath(path = '') {
  const suffix = path.replace(/^\/+/, '')
  return suffix ? `${ASR_BASE_PATH}/${suffix}` : `${ASR_BASE_PATH}/`
}

const ASR_API = asrPath('asr-api.php')
const CONNECTION_RECONNECT_INITIAL_MS = 2000
const CONNECTION_RECONNECT_MAX_MS = 30000
const NODE_COMMAND_TIMEOUT_MS = 20_000

export type BridgeId = string
export type BridgeCardType = 'standard' | 'dmr_net' | 'ysf_net' | 'p25_net' | 'nxdn_net' | 'm17_net'

export type BridgeAdminCapabilities = {
  bridgeControl: Array<'connect' | 'disconnect' | 'changeDestination' | 'restart' | 'recover'>
  clientAdmin: Array<'listClients' | 'kickClient' | 'banClient' | 'unbanClient' | 'listBans'>
  activity: Array<'currentTalker' | 'lastTalker' | 'recentActivity'>
  lifecycle: Array<'health' | 'readiness' | 'runtimeAvailability'>
  managementScope: 'bridge' | 'asr-global' | 'allstar'
  clientAuthority: 'none' | 'asr-global-ban' | 'allstar-channel'
  authoritativeClientId: string
  banScopeLabel: string
}

export type RuntimeBridgeConfig = {
  id: BridgeId
  mode?: string
  node: string
  title: string
  detailTitle: string
  friendlyName?: string
  cardType?: BridgeCardType
  fixedBridgeRecovery?: boolean
  manualDisconnect?: boolean
  linkAlias?: string
  m17Module?: string
  m17AudioQualified?: boolean
  m17QualificationState?: 'not_qualified' | 'qualifying' | 'qualified' | 'failed' | ''
  backendMode?: 'display_only' | 'managed'
  adminCapabilities?: BridgeAdminCapabilities
  /** DMR network key (#123); empty or absent on older payloads means TGIF. */
  dmrNetwork?: string
  dmrNetworkLabel?: string
}

export type RuntimeConfig = {
  node: string
  callsign: string
  netBridgeMode: string
  netBridgeDmrNetwork?: string
  bridgeOrderVersion?: number
  storageWarning?: string
  phpSecurityWarning?: string
  resourceWarnings?: string[]
  headerTitle: string
  browserTitle: string
  brandByline: string
  footerByline: string
  headerLogo: string
  footerLogo: string
  versionLabel: string
  lowPowerMode: boolean
  tgifSessionRequired: boolean
  protectedBanIdentities: string[]
  protectedDisconnectIdentities?: string[]
  hiddenStations?: string[]
  bridges: RuntimeBridgeConfig[]
}

const NET_BRIDGE_MODES = ['dmr', 'ysf', 'p25', 'nxdn', 'm17'] as const

export function bridgeProtocolCardTitle(bridge: RuntimeBridgeConfig): string {
  return bridge.title
}

export function provisionedNetBridgeModes(bridges: RuntimeBridgeConfig[]): Set<string> {
  return new Set<string>(NET_BRIDGE_MODES.filter((mode) => bridges.some((bridge) =>
    bridge.node === '1999' && bridge.cardType === `${mode}_net`,
  )))
}

const NET_BRIDGE_MODE_NAMES: Record<string, string> = {
  ysf: 'YSF', p25: 'P25', nxdn: 'NXDN', m17: 'M17',
}

// Each DMR network is its own Net Bridge mode key, `dmr-<network>`. BrandMeister is not offered.
export const DMR_NET_BRIDGE_NETWORKS: ReadonlyArray<{ key: string; name: string }> = [
  { key: 'tgif', name: 'TGIF' },
  { key: 'freedmr', name: 'FreeDMR' },
  { key: 'dmrplus', name: 'DMR+' },
  { key: 'systemx', name: 'System X' },
  { key: 'amcomm', name: 'AmComm' },
  { key: 'vkdmr', name: 'VKDMR' },
  { key: 'custom', name: 'Custom (ADN)' },
]

/** Selected Net Bridge key from saved config: `netBridgeMode` plus, for DMR, `netBridgeDmrNetwork`. */
export function netBridgeSelectedKey(mode: string | undefined | null, dmrNetwork?: string | null): string {
  const key = String(mode || '').trim().toLowerCase()
  if (key === 'dmr') return `dmr-${String(dmrNetwork || 'tgif').trim().toLowerCase() || 'tgif'}`
  return normalizeNetBridgeModeKey(key)
}

/** True when a Net Bridge card (config entry) serves the selected mode key; DMR cards match by network. */
export function netBridgeCardMatchesKey(bridge: Pick<RuntimeBridgeConfig, 'cardType' | 'dmrNetwork'>, key: string): boolean {
  const selected = normalizeNetBridgeModeKey(key)
  if (bridge.cardType === 'dmr_net') return selected === `dmr-${String(bridge.dmrNetwork || 'tgif').toLowerCase()}`
  return bridge.cardType === `${netBridgeModeProtocol(selected)}_net` && !selected.startsWith('dmr-')
}

/** Net Bridge mode key as stored: the old plain `dmr` means `dmr-tgif`. */
export function normalizeNetBridgeModeKey(mode: string | undefined | null): string {
  const key = String(mode || '').trim().toLowerCase()
  return key === 'dmr' ? 'dmr-tgif' : key
}

/** Protocol part of a Net Bridge mode key (`dmr-freedmr` is `dmr`). */
export function netBridgeModeProtocol(mode: string | undefined | null): string {
  const key = normalizeNetBridgeModeKey(mode)
  return key.startsWith('dmr-') ? 'dmr' : key
}

export type NetBridgeModeOption = { value: string; label: string; setUp: boolean }

// Full names for the Net Bridge Mode box. All DMR networks sit side by side first
// (set up or not), then the other modes.
/** Position of the Standard card for a mode key on the dashboard, or -1 when there is none. */
function standardCardPosition(bridges: RuntimeBridgeConfig[], key: string): number {
  return bridges.findIndex((bridge) => {
    if ((bridge.cardType ?? 'standard') !== 'standard') return false
    if (key.startsWith('dmr-')) return bridge.mode === 'dmr' && String(bridge.dmrNetwork || 'tgif').toLowerCase() === key.slice(4)
    return bridge.mode === key
  })
}

/** "ADN" when the custom network's server is ADN's (the API names it); otherwise the built-in name. */
function dmrNetworkName(bridges: RuntimeBridgeConfig[], network: { key: string; name: string }): string {
  if (network.key !== 'custom') return network.name
  const adn = bridges.some((bridge) => String(bridge.dmrNetwork || '').toLowerCase() === 'custom' && bridge.dmrNetworkLabel === 'ADN')
  return adn ? 'ADN' : network.name
}

// Full names for the Net Bridge Mode box, in the order the Standard cards sit on the
// dashboard (so dragging cards reorders this list too). Modes with no Standard card
// follow in the built-in order: the DMR networks first, then YSF, P25, NXDN, M17.
export function netBridgeModeOptions(bridges: RuntimeBridgeConfig[]): NetBridgeModeOption[] {
  const available = provisionedNetBridgeModes(bridges)
  const setUpNetworks = new Set(bridges
    .filter((bridge) => bridge.node === '1999' && bridge.cardType === 'dmr_net')
    .map((bridge) => String(bridge.dmrNetwork || 'tgif').toLowerCase()))
  const options: NetBridgeModeOption[] = []
  if (available.size > 0) {
    for (const network of DMR_NET_BRIDGE_NETWORKS) {
      options.push({ value: `dmr-${network.key}`, label: `DMR – ${dmrNetworkName(bridges, network)}`, setUp: setUpNetworks.has(network.key) })
    }
  }
  for (const mode of NET_BRIDGE_MODES) {
    if (mode !== 'dmr' && available.has(mode)) options.push({ value: mode, label: NET_BRIDGE_MODE_NAMES[mode], setUp: true })
  }
  const builtIn = new Map(options.map((option, index) => [option.value, index]))
  const rank = (option: NetBridgeModeOption) => {
    const position = standardCardPosition(bridges, option.value)
    return position < 0 ? Number.MAX_SAFE_INTEGER : position
  }
  return [...options].sort((left, right) => rank(left) - rank(right) || (builtIn.get(left.value) ?? 0) - (builtIn.get(right.value) ?? 0))
}

export const ASR_BUILD_VERSION_LABEL = 'v1.0.0 RC.1.1'

export const defaultRuntimeConfig: RuntimeConfig = {
  node: '',
  callsign: '',
  netBridgeMode: 'dmr-tgif',
  headerTitle: 'AllScan Reimagined',
  browserTitle: 'AllScan Reimagined',
  brandByline: 'by KE7WIL',
  footerByline: 'customized by KE7WIL',
  headerLogo: asrPath('asr-logo-bright-r-tight.png'),
  footerLogo: asrPath('asr-logo-bright-r-tight.png'),
  versionLabel: 'Version temporarily unavailable',
  lowPowerMode: false,
  tgifSessionRequired: false,
  protectedBanIdentities: [],
  bridges: [],
}

export type RowState = 'idle' | 'unknown' | 'talking' | 'relay' | 'both' | 'normal' | 'message'

export type LiveConnectionRow = {
  node: string
  info: string
  received: string
  direction: string
  connected: string
  mode: string
  state: RowState
  bridgeId?: string
  sourceIndex?: number
  linkedNodes?: string[]
  configuredTransport?: boolean
}

export type TalkerFeedEntry = {
  node: string
  networkNode?: string
  identityAuthority?: string
  originNode?: string
  originBridge?: string
  info: string
  description: string
  location: string
  source: string
  duration: string
  eventEpoch: number
  startedEpoch: number
}

export type ConnectionSnapshot = {
  rows: LiveConnectionRow[]
  currentTalker: TalkerFeedEntry | null
  recentTalkers: TalkerFeedEntry[]
  connectedCount: number
  directCount: number
  adjacentCount: number
  linkedNodes: string[]
  keyedNodes: string[]
  linkedNodeCounts: Record<string, number>
}

export type FavoriteNode = {
  index: string
  node: string
  label: string
  name: string
  description: string
  frequency: string
  desc: string
  referenceDesc: string
  customDescription: string
  location: string
  color: string
  rx: string
  lcnt: string
  href: string
}

export type FavoritesFileOption = {
  value: string
  label: string
  selected: boolean
}

export type FavoritesPayload = {
  rows: FavoriteNode[]
  files: FavoritesFileOption[]
  selectedFile: string
  fileExists?: boolean
  fileReadable?: boolean
  filePath?: string
  fileBytes?: number | null
}

export type CustomCommand = {
  id?: string
  label: string
  command: string
}

export type CustomCommandsPayload = {
  enabled: boolean
  commands: CustomCommand[]
}

export type BridgeCardView = {
  id: string
  mode: string
  node: string
  title: string
  cardType: BridgeCardType
  status: 'Idle' | 'Source/TX' | 'Relay'
  lastCaller: string
  talkerLocations?: Record<string, string>
  warning: string
  healthSeverity: 'warning' | 'unhealthy' | 'offline' | null
  healthIssues: string[]
  repairAvailable: boolean
  currentTg: string
  currentDestination: string
  currentDestinationLabel: string
  controlLinked: boolean
  digitalLinked: boolean
  allstarLinked: boolean
  manualDisconnect?: boolean
  standardLinkControl?: boolean
  beaconControlReady?: boolean
  beaconHeld?: boolean | null
  beaconModeration?: boolean | null
  beaconGainIn?: number | null
  beaconGainOut?: number | null
  detailTitle: string
  detailRows: BridgeDetailItem[]
  detailCount: number
  detailAvailable: boolean
  connectedClientCount: number
  runtimeOnline: boolean | null
  reflector: string
  module: string
  linkProtocol: string
  lastTransmitter: string
  lastTxEpoch: number
  activeStartEpoch: number
  recentTalkers: Array<{ callsign: string; startEpoch: number; eventEpoch: number; duration: number }>
  relayEventEpochs: number[]
  recentRows: BridgeDetailItem[]
  audioMeter: { inboundPeak: number; inboundRms: number; outboundPeak: number; outboundRms: number } | null
}

/**
 * Return dashboard bridge cards in the configured order while treating the
 * five node-1999 mode records as one movable Net Bridge. Legacy configurations
 * predate a movable unified group, so standard cards lead until Settings saves
 * an explicit v2 order. In v2, the group is anchored at its final mode record.
 */
export function orderedVisibleBridgeCards(
  bridges: RuntimeBridgeConfig[],
  cards: BridgeCardView[],
  activeNetBridgeMode: string,
  bridgeOrderVersion = 0,
): BridgeCardView[] {
  const cardsById = new Map(cards.map((card) => [card.id, card]))
  const isNetMode = (bridge: Pick<RuntimeBridgeConfig, 'node' | 'cardType'>) =>
    bridge.node === '1999' && NET_BRIDGE_MODES.some((mode) => bridge.cardType === `${mode}_net`)
  const netIndexes = bridges
    .map((bridge, index) => isNetMode(bridge) ? index : -1)
    .filter((index) => index >= 0)
  const netSlot = netIndexes.length ? netIndexes[netIndexes.length - 1] : -1
  const availableModes = provisionedNetBridgeModes(bridges)
  const requestedMode = netBridgeModeProtocol(activeNetBridgeMode)
  const selectedMode = availableModes.has(requestedMode)
    ? requestedMode
    : NET_BRIDGE_MODES.find((mode) => availableModes.has(mode)) || ''
  const configById = new Map(bridges.map((bridge) => [bridge.id, bridge]))
  const selectedNetCard = cards.find((card) => {
    if (!isNetMode(card) || normalizedBridgeMode(card.mode, card.id) !== selectedMode) return false
    const config = configById.get(card.id)
    // DMR has one Net Bridge per network; fall back to any DMR card if none matches.
    return selectedMode !== 'dmr' || !config || netBridgeCardMatchesKey(config, activeNetBridgeMode)
  }) || cards.find((card) => isNetMode(card) && normalizedBridgeMode(card.mode, card.id) === selectedMode)
  const hiddenStandardIds = new Set<string>()
  const ordered: BridgeCardView[] = []
  const included = new Set<string>()

  bridges.forEach((bridge, index) => {
    const netMode = isNetMode(bridge)
    if (netMode) {
      if (index === netSlot && selectedNetCard && !included.has(selectedNetCard.id)) {
        if (bridgeOrderVersion >= 2) {
          ordered.push(selectedNetCard)
          included.add(selectedNetCard.id)
        }
      }
      return
    }
    const card = cardsById.get(bridge.id)
    if (card && card.cardType === 'standard' && !included.has(card.id)) {
      ordered.push(card)
      included.add(card.id)
    }
  })

  cards.forEach((card) => {
    if (card.cardType === 'standard' && !hiddenStandardIds.has(card.id) && !included.has(card.id)) {
      ordered.push(card)
      included.add(card.id)
    }
  })
  if (selectedNetCard && !included.has(selectedNetCard.id)) ordered.push(selectedNetCard)
  return ordered
}

export type GlobalBan = { rule: string; createdAt: number; expiresAt: number; remainingSeconds: number }
export type ExactZelloBan = GlobalBan & { scope: 'zello-only'; verified: false }

export async function exactZelloBanPolicy(verb: 'list' | 'ban' | 'unban' = 'list', identity = '', duration = 'permanent'): Promise<ExactZelloBan[]> {
  const action = verb === 'list' ? 'zello-exact-ban-list' : 'zello-exact-ban-control'
  const response = await fetch(`${ASR_API}?action=${action}`, verb === 'list'
    ? { credentials: 'same-origin', cache: 'no-store' }
    : { method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': action },
        body: new URLSearchParams({ verb, identity, duration }).toString() })
  const payload = await response.json()
  if (!response.ok || payload.ok !== true || payload.scope !== 'zello-only' || !Array.isArray(payload.bans)) {
    throw new Error(payload.error || 'Exact Zello policy unavailable.')
  }
  if (payload.bans.some((ban: ExactZelloBan) => ban.scope !== 'zello-only' || ban.verified !== false || typeof ban.rule !== 'string')) {
    throw new Error('Invalid exact Zello policy response.')
  }
  return payload.bans
}

export type GlobalBanAuditEvent = { timestamp: number; action: 'kick' | 'ban' | 'unban' | 'expire'; actor: string; rule?: string; callsign?: string; protocol?: string; duration?: string; expiresAt?: number; removed?: number }
export type GlobalBanList = { rules: string[]; zelloAliases?: Record<string, string>; bans: GlobalBan[]; audit: GlobalBanAuditEvent[]; serverEpoch: number; verified: boolean; skippedBridges: string[]; asl?: { status?: string; error?: string; applied?: { externalAst?: string[]; externalEcho?: string[]; unmappedGlobalRules?: string[] } } }

type GlobalBanPayload = { ok?: boolean; error?: string; rules?: string[]; zelloAliases?: Record<string, string>; bans?: GlobalBan[]; audit?: GlobalBanAuditEvent[]; serverEpoch?: number; verified?: boolean; standalone?: { skipped?: unknown }; asl?: GlobalBanList['asl'] }

function normalizeGlobalBanList(payload: GlobalBanPayload): GlobalBanList {
  return {
    rules: Array.isArray(payload.rules) ? payload.rules : [],
    zelloAliases: payload.zelloAliases && typeof payload.zelloAliases === 'object' ? payload.zelloAliases : {},
    bans: Array.isArray(payload.bans) ? payload.bans : [],
    audit: Array.isArray(payload.audit) ? payload.audit : [],
    serverEpoch: Math.max(0, Number(payload.serverEpoch || 0)),
    asl: payload.asl,
    verified: payload.verified === true && Array.isArray(payload.standalone?.skipped) && payload.standalone.skipped.length === 0,
    skippedBridges: Array.isArray(payload.standalone?.skipped) ? payload.standalone.skipped.map(String) : [],
  }
}

export async function fetchGlobalBans(): Promise<GlobalBanList> {
  const response = await fetch(`${ASR_API}?action=global-ban-list`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = (await response.json()) as GlobalBanPayload
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'Global Ban list could not be loaded.')
  return normalizeGlobalBanList(payload)
}

export type TgifBanSync = { status: 'applied' | 'failed' | 'not-configured' | 'unavailable'; talkgroup?: string; added?: string[]; removed?: string[]; noDmrId?: string[]; errors?: string[]; error?: string }
export type GlobalBanMutation = GlobalBanList & { enforcement: string; reloadSeconds: number; removed: number; expiresAt: number; tgif?: TgifBanSync }

/** #129: bridges with no ban-capable native adapter; the ban is saved but not enforced there. */
export function globalBanPendingReason(result: Pick<GlobalBanMutation, 'skippedBridges' | 'asl'>, fallback: string): string {
  if (result.skippedBridges.length) return `not enforced on ${result.skippedBridges.map(id => id.toUpperCase()).join(', ')} (native ban enforcement unavailable or unverified)`
  return result.asl?.error || fallback
}

/** A saved rule is not proof that every backend enforces it. */
export function globalBanScope(result: Pick<GlobalBanList, 'verified' | 'skippedBridges' | 'asl'> | null): string {
  if (!result) return 'Enforcement not verified'
  if (result.skippedBridges.length || !result.verified) return `Saved policy; ${globalBanPendingReason(result, 'full enforcement not verified')}`
  return 'Enforcement verified on supported backends'
}

export async function updateGlobalBan(verb: 'ban' | 'unban', rule: string, duration = 'permanent', zelloName = ''): Promise<GlobalBanMutation> {
  const body = new URLSearchParams({ verb, rule, duration, zelloName })
  const response = await fetch(`${ASR_API}?action=global-ban-control`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'global-ban-control' },
    body: body.toString(),
  })
  const payload = (await response.json()) as GlobalBanPayload & { enforcement?: string; reloadSeconds?: number; removed?: number; expiresAt?: number; tgif?: TgifBanSync }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'Global Ban update failed.')
  return {
    ...normalizeGlobalBanList(payload),
    enforcement: String(payload.enforcement || ''),
    reloadSeconds: Math.max(0, Number(payload.reloadSeconds || 0)),
    removed: Math.max(0, Number(payload.removed || 0)),
    expiresAt: Math.max(0, Number(payload.expiresAt || 0)),
    tgif: payload.tgif && typeof payload.tgif === 'object' ? payload.tgif : undefined,
  }
}

export type AslBanKind = 'node' | 'allstar-call' | 'echolink-call'
export type AslBan = { kind: AslBanKind; value: string; createdAt: number; expiresAt: number; reason: string; actor: string }
export type AslBanList = { bans: AslBan[]; audit?: Array<{ action: string; kind: string; value: string; at: number; actor?: string }>; applied: { allstar: string[]; echolink: string[]; externalAst?: string[]; externalEcho?: string[]; unmappedGlobalRules?: string[]; pending?: { echolink?: string } }; localNode: string }

export async function fetchAslBans(): Promise<AslBanList> {
  const response = await fetch(`${ASR_API}?action=asl-ban-list`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = (await response.json()) as AslBanList & { ok?: boolean; error?: string }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'AllStar/EchoLink bans could not be loaded.')
  return payload
}

export async function changeAslBan(verb: 'ban' | 'unban', kind: AslBanKind, value: string, duration = 'permanent', reason = ''): Promise<AslBanList> {
  const body = new URLSearchParams({ verb, kind, value, duration, reason })
  const response = await fetch(`${ASR_API}?action=asl-ban-control`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'asl-ban-control' },
    body: body.toString(),
  })
  const payload = (await response.json()) as AslBanList & { ok?: boolean; error?: string }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'AllStar/EchoLink ban update failed.')
  return payload
}

export async function kickZelloClient(callsign: string): Promise<{ verified: boolean; removed: number }> {
  const body = new URLSearchParams({ callsign })
  const response = await fetch(`${ASR_API}?action=zello-client-kick`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'zello-client-kick' },
    body: body.toString(),
  })
  const payload = (await response.json()) as { ok?: boolean; error?: string; verified?: boolean; removed?: number }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'Zello Kick failed.')
  return { verified: payload.verified === true, removed: Math.max(0, Number(payload.removed || 0)) }
}

export type TgifKickResult = { ok: boolean; error?: string; talkgroup?: string; seconds?: number; released?: boolean }

export async function kickStandaloneClient(bridgeId: string, callsign: string, clientId = ''): Promise<{ verified: boolean; removed: number; tgif?: TgifKickResult }> {
  const body = new URLSearchParams({ bridgeId, callsign, clientId })
  const response = await fetch(`${ASR_API}?action=standalone-client-kick`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'standalone-client-kick' },
    body: body.toString(),
  })
  const payload = (await response.json()) as { ok?: boolean; error?: string; verified?: boolean; removed?: number; tgif?: TgifKickResult }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'Standalone bridge client Kick failed.')
  const tgif = payload.tgif && typeof payload.tgif === 'object'
    ? { ok: payload.tgif.ok === true, error: String(payload.tgif.error || ''), talkgroup: String(payload.tgif.talkgroup || ''), seconds: Number(payload.tgif.seconds || 0), released: payload.tgif.released === true }
    : undefined
  const result = { verified: payload.verified === true, removed: Math.max(0, Number(payload.removed || 0)), tgif }
  if (!result.verified || result.removed < 1) throw new Error('DMR Kick was not verified by the active media relay.')
  return result
}

export type BridgeDestination = {
  id: string
  name: string
  value: string
  label: string
}

export type BridgeDetailItem = {
  key: string
  label: string
  meta: string
  clientId?: string
  activityType?: 'CONN' | 'DISC' | 'TX'
  activityTime?: string
  activityDuration?: string
  connectedSince?: number
  connectionTimeSource?: 'native' | 'observed'
  empty?: boolean
}

export type FavoriteStats = {
  node: string
  busyPct: string
  linkCnt: number
  active: boolean
  keyed: boolean
  keyups: number
  txtime: number
  wt: boolean
  status: string
  txPct?: number
}

export type AuthStatus = {
  stickyHeader?: boolean
  loggedIn: boolean
  username: string
  permission: number
  publicPermission: number
  canRead: boolean
  canModify: boolean
  canWrite: boolean
  isAdmin: boolean
  /** Optional passkeys (issue #434) are enabled on this node. */
  passkeysEnabled?: boolean
  /** How the current session signed in: 'passkey', 'password' or '' when signed out. */
  authMethod?: string
}

export type ReleaseStatus = {
  status: 'pending' | 'up_to_date' | 'update_available'
  updateAvailable: boolean
  checkedAt: string
  installedVersion: string
  installedLabel: string
  availableVersion: string
  availableLabel: string
  releaseUrl: string
  publishedAt: string
  package: {
    name: string
    url: string
    size: number
    sha256: string
  }
}


export type UpdateOffer = { version: string; sha256: string }
export type VerifiedReleaseNotes = UpdateOffer & { markdown: string }

export type UpdateCheck = {
  ok: boolean
  installedVersion: string
  availableVersion: string
  updateAvailable: boolean
  updateMode?: 'native' | 'external' | 'container'
  checkStatus?: 'checked' | 'pending'
  offer?: UpdateOffer
  releaseNotes?: VerifiedReleaseNotes | null
  rollback?: { available: boolean; reason?: string; fromVersion?: string; toVersion?: string }
}

export type UpdateJob = {
  ok: boolean
  jobId: string
  state: string
  updatedAt: string
  currentVersion?: string
  availableVersion?: string
  message?: string
  failureReason?: string
  restoration?: 'not_needed' | 'succeeded' | 'failed'
  manualInterventionRequired?: boolean
  rollback?: { sourceJob: string; fromVersion: string; toVersion: string }
}

async function updateRequest<T>(action: string, method: 'GET' | 'POST' = 'GET', jobId = '', offer?: UpdateOffer): Promise<T> {
  const url = new URL(ASR_API, window.location.href)
  url.searchParams.set('action', action)
  if (jobId) url.searchParams.set('jobId', jobId)
  const response = await fetch(url, {
    method,
    credentials: 'same-origin',
    cache: 'no-store',
    headers: method === 'POST' ? { 'X-ASR-Requested-With': 'asr-update-control', ...(offer ? { 'Content-Type': 'application/json' } : {}) } : undefined,
    body: offer ? JSON.stringify(offer) : undefined,
  })
  const payload = (await response.json()) as T & { ok?: boolean; error?: string }
  const failedJobStatus = action === 'update-job-status'
    && response.ok
    && payload.ok === false
    && (payload as T & Partial<UpdateJob>).state === 'failed'
    && (payload as T & Partial<UpdateJob>).jobId === jobId
  if (!response.ok || (payload.ok === false && !failedJobStatus)) {
    throw new Error(payload.error || 'ASR update request failed.')
  }
  return payload
}

export const checkAsrUpdate = () => updateRequest<UpdateCheck>('update-check')
export const queueAsrUpdate = (offer: UpdateOffer) => updateRequest<UpdateJob>('update-queue', 'POST', '', offer)
export const queueAsrRollback = () => updateRequest<UpdateJob>('update-rollback', 'POST')
export const fetchAsrUpdateJob = (jobId: string) =>
  updateRequest<UpdateJob>('update-job-status', 'GET', jobId)
export const updateJobReportUrl = (jobId: string) => {
  const url = new URL(ASR_API, window.location.href)
  url.searchParams.set('action', 'update-job-report')
  url.searchParams.set('jobId', jobId)
  return url.toString()
}

export async function fetchRuntimeConfig(): Promise<RuntimeConfig> {
  const response = await fetch(`${ASR_API}?action=runtime-config`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const payload = (await response.json()) as Partial<RuntimeConfig> & { ok?: boolean; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Runtime configuration could not be loaded.')

  return {
    ...defaultRuntimeConfig,
    ...payload,
    bridges: Array.isArray(payload.bridges) ? payload.bridges : [],
  }
}

export async function fetchReleaseStatus(): Promise<ReleaseStatus> {
  const response = await fetch(`${ASR_API}?action=release-status`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const payload = (await response.json()) as ReleaseStatus & { ok?: boolean; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Release status could not be checked.')
  return payload
}

type FeedNode = {
  node: string | number
  info: string
  link: string
  ip: string
  direction: string
  keyed: string
  mode: string
  elapsed: string
  last_keyed: string
  cos_keyed: number
  tx_keyed: number
  lnodes: string[]
  num_links?: string | number
  num_alinks?: string | number
  keyed_started_epoch?: number
  event_epoch?: number
}

type WireTalker = {
  node?: string
  network_node?: string
  identity_provenance?: string
  identity_authority?: string
  callsign?: string
  origin_node?: string
  origin_bridge?: string
  info?: string
  description?: string
  location?: string
  source?: string
  duration?: string | number
  event_epoch?: number
  started_epoch?: number
}

type FeedPayload = Record<
  string,
  {
    node: string
    info: string
    remote_nodes: FeedNode[]
    current_talker?: WireTalker | null
    last_talkers?: WireTalker[]
  }
>

type BridgeLiveResponse = {
  updated?: string
  updated_epoch?: number
  dmr?: BridgeEntry
  ysf?: BridgeEntry
  zello?: BridgeEntry
} & Record<string, BridgeEntry | string | number | undefined>

type BridgeEntry = {
  active?: boolean
  role?: string
  state?: string
  active_start_epoch?: number
  activity_epoch?: number
  last_time_epoch?: number
  warning?: string
  health_severity?: 'warning' | 'unhealthy' | 'offline' | null
  health_issues?: string[]
  repair_available?: boolean
  caller?: string
  current_user?: string
  talker_locations?: Record<string, string>
  last_user?: string
  last_source_user?: string
  last_source_epoch?: number
  recent_users?: Array<Record<string, unknown> & { name?: string }>
  tx_events?: Array<Record<string, unknown>>
  client_events?: Array<Record<string, unknown>>
  client_feed_notice?: string
  online?: boolean | null
  audio_meter?: { inboundpeak?: number; inboundrms?: number; outboundpeak?: number; outboundrms?: number } | null
  linked?: boolean | null
  room_name?: string
  beacon_control_ready?: boolean
  beacon_held?: boolean | null
  beacon_moderation?: boolean | null
  beacon_gain_in?: number | null
  beacon_gain_out?: number | null
  roster_authoritative?: boolean
  reflector?: string
  module?: string
  link_protocol?: string
  linked_clients?: Array<Record<string, unknown>>
}

// The module label uses only actual, independently valid event epochs. A
// malformed field must not poison another valid event in the same snapshot.
export function bridgeLastActivityEpoch(entry: BridgeEntry | undefined, maxEpoch = Math.floor(Date.now() / 1000) + 300): number {
  if (!entry) return 0
  const valid = (value: unknown): number => {
    if (typeof value !== 'number' && typeof value !== 'string') return 0
    const epoch = Number(value)
    return Number.isFinite(epoch) && epoch > 0 && epoch <= maxEpoch ? epoch : 0
  }
  const events = (rows: unknown, includeStart: boolean): number[] => Array.isArray(rows)
    ? rows.map((row) => row && typeof row === 'object'
      ? valid(row.epoch) || valid(row.event_epoch) || (includeStart ? valid(row.start_epoch) : 0)
      : 0)
    : []
  return Math.max(
    0,
    valid(entry.activity_epoch),
    valid(entry.last_time_epoch),
    valid(entry.last_source_epoch),
    valid(entry.active_start_epoch),
    ...events(entry.tx_events, true),
    ...events(entry.client_events, false),
  )
}

export type BridgeCardsSnapshot = {
  activityScope: string
  activityEpoch: number
  updatedLabel: string
  cards: BridgeCardView[]
}

export function bridgeActivityScope(config: RuntimeConfig): string {
  return JSON.stringify([config.node, config.bridges.map((bridge) =>
    JSON.stringify([bridge.id, bridge.node, bridge.mode, bridge.cardType])).sort()])
}

/**
 * Identity of the configured bridge set as the dashboard presents it. Status
 * fields that change on their own (capabilities, readiness) and the server's
 * Net Bridge mode ordering are excluded so a routine focus check never
 * rebuilds the dashboard; adding, removing, renaming or renumbering a bridge
 * does (#612).
 */
export function bridgeConfigSignature(config: Pick<RuntimeConfig, 'node' | 'bridges'>): string {
  return JSON.stringify([config.node, config.bridges.map((bridge) => JSON.stringify([
    bridge.id, bridge.node, bridge.mode, bridge.cardType || 'standard',
    bridge.linkAlias || '', bridge.title, bridge.friendlyName || '',
  ])).sort((a, b) => a.localeCompare(b))])
}

export function retainBridgeActivity(previous: BridgeCardsSnapshot, next: BridgeCardsSnapshot): BridgeCardsSnapshot {
  // Scope to the current dashboard configuration; never carry a timestamp
  // across node/bridge changes. Missing history on a fresh page stays empty.
  if (previous.activityScope !== next.activityScope || next.activityEpoch >= previous.activityEpoch) return next
  return { ...next, activityEpoch: previous.activityEpoch, updatedLabel: previous.updatedLabel }
}

export function bridgeDashboardStatusLabel(
  card: Pick<BridgeCardView, 'cardType' | 'status' | 'runtimeOnline'>,
): 'IDLE' | 'TX ACTIVE' | 'RELAY' {
  // Beta 8.2 used the status pill for voice activity, not network health.
  // Transport and protocol connectivity remain separate card evidence.
  if (card.status === 'Source/TX') return 'TX ACTIVE'
  if (card.status === 'Relay') return 'RELAY'
  return 'IDLE'
}

type ConnectedClientsResponse = {
  dmr?: Array<Record<string, unknown>>
  ysf?: Array<Record<string, unknown>>
  zello?: Array<Record<string, unknown>>
} & Record<string, Array<Record<string, unknown>> | undefined>

type BridgeControlResponse = Record<string, {
  currentTg?: string
  currentDestination?: string
  currentDestinationLabel?: string
  linked?: boolean
  ready?: boolean
  digitalLinked?: boolean
  allstarLinked?: boolean
  manualDisconnect?: boolean
  standardLinkControl?: boolean
  abinfoAvailable?: boolean
}>

const parser = new DOMParser()

function parseHtmlBodyText(html: string) {
  const doc = parser.parseFromString(html, 'text/html')
  return (doc.body.textContent || '').replace(/\u00a0/g, ' ')
}

function htmlToText(html: string) {
  return parseHtmlBodyText(html)
    .replace(/\s+/g, ' ')
    .trim()
}

const TALKER_DIRECTION_MARKERS = new Set(['OUTBOUND', 'INBOUND', 'UNKNOWN', 'RELAY'])
const isTalkerDirectionMarker = (value: string) => TALKER_DIRECTION_MARKERS.has(value.toUpperCase())

// serverVerifiedEchoLink accepts only a callsign already verified by ASR,
// either by legacy label provenance or the explicit session authority.
export function talkerInfoParts(html: string, node: string, serverVerifiedEchoLink = false) {
  const doc = parser.parseFromString(html, 'text/html')
  const raw = (doc.body.textContent || '')
    .replace(/\u00a0/g, ' ')
    .trim()
  const chunks = raw.split(/\s{2,}/).map((value) => value.replace(/\s+/g, ' ').trim()).filter(Boolean)
  const identity = chunks.shift() || ''
  // AllStar callsigns may include an operating suffix such as /R, /P, /M,
  // /MM, or /QRP. Keep the suffix as part of the station identity instead of
  // rejecting the callsign and falling back to the numeric node number.
  const echoNumber = /^3(\d{6})$/.exec(node)
  if (echoNumber && Number(echoNumber[1]) > 0) {
    const number = String(Number(echoNumber[1]))
    const label = identity.match(/^([A-Z0-9*][A-Z0-9*/-]{1,10})\s+\[EchoLink (\d+)\]$/i)
    const verified = label && label[2] === number && /[A-Z*]/i.test(label[1]) && !isTalkerDirectionMarker(label[1])
    const bare = serverVerifiedEchoLink && /^[A-Z0-9*][A-Z0-9*/-]{1,11}$/i.test(identity) && /[A-Z*]/i.test(identity) && !isTalkerDirectionMarker(identity)
    return { callsign: verified ? label[1].toUpperCase() : bare ? identity.toUpperCase() : 'Unknown EchoLink', description: 'EchoLink ' + number, location: '', sourceOverride: 'EchoLink' }
  }
  const parsedCallsign = identity.match(/^[A-Z0-9]{3,10}(?:\/[A-Z0-9]{1,6})?(?=\s|$)/i)?.[0] || ''
  const iaxClient = /^(?:IAX(?:RPT)?|WEB\s*TRANSCEIVER)(?:\s|\/|$)/i.test(identity)
  const nodeCallsign = /^(?=[A-Z0-9]{3,10}$)(?=.*\d)[A-Z0-9]+$/i.test(node) ? node.toUpperCase() : ''
  const callsign = iaxClient && nodeCallsign ? nodeCallsign : (parsedCallsign || node)
  const description = identity.replace(/^[A-Z0-9]{3,10}(?:\/[A-Z0-9]{1,6})?(?=\s|$)\s*/i, '').trim().replace(/^\/\s*/, '')
  const location = chunks.join(' ').trim().replace(/^\/\s*/, '')
  return { callsign, description, location, sourceOverride: iaxClient ? 'VoIP App' : '' }
}

// Resolve the wire identity once, before the UI combines transport and bridge
// activity. Authority is explicit even when the session has no verified call.
export function projectWireTalker(entry: WireTalker, historical = false): TalkerFeedEntry {
  const node = String(entry.node || '')
  const sessionAuthority = entry.source === 'EchoLink' && entry.identity_authority === 'asr_echolink_session_v1'
  const m17Ingress = entry.source === 'M17' && entry.identity_authority === 'asr_m17_ingress_v1'
  const m17External = entry.source === 'M17' && entry.identity_authority === 'asr_m17_external_v1'
    && node === '53430' && entry.origin_node === '641890' && entry.origin_bridge === '1005'
  const m17Authority = m17Ingress || m17External
  const echoLinkVerified = entry.source === 'EchoLink' && (sessionAuthority
    ? ['asr_echolink_session', 'asr_echolink_session_final'].includes(entry.identity_provenance || '')
    : entry.identity_provenance === 'echolink_label')
  const parts = talkerInfoParts(sessionAuthority
    ? (echoLinkVerified ? String(entry.callsign || '') : '')
    : String(entry.info || entry.node || ''), node, echoLinkVerified)
  // Zello's verified runtime identity is a username, not an amateur
  // callsign or an ASTDB label. Preserve spaces and punctuation exactly.
  const zelloRuntime = String(entry.source || '').toUpperCase() === 'ZELLO'
    && entry.identity_provenance === 'bridge_runtime'
  const zelloName = String(entry.info || '').trim().toUpperCase()
  const validZelloName = /^[A-Z0-9 @._#/+:-]{1,48}$/.test(zelloName)
    && zelloName !== node && !['-', '--', 'UNKNOWN', 'NONE', 'N/A', 'NULL'].includes(zelloName)
    && !isTalkerDirectionMarker(zelloName)
  const zelloIdentity = validZelloName ? zelloName : 'Unknown Zello'
  const m17Callsign = String(entry.callsign || '').trim().toUpperCase()
  // Explicit native metadata takes precedence; never inherit a relay's
  // parsed description/location for an authoritative M17 transmission.
  const fallback = m17Authority ? { description: 'M17 Bridge', location: '' } : parts
  const zelloMetadata = { description: 'Zello Bridge', location: '' }
  return {
    node,
    networkNode: String(entry.network_node || '').trim() || undefined,
    identityAuthority: sessionAuthority || m17Authority ? entry.identity_authority : undefined,
    originNode: m17External ? entry.origin_node : undefined,
    originBridge: m17External ? entry.origin_bridge : undefined,
    info: m17Authority
      ? (/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/.test(m17Callsign) ? m17Callsign : 'Unknown M17')
      : zelloRuntime ? zelloIdentity : parts.callsign,
    description: zelloRuntime ? String(entry.description || '').trim() || zelloMetadata.description : String(entry.description || '').trim() || fallback.description,
    location: zelloRuntime ? String(entry.location || '').trim() || zelloMetadata.location : String(entry.location || '').trim() || fallback.location,
    source: m17Authority ? 'M17' : zelloRuntime ? 'ZELLO' : parts.sourceOverride || String(entry.source || 'AllStar'),
    duration: String(entry.duration ?? ''),
    eventEpoch: historical ? Math.max(0, Number(entry.event_epoch || 0)) : 0,
    startedEpoch: Math.max(0, Number(entry.started_epoch || 0)),
  }
}

export function hasNativeTalkerAuthority(entry: TalkerFeedEntry) {
  return entry.identityAuthority === 'asr_echolink_session_v1'
    || entry.identityAuthority === 'asr_m17_ingress_v1'
    || entry.identityAuthority === 'asr_m17_external_v1'
}

export function talkerDisplayNode(entry: TalkerFeedEntry) {
  return entry.originNode && entry.originBridge
    ? entry.originNode + '/' + entry.originBridge
    : entry.networkNode || entry.node
}

/** Avoid rendering the EchoLink protocol/number a second time as metadata. */
export function talkerCardDescription(entry: TalkerFeedEntry | null) {
  if (!entry) return ''
  const description = String(entry.description || '').trim()
  if (entry.source.trim().toUpperCase() === 'ECHOLINK') {
    const number = talkerDisplayNode(entry)
    const normalized = description.replace(/\s+/g, ' ').toUpperCase()
    if (/^\d+$/.test(number) && normalized === 'ECHOLINK ' + number) return ''
  }
  return description
}

function htmlToMessageText(html: string) {
  const withBreaks = html
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/(div|p|li)>/gi, '\n')
  return parseHtmlBodyText(withBreaks)
    .split(/\n+/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .join('\n')
}

export function isNodeMessageAuthNotice(message: string) {
  const normalized = String(message || '')
    .replace(/\s+/g, ' ')
    .replace(/^Node Messages\s+/i, '')
    .replace(/^(?:error:\s*)+/i, '')
    .trim()
  return /^Login required(?:\.| for\b.*)?$/i.test(normalized)
    || /^Insufficient user permission to retrieve data\.?$/i.test(normalized)
}

function toModeLabel(mode: string) {
  if (mode === 'R') return 'Receive Only'
  if (mode === 'T') return 'Transceive'
  if (mode === 'C') return 'Connecting'
  return mode || ''
}

function normalizeFeedTime(value: string | undefined, fallback = '') {
  const text = String(value ?? '')
  const marker = text.trim().toLowerCase()
  if (
    marker === '&nbsp;'
    || marker === '&#160;'
    || marker === '&#xa0;'
    || (marker === '' && text.includes('\u00a0'))
  ) return fallback
  return text
}

function buildLocalRow(node: string, remoteNodes: FeedNode[]): LiveConnectionRow {
  if (remoteNodes.some((row) => row.keyed === 'unknown')) {
    return { node, info: 'Status Unknown', received: '', direction: '', connected: '', mode: '', state: 'unknown' }
  }
  let cosKeyed = 0
  let txKeyed = 0

  for (const row of remoteNodes) {
    if (row.cos_keyed === 1) cosKeyed = 1
    if (row.tx_keyed === 1) txKeyed = 1
  }

  if (cosKeyed === 0 && txKeyed === 0) {
    return { node, info: 'Idle', received: '', direction: '', connected: '', mode: '', state: 'idle' }
  }
  if (cosKeyed === 0 && txKeyed === 1) {
    return { node, info: 'PTT-Keyed', received: '', direction: '', connected: '', mode: '', state: 'talking' }
  }
  if (cosKeyed === 1 && txKeyed === 0) {
    return { node, info: 'COS-Detected', received: '', direction: '', connected: '', mode: '', state: 'relay' }
  }
  return { node, info: 'COS-Detected, PTT-Keyed', received: '', direction: '', connected: '', mode: '', state: 'both' }
}

function liveBridgeRowState(keyed: string, mode: string): RowState {
  if (keyed === 'yes') return 'talking'
  if (mode === 'C') return 'relay'

  return 'normal'
}

function buildSnapshot(
  payload: FeedPayload,
  bridgeNodes: Set<string>,
  bridgeAliases: Map<string, RuntimeBridgeConfig>,
): ConnectionSnapshot {
  const nodeKey = Object.keys(payload)[0]
  if (!nodeKey) return { rows: [], currentTalker: null, recentTalkers: [], connectedCount: 0, directCount: 0, adjacentCount: 0, linkedNodes: [], keyedNodes: [], linkedNodeCounts: {} }

  const nodeData = payload[nodeKey]
  const remoteRows: LiveConnectionRow[] = []
  const linkedNodes = new Set<string>()
  const directNodeIds = new Set<string>()
  const keyedNodes = new Set<string>()
  const linkedNodeCounts: Record<string, number> = {}
  const firstExternalNode = nodeData.remote_nodes.find((row) => {
    const node = String(row.node)
    return node !== '1' && row.info !== 'NO CONNECTION' && !bridgeNodes.has(node)
  })

  let hasNoConnectionRow = false

  for (let index = 0; index < nodeData.remote_nodes.length; index += 1) {
    const row = nodeData.remote_nodes[index]
    const linkedList = (row.lnodes || []).map(String)
    linkedList.forEach((linkedNode) => linkedNodes.add(linkedNode))
    const rawNode = String(row.node)
    const aliasBridge = bridgeAliases.get(rawNode)
    const node = aliasBridge?.node || rawNode
    if (rawNode !== '1' && row.info !== 'NO CONNECTION') directNodeIds.add(rawNode)
    if (linkedList.length > 0 && node !== '1') linkedNodeCounts[node] = linkedList.length
    if (linkedList.length > 0 && node === '1' && firstExternalNode) linkedNodeCounts[String(firstExternalNode.node)] = linkedList.length
    if (row.keyed === 'yes') keyedNodes.add(node)
    if (row.info === 'NO CONNECTION') {
      hasNoConnectionRow = true
      continue
    }
    if (rawNode === '1') continue

    const info = row.info ? htmlToText(row.info) : row.ip

    remoteRows.push({
      node,
      info,
      received: normalizeFeedTime(row.last_keyed),
      direction: row.direction || '',
      connected: normalizeFeedTime(row.elapsed),
      mode: toModeLabel(row.mode),
      state: liveBridgeRowState(row.keyed, row.mode),
      bridgeId: aliasBridge?.id,
      sourceIndex: index,
      linkedNodes: linkedList,
    })
  }

  const configuredTransport = bridgeAliases.get('1999')
  const presentationRows = configuredTransport
    && configuredTransport.node === '1999'
    && !remoteRows.some((row) => row.node === '1999')
    ? [...remoteRows, configuredUnifiedNetBridgeRow(configuredTransport)]
    : remoteRows
  const detailRows = presentationRows.length
    ? presentationRows
    : hasNoConnectionRow
      ? [{ node: '', info: 'No Connections', received: '', direction: '', connected: '', mode: '', state: 'message' as const }]
      : remoteRows

  const localStatus = nodeData.remote_nodes.find((row) => String(row.node) === '1')
  const officialDirectCount = Number(localStatus?.num_alinks)
  const hasOfficialDirectCount = String(localStatus?.num_alinks ?? '').trim() !== '' && Number.isFinite(officialDirectCount)
  const directCount = hasOfficialDirectCount ? officialDirectCount : remoteRows.length
  // RPT_NUMLINKS is not a reliable full-network total on every installed
  // app_rpt version. LinkedNodes contains the propagated numeric topology;
  // merge it with visible direct rows so named IAX/EchoLink clients are also
  // counted without double-counting numeric direct nodes.
  // Count using the raw Asterisk identities. A private numeric node elsewhere
  // in the topology can legitimately have the same visible number as an ASR
  // alias-backed local bridge, and those are still two distinct links.
  const allLinkedIds = new Set([...linkedNodes, ...directNodeIds])
  const connectedCount = Math.max(allLinkedIds.size, directCount)
  const adjacentCount = Math.max(connectedCount - directCount, 0)

  const talkerRows = remoteRows.filter((row) => row.node && row.info !== 'NO CONNECTION')
  const serverCurrent = nodeData.current_talker
  const serverHistory = Array.isArray(nodeData.last_talkers) ? nodeData.last_talkers : []
  const sourceByIndex = (row: LiveConnectionRow) => row.sourceIndex === undefined ? undefined : nodeData.remote_nodes[row.sourceIndex]
  const rowTalkerEntry = (row: LiveConnectionRow): TalkerFeedEntry => {
    const sourceRow = sourceByIndex(row)
    const bridge = sourceRow ? bridgeAliases.get(String(sourceRow.node)) : undefined
    const rawInfo = String(sourceRow?.info || row.info || row.node)
    const parts = talkerInfoParts(rawInfo, row.node)
    return {
      node: row.node,
      info: parts.callsign,
      description: parts.description,
      location: parts.location,
      source: parts.sourceOverride || bridge?.mode?.toUpperCase() || 'AllStar',
      duration: row.received || '',
      eventEpoch: Math.max(0, Number(sourceRow?.event_epoch || 0)),
      startedEpoch: Math.max(0, Number(sourceRow?.keyed_started_epoch || 0)),
    }
  }
  const fallbackCurrent = talkerRows.find((row) => row.state === 'talking' || row.state === 'both') || null
  const currentTalker = serverCurrent?.node ? projectWireTalker(serverCurrent) : (fallbackCurrent ? rowTalkerEntry(fallbackCurrent) : null)
  const recentTalkers = serverHistory.length
    // Up to 12 server events: the Talkers panel filters relay echoes and
    // merges bridge events before showing the newest five (#168).
    ? serverHistory.filter((entry) => entry?.node).map((entry) => projectWireTalker(entry, true)).slice(0, 12)
    : talkerRows
      .filter((row) => row.received && row.received !== 'Never' && row.received !== 'N/A')
      .map(rowTalkerEntry)
      .slice(0, 5)

  return {
    rows: [buildLocalRow(nodeKey, nodeData.remote_nodes), ...detailRows],
    currentTalker,
    recentTalkers,
    connectedCount,
    directCount,
    adjacentCount,
    linkedNodes: Array.from(linkedNodes),
    keyedNodes: Array.from(keyedNodes),
    linkedNodeCounts,
  }
}

function patchSnapshotTimes(snapshot: ConnectionSnapshot, payload: FeedPayload): ConnectionSnapshot {
  const nodeKey = Object.keys(payload)[0]
  if (!nodeKey || snapshot.rows.length === 0) return snapshot

  const remoteNodes = payload[nodeKey].remote_nodes
  const nextRows = snapshot.rows.map((row, rowIndex) => {
    if (rowIndex === 0 || row.sourceIndex === undefined) return row
    const update = remoteNodes[row.sourceIndex]
    if (!update) return row

    return {
      ...row,
      received: normalizeFeedTime(update.last_keyed, row.received),
      connected: normalizeFeedTime(update.elapsed, row.connected),
    }
  })
  return {
    ...snapshot,
    rows: nextRows,
    // Talker durations are authoritative in the talker payload. nodetimes.last_keyed
    // means time since last key and must not overwrite current/history TX duration.
    currentTalker: snapshot.currentTalker,
    recentTalkers: snapshot.recentTalkers,
  }
}

function preserveSnapshotTimes(previous: ConnectionSnapshot, next: ConnectionSnapshot): ConnectionSnapshot {
  const rowIdentity = (row: LiveConnectionRow) => (
    `${row.bridgeId ? `bridge:${row.bridgeId}` : `node:${row.node}`}\0${row.direction}\0${row.mode}`
  )
  const previousByIdentity = new Map(previous.rows.map((row) => [rowIdentity(row), row]))
  return {
    ...next,
    rows: next.rows.map((row) => {
      const oldRow = previousByIdentity.get(rowIdentity(row))
      if (!oldRow) return row
      return {
        ...row,
        received: row.received || oldRow.received,
        connected: row.connected || oldRow.connected,
      }
    }),
  }
}

export function configuredUnifiedNetBridgeRow(bridge: RuntimeBridgeConfig): LiveConnectionRow {
  return {
    node: '1999',
    info: bridge.friendlyName?.trim() || bridge.title || 'Unified Net Bridge',
    received: 'Never',
    direction: '',
    connected: '',
    mode: 'Transceive',
    state: 'normal',
    bridgeId: bridge.id,
    configuredTransport: true,
  }
}

export function bridgeConnectionIdentities(
  configuredBridges: RuntimeBridgeConfig[],
  activeNetBridgeMode = '',
) {
  const activeMode = netBridgeModeProtocol(activeNetBridgeMode)
  return new Map(
    configuredBridges.flatMap((bridge) => {
      const identities: Array<[string, RuntimeBridgeConfig]> = []
      if (bridge.node === '1999' && activeMode
          && (normalizedBridgeMode(bridge.mode, bridge.id) !== activeMode
            || (activeMode === 'dmr' && bridge.cardType === 'dmr_net' && !netBridgeCardMatchesKey(bridge, activeNetBridgeMode)))) {
        return identities
      }
      if (bridge.linkAlias && bridge.node) identities.push([String(bridge.linkAlias), bridge])
      // Asterisk normally exposes the physical private node in rpt lstats even
      // when a Net Bridge also has an internal link alias.  Bind that identity
      // to the same configured bridge so its title and live state cannot fall
      // back to stale asdb metadata from a node's previous installation.
      if (bridge.node && bridge.cardType && bridge.cardType !== 'standard') {
        identities.push([String(bridge.node), bridge])
      }
      return identities
    }),
  )
}

export function subscribeConnectionFeed(
  localNode: string,
  configuredBridges: RuntimeBridgeConfig[],
  activeNetBridgeMode: string,
  onSnapshot: (snapshot: ConnectionSnapshot) => void,
  onMessage: (message: string) => void,
) {
  const bridgeAliases = bridgeConnectionIdentities(configuredBridges, activeNetBridgeMode)
  const bridgeNodes = new Set(
    configuredBridges.flatMap((bridge) => [bridge.node, bridge.linkAlias || '']).filter(Boolean),
  )
  let snapshot: ConnectionSnapshot = { rows: [], currentTalker: null, recentTalkers: [], connectedCount: 0, directCount: 0, adjacentCount: 0, linkedNodes: [], keyedNodes: [], linkedNodeCounts: {} }
  let source: EventSource | undefined
  let reconnectTimer: number | undefined
  let reconnectDelay = CONNECTION_RECONNECT_INITIAL_MS
  let stopped = false
  let leaderTimer: number | undefined
  let isLeader = false
  const sharedMode = typeof BroadcastChannel !== 'undefined' && typeof window.localStorage !== 'undefined'
  const channel = sharedMode ? new BroadcastChannel(`asr-feed-${localNode}`) : undefined
  const tabId = `${Date.now()}-${Math.random().toString(36).slice(2)}`
  const leaderKey = `asrFeedLeader.${localNode}`

  const resetReconnectDelay = () => {
    reconnectDelay = CONNECTION_RECONNECT_INITIAL_MS
  }

  const closeSource = () => {
    source?.close()
    source = undefined
  }

  const scheduleReconnect = () => {
    if (stopped || !isLeader || reconnectTimer !== undefined) return
    closeSource()
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = undefined
      connect()
    }, reconnectDelay + Math.floor(Math.random() * 750))
    reconnectDelay = Math.min(reconnectDelay * 2, CONNECTION_RECONNECT_MAX_MS)
  }

  const deliver = (eventName: string, rawData: string, share = false) => {
    if (share) channel?.postMessage({ eventName, rawData })
    if (eventName === 'nodes') {
      resetReconnectDelay()
      const next = preserveSnapshotTimes(
        snapshot,
        buildSnapshot(JSON.parse(rawData) as FeedPayload, bridgeNodes, bridgeAliases),
      )
      snapshot = next
      onSnapshot(next)
    } else if (eventName === 'nodetimes') {
      resetReconnectDelay()
      snapshot = patchSnapshotTimes(snapshot, JSON.parse(rawData) as FeedPayload)
      onSnapshot(snapshot)
    } else if (eventName === 'connection') {
      resetReconnectDelay()
      const data = JSON.parse(rawData) as { status?: string }
      if (data.status) onMessage(htmlToMessageText(data.status))
    } else if (eventName === 'errMsg') {
      const data = JSON.parse(rawData) as { status?: string }
      if (data.status) onMessage(`ERROR: ${htmlToMessageText(data.status)}`)
    }
  }

  if (channel) {
    channel.onmessage = (event: MessageEvent<{ eventName?: string; rawData?: string }>) => {
      if (event.data?.eventName && typeof event.data.rawData === 'string') {
        deliver(event.data.eventName, event.data.rawData)
      }
    }
  }

  const connect = () => {
    if (stopped) return

    const nextSource = new EventSource(`${asrPath('astapi/server.php')}?nodes=${encodeURIComponent(localNode)}`)
    source = nextSource

    nextSource.addEventListener('nodes', (event) => {
      deliver('nodes', (event as MessageEvent).data, sharedMode)
    })

    nextSource.addEventListener('nodetimes', (event) => {
      deliver('nodetimes', (event as MessageEvent).data, sharedMode)
    })

    nextSource.addEventListener('connection', (event) => {
      deliver('connection', (event as MessageEvent).data, sharedMode)
    })

    nextSource.addEventListener('errMsg', (event) => {
      deliver('errMsg', (event as MessageEvent).data, sharedMode)
    })

    nextSource.onerror = scheduleReconnect
  }

  const releaseLease = () => {
    if (!sharedMode) return
    try {
      const lease = JSON.parse(window.localStorage.getItem(leaderKey) || '{}') as { id?: string }
      if (lease.id === tabId) window.localStorage.removeItem(leaderKey)
    } catch {
      // Ignore local storage cleanup failures.
    }
  }

  const checkLeadership = () => {
    if (!sharedMode || stopped) return
    try {
      const now = Date.now()
      const lease = JSON.parse(window.localStorage.getItem(leaderKey) || '{}') as { id?: string; expires?: number }
      const available = !lease.id || Number(lease.expires || 0) < now || lease.id === tabId
      if (available) {
        window.localStorage.setItem(leaderKey, JSON.stringify({ id: tabId, expires: now + 3500 }))
      }
      const confirmed = JSON.parse(window.localStorage.getItem(leaderKey) || '{}') as { id?: string }
      if (confirmed.id === tabId) {
        if (!isLeader) {
          isLeader = true
          connect()
        }
      } else if (isLeader) {
        isLeader = false
        if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
        reconnectTimer = undefined
        closeSource()
      }
    } catch {
      if (!isLeader) {
        isLeader = true
        connect()
      }
    }
  }

  const releaseForPageExit = () => {
    if (!sharedMode) return
    isLeader = false
    if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
    reconnectTimer = undefined
    closeSource()
    releaseLease()
  }

  const resumeAfterPageRestore = () => {
    if (!stopped) checkLeadership()
  }

  if (sharedMode) {
    checkLeadership()
    leaderTimer = window.setInterval(checkLeadership, 1000)
    window.addEventListener('pagehide', releaseForPageExit)
    window.addEventListener('pageshow', resumeAfterPageRestore)
  } else {
    isLeader = true
    connect()
  }

  return () => {
    stopped = true
    if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
    if (leaderTimer !== undefined) window.clearInterval(leaderTimer)
    window.removeEventListener('pagehide', releaseForPageExit)
    window.removeEventListener('pageshow', resumeAfterPageRestore)
    releaseLease()
    channel?.close()
    closeSource()
  }
}

export async function manageFavorite(args: {
  operation: 'preview-import' | 'import' | 'update-description' | 'reset-description' | 'set-color' | 'reset-appearance' | 'reorder' | 'reset-order' | 'reset-favorite' | 'preview-upstream-order' | 'import-upstream-order' | 'preview-export-upstream-order' | 'export-upstream-order'
  favsfile: string
  node?: string
  value?: string
}) {
  const response = await fetch(ASR_API + '?action=favorite-manage', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      action: 'favorite-manage',
      operation: args.operation,
      favsfile: args.favsfile,
      node: args.node || '',
      value: args.value || '',
    }).toString(),
  })
  const payload = await response.json() as { ok?: boolean; error?: string; [key: string]: unknown }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Favorites operation failed.')
  return payload
}

export async function fetchCpuTemp() {
  const response = await fetch(`${ASR_API}?action=cpu-temp`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = (await response.json()) as { ok?: boolean; error?: string; value?: string; bgColor?: string }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `CPU temperature request failed (${response.status}).`)
  }
  if (!payload.value) throw new Error('CPU temperature response was incomplete.')
  return {
    value: payload.value,
    bgColor: payload.bgColor || '#59461c',
  }
}

export async function fetchFavorites(favsfile = ''): Promise<FavoritesPayload> {
  const url = new URL(ASR_API, window.location.origin)
  url.searchParams.set('action', 'favorites')
  if (favsfile) url.searchParams.set('favsfile', favsfile)

  const response = await fetch(url.toString(), {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const body = await response.text()
  let payload: FavoritesPayload & { ok?: boolean; error?: string }
  try {
    payload = JSON.parse(body) as FavoritesPayload & { ok?: boolean; error?: string }
  } catch {
    throw new Error(`Favorites request failed (${response.status}). Check node storage and the shared AllScan database.`)
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `Favorites request failed (${response.status}).`)
  }
  return {
    rows: payload.rows || [],
    files: payload.files || [],
    selectedFile: payload.selectedFile || '',
    fileExists: payload.fileExists,
    fileReadable: payload.fileReadable,
    filePath: payload.filePath,
    fileBytes: payload.fileBytes,
  }
}

export async function inspectFavoritesFiles(): Promise<{ files: Array<{ path: string; exists: boolean; symlink: boolean; readable: boolean; bytes: number | null; recoverable?: boolean; entryCount?: number; modified?: string }> }> {
  const response = await fetch(`${ASR_API}?action=favorites-diagnostics`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = await response.json() as { ok?: boolean; error?: string; files: Array<{ path: string; exists: boolean; symlink: boolean; readable: boolean; bytes: number | null; recoverable?: boolean; entryCount?: number; modified?: string }> }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Favorites diagnostics unavailable.')
  return payload
}

export async function recoverFavoritesFile(args: { operation: 'preview-recovery' | 'restore-backup'; favsfile: string; source: string; token?: string }): Promise<{ token?: string; changed?: boolean; backup?: string; target?: string; bytes?: number; existingBytes?: number; modified?: string; entryCount?: number; entries?: Array<{ section: string; label: string; command: string }> }> {
  const response = await fetch(`${ASR_API}?action=favorites-recovery`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'favorites-recovery' },
    body: new URLSearchParams({ action: 'favorites-recovery', ...args, token: args.token || '' }).toString(),
  })
  const payload = await response.json() as { ok?: boolean; error?: string; token?: string; changed?: boolean; backup?: string; target?: string; bytes?: number; existingBytes?: number; modified?: string; entryCount?: number; entries?: Array<{ section: string; label: string; command: string }> }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Favorites recovery failed.')
  return payload
}

export async function editFavoritesFile(favsfile: string, content: string, expectedHash: string): Promise<{ backup?: string; changed?: boolean }> {
  const response = await fetch(`${ASR_API}?action=favorites-edit`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ action: 'favorites-edit', favsfile, content, expectedHash }).toString(),
  })
  const payload = await response.json() as { ok?: boolean; error?: string; backup?: string; changed?: boolean }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Favorites edit failed.')
  return payload
}

export async function viewFavoritesFile(favsfile: string): Promise<{ name: string; path: string; content: string; hash: string }> {
  const response = await fetch(`${ASR_API}?action=favorites-view&favsfile=${encodeURIComponent(favsfile)}`, { credentials: 'same-origin', cache: 'no-store' })
  const payload = await response.json() as { ok?: boolean; error?: string; name: string; path: string; content: string; hash: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Favorites file is not accessible.')
  return payload
}

export async function fetchCustomCommands(): Promise<CustomCommandsPayload> {
  const response = await fetch(`${ASR_API}?action=custom-commands`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const payload = await response.json() as CustomCommandsPayload & { ok?: boolean; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Custom commands could not be loaded.')
  return {
    enabled: Boolean(payload.enabled),
    commands: Array.isArray(payload.commands) ? payload.commands : [],
  }
}

export async function saveCustomCommands(
  commands: CustomCommand[],
  enabled: boolean,
): Promise<CustomCommandsPayload> {
  const response = await fetch(`${ASR_API}?action=custom-commands-save`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      'X-ASR-Requested-With': 'custom-command-control',
    },
    body: new URLSearchParams({
      action: 'custom-commands-save',
      commands: JSON.stringify(commands.map(({ label, command }) => ({ label, command }))),
      enabled: enabled ? '1' : '0',
    }).toString(),
  })
  const payload = await response.json() as CustomCommandsPayload & { ok?: boolean; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Custom commands could not be saved.')
  return {
    enabled: Boolean(payload.enabled),
    commands: Array.isArray(payload.commands) ? payload.commands : [],
  }
}

export type DropClientEntry = {
  label: string
  channel: string
  callerId?: string
  ip?: string
}

export type DiagnosticsReport = {
  report: string
}

export async function fetchDiagnosticsReport(): Promise<DiagnosticsReport> {
  const response = await fetch(`${ASR_API}?action=diagnostics-report`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })

  const payload = (await response.json()) as DiagnosticsReport & { ok?: boolean; error?: string }
  if (!response.ok || !payload.ok) throw new Error(payload.error || 'Diagnostics report could not be generated.')
  return {
    report: payload.report || '',
  }
}

export async function fetchDropClients() {
  const response = await fetch(`${ASR_API}?action=drop-clients`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })

  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    clients?: DropClientEntry[]
  }

  if (!payload.ok) throw new Error(payload.error || 'Could not load clients.')
  return payload.clients || []
}

export async function dropClientChannel(channel: string) {
  const body = new URLSearchParams({ channel })
  const response = await fetch(`${ASR_API}?action=drop-client`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  })

  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    message?: string
  }

  if (!payload.ok) throw new Error(payload.error || 'Drop failed.')
  return payload.message || `Drop command sent for ${channel}.`
}

function rawBridgeRole(entry?: BridgeEntry): 'idle' | 'source' | 'relay' {
  if (!entry) return 'idle'
  const role = String(entry.role || entry.state || 'idle').toLowerCase()
  if (role === 'tx' || role === 'transmit' || role === 'source' || role === 'source/tx' || role === 'tx active') {
    return 'source'
  }
  if (role === 'relay' || role === 'rx') return 'relay'
  return 'idle'
}

function mapBridgeStatus(entry?: BridgeEntry): 'Idle' | 'Source/TX' | 'Relay' {
  const role = rawBridgeRole(entry)
  if (role === 'source') return 'Source/TX'
  if (role === 'relay') return 'Relay'
  return 'Idle'
}

function markBridgeRelay(entry: BridgeEntry | undefined, peer: BridgeEntry | undefined) {
  if (!entry) return
  entry.active = true
  entry.role = 'relay'
  entry.state = 'Relay'
  if (!Number(entry.active_start_epoch || 0)) {
    entry.active_start_epoch = Number(peer?.active_start_epoch || 0) || Math.floor(Date.now() / 1000)
  }
}

function normalizeBridgeRoles(bridge: BridgeLiveResponse): BridgeLiveResponse {
  if (!bridge.dmr || !bridge.zello) return bridge

  const next: BridgeLiveResponse = {
    ...bridge,
    dmr: { ...bridge.dmr },
    ysf: bridge.ysf ? { ...bridge.ysf } : bridge.ysf,
    zello: { ...bridge.zello },
  }
  const dmrRole = rawBridgeRole(next.dmr)
  const zelloRole = rawBridgeRole(next.zello)

  if (dmrRole === 'source') markBridgeRelay(next.zello, next.dmr)
  if (zelloRole === 'source') markBridgeRelay(next.dmr, next.zello)

  return next
}

function cleanBridgeCaller(value: string | undefined, config: RuntimeConfig) {
  let caller = String(value || '')
  if (config.node) {
    caller = caller
      .replace(new RegExp(`\\s*\\|\\s*Node\\s*${config.node}\\b`, 'gi'), '')
      .replace(new RegExp(`\\s+Node\\s*${config.node}\\b`, 'gi'), '')
  }
  return caller.trim()
}

export function bridgeModeLabel(mode: string) {
  const normalized = String(mode || 'unknown').toLowerCase()
  const labels: Record<string, string> = {
    dmr: 'DMR',
    ysf: 'YSF',
    zello: 'Zello',
    beacon: 'Beacon',
    p25: 'P25',
    nxdn: 'NXDN',
    m17: 'M17',
    dstar: 'D-Star',
    unknown: 'Other',
  }
  return labels[normalized] || normalized.toUpperCase()
}

export function normalizedBridgeMode(mode: string | undefined, id: string) {
  const candidate = String(mode || id || 'unknown').toLowerCase()
  const compact = candidate.replace(/[^a-z0-9]/g, '')
  const known = ['dmr', 'ysf', 'zello', 'p25', 'm17', 'nxdn', 'dstar']
    .find((value) => compact.startsWith(value))
  return known || candidate.match(/^([a-z][a-z0-9]*)(?:[_-]|$)/)?.[1] || 'unknown'
}

export type FastActivityFeeds = { standard: boolean; ysfNet: boolean; nextMode: boolean; zello: boolean }

// Each fast feed exists only to speed up one kind of bridge card. Polling a
// feed with no matching bridge only adds Apache access-log lines, which filled
// the 32 MiB log tmpfs on ASL3 Pi images (#562). Matching is deliberately
// broad: an unneeded poll is harmless, a missing one would slow a card.
export function fastActivityFeeds(bridges: Pick<RuntimeBridgeConfig, 'id' | 'mode' | 'cardType'>[]): FastActivityFeeds {
  const feeds: FastActivityFeeds = { standard: false, ysfNet: false, nextMode: false, zello: false }
  const netCardTypes: Array<BridgeCardType | undefined> = ['dmr_net', 'ysf_net', 'p25_net', 'nxdn_net', 'm17_net']
  for (const bridge of bridges) {
    const mode = normalizedBridgeMode(bridge.mode, bridge.id)
    if (!netCardTypes.includes(bridge.cardType)) feeds.standard = true
    if (mode === 'ysf' || bridge.cardType === 'ysf_net') feeds.ysfNet = true
    if (mode === 'p25' || mode === 'nxdn' || bridge.cardType === 'p25_net' || bridge.cardType === 'nxdn_net') feeds.nextMode = true
    if (mode === 'zello' || normalizedBridgeMode(undefined, bridge.id) === 'zello') feeds.zello = true
  }
  return feeds
}

type BridgeCountCard = Pick<BridgeCardView, 'mode' | 'connectedClientCount'> & Partial<Pick<
  BridgeCardView,
  'cardType' | 'controlLinked' | 'digitalLinked' | 'allstarLinked' | 'currentDestination'
>>

function connectedNetBridgeLinkCount(card: BridgeCountCard) {
  if (!card.cardType || card.cardType === 'standard') return 0
  if (card.controlLinked === true) return 1
  // P25/NXDN Gateway MQTT can confirm target selection but not remote UDP
  // reachability. Count the operator-selected Net Bridge transport only when
  // that canonical target and its AllStar side are both present, while the
  // card itself continues to label reachability as unverified.
  if ((card.cardType === 'p25_net' || card.cardType === 'nxdn_net')
    && card.allstarLinked === true
    && String(card.currentDestination || '').trim() !== '') return 1
  return 0
}

export function summarizeBridgeClientCounts(cards: BridgeCountCard[]) {
  const counts = new Map<string, number>()
  cards.forEach((card) => {
    const clientCount = Number.isFinite(card.connectedClientCount)
      ? Math.max(0, Math.floor(card.connectedClientCount))
      : 0
    const count = clientCount + connectedNetBridgeLinkCount(card)
    if (count === 0) return
    counts.set(card.mode, (counts.get(card.mode) || 0) + count)
  })
  return Array.from(counts, ([mode, count]) => ({ mode, label: bridgeModeLabel(mode), count }))
}

export function summarizeConnectionTotal(
  directCount: number,
  adjacentCount: number,
  cards: BridgeCountCard[],
) {
  // A linked Net Bridge's dedicated AllStar transport is already present in
  // directCount. Reclassify that one direct link into its digital-mode bucket
  // instead of adding a second connection to the overall total.
  const netBridgeLinks = cards.reduce(
    (total, card) => total + connectedNetBridgeLinkCount(card),
    0,
  )
  const asl = Math.max(0, Math.floor(Number(directCount) || 0) - netBridgeLinks)
  const adjacent = Math.max(0, Math.floor(Number(adjacentCount) || 0))
  const bridgeCounts = summarizeBridgeClientCounts(cards)
  return {
    total: asl + adjacent + bridgeCounts.reduce((total, item) => total + item.count, 0),
    parts: [
      `${asl} ASL`,
      ...bridgeCounts.map((item) => `${item.count} ${item.label}`),
      `${adjacent} adjacent`,
    ],
  }
}

export function resolveBridgeLastCaller(
  entry: BridgeEntry | undefined,
  status: 'Idle' | 'Source/TX' | 'Relay',
  config: RuntimeConfig,
) {
  if (!entry) return '-'
  if (status !== 'Source/TX') return '-'

  const caller = [entry.current_user, entry.caller]
    .map((value) => String(value || '').trim())
    .find((value) => value && value !== '-')

  return cleanBridgeCaller(caller, config).toUpperCase() || '-'
}

export function bridgeCardShowsClientDetails(cardType: BridgeCardView['cardType']) {
  return cardType === 'standard'
}

export function netBridgeTalkerDestinationLabel(
  cardType: BridgeCardView['cardType'],
  destination: string,
) {
  const value = String(destination || '').trim()
  if (!value || value === '-') return ''
  if (cardType === 'p25_net') {
    return /^talkgroup\s+/i.test(value) ? value : `Talkgroup ${value}`
  }
  return value
}

function bridgeTalkerNodeLabel(card: BridgeCardView) {
  if (card.node === '1999' || card.cardType !== 'standard') return 'Net Bridge'
  return String(card.node || card.title || 'Digital Bridge').trim()
}

function bridgeTalkerDescription(card: BridgeCardView) {
  return netBridgeTalkerDestinationLabel(
    card.cardType,
    card.currentDestinationLabel || card.currentDestination || card.reflector || card.title,
  ) || card.title
}

function bridgeTalkerEntry(
  card: BridgeCardView,
  callsign: string,
  startedEpoch: number,
  eventEpoch: number,
  duration: number,
): TalkerFeedEntry | null {
  // Bridge identities are callsigns; the ASR server stores them upper-case,
  // so live bridge rows must match (Zello reports e.g. "Kn4ewt", #308).
  const identity = String(callsign || '').trim().toUpperCase()
  if (!identity || identity === '-') return null
  // Private AllStar transport numbers are not digital caller identities.
  // Do not render them as talkers when a bridge status feed lacks a callsign.
  if ((card.node === '1001' || card.node === '1999') && (identity === '1001' || identity === '1999')) return null
  return {
    node: bridgeTalkerNodeLabel(card),
    info: identity,
    description: bridgeTalkerDescription(card),
    location: String(card.talkerLocations?.[identity] || '').trim(),
    source: bridgeModeLabel(card.mode),
    duration: String(Math.max(0, Math.floor(Number(duration) || 0))),
    eventEpoch: Math.max(0, Number(eventEpoch) || 0),
    startedEpoch: Math.max(0, Number(startedEpoch) || 0),
  }
}

/**
 * Promote structured digital-bridge activity into the main Talkers feed.
 * Some bridge-only nodes do not emit an AllStar transport row, so relying on
 * Connection Status alone leaves a valid DMR/YSF/etc. callsign invisible.
 */
// One transmission can arrive twice: from the ASR server's talker history
// (e.g. KN4EWT / ZELLO) and from live bridge activity (e.g. Kn4ewt / Zello).
// Compare identity and source case-insensitively so it shows once (#308).
export function sameTalkerTransmission(left: TalkerFeedEntry, right: TalkerFeedEntry) {
  // For native-owned M17 events, correlate the actual ingress interval,
  // not a guessed callsign or a three-second time bucket. Preserve re-keys.
  if ((hasNativeTalkerAuthority(left) && left.source === 'M17')
      || (hasNativeTalkerAuthority(right) && right.source === 'M17')) {
    return left.source === 'M17' && right.source === 'M17'
      && left.node === right.node && left.startedEpoch > 0
      && left.startedEpoch === right.startedEpoch
  }
  return String(left.info || '').trim().toUpperCase() === String(right.info || '').trim().toUpperCase()
    && String(left.source || '').trim().toUpperCase() === String(right.source || '').trim().toUpperCase()
    && Math.abs(left.eventEpoch - right.eventEpoch) <= 3
}

export function uniqueTalkerHistory(active: TalkerFeedEntry | null, history: TalkerFeedEntry[]) {
  const authoritative = history.filter(hasNativeTalkerAuthority)
  const resolved = history.filter((entry) => hasNativeTalkerAuthority(entry)
    || !authoritative.some((candidate) => sameTalkerTransmission(candidate, entry)))
  return resolved.filter((entry, index, entries) => {
    if (active && sameTalkerTransmission(active, entry)) return false
    return entries.findIndex((candidate) => sameTalkerTransmission(candidate, entry)) === index
  })
}

/** A confirmed digital source owns the transmission, not its AllStar relay. */
export function selectCurrentTalker(allstar: TalkerFeedEntry | null, digital: TalkerFeedEntry | null) {
  if (!digital) return allstar
  if (!allstar) return digital
  if (hasNativeTalkerAuthority(allstar)) return allstar
  const source = String(allstar.source || '').trim().toUpperCase()
  // The bridge feed contains only Source/TX, never outgoing relay rows.
  // Do not let a transport-side sample displace a verified digital caller.
  const digitalSource = String(digital.source || '').trim().toUpperCase()
  // Both feeds can describe the same incoming over. Preserve ASR metadata
  // instead of replacing the bridge description with its destination label.
  // Scope strictly to the same caller, protocol, node and positive start;
  // never borrow metadata from a relay, a different caller or a re-key.
  if (source && source !== 'ALLSTAR' && source === digitalSource
      && allstar.node === digital.node
      && String(allstar.info || '').trim() !== ''
      && String(allstar.info || '').trim().toUpperCase() === String(digital.info || '').trim().toUpperCase()
      && allstar.startedEpoch > 0 && allstar.startedEpoch === digital.startedEpoch) {
    return {
      ...digital,
      description: allstar.description || digital.description,
      location: allstar.location || digital.location,
    }
  }
  if (source === 'ALLSTAR' || source === '' || source === digitalSource) return digital
  return allstar
}

export function bridgeTalkerFeed(cards: BridgeCardView[]) {
  const active = cards
    .filter((card) => card.status === 'Source/TX')
    .map((card) => bridgeTalkerEntry(
      card,
      card.lastCaller || card.lastTransmitter,
      card.activeStartEpoch || card.lastTxEpoch,
      card.lastTxEpoch || card.activeStartEpoch,
      0,
    ))
    .filter((entry): entry is TalkerFeedEntry => entry !== null)
    .sort((left, right) => (right.startedEpoch || right.eventEpoch) - (left.startedEpoch || left.eventEpoch))

  const recent = cards.flatMap((card) => card.recentTalkers
    .map((talker) => bridgeTalkerEntry(
      card,
      talker.callsign,
      talker.startEpoch,
      talker.eventEpoch,
      talker.duration,
    ))
    .filter((entry): entry is TalkerFeedEntry => entry !== null))
    .sort((left, right) => right.eventEpoch - left.eventEpoch)

  const currentTalker = active[0] || null
  const recentTalkers = recent.filter((entry, index, entries) => {
    if (currentTalker
      && String(entry.info).toUpperCase() === String(currentTalker.info).toUpperCase()
      && Math.abs(entry.eventEpoch - currentTalker.eventEpoch) <= 3) return false
    return entries.findIndex((candidate) => sameTalkerTransmission(candidate, entry)) === index
  })

  return { currentTalker, recentTalkers }
}

export function bridgeCardWarningText(
  warning: string,
) {
  const normalized = String(warning || '').trim()
  return normalized && normalized !== '-' ? normalized : '-'
}

type BridgeClientMode = string

export function relativeBridgeTime(epoch: number) {
  if (!epoch) return ''
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - epoch))
  if (diff < 60) return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  return `${Math.floor(diff / 86400)}d ago`
}

function bridgeClientEpoch(record: Record<string, unknown>) {
  // Connection keepalives/LastHeardTime are not transmit evidence.
  // Only explicit TX/talker timestamps may drive the Connected Clients Last TX label.
  const value = record.last_tx_epoch || record.tx_epoch || record.last_talk_epoch
  return Number(value || 0) || 0
}

function bridgeClientName(record: Record<string, unknown>) {
  return String(record.callsign || record.call || record.station || record.username || record.name || record.current_user || record.display_name || record.displayName || record.user || '-').trim() || '-'
}

function formatBridgeDetailRows(value: unknown, fallback: string, mode: BridgeClientMode): BridgeDetailItem[] {
  if (!Array.isArray(value) || value.length === 0) {
    return [{ key: `${mode}-empty`, label: fallback, meta: '', empty: true }]
  }

  const rows = value
    .map((item) => typeof item === 'string'
        ? { name: item }
        : item && typeof item === 'object'
          ? item as Record<string, unknown>
          : null)
    .filter((record): record is Record<string, unknown> => Boolean(record))
    .sort((left, right) => {
      const leftEpoch = bridgeClientEpoch(left)
      const rightEpoch = bridgeClientEpoch(right)
      if (leftEpoch && rightEpoch && leftEpoch !== rightEpoch) return rightEpoch - leftEpoch
      if (leftEpoch && !rightEpoch) return -1
      if (!leftEpoch && rightEpoch) return 1
      return bridgeClientName(left).localeCompare(bridgeClientName(right), undefined, { sensitivity: 'base' })
    })
    .map((record, index) => {
      const user = bridgeClientName(record)
      const id = String(record.dmrid || record.dmr_id || record.id || '').trim()
      const label = mode === 'dmr' && id ? `${user} · ${id}` : user
      const age = relativeBridgeTime(bridgeClientEpoch(record))
      const rawConnectionTimeSource = record.connection_time_source
      const connectionTimeSource: 'native' | 'observed' | undefined =
        rawConnectionTimeSource === 'native' || rawConnectionTimeSource === 'observed'
          ? rawConnectionTimeSource
          : undefined
      return {
        key: `${mode}-${label}-${id || index}`,
        label: mode === 'dmr' ? user.replace(/\s+[A-Z]$/i, '').trim() : label,
        meta: age ? `Last TX ${age}` : 'No recent TX',
        connectedSince: connectionTimeSource ? Number(record.connected_since_epoch) || undefined : undefined,
        connectionTimeSource,
        clientId: mode === 'dmr' && /^\d{1,9}$/.test(id) ? id : undefined,
      }
    })

  return rows.length
    ? rows
    : [{ key: `${mode}-empty`, label: fallback, meta: '', empty: true }]
}

const BRIDGE_LAST_TALKER_MAX_AGE = 60 * 60
// Match the collector and API retention contract exactly.
const BRIDGE_RECENT_ACTIVITY_MAX_AGE = 24 * 60 * 60
// Same hour as Last Talker, and the same limit as the API. Older talkers are
// still in Recent Activity.
const ZELLO_RECENT_TALKERS_MAX_AGE = BRIDGE_LAST_TALKER_MAX_AGE

function zelloRecentTalkerEpoch(item: Record<string, unknown>) {
  return Number(
    item.last_tx_epoch ||
      item.tx_epoch ||
      item.last_talk_epoch ||
      0,
  )
}

function zelloRecentTalkerName(item: Record<string, unknown>) {
  return String(item.name || item.callsign || item.username || item.user || '').trim().toUpperCase()
}

function liveZelloRecentTalkers(entry?: BridgeEntry) {
  const now = Date.now() / 1000
  return (entry?.recent_users || [])
    .filter((item) => {
      const epoch = zelloRecentTalkerEpoch(item)
      return epoch > 0 && now - epoch <= ZELLO_RECENT_TALKERS_MAX_AGE
    })
    .filter((item) => Boolean(zelloRecentTalkerName(item)))
    .map((item) => ({ ...item, name: zelloRecentTalkerName(item), callsign: zelloRecentTalkerName(item) }))
}

function formatBridgeRecentRows(entry: BridgeEntry | undefined, mode: string): BridgeDetailItem[] {
  const now = Date.now() / 1000
  const normalizedMode = normalizedBridgeMode(mode, mode)
  const cleanIdentity = (value: unknown) => {
    const identity = String(value || '').trim().toUpperCase()
    // M17 modules/SSIDs are transport detail, while hyphens in every other
    // protocol's identity are significant and must be preserved verbatim.
    return normalizedMode === 'm17'
      ? identity.replace(/\s+(?:[0-9]{1,2}|[A-Z])$/, '').replace(/-(?:[0-9]{1,2}|[A-Z])$/, '')
      : identity
  }
  const rows: (BridgeDetailItem & { epoch: number })[] = []
  for (const [records, kind] of [
    [entry?.tx_events, 'TX'], [entry?.client_events, 'CLIENT'],
  ] as const) {
    if (!Array.isArray(records)) continue
    records.forEach((record, index) => {
      const epoch = Number(record.epoch || 0)
      if (!(epoch > 0 && now - epoch <= BRIDGE_RECENT_ACTIVITY_MAX_AGE)) return
      const identity = cleanIdentity(bridgeClientName(record))
      const label = identity === '-' && record.identity_available === false ? 'Unidentified talker' : identity
      if (!label || label === '-') return
      const event = String(record.event || '').toLowerCase()
      // Recent Activity labels (#134): CONN = connected, DISC = disconnected, TX = transmitted.
      const action = kind === 'CLIENT' ? (event === 'connect' ? 'CONN' : event === 'disconnect' ? 'DISC' : '') : 'TX'
      if (!action) return
      if (kind === 'TX' && String(record.direction || '').toLowerCase() !== 'incoming') return
      const sourceProtocol = normalizedBridgeMode(String(record.source_protocol || ''), '')
      if (kind === 'TX' && sourceProtocol !== 'unknown' && sourceProtocol !== normalizedMode) return
      const duration = Number(record.duration_seconds)
      // DMR network registration produces spurious 0.1s voice frames.
      if (kind === 'TX' && (!Number.isFinite(duration) || duration < (normalizedMode === 'dmr' ? 1 : Number.EPSILON))) return
      // Recent Activity keeps 24 hours at most (every card), so a clock time is enough and the line never wraps.
      const time = new Date(epoch * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
      rows.push({ key: `${mode}-${action}-${label}-${epoch}-${index}`, label,
        meta: [action, time, kind === 'TX' ? `${Math.round(duration)}s` : ''].filter(Boolean).join(' · '),
        activityType: action, activityTime: time, activityDuration: kind === 'TX' ? `${Math.round(duration)}s` : undefined, epoch })
    })
  }
  rows.sort((a, b) => b.epoch - a.epoch)
  // A feed that is not running is why connect/disconnect rows never appear; say so in plain English.
  const feedNotice = typeof entry?.client_feed_notice === 'string' ? entry.client_feed_notice.trim().slice(0, 160) : ''
  if (feedNotice) {
    const notice: BridgeDetailItem = { key: `${mode}-feed-notice`, label: feedNotice, meta: '', empty: true }
    if (!rows.length) return [{ key: `${mode}-recent-empty`, label: `No recent ${bridgeModeLabel(mode)} activity`, meta: '', empty: true }, notice]
    return [...rows.sort((a, b) => b.epoch - a.epoch).slice(0, 100).map(({ key, label, meta, activityType, activityTime, activityDuration }) => ({ key, label, meta, activityType, activityTime, activityDuration })), notice]
  }
  if (!rows.length) return [{ key: `${mode}-recent-empty`, label: `No recent ${bridgeModeLabel(mode)} activity`, meta: '', empty: true }]
  return rows.slice(0, 100).map(({ key, label, meta, activityType, activityTime, activityDuration }) => ({ key, label, meta, activityType, activityTime, activityDuration }))
}

export function safeAudioMeterLevel(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 0
  return Math.max(0, Math.min(1, value))
}

export async function fetchBridgeCards(
  config: RuntimeConfig,
  signal?: AbortSignal,
): Promise<BridgeCardsSnapshot> {
  const response = await fetch(`${ASR_API}?action=bridge-status`, { credentials: 'same-origin', cache: 'no-store', signal })
  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    bridge?: BridgeLiveResponse
    clients?: ConnectedClientsResponse
    clientCounts?: Record<string, number>
    clientMeta?: Record<string, { kind?: string; mode?: string }>
    controls?: BridgeControlResponse
  }
  if (response.ok === false || payload.ok === false) throw new Error(payload.error || 'Bridge status could not be loaded.')
  const rawBridge = payload.bridge || {}
  const bridge = normalizeBridgeRoles(rawBridge)
  const clients = payload.clients || {}
  const clientCounts = payload.clientCounts || {}
  const clientMeta = payload.clientMeta || {}
  const controls = payload.controls || {}

  const cards = config.bridges.map((bridgeConfig): BridgeCardView => {
    const entryValue = bridge[bridgeConfig.id]
    const entry = entryValue && typeof entryValue === 'object' && !Array.isArray(entryValue)
      ? entryValue as BridgeEntry
      : undefined
    const cachedDetailRows = clients[bridgeConfig.id] || []
    const zelloTalkers = bridgeConfig.id === 'zello' ? liveZelloRecentTalkers(bridge.zello) : []
    const detailRows = bridgeConfig.id === 'zello' ? zelloTalkers : cachedDetailRows
    const detailAvailable = normalizedBridgeMode(bridgeConfig.mode, bridgeConfig.id) !== 'beacon' || entry?.roster_authoritative === true
    const detailKind = String(clientMeta[bridgeConfig.id]?.kind || '')
    const detailTitle = bridgeConfig.id === 'zello' || detailKind === 'recent'
      ? 'Recent Talkers'
      : detailKind === 'current' ? 'Connected Clients' : bridgeConfig.detailTitle
    const status = mapBridgeStatus(entry)
    const mode = normalizedBridgeMode(bridgeConfig.mode, bridgeConfig.id)
    const control = controls[bridgeConfig.id] || {}
    const supportedNetCardTypes: BridgeCardType[] = ['dmr_net', 'ysf_net', 'p25_net', 'nxdn_net', 'm17_net']
    const cardType: BridgeCardType = supportedNetCardTypes.includes(bridgeConfig.cardType as BridgeCardType)
      ? bridgeConfig.cardType as BridgeCardType
      : 'standard'
    const currentDestination = String(mode === 'beacon' ? entry?.room_name || '' : control.currentDestination || control.currentTg || '')
    const rawLastTxEpoch = Number(entry?.last_source_epoch || 0)
    const lastTalkerIsFresh = rawLastTxEpoch > 0 && Date.now() / 1000 - rawLastTxEpoch <= BRIDGE_LAST_TALKER_MAX_AGE
    return {
      id: bridgeConfig.id,
      mode,
      node: bridgeConfig.node,
      title: bridgeProtocolCardTitle(bridgeConfig),
      cardType,
      status,
      lastCaller: resolveBridgeLastCaller(entry, status, config),
      talkerLocations: entry?.talker_locations,
      warning: entry?.warning || '-',
      healthSeverity: entry?.health_severity || null,
      healthIssues: Array.isArray(entry?.health_issues)
        ? entry.health_issues.map(String)
        : (entry?.warning && entry.warning !== '-' ? [String(entry.warning)] : []),
      repairAvailable: entry?.repair_available === true,
      currentTg: String(control.currentTg || control.currentDestination || ''),
      currentDestination,
      currentDestinationLabel: String(control.currentDestinationLabel || currentDestination),
      controlLinked: control.linked === true,
      digitalLinked: control.digitalLinked === true,
      allstarLinked: control.allstarLinked === true,
      manualDisconnect: control.manualDisconnect ?? bridgeConfig.manualDisconnect,
      standardLinkControl: control.standardLinkControl === true,
      beaconControlReady: entry?.beacon_control_ready === true,
      beaconHeld: entry?.beacon_held ?? null,
      beaconModeration: entry?.beacon_moderation ?? null,
      beaconGainIn: entry?.beacon_gain_in ?? null,
      beaconGainOut: entry?.beacon_gain_out ?? null,
      detailTitle,
      detailRows: formatBridgeDetailRows(
        detailRows,
        !detailAvailable ? 'Unavailable' : 'None',
        mode,
      ),
      detailCount: detailRows.length,
      detailAvailable,
      connectedClientCount: Number.isFinite(Number(clientCounts[bridgeConfig.id]))
        ? Math.max(0, Math.floor(Number(clientCounts[bridgeConfig.id])))
        : 0,
      runtimeOnline: typeof entry?.online === 'boolean' ? entry.online : null,
      reflector: String(entry?.reflector || '').trim(),
      module: String(entry?.module || '').trim(),
      linkProtocol: String(entry?.link_protocol || '').trim(),
      lastTransmitter: lastTalkerIsFresh ? String(entry?.last_source_user || entry?.last_user || '-').trim().toUpperCase() || '-' : '-',
      lastTxEpoch: lastTalkerIsFresh ? rawLastTxEpoch : 0,
      activeStartEpoch: Math.max(0, Number(entry?.active_start_epoch) || 0),
      // Digital-originated transmissions only. "outgoing" is AllStar audio
      // sent out to the digital network, so matching it hid every genuine
      // AllStar talker whenever a bridge was linked (#168).
      relayEventEpochs: (Array.isArray(entry?.tx_events) ? entry.tx_events : [])
        .filter((record) => String(record.direction || "").toLowerCase() === "incoming")
        .map((record) => Math.max(0, Number(record.epoch) || 0))
        .filter((epoch) => epoch > 0),
      // Pick the newest five identified transmissions. Relayed AllStar audio
      // logs callsign-less "outgoing" events on every bridge, which must not
      // push a digital talker out of the Talkers panel (#168).
      recentTalkers: (Array.isArray(entry?.tx_events) ? entry.tx_events : []).map((record) => ({
        callsign: String(record.callsign || '').trim().toUpperCase().slice(0, 20),
        startEpoch: Math.max(0, Number(record.start_epoch) || 0),
        eventEpoch: Math.max(0, Number(record.epoch) || 0),
        duration: Math.max(0, Number(record.duration_seconds) || 0),
      })).filter((record) => Boolean(record.callsign) && record.eventEpoch > 0)
        .sort((left, right) => right.eventEpoch - left.eventEpoch)
        .slice(0, 5),
      recentRows: formatBridgeRecentRows(entry, mode),
      audioMeter: entry?.audio_meter ? {
        inboundPeak: safeAudioMeterLevel(entry.audio_meter.inboundpeak),
        inboundRms: safeAudioMeterLevel(entry.audio_meter.inboundrms),
        outboundPeak: safeAudioMeterLevel(entry.audio_meter.outboundpeak),
        outboundRms: safeAudioMeterLevel(entry.audio_meter.outboundrms),
      } : null,
    }
  })

  // Module-level Last Activity should describe actual bridge traffic, not the
  // collector refresh time. Use the newest persisted TX/client event across every
  // configured bridge so the value is consistent on every layout/device.
  let latestActivityEpoch = 0
  for (const bridgeConfig of config.bridges) {
    // Normalized relay roles can synthesize a start time for display only.
    const value = rawBridge[bridgeConfig.id]
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue
    const entry = value as BridgeEntry
    latestActivityEpoch = Math.max(latestActivityEpoch, bridgeLastActivityEpoch(entry))
  }
  const updatedLabel = latestActivityEpoch > 0
    ? new Date(latestActivityEpoch * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    : '--:--:--'

  return { activityScope: bridgeActivityScope(config), activityEpoch: latestActivityEpoch, updatedLabel, cards }
}

export async function controlBeacon(verb: 'connect' | 'disconnect' | 'kick' | 'bans' | 'gain', fields: Record<string,string> = {}): Promise<{message:string; bans?:string[]}> {
  const response = await fetch(ASR_API + '?action=beacon-control', {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','X-ASR-Requested-With':'beacon-control'},
    body: new URLSearchParams({...fields, bridgeId:'beacon', verb}).toString(),
  })
  const result = await response.json()
  if (!response.ok || result.ok !== true) throw new Error(result.error || 'Beacon control failed.')
  return result
}

export async function setStandardBridgeLink(bridgeId: string, verb: 'connect' | 'disconnect'): Promise<{ message: string }> {
  const response = await fetch(`${ASR_API}?action=standard-bridge-link`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8', 'X-ASR-Requested-With': 'asr-standard-link' },
    body: new URLSearchParams({ bridgeId, verb }).toString(),
  })
  const payload = await response.json() as { ok?: boolean; message?: string; error?: string }
  if (!response.ok || payload.ok !== true) throw new Error(payload.error || 'Standard Bridge link control failed.')
  return { message: payload.message || 'Bridge link updated.' }
}

export async function repairStandardBridge(bridgeId: string): Promise<{ ok: boolean; message: string }> {
  const body = new URLSearchParams({ bridgeId })
  const response = await fetch(`${ASR_API}?action=standard-bridge-repair`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8', 'X-ASR-Requested-With': 'asr-bridge-repair' },
    body: body.toString(),
  })
  const payload = (await response.json()) as { ok?: boolean; message?: string; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'Bridge repair failed.')
  return { ok: true, message: payload.message || 'Bridge repair completed.' }
}

type FastCardActivity = Record<string, { role: 'idle' | 'source' | 'relay'; callsign: string }>

async function fetchFastCardActivity(action: 'fast-standard-activity' | 'fast-ysf-net-activity', errorMessage: string, signal?: AbortSignal): Promise<FastCardActivity> {
  const response = await fetch(`${ASR_API}?action=${action}`, { credentials: 'same-origin', cache: 'no-store', signal })
  if (!response.ok) throw new Error(errorMessage)
  const payload = await response.json() as { cards?: Record<string, { role?: string; callsign?: string }> }
  const cards: Record<string, { role: 'idle' | 'source' | 'relay'; callsign: string }> = {}
  for (const [id, raw] of Object.entries(payload.cards || {})) {
    const role = raw?.role === 'source' || raw?.role === 'relay' ? raw.role : 'idle'
    cards[id] = { role, callsign: String(raw?.callsign || '') }
  }
  return cards
}

export function fetchFastStandardActivity(signal?: AbortSignal): Promise<FastCardActivity> {
  return fetchFastCardActivity('fast-standard-activity', 'Fast standard bridge activity unavailable', signal)
}

export function fetchFastYsfNetActivity(signal?: AbortSignal): Promise<FastCardActivity> {
  return fetchFastCardActivity('fast-ysf-net-activity', 'Fast YSF Net Bridge activity unavailable', signal)
}

export type FastNextModeTalker = {
  callsign: string
  sourceId: number
  startEpoch: number
  eventEpoch: number
  duration: number
}

export type FastNextModeActivity = {
  ready: boolean
  role: 'idle' | 'source' | 'relay'
  callsign: string
  eventEpoch: number
  updatedEpochMs: number
  recentTalkers: FastNextModeTalker[]
}

export async function fetchFastNextModeActivity(signal?: AbortSignal): Promise<Record<string, FastNextModeActivity>> {
  const response = await fetch(`${ASR_API}?action=fast-next-mode-activity`, { credentials: 'same-origin', cache: 'no-store', signal })
  if (!response.ok) throw new Error('Fast P25/NXDN activity unavailable')
  const payload = await response.json() as { cards?: Record<string, { ready?: boolean; role?: string; callsign?: string; eventEpoch?: number; updatedEpochMs?: number; recentTalkers?: Array<Partial<FastNextModeTalker>> }> }
  const cards: Record<string, FastNextModeActivity> = {}
  for (const [id, raw] of Object.entries(payload.cards || {})) {
    const role = raw?.role === 'source' || raw?.role === 'relay' ? raw.role : 'idle'
    cards[id] = {
      ready: raw?.ready === true,
      role,
      callsign: String(raw?.callsign || ''),
      eventEpoch: Math.max(0, Number(raw?.eventEpoch) || 0),
      updatedEpochMs: Number.isSafeInteger(raw?.updatedEpochMs) ? Math.max(0, Number(raw.updatedEpochMs)) : 0,
      recentTalkers: Array.isArray(raw?.recentTalkers) ? raw.recentTalkers.slice(0, 5).map((talker) => ({
        callsign: String(talker.callsign || '').slice(0, 20),
        sourceId: Math.max(0, Number(talker.sourceId) || 0),
        startEpoch: Math.max(0, Number(talker.startEpoch) || 0),
        eventEpoch: Math.max(0, Number(talker.eventEpoch) || 0),
        duration: Math.max(0, Number(talker.duration) || 0),
      })).filter((talker) => talker.sourceId > 0 && talker.eventEpoch > 0) : [],
    }
  }
  return cards
}

export async function fetchZelloFastRelay(signal?: AbortSignal): Promise<{ active: boolean; updatedEpochMs: number }> {
  const response = await fetch(`${ASR_API}?action=zello-fast-relay`, { credentials: 'same-origin', cache: 'no-store', signal })
  if (!response.ok) throw new Error('Zello fast relay unavailable')
  const payload = await response.json() as { active?: boolean; updatedEpochMs?: number }
  return {
    active: payload.active === true,
    updatedEpochMs: Number.isSafeInteger(payload.updatedEpochMs) && Number(payload.updatedEpochMs) > 0
      ? Number(payload.updatedEpochMs)
      : 0,
  }
}

export async function fetchBridgeDestinations(bridgeId: string): Promise<BridgeDestination[]> {
  const query = new URLSearchParams({ action: 'bridge-destinations', bridgeId })
  const response = await fetch(`${ASR_API}?${query.toString()}`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    destinations?: Array<Partial<BridgeDestination>>
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `Bridge destinations could not be loaded (${response.status}).`)
  }
  if (!Array.isArray(payload.destinations)) return []
  return payload.destinations
    .map((destination) => ({
      id: String((destination as Partial<BridgeDestination>).id || '').trim(),
      name: String((destination as Partial<BridgeDestination>).name || destination.value || '').trim(),
      value: String(destination.value || (destination as Partial<BridgeDestination>).name || '').trim(),
      label: String(destination.label || destination.value || '').trim(),
    }))
    .filter((destination) => destination.id.length > 0 && destination.id.length <= 80
      && destination.name && destination.value && destination.label)
}

export async function activateNetBridgeMode(mode: string) {
  const response = await fetch(`${ASR_API}?action=net-bridge-mode`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'bridge-control' },
    body: new URLSearchParams({ mode }).toString(),
    signal: AbortSignal.timeout(45_000),
  })
  const payload = (await response.json()) as { ok?: boolean; error?: string; mode?: string; node?: number }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `Net Bridge mode switch failed (${response.status}).`)
  }
  return payload
}

export async function updateM17Qualification(
  bridgeId: string,
  verb: 'start' | 'complete' | 'cancel',
) {
  const response = await fetch(`${ASR_API}?action=m17-qualification`, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-ASR-Requested-With': 'bridge-control' },
    body: new URLSearchParams({ bridgeId, verb }).toString(),
    signal: AbortSignal.timeout(180_000),
  })
  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    qualificationState?: string
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `M17 qualification action failed (${response.status}).`)
  }
  return payload
}

export async function connectBridge(bridgeId: string, destination: string) {
  const response = await fetch(`${ASR_API}?action=bridge-connect`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      'X-ASR-Requested-With': 'bridge-control',
    },
    body: new URLSearchParams({ bridgeId, destination }).toString(),
    signal: AbortSignal.timeout(45_000),
  })
  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    message?: string
    currentDestination?: string
    currentDestinationLabel?: string
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `Bridge connection failed (${response.status}).`)
  }
  return payload
}

export async function disconnectBridge(bridgeId: string) {
  const response = await fetch(`${ASR_API}?action=bridge-disconnect`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded',
      'X-ASR-Requested-With': 'bridge-control',
    },
    body: new URLSearchParams({ bridgeId }).toString(),
    signal: AbortSignal.timeout(45_000),
  })
  const payload = (await response.json()) as {
    ok?: boolean
    error?: string
    message?: string
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(payload.error || `Bridge disconnect failed (${response.status}).`)
  }
  return payload
}

export async function fetchFavoriteStats(node: string): Promise<FavoriteStats | null> {
  const response = await fetch(asrPath('stats/stats.php'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ node }).toString(),
  })

  const payload = (await response.json()) as {
    data?: {
      status?: string
      stats?: {
        node?: string | number
        busyPct?: string | number
        linkCnt?: string | number
        active?: string | number
        keyed?: string | number
        keyups?: string | number
        txtime?: string | number
        wt?: string | number
      }
    }
  }

  const stats = payload.data?.stats
  if (!stats) throw new Error(payload.data?.status || 'No stats returned.')

  return {
    node: String(stats.node || node),
    busyPct: String(stats.busyPct ?? '').trim(),
    linkCnt: Number(stats.linkCnt ?? 0),
    active: String(stats.active ?? '0') === '1',
    keyed: String(stats.keyed ?? '0') === '1',
    keyups: Number(stats.keyups ?? 0),
    txtime: Number(stats.txtime ?? 0),
    wt: String(stats.wt ?? '0') === '1',
    status: String(payload.data?.status || '').trim(),
  }
}

export async function fetchAuthStatus(): Promise<AuthStatus> {
  const response = await fetch(`${ASR_API}?action=auth-status`, {
    credentials: 'same-origin',
    cache: 'no-store',
    // An idle browser or a broken connection must not leave the auth gate stuck.
    signal: AbortSignal.timeout(10000),
  })
  const payload = (await response.json()) as AuthStatus & { ok?: boolean; error?: string }
  const permissionValue = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value)
    || typeof value === 'string' && /^\d+$/.test(value) && Number.isSafeInteger(Number(value))
  if (!response.ok || payload?.ok !== true
    || typeof payload.username !== 'string'
    || (payload.stickyHeader !== undefined && typeof payload.stickyHeader !== 'boolean')
    || !permissionValue(payload.permission) || !permissionValue(payload.publicPermission)
    || [payload.loggedIn, payload.canRead, payload.canModify, payload.canWrite, payload.isAdmin].some((value) => typeof value !== 'boolean')
    || (!payload.loggedIn && (payload.canModify || payload.canWrite || payload.isAdmin))) {
    throw new Error(payload?.error || 'Login status could not be checked.')
  }
  return { ...payload, permission: Number(payload.permission), publicPermission: Number(payload.publicPermission) }
}

export type TgifUserStatus = {
  configured: boolean
  reauthRequired: boolean
  callsign: string
  talkgroup: string
  stale: boolean
  error: string
}

export async function fetchTgifUserStatus(): Promise<TgifUserStatus> {
  const response = await fetch(`${ASR_API}?action=tgif-user-status`, {
    credentials: 'same-origin',
    cache: 'no-store',
  })
  const payload = (await response.json()) as Partial<TgifUserStatus> & { ok?: boolean; error?: string }
  if (!response.ok || payload.ok === false) throw new Error(payload.error || 'TGIF account status could not be checked.')
  return {
    configured: payload.configured === true,
    reauthRequired: payload.reauthRequired === true,
    callsign: String(payload.callsign || ''),
    talkgroup: String(payload.talkgroup || ''),
    stale: payload.stale === true,
    error: String(payload.error || ''),
  }
}

export async function sendNodeCommand(args: {
  localNode: string
  node: string
  action: string
  permanent: boolean
  autodisc: boolean
  connectedCount: number
  favsfile?: string
}) {
  const node = args.node.trim()
  if (!node) throw new Error('Enter a node number first.')

  if (args.action === 'addfav' || args.action === 'delfav') {
    const response = await fetch(`${ASR_API}?action=favorite-command`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        action: 'favorite-command',
        favoriteAction: args.action,
        node,
        favsfile: args.favsfile || '',
      }).toString(),
    })

    if (!response.ok) throw new Error(`Favorite request failed (${response.status}).`)
    const payload = (await response.json()) as { ok?: boolean; error?: string; message?: string }
    if (!payload.ok) throw new Error(payload.error || `Favorite request failed (${response.status}).`)
    return payload.message || (args.action === 'addfav' ? `Added ${node} to Favorites.` : `Deleted ${node} from Favorites.`)
  }

  if (args.action === 'dtmf') {
    try {
      const response = await fetch(asrPath('astapi/cmd.php'), {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          button: 'dtmf',
          cmd: node,
          localnode: args.localNode,
        }).toString(),
        signal: AbortSignal.timeout(NODE_COMMAND_TIMEOUT_MS),
      })
      const message = (await response.text()).trim()
      if (!response.ok) throw new Error(message || `DTMF request failed (${response.status}).`)
      return message
    } catch (error) {
      if (error instanceof DOMException && (error.name === 'TimeoutError' || error.name === 'AbortError')) {
        throw new Error(
          'Command timed out. The controls have been released; check Asterisk/AMI and try again.',
          { cause: error },
        )
      }
      throw error
    }
  }

  const response = await fetch(asrPath('astapi/connect.php'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      remotenode: node,
      perm: String(args.permanent),
      button: args.action,
      localnode: args.localNode,
      autodisc: String(args.connectedCount > 0 ? args.autodisc : false),
    }).toString(),
  })

  if (!response.ok) throw new Error(`Node command failed (${response.status}).`)
  return (await response.text()).trim()
}

export async function restartAsteriskCommand(localNode: string) {
  const response = await fetch(asrPath('astapi/cmd.php'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      button: 'restart',
      localnode: localNode,
    }).toString(),
  })

  if (!response.ok) throw new Error(`Restart Asterisk failed (${response.status}).`)
  return (await response.text()).trim()
}
