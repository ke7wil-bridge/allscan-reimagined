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
  for(const fixture of ['healthy','failure','stale','unavailable','unverified','warning','integrity-failure','settings-review','settings-review-mobile','settings-saving','container-no-reports','review-helper-missing','grouped','guest','nonadmin']) {
    const page=await browser.newPage({viewport:{width:['healthy','settings-review'].includes(fixture)?1280:390,height:844}}); let requests=0, recovered=false, approvals=0
    await page.route('**/*',async route=>{
      const req=route.request(), u=new URL(req.url()), action=u.searchParams.get('action'); if(u.origin!==new URL(url).origin)return route.abort()
      if(['release-status','update-check'].includes(action)){const version=JSON.parse(readFileSync('package.json','utf8')).version;return route.fulfill({json:{ok:true,status:'current',updateAvailable:false,installedVersion:version,availableVersion:version,installedLabel:buildVersion,availableLabel:buildVersion}})}
      if(action==='runtime-config'){const response=await route.fetch();return route.fulfill({response,json:{...await response.json(),versionLabel:buildVersion}})}
      if(action==='auth-status'&&['guest','nonadmin'].includes(fixture)){const response=await route.fetch(), payload=await response.json();return route.fulfill({response,json:{...payload,loggedIn:fixture==='nonadmin',isAdmin:false,canModify:fixture==='nonadmin',canWrite:false,permission:fixture==='nonadmin'?4:0}})}
      if(['health-settings-preview','health-settings-approve'].includes(action)){assert(fixture.startsWith('settings-review'));assert.equal(req.method(),'POST');assert.equal(req.headers()['x-asr-requested-with'],'health-settings-review');const body=req.postDataJSON();if(action==='health-settings-preview'){assert.deepEqual(body,{});return route.fulfill({json:{ok:true,ticket:'a'.repeat(64),firstApproval:fixture==='settings-review',node:'641893',bridges:[{mode:'DMR',node:'1001',managed:true,disconnected:false}],options:{'Require sign-in':true}}})}assert.deepEqual(body,{ticket:'a'.repeat(64),confirm:true});approvals++;return fixture==='settings-review-mobile'&&approvals===1?route.fulfill({status:409,json:{ok:false}}):route.fulfill({json:{ok:true,approved:true,...(fixture==='settings-review'?{refreshed:true}:{})}})}
      if(['health-alert-settings','health-alert-save'].includes(action))throw new Error('Retired email API requested')
      if(['post-reboot-health','version-drift'].includes(action)){requests++;assert.equal(req.method(),'GET');if(fixture==='unavailable'&&!recovered)return route.fulfill({status:503,json:{}});if(fixture==='container-no-reports')return route.fulfill({json:{available:false,stale:true,ok:false,checks:[],containerReportUnavailable:true,settingsReviewAvailable:false}});const health=action==='post-reboot-health'; const checks=recovered?[{name:'recovered',ok:true}]:health&&fixture==='grouped'?[{kind:'bridge-link',mode:'beacon',node:'1977',ok:false,state:'not-linked',action:'Review bridge'},{kind:'bridge-link',mode:'zello',node:'1010',ok:false,state:'not-linked'},{kind:'asterisk-cli',ok:true,state:'responsive'},{kind:'bridge-transport',mode:'beacon',node:'1977',ok:false,state:'transport-disconnected'},{kind:'bridge-transport',mode:'zello',node:'1010',ok:true,state:'transport-connected'}]:health?[{name:fixture==='failure'||fixture==='unverified'?'Broadcastify BCSTFY remote ingest':undefined,mode:'dmr',node:'1001',ok:fixture!=='failure',state:fixture==='unverified'?'remote-status-stale':fixture==='failure'?'remote-ingest-offline':'manual-disconnect',warning:fixture==='warning'||fixture==='unverified',action:'Review bridge'}]:fixture.startsWith('settings-review')?[{name:'managed-config',ok:false,state:fixture==='settings-review-mobile'?undefined:'not-enrolled',detail:fixture==='settings-review-mobile'?'configuration differs from reviewed baseline':'reviewed configuration baseline not enrolled',action:'Administrator: review configuration and enroll its SHA-256; no automatic enrollment.'}]:fixture==='review-helper-missing'?[{name:'managed-config',ok:false,state:'not-enrolled',detail:'reviewed configuration baseline not enrolled'}]:fixture==='settings-saving'?[{name:'managed-config',ok:false,state:'settings-save-in-progress',detail:'settings are being saved'}]:[{name:'web-api',ok:fixture!=='integrity-failure',detail:fixture==='integrity-failure'?'missing or mismatched version':'version matches',action:fixture==='integrity-failure'?'Review deployment version':''}];return route.fulfill({json:{available:true,stale:!recovered&&fixture==='stale',ok:recovered?true:health?!['failure','grouped'].includes(fixture):!['integrity-failure','settings-review','settings-review-mobile','settings-saving','review-helper-missing'].includes(fixture),settingsReviewAvailable:fixture!=='review-helper-missing',checkedEpoch:Math.floor(Date.now()/1000),checks}})}
      return route.continue()
    })
    await page.goto(url,{waitUntil:'domcontentloaded'}); const panel=page.getByRole('dialog',{name:'System Health & Integrity'});
    await page.locator('.allscan-dashboard').waitFor();
    assert.equal(await panel.count(),0);assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);
    const closeUpdate=page.getByRole('button',{name:'Close Update ASR'});if(await closeUpdate.count())await closeUpdate.click();
    await page.locator('.allscan-menu-button').click();
    await page.locator('.allscan-menu-proxy-row').filter({hasText:/^Admin$/}).click();
    const item=page.getByRole('menuitem',{name:/^System Health & Integrity/});
    const dot='.asr-health-menu-dot'
    const main=page.locator('.allscan-menu-button')
    const admin=page.locator('.allscan-menu-proxy-row').filter({hasText:/^Admin$/})
    // Red only for real failures; amber for things to review; not set up / not verified stays neutral (no dot).
    const attention=['failure','integrity-failure','grouped'].includes(fixture)?'red':['warning','settings-review-mobile'].includes(fixture)?'yellow':null

    if(['guest','nonadmin'].includes(fixture)){assert.equal(await item.count(),0);assert.equal(await panel.count(),0);assert.equal(requests,0);assert.equal(await main.locator(dot).count(),0)}else{
      await page.waitForFunction(()=>document.querySelector('.allscan-submenu-admin button[aria-haspopup="dialog"]'))
      if(attention){
        for(const target of [main,admin,item]){
          await target.locator(dot).waitFor({state:'attached'})
          assert.equal(await target.locator(dot).getAttribute('data-attention'),attention)
        }
        assert.equal(await page.locator('.allscan-lcars-access-admin '+dot).getAttribute('data-attention'),attention)
      }else{
        await page.waitForFunction(()=>!!document.querySelector('.allscan-menu-button'))
        for(const target of [main,admin,item])assert.equal(await target.locator(dot).count(),0)
      }
      await item.click();await panel.waitFor();assert(await panel.evaluate(el=>el.open && el.matches(':modal') && !el.closest('main')));const expected={healthy:'Healthy',failure:'Needs attention',stale:'Stale',unavailable:'Unavailable',unverified:'Not fully verified',warning:'Warning','integrity-failure':'Healthy','settings-review':'Healthy','settings-review-mobile':'Healthy','settings-saving':'Healthy','container-no-reports':'Not applicable on Docker','review-helper-missing':'Healthy',grouped:'Needs attention'}[fixture];const runtime=panel.locator('details').first();const openReport=async d=>{if(!(await d.evaluate(e=>e.open)))await d.locator(':scope > summary').click()};await runtime.locator(':scope > summary').getByText(expected,{exact:true}).waitFor();await openReport(runtime);const integrity=panel.locator('.asr-health-report').nth(1);const integrityExpected=fixture==='integrity-failure'?'Needs attention':fixture==='settings-review-mobile'?'Warning':(fixture.startsWith('settings-review')||['settings-saving','review-helper-missing'].includes(fixture))?'Not fully verified':fixture==='stale'?'Stale':fixture==='unavailable'?'Unavailable':fixture==='container-no-reports'?'Not applicable on Docker':'Healthy';await integrity.locator(':scope > summary').getByText(integrityExpected,{exact:true}).waitFor();await openReport(integrity);if(fixture==='integrity-failure'){await integrity.getByText(/does not prove that the radio is offline/).waitFor();assert(!(await integrity.getByText('Review deployment version').isVisible()));await integrity.getByText('Technical details',{exact:true}).click();await integrity.getByText('Review deployment version').waitFor()}if(fixture==='container-no-reports'){assert.equal(await panel.getByText(/does not have a host health report available/).count(),2);assert.equal(await panel.getByText('Review and approve settings',{exact:true}).count(),0)}if(fixture==='review-helper-missing'){await integrity.getByText(/Review and approval are not available on this installation/).waitFor();assert.equal(await integrity.getByRole('button',{name:'Open settings review'}).count(),0)}if(fixture==='settings-saving'){await integrity.getByText(/Settings are being saved/).waitFor();assert.equal(await integrity.getByText('Review and approve settings',{exact:true}).count(),0)}if(fixture==='healthy'){await integrity.locator('.asr-health-passed').getByText('Dashboard program version',{exact:true}).waitFor();assert.equal(await integrity.getByText('What to do:',{exact:true}).count(),0,'passed checks stay compact')}if(fixture==='failure')await runtime.getByText('What to do:',{exact:true}).waitFor();if(fixture.startsWith('settings-review')){await integrity.getByText(fixture==='settings-review-mobile'?/saved settings changed since the last approval/:/saved settings have not yet been approved/).waitFor();assert(!(await integrity.getByText(/enroll its SHA-256/).isVisible()));await integrity.getByText('Review and approve settings',{exact:true}).click();await integrity.getByRole('button',{name:'Open settings review'}).click();await integrity.getByText('641893',{exact:true}).waitFor();const approval=integrity.getByRole('button',{name:'Approve reviewed settings'});assert(await approval.isDisabled());if(process.env.ASR_HEALTH_EVIDENCE_DIR)await page.screenshot({path:process.env.ASR_HEALTH_EVIDENCE_DIR+'/'+fixture+'.png'});await integrity.getByRole('checkbox').focus();await integrity.getByRole('checkbox').press('Space');assert(await approval.isEnabled());await approval.click();await integrity.getByText(fixture==='settings-review-mobile'?/Approval could not be confirmed/:/Settings approved and checked again\./).waitFor();if(fixture==='settings-review-mobile'){await integrity.getByRole('button',{name:'Open settings review'}).click();await integrity.getByRole('button',{name:'Cancel review'}).click();await integrity.getByText(/Review cancelled/).waitFor();assert.equal(approvals,1);await integrity.getByRole('button',{name:'Open settings review'}).click();await integrity.getByRole('checkbox').check();await integrity.getByRole('button',{name:'Approve reviewed settings'}).click();await integrity.getByText(/Settings approved\./).waitFor()}}if(fixture==='healthy')await runtime.getByText(/Intentionally disconnected/).waitFor();if(fixture==='stale')await runtime.getByText(/historical, not current/).waitFor();assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+2));assert(requests >= 2 && requests <= 4);
      const palette = {
        dark: {pass:'rgb(128, 217, 154)',fail:'rgb(255, 154, 154)',warning:'rgb(243, 207, 114)',neutral:'rgb(182, 189, 197)'},
        light: {pass:'rgb(23, 107, 53)',fail:'rgb(157, 34, 34)',warning:'rgb(128, 87, 0)',neutral:'rgb(86, 94, 102)'}
      }
      const neutralStatuses=new Set(['Not set up','Not verified','Saving','Stale','Unavailable','Not fully verified','Not applicable on Docker','Checking…'])
      if(fixture==='grouped'){
        const beacon=runtime.locator('li').filter({has:page.getByText('BEACON 1977',{exact:true})});
        const zello=runtime.locator('li').filter({has:page.getByText('ZELLO 1010',{exact:true})});
        assert.equal(await beacon.count(),1);assert.equal(await zello.count(),1);
        for(const bridge of [beacon,zello]){
          assert.equal(await bridge.getByText('Connection to your AllStar node',{exact:true}).count(),1);
          assert.equal(await bridge.getByText('Connection to the outside network',{exact:true}).count(),1);
          assert.equal(await bridge.locator('.asr-health-check-status').count(),2);
        }
        assert.deepEqual(await beacon.locator('.asr-health-check-status').evaluateAll(es=>es.map(e=>e.dataset.status)),['Problem','Problem']);
        assert.deepEqual(await zello.locator('.asr-health-check-status').evaluateAll(es=>es.map(e=>e.dataset.status)),['Problem','Passed']);
        assert.equal(await runtime.locator('li').count(),3);
      }else if(!['unavailable','container-no-reports'].includes(fixture)){
        const rowStatus={failure:'Problem',stale:'Stale',unverified:'Not verified',warning:'Warning'}[fixture]||'Intentionally disconnected'
        assert.equal(await runtime.locator('.asr-health-check-status').getAttribute('data-status'),rowStatus)
        assert.equal(await integrity.locator('.asr-health-check-status').getAttribute('data-status'),fixture==='integrity-failure'?'Problem':fixture==='settings-review-mobile'?'Needs review':fixture==='settings-saving'?'Saving':(fixture==='settings-review'||fixture==='review-helper-missing')?'Not set up':fixture==='stale'?'Stale':'Passed')
      }
      for(const mode of ['dark','light']){
        const statuses=await panel.evaluate((el,mode)=>{
          const root=document.documentElement,previous=root.getAttribute('data-asr-mode')
          root.setAttribute('data-asr-mode',mode)
          const results=Array.from(el.querySelectorAll('.asr-health-pill,.asr-health-check-status,.asr-health-counts li'),node=>({status:node.dataset.status||node.textContent,tone:node.dataset.tone,color:getComputedStyle(node).color}))
          if(previous===null)root.removeAttribute('data-asr-mode');else root.setAttribute('data-asr-mode',previous)
          return results
        },mode)
        assert(statuses.length>0)
        for(const {status,tone,color} of statuses){
          assert.equal(color,palette[mode][tone],mode+' '+status)
          if(neutralStatuses.has(status))assert.equal(tone,'neutral',status+' must be neutral')
        }
      }
      assert(await panel.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1}));
      assert.equal(await panel.getByText('System Health Email Alerts',{exact:true}).count(),0)
      assert.equal(await panel.locator('input[type=email]').count(),0)
      assert.equal(requests,fixture.startsWith('settings-review')?4:2,'panel reuses existing reports; approval refreshes them once')
      if(fixture==='failure'){
        recovered=true
        await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')))
        await runtime.getByText('Healthy',{exact:true}).waitFor()
        await main.locator(dot).waitFor({state:'detached'})
        assert.equal(requests,4,'one report refresh pair on visibility')
      }
      if(fixture==='healthy') await page.keyboard.press('Escape');else await panel.getByRole('button',{name:'Close System Health & Integrity'}).click();
      await panel.waitFor({state:'detached'});assert.equal(await page.locator('.allscan-dashboard .asr-system-health').count(),0);
      assert(await page.locator('.allscan-menu-button').evaluate(el=>el===document.activeElement));
    } await page.unrouteAll({behavior:"wait"});await page.close();console.log('System health '+fixture+': PASS')
  }
} finally {await browser?.close();vite.kill()}
