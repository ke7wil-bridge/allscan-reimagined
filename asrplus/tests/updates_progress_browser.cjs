// Browser check of the "Update all nodes" progress display with fixtures in the updater's own shape
// (run.progress, run.nodes[].progress). Run: node asrplus/tests/updates_progress_browser.cjs [outdir]
// (set PLAYWRIGHT_FROM=<a checkout with node_modules>/ if this one has none)
const { createRequire } = require('module')
const req = createRequire(process.env.PLAYWRIGHT_FROM || __filename)
const { chromium } = req('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const outDir = process.argv[2] || ''
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-upd-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [
  { id: 'hub-a', node: '2001', label: 'Hub A', controller: true }, { id: 'hub-b', node: '2002', label: 'Hub B' }, { id: 'hub-c', node: '2003', label: 'Hub C' }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const NOW = Math.floor(Date.now() / 1000)
const node = (id, label, extra = {}) => ({ id, label, node: id.slice(-1), controller: id === 'hub-a', online: true, included: true, accepting: true, acceptNote: '', needsUpdate: true,
  asrVersion: '8.9.6', asrplusVersion: '0.5.0', light: { state: 'ok', text: 'Ready' }, ...extra })
const prog = (step, label, extra = {}) => ({ step, steps: 9, percent: Math.round(Math.max(0, step - 1) / 9 * 100), label, ...extra })
function view(run) {
  return { ok: true, enabled: true, order: ['hub-a', 'hub-b', 'hub-c'], window: null, graceSeconds: 300, channel: 'final', inWindow: true,
    offer: { ok: true, version: '8.9.7', checkedEpoch: NOW - 60, checkSeconds: 2 }, nodes: [node('hub-a', 'Hub A'), node('hub-b', 'Hub B'), node('hub-c', 'Hub C')],
    run, history: [], journal: [], blockedBy: '', generatedEpoch: NOW }
}
const run = (status, nodes, progress, extra = {}) => ({ status, target: { version: '8.9.7' }, startedEpoch: NOW - 1500, nodes, progress, ...extra })
const CASES = {
  success: () => view(run('complete', [
    { id: 'hub-a', label: 'Hub A', state: 'done', stateText: 'Updated', progress: prog(10, 'Done', { percent: 100 }) },
    { id: 'hub-b', label: 'Hub B', state: 'done', stateText: 'Updated', progress: prog(10, 'Done', { percent: 100 }) },
    { id: 'hub-c', label: 'Hub C', state: 'done', stateText: 'Updated', progress: prog(10, 'Done', { percent: 100 }) }],
    { percent: 100, nodes: 3, finished: 3, skipped: 0, failed: 0, currentNode: '' }, { finishedEpoch: NOW - 60 })),
  failure: () => view(run('held', [
    { id: 'hub-a', label: 'Hub A', state: 'done', stateText: 'Updated', progress: prog(10, 'Done', { percent: 100 }) },
    { id: 'hub-b', label: 'Hub B', state: 'failed', stateText: 'Update failed', message: 'The node did not come back on 8.9.7.', progress: prog(7, 'Install', { stopped: true, stepEpoch: NOW - 900, checkedEpoch: NOW - 30 }) },
    { id: 'hub-c', label: 'Hub C', state: 'pending', stateText: 'Waiting its turn', progress: prog(0, '') }],
    { percent: 33, nodes: 3, finished: 1, skipped: 0, failed: 1, currentNode: 'hub-b' }, { reason: 'Stopped at Hub B.' })),
  slow: () => view(run('running', [
    { id: 'hub-a', label: 'Hub A', state: 'done', stateText: 'Updated', progress: prog(10, 'Done', { percent: 100 }) },
    // an emulated Pi 3B: 40 minutes in "Install", last heard 4 minutes ago. Still working, not failed.
    { id: 'hub-b', label: 'Hub B', state: 'installing', stateText: 'Installing', progress: prog(7, 'Install', { stepEpoch: NOW - 2400, checkedEpoch: NOW - 240 }) },
    { id: 'hub-c', label: 'Hub C', state: 'pending', stateText: 'Waiting its turn', progress: prog(0, '') }],
    { percent: 33, nodes: 3, finished: 1, skipped: 0, failed: 0, currentNode: 'hub-b' })),
  older: () => view(run('running', [
    { id: 'hub-a', label: 'Hub A', state: 'done', stateText: 'Updated' }, { id: 'hub-b', label: 'Hub B', state: 'installing', stateText: 'Installing' },
    { id: 'hub-c', label: 'Hub C', state: 'pending', stateText: 'Waiting its turn' }], undefined)),
}
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore',
    env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json', ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  const text = (p, sel) => p.locator(sel).innerText()
  try {
    for (const [dev, w, h] of [['desktop', 1440, 900], ['phone', 390, 844]]) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, isMobile: dev === 'phone' })
      await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
      await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
      for (const name of Object.keys(CASES)) {
        const page = await ctx.newPage(); const errors = []; page.on('pageerror', e => errors.push(String(e)))
        await page.route('**/updates/api.php', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(CASES[name]()) }))
        await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#run-nodes li'); await page.waitForTimeout(300)
        const all = await page.locator('#run-title').locator('xpath=..').innerText()
        const rows = await page.locator('#run-nodes li').count(); assert.strictEqual(rows, 3, name)
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth); assert.ok(overflow <= 0, `${name} ${dev} overflows by ${overflow}`)
        if (name === 'success') { assert(/Complete: 3 of 3 nodes done/.test(all), all); assert.strictEqual(await page.locator('.rollout-progress.is-complete').count(), 1); assert(!/Failed/.test(all)) }
        if (name === 'failure') { assert(/Stopped, needs you: 1 of 3 nodes done, 1 failed/.test(all), all); assert(/Failed/.test(all)); assert(/Stopped at step 7 of 9: Install/.test(all), all); assert.strictEqual(await page.locator('.rollout-progress.is-failed').count(), 1) }
        if (name === 'slow') {
          assert(/Running: 1 of 3 nodes done/.test(all), all); assert(/Step 7 of 9: Install/.test(all), all); assert(/This step: 40:0\d/.test(all), all)
          assert(/Node last answered 4:0\d ago/.test(all), all); assert(/still waiting, not failed/.test(all), all); assert(!/Failed|failed:/.test(all.replace('not failed', '')), all)
          const bar = await page.locator('[data-node="hub-b"] [role=progressbar]').getAttribute('aria-valuenow'); assert.strictEqual(bar, '67')
          const t1 = await text(page, '[data-node="hub-b"] .run-timer'); await page.waitForTimeout(2100); const t2 = await text(page, '[data-node="hub-b"] .run-timer'); assert.notStrictEqual(t1, t2, 'the step timer ticks')
        }
        if (name === 'older') { assert(/Running: 1 of 3 nodes done/.test(all), all); assert(/Updating/.test(all)); assert.strictEqual(await page.locator('#run-nodes [role=progressbar]').count(), 0) }
        assert.deepStrictEqual(errors, [], name)
        if (outDir) await page.screenshot({ path: path.join(outDir, `progress-${name}-${dev}.png`), fullPage: true })
        await page.close()
      }
      // brief loss of contact: the last progress stays, a notice shows, nothing turns into "failed", and it recovers
      const page = await ctx.newPage(); let down = false
      await page.route('**/updates/api.php', r => down ? r.abort() : r.fulfill({ contentType: 'application/json', body: JSON.stringify(CASES.slow()) }))
      await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#run-nodes li'); down = true
      await page.waitForSelector('.run-lost', { timeout: 8000 })
      const lost = await text(page, '#run-progress'); assert(/Step|Running: 1 of 3/.test(await text(page, '#run-nodes')) && /nothing has been marked failed/.test(lost), lost)
      assert(!/Failed/.test(await text(page, '#run-nodes')))
      if (outDir) await page.screenshot({ path: path.join(outDir, `progress-lost-contact-${dev}.png`), fullPage: true })
      down = false; await page.waitForSelector('.run-lost', { state: 'detached', timeout: 8000 })
      await ctx.close()
    }
    console.log('ASRPlus update progress browser check passed')
  } finally { await browser.close(); php.kill(); fs.rmSync(tmp, { recursive: true, force: true }) }
})().catch(e => { console.error(e); process.exit(1) })
