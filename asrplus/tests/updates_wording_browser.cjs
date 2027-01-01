// Browser check of two wordings on the Update all nodes page: a node a finished, cancelled or stopped run never
// reached says "Not started" (not "Waiting for its turn"), and "What happened" speaks plainly (node names, no ids).
// Run: node asrplus/tests/updates_wording_browser.cjs [name]   (screenshots go to <temp>/asrplus-shots/<name>; PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const outDir = require('./updates_browser_common.cjs').outputFolder(process.argv[2])
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-upd-word-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [
  { id: 'hub-a', node: '2001', label: 'Hub A', controller: true }, { id: 'hub-b', node: '2002', label: 'Hub B' }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const NOW = Math.floor(Date.now() / 1000)
const nodes = ['hub-a', 'hub-b'].map((id, i) => ({ id, label: i ? 'Hub B' : 'Hub A', node: '200' + (i + 1), controller: !i, online: true, included: true, accepting: true, acceptNote: '', needsUpdate: true,
  asrVersion: '8.9.6', asrplusVersion: '0.5.0', light: { state: 'ok', text: 'Ready' } }))
const run = (status, state, extra = {}) => ({ status, kind: 'update', target: { version: '8.9.7' }, startedEpoch: NOW - 300, finishedEpoch: status === 'running' ? 0 : NOW - 100,
  nodes: [{ id: 'hub-a', label: 'Hub A', state: 'done', progress: { step: 9, steps: 9, percent: 100, label: 'Done' } }, { id: 'hub-b', label: 'Hub B', state, message: 'Rollout cancelled', progress: { step: 0, steps: 9, percent: 0 } }],
  progress: { percent: 50, nodes: 2, finished: 1, skipped: 0, failed: 0 }, ...extra })
const journal = [
  { epoch: NOW - 10, event: 'dispatched', node: 'hub-b', detail: '8.9.7' }, { epoch: NOW - 20, event: 'installing', node: 'hub-b', detail: '20261227-140703-36bab7c9' },
  { epoch: NOW - 30, event: 'installed', node: 'hub-a', detail: '8.9.7' }, { epoch: NOW - 40, event: 'rolled-back', node: 'hub-a', detail: '8.9.5' },
  { epoch: NOW - 50, event: 'rollout-cancelled', detail: 'Cancelled by the operator.' }, { epoch: NOW - 60, event: 'something-new', node: 'hub-b', detail: 'fine' }]
const view = (r) => ({ ok: true, enabled: true, order: ['hub-a', 'hub-b'], window: null, graceSeconds: 300, channel: 'final', inWindow: true,
  offer: { ok: true, version: '8.9.7', checkedEpoch: NOW - 60, checkSeconds: 2 }, nodes, run: r, history: [], journal, blockedBy: '', generatedEpoch: NOW })
const CASES = { cancelled: view(run('cancelled', 'skipped')), finished: view(run('complete', 'pending')), stopped: view(run('held', 'pending')),
  running: view(run('running', 'pending')), failed: view(run('held', 'pending', { nodes: [{ id: 'hub-a', label: 'Hub A', state: 'failed', progress: { step: 4, steps: 9, percent: 40, label: 'Install', stopped: true } }, { id: 'hub-b', label: 'Hub B', state: 'pending', progress: { step: 0, steps: 9, percent: 0 } }] })) }
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json', ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } }); await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
    await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
    for (const [name, data] of Object.entries(CASES)) {
      const page = await ctx.newPage(); const errors = []; page.on('pageerror', e => errors.push(String(e)))
      await page.route('**/updates/api.php', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(data) }))
      await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#run-nodes li'); await page.waitForTimeout(300)
      const card = (await page.locator('#run-nodes li', { hasText: 'Hub B' }).innerText()).replace(/\s+/g, ' ')
      if (name === 'running') { assert(/Waiting for its turn/.test(card) && !/Not started/.test(card), name + ': ' + card) }
      else { assert(/Not started/.test(card) && !/Waiting for its turn|Skipped/.test(card), name + ': ' + card) }
      assert(!/rollout/i.test(card), name + ': ' + card)
      const log = (await page.locator('#log').innerText()).replace(/\s+/g, ' ')
      for (const want of ['Update sent to Hub B', 'Hub B is installing the update', 'Installed 8.9.7 on Hub A', 'Rolled back Hub A to 8.9.5', 'Update cancelled', 'Something new (Hub B): fine']) assert(log.includes(want), name + ' log lacks "' + want + '": ' + log)
      assert(!/dispatched|hub-b|hub-a|20261227|rollout-/.test(log), name + ' log shows internals: ' + log)
      assert.strictEqual(await page.locator('#log li[title="20261227-140703-36bab7c9"]').count(), 1)
      assert.deepStrictEqual(errors, [])
      if (outDir) { await page.screenshot({ path: path.join(outDir, `wording-${name}.png`), fullPage: true }) }
      await page.close()
    }
    console.log('updates wording browser check: PASS')
  } finally { await browser.close(); php.kill(); fs.rmSync(tmp, { recursive: true, force: true }) }
})().catch(e => { console.error(e); process.exit(1) })
