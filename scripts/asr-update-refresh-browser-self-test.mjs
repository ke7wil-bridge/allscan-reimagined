#!/usr/bin/env node
// #455: real React dashboard against mocked updater transport, no installation.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'
const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const label = readFileSync(new URL('../src/lib/allscanLive.ts', import.meta.url), 'utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const offeredVersion = '1.0.0-beta.99'
const offer = {version:offeredVersion,sha256:'a'.repeat(64)}
const releaseNotes = {...offer,markdown:'# Offered release\n## Changes — General Improvements\n- Fixture change\n## Upgrade Notes\n- Fixture advisory'}
// Job IDs start with the UTC start time; a current one lets the elapsed clock show.
const jobId = new Date().toISOString().replace(/[-:]/g,'').replace('T','-').slice(0,15) + '-abcdef12'
const listener = createServer()
await new Promise((resolve, reject) => { listener.once('error', reject); listener.listen(0, '127.0.0.1', resolve) })
const port = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = 'http://127.0.0.1:' + port + '/asr/'
const vite = spawn('./node_modules/.bin/vite', ['--host','127.0.0.1','--port',String(port),'--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  let ready = false
  for (let i=0; i<120; i++) {
    try { if ((await fetch(url, {signal: AbortSignal.timeout(2000)})).ok) { ready = true; break } } catch { /* starting */ }
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  assert.ok(ready, 'Mock ASR server unavailable')
  const runtimeResponse = await fetch(url + 'asr-api.php?action=runtime-config')
  assert.ok(runtimeResponse.ok, 'Mock runtime configuration unavailable')
  const runtimeFixture = await runtimeResponse.json()
  browser = await chromium.launch({headless:true, ...(process.env.CHROME_BIN ? {executablePath:process.env.CHROME_BIN} : {})})
  for (const outcome of ['complete','failed']) {
    const context = await browser.newContext({viewport: outcome === 'complete' ? {width:1280,height:800} : {width:390,height:844}})
    await context.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1',version), version)
    const page = await context.newPage()
    let state = 'installing', installed = label, unavailable = false, polls = 0, queueResponse
    const queueGate = new Promise(resolve => { queueResponse = resolve })
    const job = () => ({ok:state !== 'failed',jobId,state,updatedAt:new Date().toISOString(),availableVersion:offeredVersion,
      ...(state === 'failed' ? {failureReason:'Test failure',restoration:'succeeded',manualInterventionRequired:false} : {})})
    await context.route('**/asr-api.php?*', async route => {
      const action = new URL(route.request().url()).searchParams.get('action')
      const send = (json,status=200) => route.fulfill({status,json})
      if(action === 'runtime-config') {
        return send({...runtimeFixture,versionLabel:installed})
      }
      if(action === 'update-check') return send({ok:true,installedVersion:version,availableVersion:offeredVersion,updateAvailable:true,updateMode:'native',offer,releaseNotes})
      if(action === 'update-queue') { assert.deepEqual(route.request().postDataJSON(),offer); await queueGate; return send(job()) }
      if(action === 'update-job-status') {
        polls++
        return unavailable ? send({ok:false,error:'ASR updater is unavailable.'},503) : send(job())
      }
      return route.continue()
    })
    await page.goto(url+'?updateAsr=1')
    await page.getByRole('button',{name:'Update Now',exact:true}).click()
    const refresh = page.getByRole('button',{name:'Refresh now',exact:true})
    await page.getByText('Checking update status…',{exact:true}).waitFor()
    await refresh.waitFor({state:'hidden'})
    queueResponse()
    await page.getByText('Installing the update…',{exact:true}).waitFor()
    // #629: progress window shows the step list, bar and elapsed time.
    const bar = page.getByRole('progressbar',{name:'Update progress'})
    assert.equal(await bar.getAttribute('aria-valuenow'),'71')
    await page.getByText('Step 6 of 7',{exact:true}).waitFor()
    await page.getByText(/^Time: \d+:\d{2}$/).waitFor()
    assert.equal(await page.locator('.asr-update-steps li.is-done').count(),5)
    assert.match(await page.locator('.asr-update-steps li.is-current').innerText(),/Install/)
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')), jobId)
    installed = 'v1.0.0 Beta 99'
    state = 'restoring'
    await page.getByText('Undoing the update…',{exact:true}).waitFor()
    await page.getByText('Undo: restoring the previous version',{exact:true}).waitFor()
    assert.match(await page.locator('.asr-update-steps li.is-stopped').innerText(),/Install/)
    await page.getByText('Updating, don’t refresh. Keep this window open; it reloads itself when done.',{exact:true}).waitFor()
    assert.equal(await refresh.count(),0,'refresh appeared during restoration')
    // Active updates must keep the progress dialog visible.
    const dialog = page.getByRole('dialog',{name:'Update ASR'})
    const close = page.getByRole('button',{name:'Close Update ASR'})
    assert.equal(await close.count(),0,'close control visible during update')
    assert.ok(await page.getByRole('tab',{name:'What’s New'}).isDisabled())
    const warning = dialog.getByText('Updating, don’t refresh. Keep this window open; it reloads itself when done.',{exact:true})
    assert.equal(await warning.evaluate(el => getComputedStyle(el).color),'rgb(255, 146, 146)')
    assert.ok(await warning.evaluate(el => parseFloat(getComputedStyle(el).fontSize) > parseFloat(getComputedStyle(el.parentElement).fontSize)))
    await dialog.getByText(/shows the result when it is confirmed/).waitFor()
    await page.keyboard.press('Escape')
    assert.ok(await dialog.isVisible(),'Escape dismissed active update')
    await page.locator('.asr-update-overlay').dispatchEvent('mousedown')
    assert.ok(await dialog.isVisible(),'backdrop dismissed active update')
    const previousPolls = polls
    await new Promise(resolve => setTimeout(resolve,2800))
    assert.ok(polls > previousPolls,'polling stopped during update')
    assert.equal(await refresh.count(),0)
    // The web server restarts mid-update. A tab switch then must keep the
    // update screen, not swap it for the blank sign-in check.
    let authFailures = 0
    await context.route('**/asr-api.php?action=auth-status*', route => { authFailures++; return route.abort('connectionrefused') })
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await new Promise(resolve => setTimeout(resolve,1500))
    assert.ok(authFailures > 0,'outage was not exercised')
    assert.ok(await dialog.isVisible(),'update screen lost while the server was restarting')
    assert.equal(await page.getByText('Verifying dashboard access…').count(),0)
    await context.unroute('**/asr-api.php?action=auth-status*')
    // A real reload with an unreachable status endpoint must retain the guard
    // even before the first successful status response.
    unavailable = true
    await page.reload()
    await page.getByText(/Update completion is not yet confirmed/).waitFor()
    assert.equal(await refresh.count(),0)
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')),jobId)
    unavailable = false
    state = 'health'
    await page.getByText('Testing that everything works…',{exact:true}).waitFor()
    await page.getByText('Step 7 of 7',{exact:true}).waitFor()
    assert.equal(await refresh.count(),0)
    if(outcome === 'failed') installed = label
    state = outcome
    if(outcome === 'complete') {
      const success = page.getByText('Update Successful',{exact:true})
      await success.waitFor()
      assert.equal(await success.evaluate(el => getComputedStyle(el).color),'rgb(134, 239, 172)')
      await page.getByText('This page reloads by itself in a few seconds.').waitFor()
      await page.getByRole('button',{name:'Reload ASR',exact:true}).waitFor()
      assert.equal(await bar.getAttribute('aria-valuenow'),'100')
      await page.getByText('All steps done',{exact:true}).waitFor()
      await refresh.waitFor()
    } else {
      await page.getByText('Update needs attention',{exact:true}).waitFor()
      await page.getByText(/The previous installation was restored successfully./).waitFor()
      await page.getByRole('button',{name:'Download Error Log'}).waitFor()
      assert.match(await page.locator('.asr-update-steps li.is-stopped').innerText(),/Test/)
      assert.equal(await refresh.count(),0,'rollback must not display stale refresh prompt')
    }
    await close.waitFor()
    assert.equal(await warning.count(),0,'active warning remains after terminal outcome')
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')),null)
    if(outcome === 'complete') {
      await page.waitForEvent('load',{timeout:15_000})
    } else {
      await close.click()
    }
    assert.equal(await dialog.count(),0,'terminal dialog did not close')
    await context.unrouteAll({behavior:'wait'})
    await context.close()
    console.log(outcome + ': PASS queue, install, restore, protected dismissal, reconnect/reload, health and terminal state')
  }
  // Without a tracked update, the existing stale-tab refresh path remains usable.
  // #561: the stale-tab notice must never cover the node title.
  for (const viewport of [{width:1280,height:800},{width:390,height:844}]) {
    const probe = await browser.newPage({viewport})
    await probe.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1',version),version)
    await probe.goto(url)
    await probe.getByRole('button',{name:'Refresh now',exact:true}).waitFor()
    const notice = await probe.locator('.allscan-version-refresh').boundingBox()
    const title = await probe.locator('.allscan-title').boundingBox()
    assert.ok(notice && title, 'stale-tab notice or title missing')
    const overlap = notice.x < title.x + title.width && title.x < notice.x + notice.width && notice.y < title.y + title.height && title.y < notice.y + notice.height
    assert.ok(!overlap, `stale-tab notice covers the node title at ${viewport.width}px`)
    await probe.close()
  }
  console.log('Stale-tab notice clear of node title (desktop and mobile): PASS')
  const page = await browser.newPage()
  await page.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1',version),version)
  await page.goto(url)
  await page.getByRole('button',{name:'Refresh now',exact:true}).waitFor()
  await page.getByRole('button',{name:'Refresh now',exact:true}).click()
  await page.waitForURL(/asr-refresh=/)
  await page.close()
  console.log('Normal stale-tab refresh: PASS')
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
}
