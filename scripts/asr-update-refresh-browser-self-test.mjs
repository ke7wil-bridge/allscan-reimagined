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
const jobId = '20261206-120000-abcdef12'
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
    const context = await browser.newContext()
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
    await page.getByText('Installing the verified AllScan and ASR update…',{exact:true}).waitFor()
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')), jobId)
    installed = 'v1.0.0 Beta 99'
    state = 'restoring'
    await page.getByText('Restoring configuration…',{exact:true}).waitFor()
    await page.getByText('Please do not close this window while the update is in progress.',{exact:true}).waitFor()
    assert.equal(await refresh.count(),0,'refresh appeared during restoration')
    // Close the dialog: root polling and guard must continue.
    await page.getByRole('button',{name:'Close Update ASR'}).click()
    const previousPolls = polls
    await new Promise(resolve => setTimeout(resolve,2800))
    assert.ok(polls > previousPolls,'polling stopped after dialog closure')
    assert.equal(await refresh.count(),0)
    // A real reload with an unreachable status endpoint must retain the guard
    // even before the first successful status response.
    unavailable = true
    await page.reload()
    await page.getByText(/Update completion is not yet confirmed/).waitFor()
    assert.equal(await refresh.count(),0)
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')),jobId)
    unavailable = false
    state = 'health'
    await page.getByText('Running health checks…',{exact:true}).waitFor()
    assert.equal(await refresh.count(),0)
    if(outcome === 'failed') installed = label
    state = outcome
    if(outcome === 'complete') {
      await page.getByRole('button',{name:'Reload ASR',exact:true}).waitFor()
      await refresh.waitFor()
    } else {
      await page.getByText('Update needs attention',{exact:true}).waitFor()
      await page.getByText(/The previous installation was restored successfully./).waitFor()
      await page.getByRole('button',{name:'Download Error Log'}).waitFor()
      assert.equal(await refresh.count(),0,'rollback must not display stale refresh prompt')
    }
    assert.equal(await page.evaluate(() => localStorage.getItem('asrUpdateJobId.v1')),null)
    await context.unrouteAll({behavior:'wait'})
    await context.close()
    console.log(outcome + ': PASS queue, install, restore, close, reconnect/reload, health and terminal state')
  }
  // Without a tracked update, the existing stale-tab refresh path remains usable.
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
