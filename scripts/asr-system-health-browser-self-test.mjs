import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
const buildVersion=readFileSync('src/lib/allscanLive.ts','utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const socket = createServer(); await new Promise(r=>socket.listen(0,'127.0.0.1',r)); const port=socket.address().port; await new Promise(r=>socket.close(r))
const url=`http://127.0.0.1:${port}/asr/`
const vite=spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
let browser
try {
  let ready=false; for(let i=0;i<120;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok){ready=true;break}}catch{} await new Promise(r=>setTimeout(r,100))} assert(ready)
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  for(const fixture of ['healthy','failure','stale','unavailable','unverified','warning','integrity-failure','guest','nonadmin']) {
    const page=await browser.newPage({viewport:{width:fixture==='healthy'?1280:390,height:844}}); let requests=0
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), action=u.searchParams.get('action'); if(u.origin!==new URL(url).origin)return route.abort()
      if(action==='runtime-config'){const response=await route.fetch();return route.fulfill({response,json:{...await response.json(),versionLabel:buildVersion}})}
      if(action==='auth-status'&&['guest','nonadmin'].includes(fixture)){const response=await route.fetch(), payload=await response.json();return route.fulfill({response,json:{...payload,loggedIn:fixture==='nonadmin',isAdmin:false,canModify:fixture==='nonadmin',canWrite:false,permission:fixture==='nonadmin'?4:0}})}
      if(['post-reboot-health','version-drift'].includes(action)){requests++;assert.equal(req.method(),'GET');if(fixture==='unavailable')return route.fulfill({status:503,json:{}});const health=action==='post-reboot-health'; const checks=health?[{mode:'dmr',node:'1001',ok:fixture!=='failure',state:fixture==='unverified'?'configured-not-connectivity-verified':fixture==='failure'?'not-linked':'manual-disconnect',warning:fixture==='warning',action:'Review bridge'}]:[{name:'web-api',ok:fixture!=='integrity-failure',detail:fixture==='integrity-failure'?'missing or mismatched version':'version matches',action:fixture==='integrity-failure'?'Review deployment version':''}];return route.fulfill({json:{available:true,stale:fixture==='stale',ok:health?fixture!=='failure':fixture!=='integrity-failure',checkedEpoch:Math.floor(Date.now()/1000),checks}})}
      return route.continue()
    })
    await page.goto(url,{waitUntil:'domcontentloaded'}); const panel=page.getByRole('dialog',{name:'System Health & Integrity'});
    await page.locator('.allscan-dashboard').waitFor();
    assert.equal(await panel.count(),0);assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);assert.equal(requests,0);
    const closeUpdate=page.getByRole('button',{name:'Close Update ASR'});if(await closeUpdate.count())await closeUpdate.click();
    await page.locator('.allscan-menu-button').click();
    await page.locator('.allscan-menu-proxy-row').filter({hasText:/^Admin$/}).click();
    const item=page.getByRole('menuitem',{name:'System Health & Integrity',exact:true});
    if(['guest','nonadmin'].includes(fixture)){assert.equal(await item.count(),0);assert.equal(await panel.count(),0);assert.equal(requests,0)}else{
      await item.click();await panel.waitFor();assert(await panel.evaluate(el=>el.open && el.matches(':modal') && !el.closest('main')));const expected={healthy:'Healthy',failure:'Needs attention',stale:'Stale',unavailable:'Unavailable',unverified:'Not fully verified',warning:'Warning','integrity-failure':'Healthy'}[fixture];const runtime=panel.locator('details').first();await runtime.getByText(expected,{exact:true}).waitFor();await runtime.locator('summary').click();const integrity=panel.locator('details').nth(1);const integrityExpected=fixture==='integrity-failure'?'Needs attention':fixture==='stale'?'Stale':fixture==='unavailable'?'Unavailable':'Healthy';await integrity.getByText(integrityExpected,{exact:true}).waitFor();await integrity.locator('summary').click();if(fixture==='integrity-failure')await integrity.getByText('Review deployment version').waitFor();if(fixture==='healthy')await integrity.getByText('version matches',{exact:true}).waitFor();if(fixture==='failure')await runtime.getByText('Review bridge').waitFor();if(fixture==='healthy')await runtime.getByText(/Intentionally disconnected/).waitFor();if(fixture==='stale')await runtime.getByText(/historical, not current/).waitFor();assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+2));assert(requests >= 2 && requests <= 4);
      const palette = {
        dark: {'Healthy':'rgb(128, 217, 154)','Pass':'rgb(128, 217, 154)','Needs attention':'rgb(255, 154, 154)','Fail':'rgb(255, 154, 154)','Warning':'rgb(243, 207, 114)','Not fully verified':'rgb(243, 207, 114)','Stale':'rgb(182, 189, 197)','Unavailable':'rgb(182, 189, 197)'},
        light: {'Healthy':'rgb(23, 107, 53)','Pass':'rgb(23, 107, 53)','Needs attention':'rgb(157, 34, 34)','Fail':'rgb(157, 34, 34)','Warning':'rgb(128, 87, 0)','Not fully verified':'rgb(128, 87, 0)','Stale':'rgb(86, 94, 102)','Unavailable':'rgb(86, 94, 102)'}
      }
      if(fixture!=='unavailable'){
        const rowStatus={failure:'Fail',stale:'Stale',unverified:'Not fully verified',warning:'Warning'}[fixture]||'Pass'
        assert.equal(await runtime.locator('.asr-health-check-status').getAttribute('data-status'),rowStatus)
        assert.equal(await integrity.locator('.asr-health-check-status').getAttribute('data-status'),fixture==='integrity-failure'?'Fail':fixture==='stale'?'Stale':'Pass')
      }
      for(const mode of ['dark','light']){
        const statuses=await panel.evaluate((el,mode)=>{
          const root=document.documentElement,previous=root.getAttribute('data-asr-mode')
          root.setAttribute('data-asr-mode',mode)
          const results=Array.from(el.querySelectorAll('[data-status]'),node=>({status:node.dataset.status,color:getComputedStyle(node).color}))
          if(previous===null)root.removeAttribute('data-asr-mode');else root.setAttribute('data-asr-mode',previous)
          return results
        },mode)
        for(const {status,color} of statuses)assert.equal(color,palette[mode][status],mode+' '+status)
      }
      assert(await panel.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1}));
      if(fixture==='healthy') await page.keyboard.press('Escape');else await panel.getByRole('button',{name:'Close System Health & Integrity'}).click();
      await panel.waitFor({state:'detached'});assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);
      assert(await page.locator('.allscan-menu-button').evaluate(el=>el===document.activeElement));
    } await page.unrouteAll({behavior:"wait"});await page.close();console.log('System health '+fixture+': PASS')
  }
} finally {await browser?.close();vite.kill()}
