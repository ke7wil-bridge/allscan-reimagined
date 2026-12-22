#!/usr/bin/env node
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const versionLabel = 'v' + version.replace('-beta.', ' Beta ').replace('-rc.', ' RC.')
const server = createServer()
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
const port = server.address().port
await new Promise(resolve => server.close(resolve))
const url = 'http://127.0.0.1:' + port + '/asr/'
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(url)).ok) break } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  const setup = async (options) => {
    const page = await browser.newPage(options)
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.addInitScript((version) => {
      localStorage.setItem('asrThemeSettings.v1', JSON.stringify({ theme: 'lcars-frame', mode: 'dark' }))
      localStorage.setItem('asrWhatsNewSeenVersion.v1', version)
      localStorage.setItem('asrUpdateNoticeDismissedVersion.v1', version)
    }, version)
    await page.route('**/asr-api.php?*', async route => {
      if (new URL(route.request().url()).searchParams.get('action') === 'runtime-config') {
        const response = await route.fetch()
        const data = await response.json()
        data.versionLabel = versionLabel
        return route.fulfill({ response, json: data })
      }
      return route.continue()
    })
    await page.goto(url)
    await page.locator('.allscan-talker-card').first().waitFor()
    return { page, errors }
  }
  const { page, errors } = await setup({ viewport: { width: 1920, height: 900 } })
  for (const width of [1920, 1604, 1570, 1536, 1440, 1274, 1200, 1199, 1024, 900, 851, 850, 600, 390, 320, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    await page.waitForTimeout(200)
    const metrics = await page.evaluate(() => {
      const q = selector => document.querySelector(selector)
      const box = element => element.getBoundingClientRect()
      const header = box(q('.allscan-header')), main = box(q('main.allscan-dashboard')), arm = box(q('.allscan-lcars-arm'))
      const buttons = [...document.querySelectorAll('.allscan-lcars-access-button')].filter(e => e.getClientRects().length > 0)
      const nums = q('.allscan-access-numbers')
      const corner = q('.allscan-lcars-left-arm-corner')
      const cornerBox = box(corner)
      const clip = getComputedStyle(corner).clipPath.match(/^path\("(.*)"\)$/)
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path')
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
      svg.style.cssText = 'position:absolute;width:0;height:0;pointer-events:none'
      svg.append(path)
      document.body.append(svg)
      if (clip) path.setAttribute('d', clip[1])
      const clear = () => [...document.querySelectorAll('.allscan-dashboard-module > .allscan-section-title')].every(e => {
        const r = box(e)
        if (r.top >= cornerBox.bottom) return true
        // The upper-left title corner must clear the decorative rail by 4px.
        return !path.isPointInFill(new DOMPoint(r.left - cornerBox.left - 4, r.top - cornerBox.top - 4))
      })
      const clipValid = !!clip && path.isPointInFill(new DOMPoint(20, 60))
      const withNotices = clear()
      // A dismissed notice must not conceal an elbow collision or excessive gap.
      const notices = [...document.querySelectorAll('.allscan-update-notice,.allscan-tgif-notice')]
      const oldStyles = notices.map(e => e.getAttribute('style'))
      notices.forEach(e => e.style.setProperty('display','none','important'))
      const withoutNotices = clear()
      const firstTop = Math.min(...[...document.querySelectorAll('.allscan-dashboard-module > .allscan-section-title')].filter(e => e.getClientRects().length).map(e => box(e).top))
      const topGap = firstTop - arm.top
      notices.forEach((e,i) => oldStyles[i] === null ? e.removeAttribute('style') : e.setAttribute('style',oldStyles[i]))
      svg.remove()
      return {
        elbowClear: withNotices && withoutNotices && clipValid, topGap,
        theme: document.documentElement.dataset.asrTheme,
        overflow: document.documentElement.scrollWidth - innerWidth,
        headerHeight: header.height, headerTop: header.top, armVisible: arm.width > 0,
        frameAligned: Math.abs(arm.top - header.bottom) < 1 && main.top >= header.bottom - 1,
        buttons: buttons.length,
        headerContained: buttons.every(e => { const r = box(e); return r.right <= innerWidth && r.bottom <= header.bottom && r.left >= 0 }),
        headerNumbers: getComputedStyle(nums).color,
        numbersVisible: nums.getClientRects().length > 0,
        modulesContained: [...document.querySelectorAll('.allscan-dashboard-module')].every(e => {const r = box(e); return r.left >= main.left - 1 && r.right <= main.right + 1 }),
        preference: JSON.parse(localStorage.getItem('asrThemeSettings.v1')).theme,
      }
    })
    assert.equal(metrics.theme, 'lcars-frame', JSON.stringify({width, metrics}))
    assert.equal(metrics.preference, 'lcars-frame')
    assert.ok(metrics.overflow <= 2 && metrics.modulesContained, JSON.stringify({width, metrics}))
    assert.equal(metrics.armVisible, width >= 851)
    assert.equal(metrics.buttons, width >= 851 ? 4 : 0)
    if (width >= 851) {
      assert.equal(metrics.headerHeight, 112)
      assert.equal(metrics.headerTop, 5)
      assert.ok(metrics.elbowClear && metrics.topGap <= (width >= 1200 ? 25 : 44), JSON.stringify({width, metrics}))
      assert.ok(metrics.frameAligned && metrics.headerContained && metrics.numbersVisible)
      assert.equal(metrics.headerNumbers, 'rgb(53, 163, 199)')
      const access = await page.locator('.allscan-menu-slot').evaluate(e=>{
        const c=getComputedStyle(e,'::before')
        return {content:c.content,font:c.fontFamily,weight:c.fontWeight,spacing:parseFloat(c.letterSpacing),size:parseFloat(c.fontSize),color:c.color,align:c.textAlign}
      })
      assert.equal(access.content,'"SYSTEM ACCESS"')
      assert.match(access.font,/Arial Narrow/)
      assert.equal(access.weight,'700')
      assert.ok(Math.abs(access.spacing-access.size*.12)<.02)
      assert.equal(access.color,'rgb(255, 151, 124)')
      assert.equal(access.align,'right')

      const colors = await page.locator('.allscan-lcars-left-arm-segment').evaluateAll(es=>es.map(e=>getComputedStyle(e).backgroundColor))
      assert.deepEqual(colors,['rgb(81, 86, 107)','rgb(119, 126, 148)','rgb(61, 191, 230)','rgb(255, 151, 124)','rgb(174, 181, 199)','rgb(48, 54, 70)','rgb(53, 163, 199)','rgb(61, 191, 230)','rgb(255, 151, 124)','rgb(119, 126, 148)','rgb(208, 211, 221)','rgb(81, 86, 107)'])

      const rootButton = page.locator('.allscan-lcars-access-admin')
      await rootButton.click()
      const root = page.locator('.allscan-menu-proxy-list')
      await root.waitFor({ state: 'visible' })
      await root.locator('button').filter({hasText:'Admin'}).first().click()
      await page.locator('.allscan-submenu-admin').waitFor({ state: 'visible' })
      await page.keyboard.press('Escape')
      for (const group of ['resources','theme']) {
        await page.locator('.allscan-lcars-access-' + group).click()
        const submenu = page.locator('.allscan-submenu-' + group)
        await submenu.waitFor({ state: 'visible' })
        assert.ok(await submenu.locator('a:visible,button:visible').count() > 0)
        const r = await submenu.boundingBox()
        assert.ok(r.x >= 0 && r.x + r.width <= width + 1 && r.y + r.height <= 901, JSON.stringify({width,group,r}))
        await page.keyboard.press('Escape')
      }
    } else {
      await page.locator('.allscan-menu-button').click()
      await page.locator('.allscan-menu-proxy-list').locator('button').filter({hasText:'Theme'}).first().click()
      const themeOption = page.locator('.allscan-submenu-theme button[role="menuitemradio"]').filter({hasText:'ST:ASL'})
      await themeOption.waitFor({state:'visible'})
      assert.equal(await themeOption.getAttribute('aria-checked'),'true')
      const menuBox = await page.locator('.allscan-menu-panel').boundingBox()
      assert.ok(menuBox.x >= 0 && menuBox.x + menuBox.width <= width + 1 && menuBox.width <= 231, JSON.stringify({width, menuBox}))
      await themeOption.click()
      assert.equal(await page.locator('html').getAttribute('data-asr-theme'),'lcars-frame')
      await page.keyboard.press('Escape')
    }
    console.log('Desktop resize/menu PASS', width)
  }
  const arm = page.locator('.allscan-lcars-left-arm-segment')
  await page.bringToFront()
  const old = await arm.evaluateAll(es => es.map(e => e.dataset.lcarsNum))
  await page.waitForTimeout(900)
  const next = await arm.evaluateAll(es => es.map(e => e.dataset.lcarsNum))
  assert.notDeepEqual(old,next)
  assert.deepEqual(errors, [])
  await page.close()
  for (const [name, userAgent, viewport] of [
    ['iPhone', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile Safari/605.1', {width:390,height:844}],
    ['Android', 'Mozilla/5.0 (Linux; Android 15; Pixel 8) Mobile Safari/537.36', {width:844,height:390}],
    ['iPad', 'Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) Safari/605.1', {width:1440,height:900}],
  ]) {
    const { page, errors } = await setup({viewport,userAgent})
    assert.equal(await page.locator('html').getAttribute('data-asr-theme'), 'standard')
    assert.equal(await page.locator('.allscan-lcars-arm').isVisible(), false)
    await page.locator('.allscan-menu-button').click()
    await page.locator('.allscan-menu-proxy-list').locator('button').filter({hasText:'Theme'}).first().click()
    assert.equal(await page.locator('.allscan-submenu-theme button[role=menuitemradio]').filter({hasText:'ST:ASL'}).count(),0)
    assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem('asrThemeSettings.v1')).theme),'lcars-frame')
    assert.deepEqual(errors,[])
    await page.close()
    console.log('Mobile fallback PASS',name)
  }
} finally {
  await browser?.close()
  vite.kill()
}
