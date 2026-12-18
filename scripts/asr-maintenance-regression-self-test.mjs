#!/usr/bin/env node

import { readFileSync } from 'node:fs'

const root = new URL('../', import.meta.url)
const read = (path) => readFileSync(new URL(path, root), 'utf8')
const check = (condition, message) => {
  if (!condition) throw new Error(message)
}

const app = read('src/App.tsx')
const live = read('src/lib/allscanLive.ts')
const api = read('asr-api.php')
const serverApi = read('server/asr-api.php')
const installer = read('install.sh')
{
  // Terminal installs must use the release-pinned stock AllScan, never whatever upstream main is today.
  const branch = installer.slice(installer.indexOf('Official AllScan will be installed or upgraded'), installer.indexOf('Official AllScan is already current'))
  const official = branch.indexOf("Run David Gleason's official AllScan installer now?")
  const pinned = branch.indexOf('elif [ -d "$STOCK_ALLSCAN_DIR" ]; then')
  check(installer.includes('install_pinned_stock() {') && pinned > 0 && official > pinned
      && branch.slice(pinned, official).includes('install_pinned_stock')
      && /official_version" != "\$latest_version" \]; then[\s\S]{0,200}install_pinned_stock/.test(branch),
    'Terminal installs must pin stock AllScan to the release manifest version.')
}
const dockerfile = read('Dockerfile.layered')
const build = read('build-release.sh')
const stockManifest = JSON.parse(read('stock-allscan.json'))

check(api === serverApi, 'Native and packaged ASR API sources differ.')
check(
  app.includes('const TALKER_HISTORY_MAX_AGE_SECONDS = 24 * 60 * 60')
    && app.includes('.filter((entry) => entry.eventEpoch >= cutoff)')
    && app.includes('Math.max(activeCandidate.eventEpoch, activeCandidate.startedEpoch) >= cutoff')
    && app.includes('[clock, currentTalker, recentTalkers, bridgeState.cards, enrichBridgeTalker, config.hiddenStations, config.node]'),
  'Talker cards are not capped and re-evaluated at the 24-hour boundary.',
)
check(
  stockManifest.version === 'v1.14'
    && stockManifest.commit === '261600e5302d97fec9332b1e1ab1740c3a2e56c2'
    && stockManifest.sha256 === '51e026edc253a685cdf7f14417d23b8fff2c2e1dd82988109a289ebf25731aa0',
  'Pinned stock AllScan v1.14 provenance changed.',
)
check(
  app.includes('className="allscan-action-button allscan-custom-commands-button"'),
  'Commands button does not inherit the shared action-button theme.',
)
check(
  app.includes('config.phpSecurityWarning')
    && app.includes('warnings.forEach((warning) => appendNodeMessage(warning))')
    && live.includes('storageWarning?: string')
    && live.includes('phpSecurityWarning?: string'),
  'Storage and Docker PHP runtime warnings are not surfaced in Node Messages.',
)
check(
  live.includes('const body = await response.text()')
    && live.includes('Favorites request failed (${response.status}). Check node storage and the shared AllScan database.'),
  'Favorites failures do not preserve an actionable storage/database error.',
)
check(
  api.includes("define('ASR_JSON_API', true)")
    && api.includes("'Node storage or the shared AllScan database is unavailable. Check disk space, inodes, and database health.'")
    && api.includes("'storageWarning' => $storageWarning")
    && api.includes("'phpSecurityWarning' => $phpSecurityWarning"),
  'ASR API does not fail closed with JSON or report critical node storage pressure.',
)
for (const version of ['v1.02', 'v1.03', 'v1.04', 'v1.05', 'v1.06', 'v1.07', 'v1.08', 'v1.09', 'v1.10', 'v1.14']) {
  const database = read(`compat/allscan-${version}/include/dbUtils.php`)
  check(
    database.includes("defined('ASR_JSON_API')")
      && database.includes("throw new RuntimeException('Shared AllScan database validation failed.')"),
    `AllScan ${version} database initialization can still corrupt ASR JSON output.`,
  )
}
check(
  read('compat/allscan-v1.07/include/common.php').includes('$AllScanVersion = "v1.07";')
    && build.includes('COMPAT_VERSIONS="v1.02 v1.03 v1.04 v1.05 v1.06 v1.07 v1.08 v1.09 v1.10 v1.14"'),
  'AllScan v1.07 compatibility is not included in the release manifest.',
)
check(
  dockerfile.includes('FROM php:8.3.36-apache')
    && installer.includes('ensure_php_security_updates')
    && installer.includes('apt-get install -y --only-upgrade'),
  'Docker and native installers do not enforce the critical PHP security refresh.',
)

console.log('maintenance regression self-test: ok')
