// The Update all nodes page against the Update Manager's own overview() output (made by updates_real_views.py), not hand-written fixtures.
// Run: node asrplus/tests/updates_progress_real_browser.cjs   (it runs updates_real_views.py itself; PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { spawn, execFileSync } = require('child_process'); const path = require('path'); const assert = require('assert')
const { chromium, web, stub, free, realNetwork } = require('./updates_browser_common.cjs')
const tmp = realNetwork('asrplus-real-')
const views = JSON.parse(execFileSync('/usr/bin/python3', [path.join(__dirname, 'updates_real_views.py')], { encoding: 'utf8', maxBuffer: 1 << 26 }))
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
