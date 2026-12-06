#!/usr/bin/env node
// #454: exercise the real update notice in every supported theme and layout.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'

const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const listener = createServer()
await new Promise((resolve, reject) => {
  listener.once('error', reject)
  listener.listen(0, '127.0.0.1', resolve)
})
const port = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = 'http://127.0.0.1:' + port + '/asr/'
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'],
  { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  let ready = false
  for (let i = 0; i < 120; i++) {
    try { if ((await fetch(url, { signal: AbortSignal.timeout(2000) })).ok) { ready = true; break } } catch { /* starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  assert.ok(ready, 'Mock ASR server unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  for (const [theme, mode] of [['standard','dark'], ['standard','light'], ['deep-ocean-animated','dark'], ['matrix','dark'], ['lcars-frame','dark']]) {
    for (const [width, height, mobile] of [[1440,900,false], [1024,768,false], [901,700,false], [320,740,true], [390,844,true], [844,390,true]]) {
      const name = theme + '/' + mode + ' ' + width + 'x' + height
      const context = await browser.newContext({ viewport: { width, height }, isMobile: mobile,
        ...(mobile ? { userAgent: 'Mozilla/5.0 (Linux; Android 14) Mobile Safari/537.36', hasTouch: true } : {}) })
      await context.addInitScript(({ theme, mode, version }) => {
        localStorage.setItem('asrThemeSettings.v1', JSON.stringify({ theme, mode }))
        localStorage.setItem('asrWhatsNewSeenVersion.v1', version)
      }, { theme, mode, version })
      const page = await context.newPage()
      await page.goto(url, { waitUntil: 'domcontentloaded' })
      const notice = page.locator('.allscan-update-notice')
      const primary = notice.getByRole('button', { name: 'Update in Browser', exact: true })
      await primary.waitFor()
      assert.equal(await page.locator('html').getAttribute('data-asr-theme'), mobile && theme === 'lcars-frame' ? 'standard' : theme, name)
      assert.equal(await page.locator('html').getAttribute('data-asr-mode'), mode, name)
      const actions = notice.locator('.allscan-update-actions > :is(a,button)')
      assert.deepEqual(await actions.allTextContents(), ['Update in Browser','Remind me with the next version','Release details','Download archive (advanced)'], name)
      const metrics = await actions.evaluateAll(elements => {
        const parent = elements[0].closest('.allscan-update-notice').getBoundingClientRect()
        const copy = elements[0].closest('.allscan-update-notice').querySelector('.allscan-update-notice-copy').getBoundingClientRect()
        return { copyWidth: copy.width, buttons: elements.map(e => {
          const s = getComputedStyle(e), r = e.getBoundingClientRect()
          return { height: r.height, width: r.width, inside: r.left >= parent.left && r.right <= parent.right && r.right <= innerWidth + 1,
            font: s.fontSize + '/' + s.fontWeight + '/' + s.fontFamily, padding: s.padding, radius: s.borderRadius,
            border: s.borderTopWidth + '/' + s.borderTopStyle, borderColor: s.borderTopColor, background: s.backgroundColor, color: s.color, cursor: s.cursor }
        }) }
      })
      const [first, ...others] = metrics.buttons
      assert.ok(metrics.copyWidth >= 100, name + ': notice text crushed ' + JSON.stringify(metrics))
      for (const item of metrics.buttons) {
        assert.ok(item.inside && item.height >= 34 && item.width > 0 && item.border === '1px/solid' && item.cursor === 'pointer', name + ': invisible or clipped button ' + JSON.stringify(item))
        assert.equal(item.font, first.font, name)
        assert.equal(item.padding, first.padding, name)
        assert.equal(item.radius, first.radius, name)
        assert.equal(item.color, first.color, name)
      }
      assert.ok(others.every(item => item.background !== first.background && item.borderColor !== first.borderColor), name + ': primary emphasis missing')
      assert.ok(others.every(item => item.background === others[0].background && item.borderColor === others[0].borderColor), name + ': secondary styling mismatch')
      await primary.focus()
      await page.keyboard.press('Shift+Tab')
      await page.keyboard.press('Tab')
      assert.ok(await primary.evaluate(e => e === document.activeElement && e.matches(':focus-visible') && getComputedStyle(e).outlineStyle === 'solid' && parseFloat(getComputedStyle(e).outlineWidth) >= 2), name + ': keyboard focus invisible')
      await primary.evaluate(e => { e.disabled = true })
      assert.ok(await primary.evaluate(e => e.matches(':disabled') && parseFloat(getComputedStyle(e).opacity) < 1 && getComputedStyle(e).cursor === 'not-allowed'), name + ': disabled state not distinguishable')
      await primary.evaluate(e => { e.disabled = false })
      await primary.focus()
      await page.keyboard.press('Enter')
      await page.locator('.asr-update-dialog').waitFor()
      assert.ok(await notice.getByRole('link', { name: 'Release details' }).getAttribute('href'), name)
      assert.ok(await notice.getByRole('link', { name: 'Download archive (advanced)' }).getAttribute('href'), name)
      await context.close()
      console.log(name + ': PASS')
    }
  }
  // Check that the reminder still dismisses only the current offered release.
  const page = await browser.newPage()
  await page.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1', version), version)
  await page.goto(url)
  await page.getByRole('button', { name: 'Remind me with the next version' }).click()
  await page.locator('.allscan-update-notice').waitFor({ state: 'hidden' })
  await Promise.all([page.waitForResponse(r => r.url().includes('action=release-status')), page.reload()])
  assert.ok(await page.evaluate(() => Boolean(localStorage.getItem('asrUpdateNoticeDismissedVersion.v1'))))
  assert.equal(await page.locator('.allscan-update-notice').count(), 0)
  await page.close()
  console.log('ASR update notice browser self-test passed')
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
}
