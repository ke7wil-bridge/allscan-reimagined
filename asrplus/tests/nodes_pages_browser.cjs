// Browser check of the Nodes page (master) and the Join page (a node not set up yet), with a fake
// helper behind the API: the flow, the confirmations, refusals, phone layout and no HTML injection.
// Run: node asrplus/tests/nodes_pages_browser.cjs   (PLAYWRIGHT_FROM=<checkout with node_modules>/, SHOTS=<folder> to save screenshots)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-nodes-'))
const shots = process.env.SHOTS || ''; if (shots) fs.mkdirSync(shots, { recursive: true })
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [{ id: 'hub-a', node: '2001', label: 'Hub A', controller: true }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const FP = 'SHA256:Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Njc4OTA'
const base = () => ({ ok: true, role: 'controller', network: 'Test Network', members: [
  { node: '2001', label: 'Hub A', controller: true, address: '', bridgeControl: true },
  { node: '2002', label: 'Pi <b>Three</b>', controller: false, address: '192.168.1.12', bridgeControl: false },
  { node: '2003', label: 'Garage', controller: false, address: 'garage.local', bridgeControl: true }], pending: [] })
const startServer = async (network) => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: network, ASRPLUS_CACHE_DIR: tmp } })
  await new Promise(r => setTimeout(r, 600)); return [php, port]
}
const shot = async (p, name) => { if (shots) await p.addStyleTag({ content: '.topbar,.page-header,header{position:static!important}' }).catch(() => {}); if (shots) await p.screenshot({ path: path.join(shots, name + '.png'), fullPage: true }) }
;(async () => {
  const [php, port] = await startServer(tmp + '/network.json')
  const [php2, port2] = await startServer(tmp + '/missing.json')
  const browser = await chromium.launch()
  try {
    for (const [label, viewport] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
      const ctx = await browser.newContext({ viewport }); await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }, { name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port2}` }])
      await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
      let state = base(); const posts = []
      await ctx.route('**/nodes/api.php', async r => {
        if (r.request().method() !== 'POST') return r.fulfill({ contentType: 'application/json', body: JSON.stringify(state) })
        const body = JSON.parse(r.request().postData()); posts.push(body)
        const answer = (o, status = 200) => r.fulfill({ status, contentType: 'application/json', body: JSON.stringify(o) })
        if (body.action === 'submit') {
          if (body.code === 'bad') return answer({ ok: false, error: 'That join code is damaged. Copy the whole line again.' }, 409)
          state = { ...state, pending: [{ id: 'ab12ab12ab12ab12', node: '2004', label: 'Shed <img src=x onerror=alert(1)>', address: '10.0.0.4', fingerprint: FP, bridgeControl: false, minutesLeft: 58 }] }
          return answer({ ...state, message: 'Request from node 2004 received. Check the fingerprint with that node before you approve.' })
        }
        if (body.action === 'approve') {
          if (body.fingerprint !== FP) return answer({ ok: false, error: 'That fingerprint does not match this request. Nothing was approved.' }, 409)
          state = { ...state, pending: [], members: [...state.members, { node: '2004', label: 'Shed', controller: false, address: '10.0.0.4', bridgeControl: false }] }
          return answer({ ...state, message: 'Approved Shed (node 2004).', approval: 'ASRPLUS-OK-1:SECRETCODE', note: 'Rolling updates are on, but this node is not in them yet.' })
        }
        if (body.action === 'remove') {
          if (body.confirm !== body.node) return answer({ ok: false, error: 'Type the node number again to confirm.' }, 409)
          state = { ...state, members: state.members.filter(m => m.node !== body.node) }; return answer({ ...state, message: `Node ${body.node} removed.` })
        }
        return answer({ ok: false, error: 'Unknown action.' }, 400)
      })
      const open = async (p, url) => { const errors = []; p.on('pageerror', e => errors.push(String(e))); await p.goto(url); await p.waitForTimeout(500); return errors }
      let p = await ctx.newPage(); let alerts = 0; p.on('dialog', d => { alerts++; d.dismiss() })
      let errors = await open(p, `http://127.0.0.1:${port}/nodes/`)
      assert.strictEqual(await p.locator('#members .nodes-row').count(), 3)
      assert.ok((await p.textContent('#members')).includes('Pi <b>Three</b>'), 'labels are text, not HTML')
      assert.strictEqual(await p.locator('#members b').count(), 0)
      assert.ok((await p.textContent('#bridge-list')).includes('Bridge control is off'))
      assert.strictEqual(await p.locator('#members .nodes-row', { hasText: 'Hub A' }).locator('button').count(), 0, 'the master has no Remove')
      await shot(p, `nodes-${label}-1-list`)
      // a bad code shows its reason and nothing is waiting
      await p.fill('#join-code', 'bad'); await p.click('#join-submit'); await p.waitForTimeout(300)
      assert.ok((await p.textContent('#notice')).includes('damaged')); assert.strictEqual(await p.locator('#pending button').count(), 0)
      // a good code waits with its fingerprint; the textarea is cleared
      await p.fill('#join-code', 'ASRPLUS-JOIN-1:good'); await p.click('#join-submit'); await p.waitForTimeout(300)
      assert.strictEqual(await p.inputValue('#join-code'), ''); assert.ok((await p.textContent('#pending')).includes(FP))
      assert.ok((await p.textContent('#pending')).includes('<img src=x'), 'a hostile label stays text'); assert.strictEqual(await p.locator('#pending img').count(), 0)
      await shot(p, `nodes-${label}-2-waiting`)
      // approve with the wrong fingerprint is refused and nothing changes
      await p.click('#pending >> text=Approve'); await p.waitForSelector('#nodes-dialog[open]')
      assert.ok((await p.textContent('#nodes-dialog-text')).includes('Bridge control will be off'))
      await shot(p, `nodes-${label}-3-approve-dialog`)
      await p.fill('#nodes-dialog-field', 'SHA256:wrong'); await p.click('#nodes-dialog-yes'); await p.waitForTimeout(300)
      assert.ok((await p.textContent('#notice')).includes('does not match')); assert.strictEqual(await p.locator('#members .nodes-row').count(), 3)
      assert.strictEqual(await p.locator('#approval-box').isHidden(), true)
      // cancel does nothing
      const before = posts.length
      await p.click('#pending >> text=Approve'); await p.waitForSelector('#nodes-dialog[open]'); await p.click('#nodes-dialog-no'); await p.waitForTimeout(200)
      assert.strictEqual(posts.length, before)
      // the right fingerprint approves; the approval code shows once and can be hidden
      await p.click('#pending >> text=Approve'); await p.waitForSelector('#nodes-dialog[open]')
      await p.fill('#nodes-dialog-field', FP); await p.click('#nodes-dialog-yes'); await p.waitForTimeout(300)
      assert.strictEqual(await p.inputValue('#approval-code'), 'ASRPLUS-OK-1:SECRETCODE'); assert.strictEqual(await p.locator('#members .nodes-row').count(), 4)
      assert.ok((await p.textContent('#notice')).includes('Rolling updates are on'))
      await shot(p, `nodes-${label}-4-approved`)
      await p.click('#approval-hide'); assert.strictEqual(await p.inputValue('#approval-code'), ''); assert.strictEqual(await p.locator('#approval-box').isHidden(), true)
      // remove asks for the number
      await p.click('#members .nodes-row:has-text("Garage") >> text=Remove'); await p.waitForSelector('#nodes-dialog[open]')
      await shot(p, `nodes-${label}-5-remove-dialog`)
      await p.fill('#nodes-dialog-field', '9999'); await p.click('#nodes-dialog-yes'); await p.waitForTimeout(300)
      assert.ok((await p.textContent('#notice')).includes('Type the node number')); assert.strictEqual(await p.locator('#members .nodes-row').count(), 4)
      await p.click('#members .nodes-row:has-text("Garage") >> text=Remove'); await p.waitForSelector('#nodes-dialog[open]')
      await p.fill('#nodes-dialog-field', '2003'); await p.click('#nodes-dialog-yes'); await p.waitForTimeout(300)
      assert.strictEqual(await p.locator('#members .nodes-row').count(), 3)
      assert.strictEqual(alerts, 0, 'no script ran')
      assert.strictEqual(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, 'no sideways scroll')
      assert.deepStrictEqual(errors, []); await p.close()
      // every POST carried only expected keys
      for (const b of posts) assert.ok(Object.keys(b).every(k => ['action', 'code', 'id', 'fingerprint', 'node', 'confirm'].includes(k)), JSON.stringify(b))
      // Join page on a node that is not set up
      const jctx = ctx; let jstate = { ok: true, role: 'none', joining: null }; const jposts = []
      await jctx.unroute('**/nodes/api.php')
      await jctx.route('**/nodes/api.php', async r => {
        if (r.request().method() !== 'POST') return r.fulfill({ contentType: 'application/json', body: JSON.stringify(jstate) })
        const body = JSON.parse(r.request().postData()); jposts.push(body)
        const answer = (o, status = 200) => r.fulfill({ status, contentType: 'application/json', body: JSON.stringify(o) })
        if (body.action === 'join-start') {
          if (!/^[0-9]{3,10}$/.test(body.node)) return answer({ ok: false, error: 'a node number is 3 to 10 digits' }, 409)
          jstate = { ok: true, role: 'none', joining: { node: body.node, label: body.label } }
          return answer({ ...jstate, code: 'ASRPLUS-JOIN-1:abc', fingerprint: FP, bridgeControl: body.allowBridgeControl, message: 'Join code ready. It lasts one hour and works once.' })
        }
        if (body.action === 'finish') { if (!body.code.startsWith('ASRPLUS-OK-1:')) return answer({ ok: false, error: 'that code is not the right kind' }, 409); jstate = { ok: true, role: 'member' }; return answer({ ...jstate, message: 'Node 2010 is ready.' }) }
        return answer({ ok: false, error: 'no' }, 400)
      })
      p = await ctx.newPage(); errors = await open(p, `http://127.0.0.1:${port2}/nodes/`)  // not a master: sent to the Join page
      assert.ok(p.url().endsWith('/join/'), p.url())
      await p.waitForTimeout(300); assert.ok((await p.textContent('h1')).includes('Join a network'))
      assert.strictEqual(await p.locator('#finish-section').isHidden(), true); await shot(p, `join-${label}-1-start`)
      await p.fill('#j-node', 'abc'); await p.click('#j-start'); await p.waitForTimeout(300); assert.ok((await p.textContent('#notice')).includes('3 to 10 digits'))
      await p.fill('#j-node', '2010'); await p.fill('#j-address', '192.168.1.20'); await p.fill('#j-label', 'Pi Ten'); await p.click('#j-start'); await p.waitForTimeout(300)
      assert.strictEqual(jposts.at(-1).allowBridgeControl, false, 'bridge control is off unless ticked')
      assert.strictEqual(await p.inputValue('#j-code'), 'ASRPLUS-JOIN-1:abc'); assert.strictEqual(await p.textContent('#j-fingerprint'), FP)
      assert.ok((await p.textContent('#j-bridge-note')).includes('OFF')); assert.strictEqual(await p.locator('#finish-section').isVisible(), true)
      await shot(p, `join-${label}-2-code`)
      await p.fill('#j-approval', 'hello'); await p.click('#j-finish'); await p.waitForTimeout(300); assert.ok((await p.textContent('#notice')).includes('not the right kind'))
      await p.fill('#j-approval', 'ASRPLUS-OK-1:xyz'); await p.click('#j-finish'); await p.waitForTimeout(300)
      assert.ok((await p.textContent('#notice')).includes('ready')); assert.strictEqual(await p.inputValue('#j-approval'), '')
      assert.strictEqual(await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true)
      await shot(p, `join-${label}-3-done`)
      assert.deepStrictEqual(errors, []); await p.close(); await ctx.close()
    }
    console.log('ASRPlus Nodes and Join pages browser check passed')
  } finally { await browser.close(); php.kill(); php2.kill() }
})().catch(e => { console.error(e); process.exit(1) })
