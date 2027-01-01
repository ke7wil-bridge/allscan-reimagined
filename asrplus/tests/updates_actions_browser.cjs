// Browser check of the per-node "Update now" and "Roll back" buttons on the Update all nodes page, with fixtures in the
// contract's shape (nodes[].updateNow {available, reason}, nodes[].rollback {available, version, reason}, run.kind).
// Run: node asrplus/tests/updates_actions_browser.cjs [name]   (screenshots go to <temp>/asrplus-shots/<name>; PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const outDir = require('./updates_browser_common.cjs').outputFolder(process.argv[2])
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-upd-act-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [
  { id: 'hub-a', node: '2001', label: 'Hub A', controller: true }, { id: 'hub-b', node: '2002', label: 'Hub B' }, { id: 'hub-c', node: '2003', label: 'Hub C' }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const NOW = Math.floor(Date.now() / 1000)
const node = (id, label, extra = {}) => ({ id, label, node: '200' + id.slice(-1).charCodeAt(0) % 10, controller: id === 'hub-a', online: true, included: true, accepting: true, acceptNote: '', needsUpdate: true,
  asrVersion: '8.9.6', asrplusVersion: '0.5.0', light: { state: 'ok', text: 'Ready' }, ...extra })
const view = (nodes, run = null) => ({ ok: true, enabled: true, order: ['hub-a', 'hub-b', 'hub-c'], window: null, graceSeconds: 300, channel: 'final', inWindow: true,
  offer: { ok: true, version: '8.9.7', checkedEpoch: NOW - 60, checkSeconds: 2 }, nodes, run, history: [], journal: [], blockedBy: '', generatedEpoch: NOW })
const can = (extra = {}) => ({ updateNow: { available: true, reason: '' }, rollback: { available: true, version: '8.9.5', reason: '' }, ...extra })
const WHY = 'This node has no earlier ASR version saved to go back to.'
const CASES = {
  available: () => view([node('hub-a', 'Hub A', can()), node('hub-b', 'Hub B', can()), node('hub-c', 'Hub C', can())]),
  unavailable: () => view([node('hub-a', 'Hub A', can()),
    node('hub-b', 'Hub B', { updateNow: { available: false, reason: 'This node is already on ASR 8.9.7.' }, rollback: { available: false, version: '', reason: WHY } }),
    node('hub-c', 'Hub C', can({ updateNow: { available: false, reason: 'This node is not reporting right now.' } }))]),
  older: () => view([node('hub-a', 'Hub A'), node('hub-b', 'Hub B'), node('hub-c', 'Hub C')]),
  running: () => view([node('hub-a', 'Hub A', can()), node('hub-b', 'Hub B', can()), node('hub-c', 'Hub C', can())], { status: 'running', kind: 'update', target: { version: '8.9.7' }, startedEpoch: NOW - 100,
    nodes: [{ id: 'hub-b', label: 'Hub B', state: 'installing', stateText: 'Installing', progress: { step: 4, steps: 9, percent: 33, label: 'Install', stepEpoch: NOW - 50, checkedEpoch: NOW - 5 } }],
    progress: { percent: 33, nodes: 1, finished: 0, skipped: 0, failed: 0, currentNode: 'hub-b' } }),
  failed: () => view([node('hub-a', 'Hub A', can()), node('hub-b', 'Hub B', can()), node('hub-c', 'Hub C', can())], { status: 'held', kind: 'update', target: { version: '8.9.7' }, startedEpoch: NOW - 900, reason: 'Stopped at Hub B.',
    nodes: [{ id: 'hub-b', label: 'Hub B', state: 'failed', stateText: 'Update failed', message: 'The node did not come back on 8.9.7.', progress: { step: 7, steps: 9, percent: 66, label: 'Install', stopped: true, stepEpoch: NOW - 800, checkedEpoch: NOW - 30 } }],
    progress: { percent: 66, nodes: 1, finished: 0, skipped: 0, failed: 1, currentNode: 'hub-b' } }),
  rollback: () => view([node('hub-a', 'Hub A', can()), node('hub-b', 'Hub B', can()), node('hub-c', 'Hub C', can())], { status: 'running', kind: 'rollback', target: { version: '8.9.5' }, startedEpoch: NOW - 70,
    nodes: [{ id: 'hub-b', label: 'Hub B', state: 'installing', stateText: 'Installing', progress: { step: 2, steps: 3, percent: 33, label: 'Restore the earlier ASR', stepEpoch: NOW - 20, checkedEpoch: NOW - 3 } }],
    progress: { percent: 33, nodes: 1, finished: 0, skipped: 0, failed: 0, currentNode: 'hub-b' } }),
}
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json', ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    for (const [dev, w, h] of [['desktop', 1440, 900], ['phone', 390, 844]]) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, isMobile: dev === 'phone' })
      await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
      await ctx.route('**/asr/**', r => { const file = path.resolve(__dirname, '..', '..', 'public', path.basename(new URL(r.request().url()).pathname)); return fs.existsSync(file) ? r.fulfill({ path: file }) : r.fulfill({ status: 404, body: '' }) })
      const open = async (name, posts = []) => {
        const page = await ctx.newPage(); const errors = []; page.on('pageerror', e => errors.push(String(e)))
        await page.route('**/updates/api.php', async r => {
          if (r.request().method() === 'POST') { posts.push(JSON.parse(r.request().postData())); return r.fulfill({ contentType: 'application/json', body: JSON.stringify(CASES[name]()) }) }
          return r.fulfill({ contentType: 'application/json', body: JSON.stringify(CASES[name]()) })
        })
        await page.goto(`http://127.0.0.1:${port}/updates/`); await page.waitForSelector('#nodes tbody tr'); await page.waitForTimeout(300)
        return [page, errors]
      }
      const shot = async (p, n) => { if (outDir) await p.evaluate(() => window.scrollTo(0, 0)); if (outDir) await p.addStyleTag({ content: '.topbar,.page-header,header{position:static!important}' }).catch(() => {}); if (outDir) await p.screenshot({ path: path.join(outDir, `${dev}-${n}.png`), fullPage: true }) }
      const noSideways = async (p) => assert.strictEqual(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, 'page scrolls sideways')
      const row = (p, label) => p.locator('#nodes tbody tr', { hasText: label })  // a node's row and the actions line under it
      const acts = (p, label) => p.locator('#nodes tbody tr.update-actions-row', { has: p.locator('button[aria-label$=": ' + label + '"]') })
      // available: both buttons work and ask first, naming the node and version
      let posts = []; let [p, errors] = await open('available', posts)
      assert.ok(await p.locator('.update-actions-row').count() >= 3)
      let said = ''; p.on('dialog', d => { said = d.message(); d.dismiss() })
      await acts(p, 'Hub B').getByRole('button', { name: 'Update now: Hub B' }).click(); await p.waitForTimeout(150)
      assert.ok(said.includes('Hub B') && said.includes('8.9.7') && /Only this node/.test(said), said); assert.strictEqual(posts.length, 0, 'cancelled: nothing sent')
      await acts(p, 'Hub B').getByRole('button', { name: 'Roll back: Hub B' }).click(); await p.waitForTimeout(150)
      assert.ok(said.includes('Hub B') && said.includes('8.9.5') && /ASRPlus on the node stays as it is/.test(said), said); assert.strictEqual(posts.length, 0)
      await shot(p, 'available'); await noSideways(p)
      p.removeAllListeners('dialog'); p.on('dialog', d => d.accept())
      await acts(p, 'Hub B').getByRole('button', { name: 'Update now: Hub B' }).click(); await p.waitForTimeout(250)
      assert.deepStrictEqual(posts.at(-1), { action: 'start', nodes: ['hub-b'] })
      await acts(p, 'Hub C').getByRole('button', { name: 'Roll back: Hub C' }).click(); await p.waitForTimeout(250)
      assert.deepStrictEqual(posts.at(-1), { action: 'rollback', node: 'hub-c', version: '8.9.5' })
      assert.deepStrictEqual(errors, []); await p.close()
      // the ordinary Start updating still sends no node list
      posts = []; ;[p, errors] = await open('available', posts); p.on('dialog', d => d.accept())
      await p.click('#start'); await p.waitForTimeout(250); assert.deepStrictEqual(posts.at(-1), { action: 'start' }); await p.close()
      // unavailable: disabled, with the reason written on the page (visible text, not a tooltip)
      ;[p, errors] = await open('unavailable')
      const b = acts(p, 'Hub B')
      assert.strictEqual(await b.getByRole('button', { name: 'Update now: Hub B' }).isDisabled(), true)
      assert.strictEqual(await b.getByRole('button', { name: 'Roll back: Hub B' }).isDisabled(), true)
      assert.ok(await b.getByText('already on ASR 8.9.7').isVisible()); assert.ok(await b.getByText(WHY).isVisible())
      assert.ok(await acts(p, 'Hub C').getByText('not reporting right now').isVisible())
      assert.strictEqual(await acts(p, 'Hub C').getByRole('button', { name: 'Roll back: Hub C' }).isDisabled(), false)
      // disabled looks disabled in every theme: dimmer, grey, not-allowed cursor, dashed edge
      for (const theme of ['standard', 'dark', 'light', 'ocean', 'matrix']) {
        await p.evaluate(t => { document.documentElement.dataset.theme = t }, theme)
        const look = await p.evaluate(() => { const g = (el) => { const c = getComputedStyle(el); return { o: Number(c.opacity), cur: c.cursor, f: c.filter, bs: c.borderTopStyle } }
          return { off: g(document.querySelector('button[aria-label="Update now: Hub B"]')), on: g(document.querySelector('button[aria-label="Update now: Hub A"]')) } })
        assert.ok(look.off.o < look.on.o && look.off.o <= 0.5, theme + ' dimmer: ' + JSON.stringify(look)); assert.strictEqual(look.off.cur, 'not-allowed', theme); assert.ok(look.off.f.includes('grayscale'), theme); assert.strictEqual(look.off.bs, 'dashed', theme); assert.notStrictEqual(look.on.bs, 'dashed', theme)
      }
      await p.evaluate(() => { document.documentElement.dataset.theme = 'standard' })
      // steady layout: each button sits in the same place whatever the length of any reason text
      const pos = await p.evaluate(() => ['Hub A', 'Hub B', 'Hub C'].map(n => ['Update now', 'Roll back'].map(l => { const r = document.querySelector(`button[aria-label="${l}: ${n}"]`).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.width)] })))
      if (dev === 'desktop') { for (const rowPos of pos) assert.deepStrictEqual(rowPos, pos[0], 'same columns in every row: ' + JSON.stringify(pos)) }
      else { for (const rowPos of pos) assert.strictEqual(rowPos[0][0], pos[0][0][0]); assert.strictEqual(pos[0][1][0], pos[0][0][0], 'one column on a phone') }
      await shot(p, 'unavailable'); await noSideways(p); assert.deepStrictEqual(errors, []); await p.close()
      // older master: no buttons and no column
      ;[p, errors] = await open('older')
      assert.strictEqual(await p.locator('#nodes tbody button', { hasText: /Update now|Roll back/ }).count(), 0); assert.strictEqual(await p.locator('.update-actions-row').count(), 0)
      await shot(p, 'older'); assert.deepStrictEqual(errors, []); await p.close()
      // running: both disabled on every node, with a reason
      ;[p, errors] = await open('running')
      assert.strictEqual(await p.locator('#nodes tbody button', { hasText: /Update now|Roll back/ }).evaluateAll(bs => bs.every(x => x.disabled)), true)
      assert.ok(await acts(p, 'Hub A').getByText('An update or rollback is already running.').isVisible()); assert.ok((await p.textContent('#run-state')).startsWith('ASR 8.9.7'))
      await shot(p, 'running'); await noSideways(p); assert.deepStrictEqual(errors, [])
      // the progress panel is first on the page while an update runs; the plain-words names are used
      const firstId = (pg) => pg.locator('main > section').first().locator('h2').first().getAttribute('id')
      assert.strictEqual(await firstId(p), 'run-title', 'progress first while running')
      assert.ok((await p.locator('#run-title').textContent()) === 'Update progress'); assert.ok(await p.getByRole('button', { name: 'Cancel update' }).isVisible()); await p.close()
      // idle: the panel stays in its old place, and the button is named in plain words
      ;[p, errors] = await open('available'); assert.notStrictEqual(await firstId(p), 'run-title'); assert.ok(await p.getByRole('button', { name: 'Start updating' }).isVisible()); assert.strictEqual(await p.locator('#run-state').textContent(), 'No update yet.'); await p.close()
      // an update that starts while someone is typing does not move the page; it moves when they leave the field
      {
        let now = 'available'; const pg = await ctx.newPage()
        await pg.route('**/updates/api.php', r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(CASES[now]()) }))
        await pg.goto(`http://127.0.0.1:${port}/updates/`); await pg.waitForSelector('#nodes tbody tr')
        await pg.focus('#grace'); now = 'running'; await pg.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await pg.waitForTimeout(400)
        assert.notStrictEqual(await firstId(pg), 'run-title', 'not while typing'); assert.ok(await pg.locator('#run-nodes li').count() >= 1, 'but the data is up to date')
        await pg.evaluate(() => document.activeElement.blur()); await pg.waitForTimeout(300)
        assert.strictEqual(await firstId(pg), 'run-title', 'after leaving the field'); await pg.close()
      }
      // failed: the run shows its failure and the buttons stay off while it is held
      ;[p, errors] = await open('failed')
      assert.ok((await p.textContent('#run-nodes')).includes('Stopped at step 7 of 9')); assert.strictEqual(await acts(p, 'Hub A').getByRole('button', { name: 'Update now: Hub A' }).isDisabled(), true)
      await shot(p, 'failed'); assert.deepStrictEqual(errors, []); await p.close()
      // rollback run: three steps, read from the data, "Rolling back"
      ;[p, errors] = await open('rollback')
      const t = await p.textContent('#run-nodes'); assert.ok(t.includes('Step 2 of 3: Restore the earlier ASR'), t); assert.ok(t.includes('Rolling back'), t)
      assert.ok((await p.textContent('#run-state')).startsWith('Roll back to ASR 8.9.5'), await p.textContent('#run-state'))
      await shot(p, 'rollback'); await noSideways(p); assert.deepStrictEqual(errors, []); await p.close(); await ctx.close()
    }
    console.log('ASRPlus update-now and rollback browser check passed')
  } finally { await browser.close(); php.kill() }
})().catch(e => { console.error(e); process.exit(1) })
