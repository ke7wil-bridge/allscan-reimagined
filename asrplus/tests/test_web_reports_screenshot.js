// Headless visual check of the ASRPlus Reports page with fixture data.
// Usage: node asrplus/tests/test_web_reports_screenshot.js <out.png> [width]
// (set PLAYWRIGHT_FROM=<a checkout with node_modules>/ if this one has none)
// Builds a report database with test_web_reports.build_fixture (documentation
// node numbers only), serves asrplus/web with `php -S` and a stand-in for
// ASR's sign-in, then saves screenshots of Today so far, a daily report and
// the graphs: <out>.png, <out>-daily.png, <out>-graphs.png, <out>-hourly.png.
import { createRequire } from 'module'
import { spawn, execFileSync } from 'child_process'
import fs from 'fs'
import os from 'os'
import path from 'path'
import net from 'net'
import { fileURLToPath } from 'url'

const require = createRequire(process.env.PLAYWRIGHT_FROM || import.meta.url)
const { chromium } = require('playwright')
const __dirname = path.dirname(fileURLToPath(import.meta.url))

const out = process.argv[2] || path.join(os.tmpdir(), 'asrplus-reports.png')
const width = Number(process.argv[3] || 1440)
const web = path.resolve(__dirname, '..', 'web')
const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-reports-shot-'))
const data = path.join(tmp, 'reports')
const networkPath = path.join(tmp, 'network.json')
fs.writeFileSync(networkPath, JSON.stringify({
  schema: 1, networkId: 'test-net', name: 'Test Network',
  hubs: [
    { id: 'hub-a', node: '2001', label: 'Hub A', controller: true },
    { id: 'hub-b', node: '2002', label: 'Hub B' },
  ],
}))
// Fourteen daily reports ending yesterday, hourly data for the last two days
// and a live report for today, all in the fixture's time zone.
execFileSync('/usr/bin/python3', ['-c', `
import sys, datetime, zoneinfo
sys.path.insert(0, ${JSON.stringify(__dirname)})
import test_web_reports as t
today = datetime.datetime.now(zoneinfo.ZoneInfo(t.ZONE)).date()
days = [(today - datetime.timedelta(days=n)).isoformat() for n in range(14, 0, -1)]
t.build_fixture(t.Path(${JSON.stringify(data)}), days, days[-2:])
t.write_live(t.Path(${JSON.stringify(data)}), today.isoformat(), days[-1])
`], { stdio: 'inherit' })

async function freePort() {
  return new Promise(resolve => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)) }) })
}

;(async () => {
  const port = await freePort()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], {
    stdio: 'ignore',
    env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: networkPath,
      ASRPLUS_STATUS_PATH: path.join(tmp, 'status.json'), ASRPLUS_CACHE_DIR: tmp, ASRPLUS_REPORTS_DIR: data },
  })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 })
    await context.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
    await context.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(String(e)))
    page.on('console', m => { if (m.type() === 'error' && !/404/.test(m.text())) errors.push(m.text()) })
    await page.goto(`http://127.0.0.1:${port}/reports/`)
    await page.waitForSelector('#live-freshness', { timeout: 8000 })
    await page.waitForTimeout(500)
    await page.screenshot({ path: out, fullPage: true })
    const live = (await page.textContent('#daily-report')).slice(0, 120).replace(/\s+/g, ' ')
    await page.click('#live-refresh ~ button[data-day]')
    await page.waitForSelector('.eyebrow:text("DAILY REPORT")')
    await page.screenshot({ path: out.replace(/\.png$/, '-daily.png'), fullPage: true })
    if (await page.isVisible('#menu-button')) await page.click('#menu-button')
    await page.click('nav [data-view="analytics"]')
    await page.waitForTimeout(800)
    await page.screenshot({ path: out.replace(/\.png$/, '-graphs.png'), fullPage: true })
    const bridgeHidden = await page.$eval('#bridge-panel', e => e.hidden)
    await page.selectOption('#analytics-resolution', 'hourly')
    await page.waitForTimeout(300)
    await page.screenshot({ path: out.replace(/\.png$/, '-hourly.png'), fullPage: true })
    const summary = (await page.textContent('#analytics-summary')).replace(/\s+/g, ' ')
    const title = await page.title()
    const zone = await page.textContent('#node-zone')
    console.log(JSON.stringify({ title, zone, live, summary, bridgeHidden, errors }, null, 1))
  } finally {
    await browser.close()
    php.kill()
    fs.rmSync(tmp, { recursive: true, force: true })
  }
})().catch(e => { console.error(e); process.exit(1) })
