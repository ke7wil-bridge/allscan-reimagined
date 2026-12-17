#!/usr/bin/env node
// #454: exercise the real update notice in every supported theme and layout.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'

const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const offer = {version:'1.0.0-beta.6.1',sha256:'0123456789abcdef'.repeat(4)}
const releaseNotes = {...offer,markdown:'# Future fixture\n## Changes — General Improvements\n- Fixture improvement\n## Upgrade Notes\n- Keep a backup.'}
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
      await context.route('**/asr-api.php?*', async route => {
        const action = new URL(route.request().url()).searchParams.get('action')
        if (action === 'update-check') return route.fulfill({json:{ok:true,installedVersion:'1.0.0-beta.6',availableVersion:'1.0.0-beta.6.1',updateAvailable:true,updateMode:'native',offer,releaseNotes}})
        return route.continue()
      })
      const page = await context.newPage()
      await page.goto(url, { waitUntil: 'domcontentloaded' })
      const notice = page.locator('.allscan-header .allscan-brand .allscan-update-notice')
      const details = notice.getByRole('button', { name: 'Details', exact: true })
      await details.waitFor()
      // Wait for asynchronous theme hydration before measuring the header.
      await page.waitForFunction(({theme,mode}) => document.documentElement.dataset.asrTheme===theme && document.documentElement.dataset.asrMode===mode, {theme: mobile && theme==='lcars-frame' ? 'standard' : theme, mode})
      assert.equal(await notice.locator('span').textContent(), 'Update available')
      assert.equal(await page.locator('.allscan-dashboard .allscan-update-notice').count(),0)
      assert.equal(await notice.getByRole('button').count(),1)
      const metrics = await notice.evaluate(e => {
        const r=e.getBoundingClientRect(), header=e.closest('.allscan-header').getBoundingClientRect(), brand=e.closest('.allscan-brand').querySelector('.allscan-brand-main').getBoundingClientRect(), title=document.querySelector('.allscan-header-center').getBoundingClientRect(), main=document.querySelector('.allscan-dashboard').getBoundingClientRect()
        return {x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom,right:r.right,headerBottom:header.bottom,brandBottom:brand.bottom,titleRight:title.right,titleLeft:title.left,titleTop:title.top,titleBottom:title.bottom,mainTop:main.top,headerHeight:header.height,viewport:innerWidth}
      })
      assert.ok(metrics.width <= 170 && metrics.height <= 32 && metrics.x>=0 && metrics.right<=metrics.viewport && metrics.bottom<=metrics.headerBottom+1 && metrics.y>=metrics.brandBottom-2, name+': alert not contained below branding '+JSON.stringify(metrics))
      // Compare the exact same header with the notice removed: no height increase.
      const baselineHeight = await notice.evaluate(e => {const parent=e.parentNode,next=e.nextSibling;e.remove();const height=document.querySelector('.allscan-header').getBoundingClientRect().height;parent.insertBefore(e,next);return height})
      assert.ok(Math.abs(metrics.headerHeight-baselineHeight)<0.5,name+': header grew '+JSON.stringify({metrics,baselineHeight}))
      if(width>480) assert.ok(metrics.right <= metrics.titleLeft || metrics.y >= metrics.titleBottom-1, name+': alert overlaps center branding '+JSON.stringify(metrics))
      assert.equal(await page.locator('html').getAttribute('data-asr-theme'), mobile && theme === 'lcars-frame' ? 'standard' : theme, name)
      assert.equal(await page.locator('html').getAttribute('data-asr-mode'), mode, name)
      await details.focus()
      await page.keyboard.press('Shift+Tab')
      await page.keyboard.press('Tab')
      assert.ok(await details.evaluate(e => e === document.activeElement && e.matches(':focus-visible') && getComputedStyle(e).outlineStyle === 'solid' && parseFloat(getComputedStyle(e).outlineWidth) >= 2), name+': keyboard focus invisible')
      await page.keyboard.press('Enter')
      const dialog = page.getByRole('dialog',{name:'Update ASR'})
      await dialog.waitFor()
      await dialog.getByRole('button',{name:'Update Now',exact:true}).waitFor()
      const updateButton=dialog.getByRole('button',{name:'Update Now',exact:true})
      assert.equal(await updateButton.isEnabled(),true)
      const style=await updateButton.evaluate(e=>{const c=getComputedStyle(e);return {border:parseFloat(c.borderTopWidth),background:c.backgroundColor,height:e.getBoundingClientRect().height,cursor:c.cursor}})
      assert.ok(style.border>=1 && style.background!=='rgba(0, 0, 0, 0)' && style.height>=30 && style.cursor==='pointer',name+': update action not styled as a button '+JSON.stringify(style))
      await updateButton.focus()
      await page.keyboard.press('Shift+Tab')
      await page.keyboard.press('Tab')
      assert.ok(await updateButton.evaluate(e=>e===document.activeElement && e.matches(':focus-visible') && parseFloat(getComputedStyle(e).outlineWidth)>=2),name+': update action keyboard focus invisible')
      assert.ok(await dialog.getByRole('link', { name: 'Release details' }).getAttribute('href'), name)
      assert.ok(await dialog.getByRole('link', { name: 'Download archive (advanced)' }).getAttribute('href'), name)
      assert.deepEqual(await dialog.locator('.asr-release-version-transition > *').allTextContents(), ['v1.0.0 Beta 6','→','v1.0.0 Beta 6.1'])
      assert.equal(await dialog.getByText('Package and SHA-256',{exact:true}).count(),1)
      assert.equal(await dialog.getByRole('button',{name:'Remind me with the next version'}).count(),1)
      await dialog.getByRole('button',{name:'Close Update ASR'}).click()
      assert.equal(await dialog.count(),0)
      await context.close()
      console.log(name + ': PASS')
    }
  }
  // #561: stale daily release metadata must never be presented as the checked update.
  for (const width of [390,1280]) {
    const context=await browser.newContext({viewport:{width,height:844}})
    await context.addInitScript(version=>localStorage.setItem('asrWhatsNewSeenVersion.v1',version),version)
    let latest='1.0.0-beta.8.9.2'
    let eligible=true
    await context.route('**/asr-api.php?*',async route=>{
      const action=new URL(route.request().url()).searchParams.get('action')
      if(action==='release-status')return route.fulfill({json:{ok:true,status:'update_available',updateAvailable:true,installedVersion:'1.0.0-beta.8.8.2',installedLabel:'Beta 8.8.2',availableVersion:'1.0.0-beta.8.9.1',availableLabel:'Beta 8.9.1',releaseUrl:'https://github.com/ke7wil-bridge/allscan-reimagined/releases/tag/v1.0.0-beta.8.9.1',package:{name:'old.tar.gz',url:'https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/v1.0.0-beta.8.9.1/old.tar.gz',sha256:'a'.repeat(64)}}})
      if(action==='update-check'){
        const live={version:latest,sha256:'b'.repeat(64)}
        return route.fulfill({json:{ok:true,installedVersion:'1.0.0-beta.8.8.2',availableVersion:eligible?latest:'1.0.0-beta.8.8.2',updateAvailable:eligible,checkStatus:'checked',updateMode:'native',...(eligible?{offer:live,releaseNotes:{...live,markdown:releaseNotes.markdown}}:{})}})
      }
      return route.continue()
    })
    const page=await context.newPage()
    await page.goto(url)
    const notice=page.locator('.allscan-update-notice')
    await notice.getByRole('button',{name:'Details'}).click()
    const dialog=page.getByRole('dialog',{name:'Update ASR'})
    await dialog.getByRole('button',{name:'Update Now',exact:true}).waitFor()
    assert.deepEqual(await dialog.locator('.asr-release-version-transition > *').allTextContents(),['1.0.0-beta.8.8.2','→','1.0.0-beta.8.9.2'])
    assert.equal(await dialog.getByText('Beta 8.9.1',{exact:true}).count(),0)
    assert.equal(await dialog.getByRole('link',{name:'Download archive (advanced)'}).count(),0)
    await dialog.getByRole('button',{name:'Remind me with the next version'}).click()
    await notice.waitFor({state:'hidden'})
    assert.equal(await page.evaluate(()=>localStorage.getItem('asrUpdateNoticeDismissedVersion.v1')),'1.0.0-beta.8.9.2')
    await page.reload()
    await notice.getByRole('button',{name:'Details'}).click()
    await dialog.getByRole('button',{name:'Update Now',exact:true}).waitFor()
    await notice.waitFor({state:'hidden'})
    latest='1.0.0-beta.8.9.3'
    await dialog.getByRole('button',{name:'Check for Update'}).click()
    await dialog.locator('.asr-release-version-transition strong').getByText(latest,{exact:true}).waitFor()
    await notice.waitFor()
    eligible=false
    await dialog.getByRole('button',{name:'Check for Update'}).click()
    await dialog.getByText('ASR is up to date.',{exact:true}).waitFor()
    await notice.waitFor({state:'hidden'})
    assert.equal(await dialog.locator('.asr-release-details').count(),0)
    await context.close()
    console.log('#561 stale cached version, dismissal, reload, new release and up-to-date: '+width+' PASS')
  }
  // An update notice must never be fetched or rendered for non-admin accounts.
  for (const permission of [0,2,4,6]) {
    const context = await browser.newContext()
    let releaseRequests = 0
    await context.route('**/asr-api.php?*', async route => {
      const action = new URL(route.request().url()).searchParams.get('action')
      if (action === 'auth-status') return route.fulfill({json:{ok:true,loggedIn:permission!==0,username:'qa-viewer',permission,publicPermission:2,canRead:true,canModify:permission>=4,canWrite:permission>=6,isAdmin:false}})
      if (action === 'release-status') releaseRequests++
      return route.continue()
    })
    const page = await context.newPage()
    await page.goto(url)
    await page.locator('.allscan-dashboard').waitFor()
    assert.equal(await page.locator('.allscan-update-notice').count(),0)
    assert.equal(releaseRequests,0)
    await context.close()
  }
  // Check that the reminder still dismisses only the current offered release.
  const page = await browser.newPage()
  // Use the same explicit checked offer as the theme fixtures, not the
  // mock server's default updater response (which can report no update).
  await page.route('**/asr-api.php?*', async route => {
    const action = new URL(route.request().url()).searchParams.get('action')
    if (action === 'update-check') return route.fulfill({json:{ok:true,installedVersion:'1.0.0-beta.6',availableVersion:offer.version,updateAvailable:true,checkStatus:'checked',updateMode:'native',offer,releaseNotes}})
    return route.continue()
  })
  await page.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1', version), version)
  await page.goto(url)
  await page.locator('.allscan-update-notice').getByRole('button',{name:'Details'}).click()
  await page.getByRole('button', { name: 'Remind me with the next version' }).click()
  await page.locator('.allscan-update-notice').waitFor({ state: 'hidden' })
  await Promise.all([page.waitForResponse(r => r.url().includes('action=release-status')), page.reload()])
  assert.ok(await page.evaluate(() => localStorage.getItem('asrUpdateNoticeDismissedVersion.v1') === '1.0.0-beta.6.1'))
  assert.equal(await page.locator('.allscan-update-notice').count(), 0)
  await page.close()
  console.log('ASR update notice browser self-test passed')
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
}
