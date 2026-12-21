#!/usr/bin/env node
// Browser test of optional passkey sign-in UI (issue #434).
// Uses the Vite mock dashboard with a Chromium virtual WebAuthn authenticator,
// so real navigator.credentials ceremonies run against mocked ASR endpoints.
// Server-side verification is covered by asr-passkeys-self-test.py.
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { generateKeyPairSync } from 'node:crypto'
import { readFileSync } from 'node:fs'

const assert = (value, message) => { if (!value) throw new Error(message) }
const buildVersion = readFileSync('src/lib/allscanLive.ts', 'utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const b64u = (buffer) => Buffer.from(buffer).toString('base64url')
let passed = 0
const posted = (state, action) => {
  const post = state.posts.find((entry) => entry.action === action)
  if (!post) throw new Error(`no ${action} request was sent`)
  return post
}
const pass = (label) => { passed += 1; console.log('PASS', label) }

const listener = createServer()
await new Promise((resolve, reject) => { listener.once('error', reject); listener.listen(0, '127.0.0.1', resolve) })
const port = listener.address().port
await new Promise((resolve) => listener.close(resolve))
// localhost is a secure context and a valid WebAuthn RP ID.
const url = `http://localhost:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })

const signedOut = { ok: true, loggedIn: false, username: '', permission: 0, publicPermission: 0, canRead: false, canModify: false, canWrite: false, isAdmin: false }
const admin = { ok: true, loggedIn: true, username: 'qa-admin', permission: 4, publicPermission: 0, canRead: true, canModify: true, canWrite: false, isAdmin: false }

let browser
try {
  let ready = false
  for (let i = 0; i < 150; i++) { try { if ((await fetch(`http://127.0.0.1:${port}/asr/`, { signal: AbortSignal.timeout(2000) })).ok) { ready = true; break } } catch { /* starting */ } await delay(100) }
  assert(ready, 'Vite unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })

  async function makeContext({ enabled, method }) {
    const context = await browser.newContext({ viewport: { width: 1280, height: 860 } })
    const state = { auth: method ? { ...admin, authMethod: method, passkeysEnabled: enabled } : { ...signedOut, passkeysEnabled: enabled }, posts: [], credentials: [] }
    await context.route('**/asr/user/**', (route) => route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>AllScan Login</title><h1>Password login page</h1>' }))
    await context.route('**/asr-api.php?action=auth-status', (route) => route.fulfill({ json: state.auth }))
    // The generic mock advertises an old version; keep the update notice out of the way.
    await context.route('**/asr-api.php?action=runtime-config', async (route) => {
      const response = await route.fetch()
      await route.fulfill({ response, json: { ...await response.json(), versionLabel: buildVersion } })
    })
    await context.route('**/asr-api.php?action=passkey-*', async (route) => {
      const action = new URL(route.request().url()).searchParams.get('action')
      const request = route.request()
      if (request.method() === 'POST') {
        const headers = request.headers()
        assert(headers['x-asr-requested-with'] === 'passkey' && headers['content-type'] === 'application/json', `${action} request headers`)
        state.posts.push({ action, body: request.postDataJSON() })
      }
      const challenge = b64u(Buffer.alloc(32, state.posts.length))
      if (action === 'passkey-status') return route.fulfill({ json: { ok: true, enabled: true, credentials: state.credentials } })
      if (action === 'passkey-login-options') return route.fulfill({ json: { ok: true, publicKey: { challenge, rpId: 'localhost', timeout: 60000, userVerification: 'required', allowCredentials: [] } } })
      if (action === 'passkey-login') {
        state.auth = { ...admin, authMethod: 'passkey', passkeysEnabled: true }
        return route.fulfill({ json: { ok: true, username: 'qa-admin' } })
      }
      if (action === 'passkey-stepup-options') return route.fulfill({ json: state.credentials.length
        ? { ok: true, required: true, publicKey: { challenge, rpId: 'localhost', timeout: 60000, userVerification: 'required', allowCredentials: state.credentials.map((item) => ({ type: 'public-key', id: item.id })) } }
        : { ok: true, required: false } })
      if (action === 'passkey-register-options') return route.fulfill({ json: { ok: true, publicKey: {
        challenge, rp: { id: 'localhost', name: 'AllScan Reimagined' }, user: { id: b64u(Buffer.alloc(32, 7)), name: 'qa-admin', displayName: 'qa-admin' },
        pubKeyCredParams: [{ type: 'public-key', alg: -7 }, { type: 'public-key', alg: -257 }], timeout: 60000, attestation: 'none',
        authenticatorSelection: { residentKey: 'required', requireResidentKey: true, userVerification: 'required' }, excludeCredentials: [] } } })
      if (action === 'passkey-register') {
        state.credentials = [...state.credentials, { id: request.postDataJSON().id, label: request.postDataJSON().label, created: 1765000000, lastUsed: 0, current: false }]
        return route.fulfill({ json: { ok: true, credentials: state.credentials } })
      }
      return route.fulfill({ status: 404, json: { ok: false, error: 'unexpected' } })
    })
    return { context, state }
  }

  async function addAuthenticator(page, withCredential) {
    const cdp = await page.context().newCDPSession(page)
    await cdp.send('WebAuthn.enable')
    const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', { options: {
      protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } })
    if (withCredential) {
      const { privateKey } = generateKeyPairSync('ec', { namedCurve: 'P-256' })
      await cdp.send('WebAuthn.addCredential', { authenticatorId, credential: {
        credentialId: b64u(Buffer.alloc(32, 9)).replace(/-/g, '+').replace(/_/g, '/') + '=', isResidentCredential: true, rpId: 'localhost',
        privateKey: privateKey.export({ format: 'der', type: 'pkcs8' }).toString('base64'), userHandle: Buffer.alloc(32, 7).toString('base64'), signCount: 0 } })
    }
    return cdp
  }

  // 1. Passkeys disabled: the existing password login redirect is unchanged.
  {
    const { context } = await makeContext({ enabled: false })
    const page = await context.newPage()
    await page.goto(url)
    await page.waitForURL('**/asr/user/', { timeout: 15000 })
    assert(await page.locator('h1').textContent() === 'Password login page', 'password page')
    pass('disabled: signed-out users go straight to the password login page')
    await context.close()
  }

  // 2. Enabled, first visit: both choices, password first; passkey sign-in works.
  {
    const { context, state } = await makeContext({ enabled: true })
    const page = await context.newPage()
    await addAuthenticator(page, true)
    await page.goto(url)
    const choices = page.locator('.asr-passkey-choices > *')
    await choices.first().waitFor()
    const labels = await choices.allTextContents()
    assert(labels[0] === 'Sign in with username and password' && labels[1] === 'Sign in with passkey', `first-visit order ${labels}`)
    assert(await page.locator('.asr-passkey-choices a').getAttribute('href') === '/asr/user/index.php', 'password link targets the credential controller')
    pass('enabled: one sign-in screen offers password and passkey (password first on a new device)')
    await page.getByRole('button', { name: 'Sign in with passkey' }).click()
    await page.locator('.allscan-header').waitFor({ timeout: 15000 })
    const login = posted(state, 'passkey-login')
    assert(login.body.id && ['clientDataJSON', 'authenticatorData', 'signature', 'userHandle'].every((key) => /^[A-Za-z0-9_-]+$/.test(login.body.response[key])), 'assertion payload')
    const clientData = JSON.parse(Buffer.from(login.body.response.clientDataJSON, 'base64url'))
    assert(clientData.type === 'webauthn.get' && clientData.origin === `http://localhost:${port}`, 'client data')
    pass('passkey sign-in sends a real WebAuthn assertion and opens the dashboard')
    assert(await page.evaluate(() => localStorage.getItem('asr.passkey.used') === '1' && sessionStorage.getItem('asr.passkey.tab') === '1'), 'storage markers')
    await page.reload()
    await page.locator('.allscan-header').waitFor()
    assert(await page.locator('.asr-passkey-signin').count() === 0, 'reload keeps session')
    pass('refresh keeps the passkey session in this tab')

    // 3. A genuinely new tab asks again; passkey is offered first.
    const second = await context.newPage()
    await addAuthenticator(second, true)
    await second.goto(url)
    await second.getByText('Confirm it’s you').waitFor()
    const secondLabels = await second.locator('.asr-passkey-choices > *').allTextContents()
    assert(secondLabels[0] === 'Sign in with passkey' && secondLabels.includes('Sign out'), `new-tab order ${secondLabels}`)
    assert(await second.locator('.asr-passkey-choices a').getAttribute('href') === '/asr/user/index.php?logout=1', 'alternate sign-in logs out through the credential controller')
    pass('new tab asks for the passkey again, passkey first, sign-out offered')
    await second.getByRole('button', { name: 'Sign in with passkey' }).click()
    await second.locator('.allscan-header').waitFor({ timeout: 15000 })
    pass('new tab continues after passkey confirmation')

    // 4. Duplicated tab (copied sessionStorage) and restored tab keep the session.
    const restored = await context.newPage()
    await restored.addInitScript(() => sessionStorage.setItem('asr.passkey.tab', '1'))
    await restored.goto(url)
    await restored.locator('.allscan-header').waitFor()
    assert(await restored.locator('.asr-passkey-signin').count() === 0, 'restored tab')
    pass('restored or duplicated tab with session state stays signed in')
    await context.close()
  }

  // 5. Returning device prefers the passkey; password still offered.
  {
    const { context } = await makeContext({ enabled: true })
    await context.addInitScript(() => localStorage.setItem('asr.passkey.used', '1'))
    const page = await context.newPage()
    await page.goto(url)
    await page.locator('.asr-passkey-choices > *').first().waitFor()
    const labels = await page.locator('.asr-passkey-choices > *').allTextContents()
    assert(labels[0] === 'Sign in with passkey' && labels[1] === 'Sign in with username and password', `returning order ${labels}`)
    pass('device that used a passkey before shows passkey first, password still available')
    await context.close()
  }

  // 6. Password session: no new-tab prompt; manage passkeys from the menu.
  {
    const { context, state } = await makeContext({ enabled: true, method: 'password' })
    const page = await context.newPage()
    await addAuthenticator(page, false)
    await page.goto(url)
    await page.locator('.allscan-header').waitFor()
    assert(await page.locator('.asr-passkey-signin').count() === 0, 'password session not gated')
    pass('password sessions are never asked for a passkey')
    await page.locator('.allscan-menu-button').click()
    await page.locator('.allscan-submenu-admin').waitFor({ state: 'attached' })
    await page.evaluate(() => [...document.querySelectorAll('.allscan-submenu-admin button')].find((item) => item.textContent === 'Passkeys').click())
    await page.getByRole('dialog', { name: 'Passkeys for qa-admin' }).waitFor()
    await page.getByText('No passkeys yet.').waitFor()
    await page.getByRole('button', { name: 'Add a passkey on this device' }).click()
    await page.getByText('Enter your current account password first.').waitFor()
    pass('adding a passkey requires the current password')
    await page.getByLabel('Current password (required to add or remove)').fill('qa-pass1')
    await page.getByLabel('Name for a new passkey').fill('QA laptop')
    await page.getByRole('button', { name: 'Add a passkey on this device' }).click()
    await page.getByText('Passkey added.').waitFor({ timeout: 15000 })
    const options = posted(state, 'passkey-register-options')
    const registration = posted(state, 'passkey-register')
    assert(options.body.password === 'qa-pass1', 'password sent for fresh verification')
    assert(!('stepUp' in options.body), 'first passkey needs no step-up')
    assert(registration.body.label === 'QA laptop' && /^[A-Za-z0-9_-]+$/.test(registration.body.response.attestationObject), 'attestation payload')
    assert(JSON.parse(Buffer.from(registration.body.response.clientDataJSON, 'base64url')).type === 'webauthn.create', 'create client data')
    await page.getByText('QA laptop').waitFor()
    pass('passkey enrollment sends a real attestation and lists the new passkey')
    await context.close()
  }

  // 8. #594: a second passkey is confirmed with an existing one first.
  {
    const { context, state } = await makeContext({ enabled: true, method: 'password' })
    const existingId = b64u(Buffer.alloc(32, 9))
    state.credentials = [{ id: existingId, label: 'QA phone', created: 1765000000, lastUsed: 0, current: false }]
    const page = await context.newPage()
    await addAuthenticator(page, true)
    await page.goto(url)
    await page.locator('.allscan-header').waitFor()
    await page.locator('.allscan-menu-button').click()
    await page.locator('.allscan-submenu-admin').waitFor({ state: 'attached' })
    await page.evaluate(() => [...document.querySelectorAll('.allscan-submenu-admin button')].find((item) => item.textContent === 'Passkeys').click())
    await page.getByRole('dialog', { name: 'Passkeys for qa-admin' }).waitFor()
    await page.getByLabel('Current password (required to add or remove)').fill('qa-pass1')
    await page.getByLabel('Name for a new passkey').fill('QA laptop')
    await page.getByRole('button', { name: 'Add a passkey on this device' }).click()
    await page.getByText('Passkey added.').waitFor({ timeout: 15000 })
    const actions = state.posts.map((post) => post.action)
    assert(actions.indexOf('passkey-stepup-options') < actions.indexOf('passkey-register-options'), `step-up first ${actions}`)
    const stepUp = state.posts.find((post) => post.action === 'passkey-register-options')?.body?.stepUp
    assert(stepUp?.id === existingId, 'step-up uses the existing passkey')
    assert(JSON.parse(Buffer.from(stepUp.response.clientDataJSON, 'base64url')).type === 'webauthn.get', 'step-up is an assertion')
    pass('a second passkey is confirmed with an existing passkey before it is created')
    const seen = await page.evaluate(() => JSON.parse(localStorage.getItem('asr.passkey.seen:qa-admin') || 'null'))
    assert(Array.isArray(seen) && seen.length === 2, `adding device records both passkeys ${seen}`)
    await context.close()
  }

  // 9. #594: another browser is told once about a passkey added elsewhere.
  {
    const { context, state } = await makeContext({ enabled: true, method: 'password' })
    state.credentials = [{ id: b64u(Buffer.alloc(32, 9)), label: 'QA phone', created: 1765000000, lastUsed: 0, current: false }]
    const fresh = await context.newPage()
    await fresh.goto(url)
    await fresh.locator('.allscan-header').waitFor()
    await fresh.waitForFunction(() => localStorage.getItem('asr.passkey.seen:qa-admin') !== null)
    assert(await fresh.getByRole('alertdialog').count() === 0, 'first look on a browser records passkeys silently')
    pass('a browser that never looked before records existing passkeys without a notice')
    state.credentials = [...state.credentials, { id: b64u(Buffer.alloc(32, 11)), label: 'Unknown tablet', created: 1765100000, lastUsed: 0, current: false }]
    await fresh.reload()
    const notice = fresh.getByRole('alertdialog', { name: 'New passkey on your account' })
    await notice.waitFor()
    assert(await notice.getByText('Unknown tablet').count() === 1 && await notice.getByText('QA phone').count() === 0, 'notice lists only the new passkey')
    await notice.getByRole('button', { name: 'I added this' }).click()
    await fresh.reload()
    await fresh.locator('.allscan-header').waitFor()
    await delay(800)
    assert(await fresh.getByRole('alertdialog').count() === 0, 'notice shown once')
    pass('another browser is told once about a passkey added elsewhere')
    await context.close()
  }

  // 7. Disabled node never shows passkey controls to signed-in users.
  {
    const { context } = await makeContext({ enabled: false, method: 'password' })
    const page = await context.newPage()
    await page.goto(url)
    await page.locator('.allscan-header').waitFor()
    await page.locator('.allscan-menu-button').click()
    await page.locator('.allscan-submenu-admin').waitFor({ state: 'attached' })
    const items = await page.locator('.allscan-submenu-admin').allTextContents()
    assert(items.join(' ').includes('Settings'), 'admin submenu rendered')
    assert(!items.join(' ').includes('Passkeys'), 'no passkey menu when disabled')
    pass('disabled: no passkey menu items')
    await context.close()
  }
} finally {
  await browser?.close()
  vite.kill()
}
console.log(`asr passkeys browser self-test: ${passed} checks passed`)
