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
  for(const fixture of ['healthy','failure','stale','unavailable','unverified','warning','integrity-failure','grouped','guest','nonadmin']) {
    const page=await browser.newPage({viewport:{width:fixture==='healthy'?1280:390,height:844}}); let requests=0, alertRequests=0, alertSettings={enabled:false,recipient:""}
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), action=u.searchParams.get('action'); if(u.origin!==new URL(url).origin)return route.abort()
      if(action==='runtime-config'){const response=await route.fetch();return route.fulfill({response,json:{...await response.json(),versionLabel:buildVersion}})}
      if(action==='auth-status'&&['guest','nonadmin'].includes(fixture)){const response=await route.fetch(), payload=await response.json();return route.fulfill({response,json:{...payload,loggedIn:fixture==='nonadmin',isAdmin:false,canModify:fixture==='nonadmin',canWrite:false,permission:fixture==='nonadmin'?4:0}})}
      if(['health-alert-settings','health-alert-save'].includes(action)){
        alertRequests++;assert.equal(req.headers()['x-asr-requested-with'],'settings-admin');
        assert(!['guest','nonadmin'].includes(fixture));
        if(fixture==='unavailable')return route.fulfill({status:503,json:{ok:false}});
        if(action==='health-alert-settings'){assert.equal(req.method(),'GET')}
        else {assert.equal(req.method(),'POST');const form=new URLSearchParams(req.postData());alertSettings={enabled:form.get('enabled')==='1',recipient:form.get('recipient')};}
        return route.fulfill({json:{ok:true,...alertSettings}})
      }
      if(['post-reboot-health','version-drift'].includes(action)){requests++;assert.equal(req.method(),'GET');if(fixture==='unavailable')return route.fulfill({status:503,json:{}});const health=action==='post-reboot-health'; const checks=health&&fixture==='grouped'?[{kind:'bridge-link',mode:'beacon',node:'1977',ok:false,state:'not-linked',action:'Review bridge'},{kind:'bridge-link',mode:'zello',node:'1010',ok:false,state:'not-linked'},{kind:'asterisk-cli',ok:true,state:'responsive'},{kind:'bridge-transport',mode:'beacon',node:'1977',ok:false,state:'transport-disconnected'},{kind:'bridge-transport',mode:'zello',node:'1010',ok:true,state:'transport-connected'}]:health?[{mode:'dmr',node:'1001',ok:fixture!=='failure',state:fixture==='unverified'?'configured-not-connectivity-verified':fixture==='failure'?'not-linked':'manual-disconnect',warning:fixture==='warning',action:'Review bridge'}]:[{name:'web-api',ok:fixture!=='integrity-failure',detail:fixture==='integrity-failure'?'missing or mismatched version':'version matches',action:fixture==='integrity-failure'?'Review deployment version':''}];return route.fulfill({json:{available:true,stale:fixture==='stale',ok:health?!['failure','grouped'].includes(fixture):fixture!=='integrity-failure',checkedEpoch:Math.floor(Date.now()/1000),checks}})}
      return route.continue()
    })
    await page.goto(url,{waitUntil:'domcontentloaded'}); const panel=page.getByRole('dialog',{name:'System Health & Integrity'});
    await page.locator('.allscan-dashboard').waitFor();
    assert.equal(await panel.count(),0);assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);assert.equal(requests,0);
    const closeUpdate=page.getByRole('button',{name:'Close Update ASR'});if(await closeUpdate.count())await closeUpdate.click();
    await page.locator('.allscan-menu-button').click();
    await page.locator('.allscan-menu-proxy-row').filter({hasText:/^Admin$/}).click();
    const item=page.getByRole('menuitem',{name:'System Health & Integrity',exact:true});
    if(['guest','nonadmin'].includes(fixture)){assert.equal(await item.count(),0);assert.equal(await panel.count(),0);assert.equal(requests,0);assert.equal(alertRequests,0)}else{
      await item.click();await panel.waitFor();assert(await panel.evaluate(el=>el.open && el.matches(':modal') && !el.closest('main')));const expected={healthy:'Healthy',failure:'Needs attention',stale:'Stale',unavailable:'Unavailable',unverified:'Not fully verified',warning:'Warning','integrity-failure':'Healthy',grouped:'Needs attention'}[fixture];const runtime=panel.locator('details').first();await runtime.getByText(expected,{exact:true}).waitFor();await runtime.locator('summary').click();const integrity=panel.locator('details').nth(1);const integrityExpected=fixture==='integrity-failure'?'Needs attention':fixture==='stale'?'Stale':fixture==='unavailable'?'Unavailable':'Healthy';await integrity.getByText(integrityExpected,{exact:true}).waitFor();await integrity.locator('summary').click();if(fixture==='integrity-failure')await integrity.getByText('Review deployment version').waitFor();if(fixture==='healthy')await integrity.getByText('version matches',{exact:true}).waitFor();if(fixture==='failure')await runtime.getByText('Review bridge').waitFor();if(fixture==='healthy')await runtime.getByText(/Intentionally disconnected/).waitFor();if(fixture==='stale')await runtime.getByText(/historical, not current/).waitFor();assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+2));assert(requests >= 2 && requests <= 4);
      const palette = {
        dark: {'Healthy':'rgb(128, 217, 154)','Pass':'rgb(128, 217, 154)','Needs attention':'rgb(255, 154, 154)','Fail':'rgb(255, 154, 154)','Warning':'rgb(243, 207, 114)','Not fully verified':'rgb(243, 207, 114)','Stale':'rgb(182, 189, 197)','Unavailable':'rgb(182, 189, 197)'},
        light: {'Healthy':'rgb(23, 107, 53)','Pass':'rgb(23, 107, 53)','Needs attention':'rgb(157, 34, 34)','Fail':'rgb(157, 34, 34)','Warning':'rgb(128, 87, 0)','Not fully verified':'rgb(128, 87, 0)','Stale':'rgb(86, 94, 102)','Unavailable':'rgb(86, 94, 102)'}
      }
      if(fixture==='grouped'){
        const beacon=runtime.locator('li').filter({has:page.getByText('BEACON 1977',{exact:true})});
        const zello=runtime.locator('li').filter({has:page.getByText('ZELLO 1010',{exact:true})});
        assert.equal(await beacon.count(),1);assert.equal(await zello.count(),1);
        for(const bridge of [beacon,zello]){
          assert.equal(await bridge.getByText('Local AllStar link',{exact:true}).count(),1);
          assert.equal(await bridge.getByText('Network transport',{exact:true}).count(),1);
          assert.equal(await bridge.locator('.asr-health-check-status').count(),2);
        }
        assert.deepEqual(await beacon.locator('.asr-health-check-status').evaluateAll(es=>es.map(e=>e.dataset.status)),['Fail','Fail']);
        assert.deepEqual(await zello.locator('.asr-health-check-status').evaluateAll(es=>es.map(e=>e.dataset.status)),['Fail','Pass']);
        assert.equal(await runtime.locator('li').count(),3);
      }else if(fixture!=='unavailable'){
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
      const toggle=panel.getByRole('checkbox',{name:'Enable System Health Email Alerts'});
      const recipient=panel.getByRole('textbox',{name:'Recipient email'});
      const save=panel.getByRole('button',{name:'Save email settings'});
      if(fixture==='unavailable'){
        await panel.getByText('Email settings unavailable on this installation.').waitFor();assert(await toggle.isDisabled());assert(await save.isDisabled());
      }else{
        await save.waitFor();await page.waitForFunction(()=>!document.querySelector('.asr-health-alerts button').disabled);
        assert(!(await toggle.isChecked()));assert(await recipient.isDisabled());
        if(fixture==='healthy'||fixture==='failure'){
          await toggle.check();await recipient.fill('health@example.invalid');await save.click();
          await panel.getByText('Email alert settings saved.',{exact:true}).waitFor();
          assert.deepEqual(alertSettings,{enabled:true,recipient:'health@example.invalid'});
          await toggle.uncheck();await save.click();
          await panel.getByText('Email alert settings saved.',{exact:true}).waitFor();
          assert.deepEqual(alertSettings,{enabled:false,recipient:''});
          assert.equal(await recipient.inputValue(),'');
        }
      }
      assert(alertRequests>=1);
      if(fixture==='healthy') await page.keyboard.press('Escape');else await panel.getByRole('button',{name:'Close System Health & Integrity'}).click();
      await panel.waitFor({state:'detached'});assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);
      assert(await page.locator('.allscan-menu-button').evaluate(el=>el===document.activeElement));
    } await page.unrouteAll({behavior:"wait"});await page.close();console.log('System health '+fixture+': PASS')
  }
} finally {await browser?.close();vite.kill()}
