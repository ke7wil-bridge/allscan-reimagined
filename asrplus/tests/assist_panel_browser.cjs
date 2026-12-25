// Browser check of the ASR Assist panel with a fake dashboard. Run: node asrplus/tests/assist_panel_browser.cjs
const { chromium } = require('playwright'); const path = require('path'); const assert = require('assert')
;(async () => {
  const b = await chromium.launch(); const p = await b.newPage()
  await p.setContent('<section id="command-center"></section><dialog id="appearance-settings-dialog"><form method="dialog"><button>Done</button></form></dialog>')
  await p.addScriptTag({ path: path.join(__dirname, '../web/assist.js') })
  await p.evaluate(() => {
    window.calls = []
    const cards = [{ id: 'dmr', title: 'DMR', mode: 'dmr', cardType: 'standard', kickControl: true, clients: [{ identity: 'W1AW', clientId: 'c1' }] },
      { id: 'net-ysf', title: 'Net Bridge', mode: 'ysf', cardType: 'net', selected: true, linkControl: true, netKey: 'ysf', netLabel: 'YSF' },
      { id: 'net-dmr', title: 'Net Bridge', mode: 'dmr', cardType: 'net', netKey: 'dmr', netLabel: 'DMR' }]
    window.bcalls = []; window.allowBridge = true; window.xcalls = []
    const hubs = [{ id: 'h1', name: 'Hub One', node: '100001', bridgeCards: cards }, { id: 'h2', name: 'Hub Two', node: '100002', bridgeCards: [] }]
    window.asrplusAssistInit({ hubs: () => hubs, selectedHub: () => hubs[0], hubAllows: (h, a) => a !== 'bridgeControl' || window.allowBridge, bansCall: async body => { window.xcalls.push(['ban', body]); return { ok: true, message: 'Done: ' + body.action } },
      schedCall: async body => { if (!body) return { ok: true, on: true, nodes: [{ id: 'n1', node: '100001', label: 'Hub One', allowed: true, scheduleControl: { schedules: [{ name: 'nightly', state: 'active' }], timers: [{ unit: 'backup.timer', found: true, active: true }] } }] }; window.xcalls.push(['sched', body]); return { ok: true, message: 'Done: ' + body.op } },
      bridgeControl: async (h, c, op, v, x) => { window.bcalls.push([h.id, c.id, op, v == null ? '' : v, x && x.clientId || '']) }, control: async (...a) => { window.calls.push(a.map(x => x && x.id ? x.id : x)) } })
  })
  await p.locator('#asr-assist-box summary').click()
  const ask = async t => { await p.fill('#asr-assist-input', t); await p.click('#asr-assist-form button[type=submit]'); await p.waitForTimeout(80) }
  await ask('connect to 12345'); await ask('on hub two disconnect from 54321'); await ask('what is the weather'); await ask('connect to 12')
  const calls = await p.evaluate(() => window.calls)
  assert.deepStrictEqual(calls, [['h1', 'connect', '12345', false, ''], ['h2', 'disconnect', '54321', false, '']])
  const log = await p.locator('#asr-assist-log').innerText()
  assert(/only help with this network/.test(log) && /3 to 10 digits/.test(log), log)
  await ask('kick w1aw'); await ask('kick W1AW from DMR'); await ask('net mode dmr'); await ask('net connect to 5 3 4 3 0'); await ask('net disconnect')
  await ask('kick nobody'); await ask('net mode bogus'); await ask('kick W1AW on hub two')
  assert.deepStrictEqual(await p.evaluate(() => window.bcalls), [['h1', 'dmr', 'kick', 'W1AW', 'c1'], ['h1', 'dmr', 'kick', 'W1AW', 'c1'],
    ['h1', 'net-ysf', 'mode', 'dmr', ''], ['h1', 'net-ysf', 'connect', '53430', ''], ['h1', 'net-ysf', 'disconnect', '', '']])
  await p.evaluate(() => { window.allowBridge = false }); await ask('net disconnect')
  const log2 = await p.locator('#asr-assist-log').innerText()
  assert(/Bridge controls are turned off/.test(log2), log2)
  assert.strictEqual((await p.evaluate(() => window.bcalls)).length, 5, 'nothing runs when bridge controls are off')
  await ask('ban w1aw for 1 hour'); await ask('unban node 12345'); await ask('pause schedule nightly for 1 hour'); await ask('disable timer backup'); await ask('pause schedule nope')
  assert.deepStrictEqual(await p.evaluate(() => window.xcalls), [
    ['ban', { action: 'ban', kind: 'callsign', value: 'W1AW', duration: '1h', reason: 'ASR Assist' }],
    ['ban', { action: 'unban', kind: 'node', value: '12345' }],
    ['sched', { action: 'act', node: 'n1', kind: 'schedule', name: 'nightly', op: 'pause-60' }],
    ['sched', { action: 'act', node: 'n1', kind: 'timer', name: 'backup.timer', op: 'disable' }]])
  assert(/do not see a schedule called "nope"/.test(await p.locator('#asr-assist-log').innerText()))
  assert.strictEqual(await p.locator('#asr-assist-talk').isHidden(), true, 'mic off by default')
  assert.strictEqual(await p.locator('#aa-speak').isChecked(), false, 'read-aloud off by default')
  console.log('ASRPlus ASR Assist browser check passed'); await b.close()
})().catch(e => { console.error(e); process.exit(1) })
