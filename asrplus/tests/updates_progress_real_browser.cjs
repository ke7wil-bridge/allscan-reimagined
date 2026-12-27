// The Update all nodes page against the Update Manager's own overview() output (made by updates_real_views.py), not hand-written fixtures.
// Run: python3 asrplus/tests/updates_real_views.py <dir> && node asrplus/tests/updates_progress_real_browser.cjs <dir>   (PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const dir = process.argv[2]; if (!dir) { console.error('usage: updates_progress_real_browser.cjs <views dir>'); process.exit(2) }
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-real-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [{ id: 'master', node: '2000', label: 'Master', controller: true }, { id: 'hub-b', node: '2001', label: 'Hub B' }, { id: 'hub-c', node: '2002', label: 'Hub C' }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const views = Object.fromEntries(fs.readdirSync(dir).filter(f => f.endsWith('.json')).map(f => [f.slice(0, -5), JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'))]))
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json', ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    for (const [dev, w, h] of [['desktop', 1440, 900], ['phone', 390, 844]]) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, isMobile: dev === 'phone' })
      await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
      await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
      for (const name of Object.keys(views)) {
        const page = await ctx.newPage(); const errors = []; page.on('pageerror', e => errors.push(String(e)))
        await page.route('**/updates/api.php', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(views[name]) }))
        await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#nodes tbody tr'); await page.waitForTimeout(400)
        const run = views[name].run
        if (run) {
          const text = await page.locator('#run-progress').innerText(); const nodes = await page.locator('#run-nodes').innerText()
          assert.ok(text.includes(`${run.progress.finished} of ${run.progress.nodes} node`), name + ': ' + text)
          const bar = await page.locator('#run-progress [role="progressbar"]').first().getAttribute('aria-valuenow')
          assert.strictEqual(Number(bar), run.progress.percent, name + ' overall bar')
          for (const n of run.nodes) if (n.state === 'installing' || n.state === 'verifying') assert.ok(nodes.includes(`Step ${n.progress.step} of ${n.progress.steps}: ${n.progress.label}`), `${name} ${n.id}: ${nodes}`)
          assert.ok(!/Failed/.test(nodes), name + ' nothing failed')
        }
        assert.strictEqual(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, name + ' no sideways scroll')
        assert.deepStrictEqual(errors, [], name); await page.close()
      }
      await ctx.close()
    }
    console.log('ASRPlus update progress against the real Update Manager output passed (' + Object.keys(views).join(', ') + ')')
  } finally { await browser.close(); php.kill() }
})().catch(e => { console.error(e); process.exit(1) })
