// Headless visual check of the ASRPlus dashboard with fixture data.
// Usage: node asrplus/tests/test_web_screenshot.js <out.png> [width]
// (set PLAYWRIGHT_FROM=<a checkout with node_modules>/ if this one has none)
// Serves asrplus/web with `php -S`, a stand-in for ASR's sign-in and a fake
// network (documentation node numbers only), then saves a screenshot.
import { createRequire } from 'module'
import { spawn } from 'child_process'
import fs from 'fs'
import os from 'os'
import path from 'path'
import net from 'net'
import { fileURLToPath } from 'url'

const require = createRequire(process.env.PLAYWRIGHT_FROM || import.meta.url)
const { chromium } = require('playwright')
const __dirname = path.dirname(fileURLToPath(import.meta.url))

const out = process.argv[2] || path.join(os.tmpdir(), 'asrplus-dashboard.png')
const width = Number(process.argv[3] || 1440)
const web = path.resolve(__dirname, '..', 'web')
const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-shot-'))
const networkPath = path.join(tmp, 'network.json')
const statusPath = path.join(tmp, 'status.json')

fs.writeFileSync(networkPath, JSON.stringify({
  schema: 1, networkId: 'test-net', name: 'Test Network',
  hubs: [
    { id: 'hub-a', node: '2001', label: 'Hub A', controller: true },
    { id: 'hub-b', node: '2002', label: 'Hub B', permanentLinks: false },
  ],
}))
const row = (node, label, mode, direction, received, connected, extra = {}) =>
  ({ node, label, mode, direction, received, connected, keyed: false, ...extra })
function writeStatus() {
  const now = Math.floor(Date.now() / 1000)
  fs.writeFileSync(statusPath, JSON.stringify({
    ok: true, generatedEpoch: now,
    hubs: [
      { id: 'hub-a', node: '2001', available: true, stale: false, controlsAvailable: true, talkerDataAvailable: true,
        txState: 'origin', txLabel: 'TX · N0CALL', statusGeneratedEpoch: now,
        connections: [
          row('2002', 'Hub B', 'Transceive', 'OUT', '00:00:04', '2:14:09'),
          row('1999', 'Net Bridge', 'Monitor', 'OUT', 'Never', '0:45:10'),
          row('N0CALL', 'IaxRpt / Web Transceiver client', 'IAX', 'IN', '00:00:01', '0:03:22', { keyed: true }),
        ] },
      { id: 'hub-b', node: '2002', available: true, stale: false, controlsAvailable: true, talkerDataAvailable: true,
        txState: 'idle', txLabel: 'Idle', statusGeneratedEpoch: now,
        pendingConnections: [{ node: '1999', label: 'Net Bridge', state: 'connecting', elapsed: '4s' }],
        connections: [row('2001', 'Hub A', 'Transceive', 'IN', '00:00:04', '2:14:09')] },
    ],
    talkers: [
      { current: true, callsign: 'N0CALL', source: 'AllStar', node: '2001', hubId: 'hub-a', description: 'Web Transceiver',
        location: 'Test City', startedEpoch: now - 12, eventEpoch: now },
      { current: false, callsign: 'N0CALL', source: 'AllStar', node: '1999', hubId: 'hub-b', description: 'Net Bridge',
        location: 'Test City', eventEpoch: now - 300, duration: '00:42' },
      { current: false, callsign: 'N0CALL', source: 'DMR', node: '1999', hubId: 'hub-a', eventEpoch: now - 900, duration: '01:10' },
    ],
  }))
}

async function freePort() {
  return new Promise(resolve => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)) }) })
}

// ASR's own images come from this repository's public folder.
async function serveAsrImages(context) {
  const publicDir = path.resolve(__dirname, '..', '..', 'public')
  await context.route('**/asr/**', r => {
    const file = path.join(publicDir, new URL(r.request().url()).pathname.replace(/^\/asr\//, ''))
    if (file.startsWith(publicDir) && fs.existsSync(file) && fs.statSync(file).isFile()) r.fulfill({ path: file })
    else r.fulfill({ status: 404, body: '' })
  })
  // No live AllStarLink lookups from a test.
  await context.route(/(network-graph|node-info)\.php/, r => r.fulfill({ contentType: 'application/json',
    body: JSON.stringify({ node: '1999', status: 'ok', reported: true, links: ['2001'], callsign: 'N0CALL', description: 'Test node' }) }))
}

;(async () => {
  writeStatus()
  const ticker = setInterval(writeStatus, 1000)
  const port = await freePort()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], {
    stdio: 'ignore',
    env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: networkPath,
      ASRPLUS_STATUS_PATH: statusPath, ASRPLUS_CONTROL_HELPER: path.join(tmp, 'missing-helper'), ASRPLUS_CACHE_DIR: tmp },
  })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 })
    await context.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(String(e)))
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
    await serveAsrImages(context)
    await page.goto(`http://127.0.0.1:${port}/index.php`)
    await page.waitForSelector('.node-section', { timeout: 8000 })
    await page.waitForTimeout(800)
    await page.screenshot({ path: out, fullPage: true })
    const summary = await page.textContent('#summary')
    const hubs = await page.$$eval('.node-section h2', n => n.map(e => e.textContent))
    const options = await page.$$eval('#command-hub option', n => n.map(e => e.textContent))
    // A connect with no control helper installed is refused in plain words.
    await page.fill('#command-node', '1999')
    await page.click('#command-go')
    await page.waitForTimeout(800)
    const commandMessage = await page.textContent('#command-message-preview')
    // The node map opens from a node row.
    await page.click('a.node-map-link >> nth=0')
    await page.waitForTimeout(1200)
    const mapOpen = await page.$eval('#network-map-dialog', d => d.open)
    const mapNodes = await page.$$eval('#network-map-graph [data-graph-node]', n => n.length)
    await page.screenshot({ path: out.replace(/\.png$/, '-map.png') })
    if (mapOpen) await page.click('#network-map-close')
    // Not signed in: notice page, no data.
    const anonContext = await browser.newContext({ viewport: { width, height: 500 }, deviceScaleFactor: 1 })
    await serveAsrImages(anonContext)
    const anon = await anonContext.newPage()
    await anon.goto(`http://127.0.0.1:${port}/index.php`)
    const anonText = await anon.textContent('main')
    await anon.screenshot({ path: out.replace(/\.png$/, '-signed-out.png') })
    console.log(JSON.stringify({ summary, hubs, options, commandMessage, mapOpen, mapNodes, errors: errors.filter(e => !/404/.test(e)), anon: anonText.trim().replace(/\s+/g, ' ') }, null, 1))
  } finally {
    await browser.close()
    clearInterval(ticker)
    php.kill()
    fs.rmSync(tmp, { recursive: true, force: true })
  }
})().catch(e => { console.error(e); process.exit(1) })
