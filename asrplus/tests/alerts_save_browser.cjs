// Browser check of the Alerts page: a save redraws only the part it saved. A value typed in another
// part (Report email) and not saved yet stays, and a button pressed while another save is still
// running says so instead of doing nothing.
// Run: node asrplus/tests/alerts_save_browser.cjs   (PLAYWRIGHT_FROM=<checkout with node_modules>/)
const { createRequire } = require('module')
const { chromium } = createRequire(process.env.PLAYWRIGHT_FROM || __filename)('playwright')
const { spawn } = require('child_process'); const fs = require('fs'); const os = require('os'); const path = require('path'); const net = require('net'); const assert = require('assert')
const web = path.resolve(__dirname, '..', 'web'); const stub = path.resolve(__dirname, 'test_web_stub_asr.php')
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'asrplus-alerts-'))
fs.writeFileSync(tmp + '/network.json', JSON.stringify({ schema: 1, networkId: 'test-net', name: 'Test Network', hubs: [{ id: 'hub-a', node: '2001', label: 'Hub A', controller: true, address: '127.0.0.1' }] }))
const free = () => new Promise(r => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => r(p)) }) })
const state = { down: 5, top: 10 }
const answer = () => ({ ok: true, on: false, eventNames: { down: 'A node is down' }, events: { down: true }, thresholds: { downMinutes: state.down, staleMinutes: 10, capacityPercent: 90, reminderHours: 0 },
  thresholdRange: { downMinutes: [1, 999], staleMinutes: [1, 999], capacityPercent: [1, 100], reminderHours: [0, 99] }, quiet: { on: false, start: '22:00', end: '07:00' },
  reports: { on: false, daily: true, weekly: false, time: '07:00', weekday: 0, top: state.top, channels: [] }, reportState: {}, drift: { on: false, files: ['/etc/a'] },
  active: [], channels: [], types: { ntfy: 'ntfy' }, maxChannels: 5, history: [], message: 'Saved.' })
;(async () => {
  const port = await free()
  const php = spawn('/usr/bin/php', ['-S', `127.0.0.1:${port}`, '-t', web], { stdio: 'ignore', env: { ...process.env, ASRPLUS_ASR_COMMON: stub, ASRPLUS_NETWORK_PATH: tmp + '/network.json' } })
  await new Promise(r => setTimeout(r, 600))
  const browser = await chromium.launch()
  try {
    const ctx = await browser.newContext(); await ctx.addCookies([{ name: 'stub_user', value: 'admin', url: `http://127.0.0.1:${port}` }])
    await ctx.route('**/asr/**', r => r.fulfill({ status: 404, body: '' }))
    const posts = []; let slow = true
    await ctx.route('**/alerts/api.php', async r => {
      if (r.request().method() === 'POST') {
        const body = JSON.parse(r.request().postData()); posts.push(body)
        if (body.settings.thresholds) state.down = body.settings.thresholds.downMinutes
        if (body.settings.reports) state.top = body.settings.reports.top
        if (slow && !body.settings.reports) await new Promise(x => setTimeout(x, 700))
      }
      return r.fulfill({ contentType: 'application/json', body: JSON.stringify(answer()) })
    })
    const p = await ctx.newPage(); const errors = []; p.on('pageerror', e => errors.push(String(e)))
    await p.goto(`http://127.0.0.1:${port}/alerts/`); await p.waitForSelector('#r-top'); await p.waitForTimeout(300)
    // Press Save (slow), type a Report email value meanwhile, press its Save: it is refused with a message, not lost silently.
    await p.fill('#downMinutes', '6'); await p.click('#save'); await p.waitForTimeout(100)
    await p.fill('#r-top', '11')
    await p.evaluate(() => { document.getElementById('r-save').disabled = false; document.getElementById('r-save').click() })
    assert.match(await p.textContent('#notice'), /still being saved/i)
    await p.waitForTimeout(1000)
    assert.strictEqual(await p.inputValue('#downMinutes'), '6', 'the saved part shows the saved value')
    assert.strictEqual(await p.inputValue('#r-top'), '11', 'an unsaved value in another part is kept')
    assert.strictEqual(posts.length, 1)
    // Now its own Save sends it, and the page shows it after.
    await p.click('#r-save'); await p.waitForTimeout(400)
    assert.strictEqual(posts.length, 2); assert.strictEqual(posts[1].settings.reports.top, 11)
    assert.strictEqual(await p.inputValue('#r-top'), '11')
    await p.reload(); await p.waitForSelector('#r-top'); await p.waitForTimeout(300)
    assert.strictEqual(await p.inputValue('#r-top'), '11'); assert.strictEqual(await p.inputValue('#downMinutes'), '6')
    assert.deepStrictEqual(errors, [])
    console.log('alerts save browser check: PASS')
  } finally { await browser.close(); php.kill(); fs.rmSync(tmp, { recursive: true, force: true }) }
})().catch(e => { console.error(e); process.exit(1) })
