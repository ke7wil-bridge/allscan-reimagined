import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync, mkdirSync } from 'node:fs'
const buildVersion = readFileSync('src/lib/allscanLive.ts', 'utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const evidence = process.env.ASR_ASSISTANT_EVIDENCE_DIR
if (evidence) mkdirSync(evidence, { recursive: true })
const socket = createServer(); await new Promise(r => socket.listen(0, '127.0.0.1', r)); const port = socket.address().port; await new Promise(r => socket.close(r))
const url = `http://127.0.0.1:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
const items = [
  ['node_identity.node', 'This node', 'Node number', false], ['node_identity.callsign', 'This node', 'Callsign', false],
  ['node_identity.description', 'This node', 'Description', false], ['node_identity.location', 'This node', 'Location', true],
  ['connections.node', 'Connected nodes', 'Node numbers', false], ['connections.callsign', 'Connected nodes', 'Callsigns', false],
  ['current_talker.callsign', 'Who is talking now', 'Callsigns', false], ['recent_talkers.callsign', 'Recently heard', 'Callsigns', false],
  ['bridge_status.name', 'Bridges', 'Bridge names', false], ['bridge_status.state', 'Bridges', 'Bridge state', false],
].map(([key, group, label, priv]) => ({ key, group, label, private: priv }))
const themes = [['standard', 'dark'], ['standard', 'light'], ['deep-ocean-animated', 'dark'], ['matrix', 'dark'], ['lcars-frame', 'dark']]
let browser
try {
  let ready = false; for (let i = 0; i < 120; i++) { try { if ((await fetch(url, { signal: AbortSignal.timeout(1000) })).ok) { ready = true; break } } catch { /* retry */ } await new Promise(r => setTimeout(r, 100)) } assert(ready)
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  for (const fixture of ['off', 'guest', 'user-chat', 'user-error', 'admin-settings']) {
    for (const mobile of fixture === 'admin-settings' || fixture === 'user-chat' ? [false, true] : [false]) {
      const page = await browser.newPage({ viewport: mobile ? { width: 390, height: 844 } : { width: 1280, height: 900 } })
      const server = { enabled: fixture === 'user-chat' || fixture === 'user-error', provider: 'quick', localUrl: '', cloudUrl: 'https://api.openai.com/v1', model: '', share: [], keySaved: false }
      const seen = { status: 0, ask: [], save: [], connect: [], restart: 0 }
      await page.route('**/*', async route => {
        const req = route.request(), u = new URL(req.url()), action = u.searchParams.get('action')
        if (u.origin !== new URL(url).origin) return route.abort()
        if (['release-status', 'update-check'].includes(action)) { const version = JSON.parse(readFileSync('package.json', 'utf8')).version; return route.fulfill({ json: { ok: true, status: 'current', updateAvailable: false, installedVersion: version, availableVersion: version, installedLabel: buildVersion, availableLabel: buildVersion } }) }
        if (action === 'runtime-config') { const response = await route.fetch(); return route.fulfill({ response, json: { ...await response.json(), versionLabel: buildVersion } }) }
        if (action === 'auth-status' && ['guest', 'user-chat', 'user-error'].includes(fixture)) {
          const response = await route.fetch(), payload = await response.json(), signed = fixture !== 'guest'
          return route.fulfill({ response, json: { ...payload, loggedIn: signed, isAdmin: false, canModify: signed, canWrite: false, permission: signed ? 4 : 0 } })
        }
        if (u.pathname.endsWith('/astapi/cmd.php')) { seen.restart++; return route.fulfill({ body: 'ok' }) }
        if (u.pathname.endsWith('/astapi/connect.php')) { seen.connect.push(Object.fromEntries(new URLSearchParams(req.postData() || ''))); return route.fulfill({ body: 'Connected 2000' }) }
        if (action === 'assistant-status') {
          seen.status++; assert.equal(req.method(), 'GET')
          const admin = fixture === 'admin-settings' || fixture === 'off'
          return route.fulfill({ json: { ok: true, enabled: server.enabled, mode: server.provider, canUse: server.enabled && fixture !== 'guest', canAct: server.enabled && fixture === 'user-chat', canConfigure: admin, ...(admin ? { settings: { provider: server.provider, localUrl: server.localUrl, cloudUrl: server.cloudUrl, model: server.model, share: server.share, items, keySaved: server.keySaved } } : {}) } })
        }
        if (action === 'assistant-ask') {
          assert.equal(req.method(), 'POST'); assert.equal(req.headers()['x-asr-requested-with'], 'assistant')
          const text = new URLSearchParams(req.postData() || '').get('text'); seen.ask.push(text)
          if (fixture === 'user-error') return route.fulfill({ status: 502, json: { ok: false, error: 'The model could not be reached.' } })
          if (text === 'connect to 2000') return route.fulfill({ json: { ok: true, text: 'Sending: connect 2000.', tools: [], mode: 'quick', actions: [{ action: 'connect', node: '2000' }, { action: 'connect', node: '3000' }] } })
          if (text === 'restart asterisk') return route.fulfill({ json: { ok: true, text: 'Restarting.', tools: [], mode: 'quick', actions: [{ action: 'restart_asterisk' }] } })
          if (text === 'connect to 9; reboot') return route.fulfill({ json: { ok: true, text: 'No.', tools: [], mode: 'quick', actions: [{ action: 'restart', node: '9' }] } })
          return route.fulfill({ json: { ok: true, text: text.includes('<') ? 'Plain <b>text</b> only' : '2 node(s) linked: HUB 2000, W1AW 1234.', tools: ['connections'], mode: 'quick' } })
        }
        if (action === 'assistant-settings-save') {
          assert.equal(req.method(), 'POST'); assert.equal(req.headers()['x-asr-requested-with'], 'assistant-settings')
          const body = Object.fromEntries(new URLSearchParams(req.postData() || '')); seen.save.push(body)
          Object.assign(server, { enabled: body.enabled === '1', provider: body.provider, localUrl: body.localUrl, cloudUrl: body.cloudUrl, model: body.model, share: JSON.parse(body.shareJson) })
          if (body.apiKey) server.keySaved = true
          if (body.clearKey === '1' && !body.apiKey) server.keySaved = false
          return route.fulfill({ json: { ok: true, enabled: server.enabled, mode: server.provider, canUse: server.enabled, canConfigure: true, settings: { provider: server.provider, localUrl: server.localUrl, cloudUrl: server.cloudUrl, model: server.model, share: server.share, items, keySaved: server.keySaved } } })
        }
        return route.continue()
      })
      await page.goto(url, { waitUntil: 'domcontentloaded' }); await page.locator('.allscan-dashboard').waitFor()
      const closeUpdate = page.getByRole('button', { name: 'Close Update ASR' }); if (await closeUpdate.count()) await closeUpdate.click()
      const launch = page.locator('.asr-assistant-launch')
      const shot = async (name, theme, mode) => {
        if (!evidence) return
        await page.evaluate(([t, m]) => { for (const el of [document.documentElement, document.body]) { el.dataset.asrTheme = t; el.dataset.asrMode = m } }, [theme, mode])
        await page.waitForTimeout(150)
        await page.screenshot({ path: `${evidence}/${name}-${theme}-${mode}-${mobile ? 'mobile' : 'desktop'}.png` })
      }
      // ASR Assist settings live in ASR Settings > My Account, which links here with ?assistant=1 (not in the Admin menu).
      const openAssistantMenu = async () => {
        await page.locator('.allscan-menu-button').click()
        await page.locator('.allscan-menu-proxy-row').filter({ hasText: /^Admin$/ }).click()
        assert.equal(await page.getByRole('menuitem', { name: 'ASR Assist', exact: true }).count(), 0, 'no ASR Assist item in the Admin menu')
        await page.keyboard.press('Escape')
        await page.goto(url + (url.includes('?') ? '&' : '?') + 'assistant=1', { waitUntil: 'domcontentloaded' })
      }
      if (fixture === 'guest') {
        await page.waitForTimeout(500)
        assert.equal(await launch.count(), 0); assert.equal(seen.status, 0, 'guest makes no assistant request'); assert.deepEqual(seen.ask, [])
      } else if (fixture === 'off') {
        await page.waitForTimeout(500)
        assert.equal(await launch.count(), 0, 'no chat button when off'); assert.deepEqual(seen.ask, [])
        const chunks = []; page.on('request', r => { if (/Assistant(Chat|Settings)/.test(r.url())) chunks.push(r.url()) }); assert.deepEqual(chunks, [])
        await openAssistantMenu()
        const dialog = page.getByRole('dialog', { name: 'ASR Assist' }); await dialog.waitFor()
        assert.equal(await dialog.getByRole('checkbox', { name: /Turn on ASR Assist/ }).isChecked(), false, 'off by default')
        assert.equal(await dialog.getByRole('radio', { name: /Quick answers/ }).isChecked(), true)
        assert.equal(await dialog.locator('.asr-assistant-share input:checked').count(), 0, 'nothing ticked by default')
        assert.equal(await dialog.locator('.asr-assistant-share').evaluate(el => el.disabled), true, 'checklist inactive with Quick answers')
        assert.equal(await dialog.getByText(/password/i).count() > 0, true); assert.equal(await dialog.getByLabel(/password|secret|token/i).count(), 0, 'no secret can be ticked')
      } else if (fixture === 'admin-settings') {
        await openAssistantMenu()
        const dialog = page.getByRole('dialog', { name: 'ASR Assist' }); await dialog.waitFor()
        await dialog.getByRole('radio', { name: /cloud model/i }).check()
        assert.equal(await dialog.locator('.asr-assistant-share').evaluate(el => el.disabled), false)
        await dialog.getByLabel('Model name').fill('gpt-test')
        const key = dialog.getByLabel('API key'); assert.equal(await key.getAttribute('type'), 'password')
        assert.equal(await key.getAttribute('placeholder'), 'Paste your key')
        await key.fill('sk-test-browser-key')
        await dialog.getByLabel('Callsigns').first().check().catch(() => {})
        await dialog.locator('label', { hasText: 'Bridge state' }).locator('input').check()
        await dialog.getByRole('checkbox', { name: /Turn on ASR Assist/ }).check()
        await shot('settings-cloud', 'standard', 'dark')
        await dialog.getByRole('button', { name: 'Save', exact: true }).click(); await dialog.getByText('Saved.').waitFor()
        assert.equal(seen.save.length, 1); const sent = seen.save[0]
        assert.equal(sent.provider, 'cloud'); assert.equal(sent.enabled, '1'); assert.equal(sent.apiKey, 'sk-test-browser-key'); assert(JSON.parse(sent.shareJson).includes('bridge_status.state'))
        assert.equal(await key.inputValue(), '', 'key field cleared after save')
        assert.equal(await key.getAttribute('placeholder'), 'Saved. Leave blank to keep it.')
        assert.equal(await dialog.getByText('sk-test-browser-key').count(), 0, 'key never shown again')
        await dialog.getByRole('button', { name: 'Close', exact: true }).click(); await dialog.waitFor({ state: 'detached' })
        await launch.waitFor()
        await openAssistantMenu()
        const again = page.getByRole('dialog', { name: 'ASR Assist' }); await again.waitFor()
        assert.equal(await again.getByLabel('API key').inputValue(), ''); assert.equal(await again.getByLabel('API key').getAttribute('placeholder'), 'Saved. Leave blank to keep it.')
        await again.getByRole('button', { name: 'Save', exact: true }).click(); await again.getByText('Saved.').waitFor()
        assert.equal(seen.save[1].apiKey, '', 'blank key keeps the old one')
        assert.equal(await again.locator('.asr-assistant-share input:checked').count() >= 1, true, 'ticks persisted')
        await again.getByRole('button', { name: 'Remove saved key' }).click(); await again.getByRole('button', { name: 'Save', exact: true }).click(); await again.getByText('Saved.').waitFor()
        assert.equal(seen.save[2].clearKey, '1')
        assert(await again.evaluate(el => el.scrollWidth <= el.clientWidth + 2), 'no horizontal overflow')
        for (const [theme, mode] of themes) await shot('settings-cloud', theme, mode)
      } else {
        await launch.waitFor(); assert.equal(await page.getByRole('menuitem', { name: 'ASR Assist', exact: true }).count(), 0, 'non-admin has no settings entry')
        await launch.click()
        const chat = page.getByRole('region', { name: 'ASR Assist' }); await chat.waitFor()
        await chat.getByLabel('Your question').fill(fixture === 'user-error' ? 'who is connected?' : 'who is connected <b>?')
        await chat.getByRole('button', { name: 'Send' }).click()
        if (fixture === 'user-error') { await chat.getByText('The model could not be reached.').waitFor(); assert.equal(await chat.locator('[data-who="assistant"]').count(), 0, 'no fallback answer') }
        else {
          await chat.getByText('Plain <b>text</b> only').waitFor(); assert.equal(await chat.locator('b').count(), 0, 'reply is plain text')
          await chat.getByLabel('Your question').fill('who is connected?'); await chat.getByRole('button', { name: 'Send' }).click()
          await chat.getByText(/2 node\(s\) linked/).waitFor(); assert.equal(seen.ask.length, 2)
          await chat.getByLabel('Your question').fill('connect to 9; reboot'); await chat.getByRole('button', { name: 'Send' }).click()
          await chat.getByText('No.').waitFor(); assert.deepEqual(seen.connect, [], 'unknown action from the server is never run')
          await chat.getByLabel('Your question').fill('restart asterisk'); await chat.getByRole('button', { name: 'Send' }).click()
          await chat.getByText('Restarting.').waitFor(); await page.waitForTimeout(400); assert.equal(seen.restart, 0, 'a non-admin can never restart Asterisk through ASR Assist')
          await chat.getByLabel('Your question').fill('connect to 2000'); await chat.getByRole('button', { name: 'Send' }).click()
          await chat.getByText('Sending: connect 2000.').waitFor(); await page.waitForTimeout(600)
          assert.equal(seen.connect.length, 1, 'exactly one action runs, no confirm tap'); assert.equal(seen.connect[0].button, 'connect'); assert.equal(seen.connect[0].remotenode, '2000')
          assert.equal(await chat.getByRole('button', { name: /talk/i }).count(), 0, 'voice is off until the user opts in')
          assert.equal(await chat.getByRole('checkbox').count() + await chat.locator('select, input[type=range]').count(), 0, 'no voice settings inside the chat window')
          assert(await chat.evaluate(el => el.getBoundingClientRect().right <= innerWidth && el.getBoundingClientRect().left >= 0), 'panel fits viewport')
          for (const [theme, mode] of themes) await shot('chat', theme, mode)
        }
      }
      await page.close()
    }
  }
  console.log('assistant browser self-test passed')
} finally { await browser?.close(); vite.kill() }
