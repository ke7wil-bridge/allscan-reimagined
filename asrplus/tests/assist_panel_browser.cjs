// Browser check of the ASR Assist panel with a fake dashboard. Run: node asrplus/tests/assist_panel_browser.cjs
const { chromium } = require('playwright'); const path = require('path'); const assert = require('assert')
;(async () => {
  const b = await chromium.launch(); const p = await b.newPage()
  await p.setContent('<section id="command-center"></section><dialog id="appearance-settings-dialog"><form method="dialog"><button>Done</button></form></dialog>')
  await p.addScriptTag({ path: path.join(__dirname, '../web/assist.js') })
  await p.evaluate(() => {
    window.calls = []
    const hubs = [{ id: 'h1', name: 'Hub One', node: '100001' }, { id: 'h2', name: 'Hub Two', node: '100002' }]
    window.asrplusAssistInit({ hubs: () => hubs, selectedHub: () => hubs[0], hubAllows: () => true, control: async (...a) => { window.calls.push(a.map(x => x && x.id ? x.id : x)) } })
  })
  await p.locator('#asr-assist-box summary').click()
  const ask = async t => { await p.fill('#asr-assist-input', t); await p.click('#asr-assist-form button[type=submit]'); await p.waitForTimeout(80) }
  await ask('connect to 12345'); await ask('on hub two disconnect from 54321'); await ask('what is the weather'); await ask('connect to 12')
  const calls = await p.evaluate(() => window.calls)
  assert.deepStrictEqual(calls, [['h1', 'connect', '12345', false, ''], ['h2', 'disconnect', '54321', false, '']])
  const log = await p.locator('#asr-assist-log').innerText()
  assert(/only help with this network/.test(log) && /3 to 10 digits/.test(log), log)
  assert.strictEqual(await p.locator('#asr-assist-talk').isHidden(), true, 'mic off by default')
  assert.strictEqual(await p.locator('#aa-speak').isChecked(), false, 'read-aloud off by default')
  console.log('ASRPlus ASR Assist browser check passed'); await b.close()
})().catch(e => { console.error(e); process.exit(1) })
