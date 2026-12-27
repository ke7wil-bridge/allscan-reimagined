// Browser check of the three "Who can connect" pages that share capacity.js (Station limit,
// Idle disconnect, Always allowed): each renders only its own settings, each save sends only its
// own action and data, and the old #anchor addresses land on the new pages.
// Run: node asrplus/tests/capacity_pages_browser.cjs   (PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-cap-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [{ id: 'hub-a', node: '2001', label: 'Hub A', controller: true }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const overview = { ok: true, limit: 40, enforce: true, limitRange: [1, 999],
  nodes: [{ id: 'hub-a', label: 'Hub A', node: '2001', controller: true, online: true, included: true, settings: 'applied', node_status: null }],
  recording: { mode: 'off', maxSeconds: 15, maxText: 300, voices: [{ id: 'v1', label: 'Voice' }], voice: 'v1', text: '', hasAudio: false },
  idle: { mode: 'watch', tier1: { on: true, percent: 80, minutes: 30 }, tier2: { on: false, percent: 95, minutes: 10 }, minInterval: 60, maxPerHour: 6, protected: ['1999'],
    ranges: { idleTier1Percent: [1, 100], idleTier1Minutes: [1, 999], idleTier2Percent: [1, 100], idleTier2Minutes: [1, 999], idleMinInterval: [1, 3600], idleMaxPerHour: [1, 999] } },
  exempt: { network: ['2001'], bridges: ['1999'], whitelist: { on: true, nodes: ['3000'], echolink: [], iax: [] } } }
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json', ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    const ctx = await browser.newContext(); await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
    await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
    const posts = []
    await ctx.route('**/capacity/api.php', async r => {
      if (r.request().method() === 'POST') { posts.push(JSON.parse(r.request().postData())); return r.fulfill({ contentType: 'application/json', body: JSON.stringify(overview) }) }
      return r.fulfill({ contentType: 'application/json', body: JSON.stringify(overview) })
    })
    const open = async (url) => { const p = await ctx.newPage(); const errors = []; p.on('pageerror', e => errors.push(String(e))); await p.goto(`http://127.0.0.1:${port}${url}`); await p.waitForTimeout(500); return [p, errors] }
    // Station limit: shows its own values, saves only action:save
    let [p, errors] = await open('/capacity/')
    assert.strictEqual(await p.inputValue('#limit'), '40'); assert.strictEqual(await p.locator('#idle-mode').count(), 0)
    await p.fill('#limit', '41'); await p.click('#save'); await p.waitForTimeout(300)
    assert.deepStrictEqual(posts.map(x => x.action), ['save']); assert.deepStrictEqual(Object.keys(posts[0]).sort((a, b) => a.localeCompare(b)), ['action', 'enforce', 'limit', 'nodes'])
    assert.deepStrictEqual(errors, []); await p.close()
    // Idle disconnect: shows idle values, saves only action:idle-save
    posts.length = 0; ;[p, errors] = await open('/idle/')
    assert.strictEqual(await p.inputValue('#idle-t1-percent'), '80'); assert.strictEqual(await p.inputValue('#idle-protected'), '1999'); assert.strictEqual(await p.locator('#limit').count(), 0)
    await p.fill('#idle-t1-percent', '85'); await p.click('#idle-save'); await p.waitForTimeout(300)
    assert.deepStrictEqual(posts.map(x => x.action), ['idle-save']); assert.deepStrictEqual(Object.keys(posts[0]).sort((a, b) => a.localeCompare(b)), ['action', 'idle']); assert.strictEqual(posts[0].idle.tier1.percent, 85)
    assert.deepStrictEqual(errors, []); await p.close()
    // Always allowed: shows exempt values, saves only action:exempt-save
    posts.length = 0; ;[p, errors] = await open('/exempt/')
    assert.strictEqual(await p.inputValue('#exempt-bridges'), '1999'); assert.strictEqual(await p.inputValue('#exempt-list'), '3000')
    await p.fill('#exempt-list', '3000 3001'); await p.click('#exempt-save'); await p.waitForTimeout(300)
    assert.deepStrictEqual(posts.map(x => x.action), ['exempt-save']); assert.deepStrictEqual(Object.keys(posts[0]).sort((a, b) => a.localeCompare(b)), ['action', 'exempt'])
    assert.deepStrictEqual(posts[0].exempt.whitelist.nodes, ['3000', '3001']); assert.deepStrictEqual(posts[0].exempt.bridges, ['1999'])
    assert.deepStrictEqual(errors, []); await p.close()
    // Old addresses land on the right new page
    for (const [from, to] of [['/capacity/#idle-title', '/idle/'], ['/capacity/#exempt-title', '/exempt/'], ['/updates/#fast-title', '/fast/']]) {
      const q = await ctx.newPage(); await q.goto(`http://127.0.0.1:${port}${from}`); await q.waitForURL(u => u.pathname.endsWith(to), { timeout: 5000 })
      assert.ok(new URL(q.url()).pathname.endsWith(to), `${from} -> ${q.url()}`); await q.close()
    }
    console.log('ASRPlus capacity pages browser check passed')
  } finally { await browser.close(); php.kill(); fs.rmSync(tmp, { recursive: true, force: true }) }
})().catch(e => { console.error(e); process.exit(1) })
