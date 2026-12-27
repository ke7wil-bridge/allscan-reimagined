// Update now / Roll back against the Update Manager's own overview() output (updates_real_views_860.py).
// Run: python3 asrplus/tests/updates_real_views_860.py <dir> && node asrplus/tests/updates_actions_real_browser.cjs <dir>   (PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const dir = process.argv[2]; if (!dir) { console.error('usage: updates_actions_real_browser.cjs <views dir>'); process.exit(2) }
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-realact-'))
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
      const open = async (name, posts) => {
        const page = await ctx.newPage(); const errors = []; page.on('pageerror', e => errors.push(String(e)))
        await page.route('**/updates/api.php', async r => { if (r.request().method() === 'POST') posts.push(JSON.parse(r.request().postData())); return r.fulfill({ contentType: 'application/json', body: JSON.stringify(views[name]) }) })
        await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#nodes tbody tr'); await page.waitForTimeout(400); page.on('dialog', d => d.accept())
        return [page, errors]
      }
      const btn = (p, label, who) => p.getByRole('button', { name: `${label}: ${who}` })
      let posts = []; let [p, errors] = await open('buttons-available', posts)
      assert.strictEqual(await btn(p, 'Roll back', 'Hub B').isDisabled(), false); assert.strictEqual(await btn(p, 'Update now', 'Hub B').isDisabled(), true)
      assert.strictEqual(await btn(p, 'Update now', 'Hub C').isDisabled(), false); assert.strictEqual(await btn(p, 'Roll back', 'Hub C').isDisabled(), true)
      assert.ok(await p.getByText('Already up to date.').isVisible()); assert.ok(await p.getByText('There is no earlier version to go back to.').first().isVisible())
      await btn(p, 'Roll back', 'Hub B').click(); await p.waitForTimeout(250)
      assert.deepStrictEqual(posts.at(-1), { action: 'rollback', node: 'hub-b', version: '1.2.0' })
      await btn(p, 'Update now', 'Hub C').click(); await p.waitForTimeout(250)
      assert.deepStrictEqual(posts.at(-1), { action: 'start', nodes: ['hub-c'] })
      assert.deepStrictEqual(errors, []); await p.close()
      posts = []; ;[p, errors] = await open('rollback-running', posts)
      assert.strictEqual(await p.locator('#nodes tbody button', { hasText: /Update now|Roll back/ }).evaluateAll(bs => bs.length > 0 && bs.every(x => x.disabled)), true)
      assert.ok(await p.getByText('A rollout is in progress.').first().isVisible())
      assert.ok((await p.textContent('#run-state')).startsWith('Roll back to ASR 1.2.0'), await p.textContent('#run-state'))
      const t = await p.textContent('#run-nodes'); assert.ok(t.includes('Step 2 of 3: Putting the previous version back'), t); assert.ok(t.includes('Rolling back'), t)
      assert.strictEqual(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true)
      assert.deepStrictEqual(errors, []); await p.close(); await ctx.close()
    }
    console.log('ASRPlus Update now / Roll back against the real Update Manager output passed')
  } finally { await browser.close(); php.kill() }
})().catch(e => { console.error(e); process.exit(1) })
