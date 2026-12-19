#!/usr/bin/env node
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'

const socket = createServer()
await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve))
const port = socket.address().port
await new Promise(resolve => socket.close(resolve))
const url = 'http://127.0.0.1:' + port + '/asr/'
const vite = spawn('./node_modules/.bin/vite', ['--host','127.0.0.1','--port',String(port),'--strictPort'], {env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
let browser
try {
  let ready=false
  for(let i=0;i<120;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok){ready=true;break}}catch{} await new Promise(r=>setTimeout(r,100))}
  assert(ready,'Vite unavailable')
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  for(const admin of [true,false]){
    const page=await browser.newPage({viewport:{width:390,height:844}})
    // Kick and Ban are immediate; only Reconnect after an admin hold asks first.
    const confirms=[]; let acceptDialogs=true
    page.on('dialog',dialog=>{confirms.push(dialog.message());void (acceptDialogs?dialog.accept():dialog.dismiss())})
    const requests=[]; let globalRules=[]
    let linked=true, held=false, gainIn=-4, gainOut=-3, stale=false, reject=false
    const callsign='N0QA/7'
    try {
      await page.route('**/*',async route=>{
        const req=route.request(), u=new URL(req.url()), action=u.searchParams.get('action')
        if(u.origin!==new URL(url).origin)return route.abort()
        if(action==='runtime-config'){
          const response=await route.fetch(), payload=await response.json()
          payload.bridges=[{id:'beacon',mode:'beacon',node:'1006',title:'Beacon Bridge',detailTitle:'Connected Clients',cardType:'standard'}]
          return route.fulfill({response,json:payload})
        }
        if(action==='bridge-status'){
          const now=Math.floor(Date.now()/1000)
          return route.fulfill({json:{ok:true,bridge:{beacon:{role:'idle',online:linked&&!stale,linked,room_name:'SIMULATED QA',roster_authoritative:linked&&!stale,beacon_control_ready:!stale,beacon_held:held,beacon_gain_in:gainIn,beacon_gain_out:gainOut,last_source_user:callsign,last_source_epoch:now-5}},controls:{beacon:{digitalLinked:linked,allstarLinked:true,standardLinkControl:false}},clients:{beacon:linked&&!stale?[{callsign,connected_since_epoch:now-60,connection_time_source:'native'}]:[]},clientCounts:{beacon:linked&&!stale?1:0},clientMeta:{beacon:{kind:'current'}}}})
        }
        if(action==='global-ban-list')return route.fulfill({json:{ok:true,rules:globalRules,bans:globalRules.map(rule=>({rule,expiresAt:Math.floor(Date.now()/1000)+900})),audit:[],verified:true,standalone:{skipped:[]}}})
        if(action==='global-ban-control'){
          const body=Object.fromEntries(new URLSearchParams(req.postData()||''))
          requests.push({...body,method:req.method(),header:req.headers()['x-asr-requested-with']})
          if(!admin||reject)return route.fulfill({status:403,json:{ok:false,error:'Fixture control rejected'}})
          globalRules=body.verb==='ban'?[body.rule]:[]
          return route.fulfill({json:{ok:true,rules:globalRules,bans:globalRules.map(rule=>({rule,expiresAt:Math.floor(Date.now()/1000)+900})),audit:[],verified:true,standalone:{skipped:[]}}})
        }
        if(action==='asl-ban-list')return route.fulfill({json:{ok:true,bans:[],applied:{externalAst:[],externalEcho:[]}}})
        if(action==='beacon-control'){
          const body=Object.fromEntries(new URLSearchParams(req.postData()||''))
          requests.push({...body,method:req.method(),header:req.headers()['x-asr-requested-with']})
          if(!admin||reject)return route.fulfill({status:403,json:{ok:false,error:'Fixture control rejected'}})
          if(body.verb==='disconnect'){linked=false;held=true}
          if(body.verb==='connect'){linked=true;held=false}
          if(body.verb==='gain'){if(body.direction==='in')gainIn=Number(body.gainDb);else gainOut=Number(body.gainDb)}
          return route.fulfill({json:{ok:true,message:'Fixture '+body.verb+' accepted',...(body.verb==='bans'?{bans:[callsign]}:{})}})
        }
        if(action==='auth-status'&&!admin){
          const response=await route.fetch(), payload=await response.json()
          return route.fulfill({response,json:{...payload,loggedIn:false,isAdmin:false,canModify:false,canWrite:false,permission:0}})
        }
        if(!['GET','HEAD','OPTIONS'].includes(req.method()) && !u.pathname.endsWith('/stats/stats.php'))return route.fulfill({status:403,json:{ok:false,error:'Isolated fixture'}})
        return route.continue()
      })
      await page.goto(url,{waitUntil:'domcontentloaded'})
      const card=page.locator('.allscan-bridge-card').filter({has:page.locator('.allscan-bridge-head-title',{hasText:/^Beacon Bridge$/})})
      await card.waitFor({timeout:30000})
      const close=page.getByRole('button',{name:'Close Update ASR'})
      if(await close.count())await close.click()
      const rosterButton=card.getByRole('button',{name:/Connected Clients/})
      if(await rosterButton.getAttribute('aria-expanded')!=='true')await rosterButton.click()
      await card.getByText(callsign,{exact:true}).first().waitFor()
      if(!admin){
        assert.equal(await card.getByRole('button',{name:/^(Kick|Ban|Manage|Connect|Reconnect|Disconnect)$/}).count(),0)
        assert.equal(requests.length,0)
        console.log('Beacon dashboard read-only authorization: PASS')
        continue
      }
      const click=async name=>card.getByRole('button',{name,exact:true}).click()
      const awaitRequest=async count=>{for(let i=0;i<100&&requests.length<count;i++)await page.waitForTimeout(100);assert.equal(requests.length,count)}
      await click('Disconnect');await awaitRequest(1)
      await card.getByText('Unlinked',{exact:true}).waitFor()
      await page.getByText('stays down until someone presses Reconnect',{exact:false}).first().waitFor()
      assert.deepEqual(confirms,[],'Disconnect must stay immediate')
      // Thomas report: a second click on the same spot silently re-linked the room.
      acceptDialogs=false;await click('Reconnect');await page.waitForTimeout(1500)
      assert.equal(requests.length,1,'Declining the hold prompt must not reconnect')
      assert.equal(confirms.length,1)
      assert.match(confirms[0],/disconnected on purpose/)
      assert(await card.getByText('Unlinked',{exact:true}).isVisible())
      acceptDialogs=true
      reject=true;await click('Reconnect');await awaitRequest(2)
      await page.getByText('Fixture control rejected',{exact:false}).first().waitFor()
      assert(await card.getByText('Unlinked',{exact:true}).isVisible())
      reject=false;await click('Reconnect');await awaitRequest(3)
      await card.getByRole('button',{name:'Disconnect',exact:true}).waitFor()
      assert.equal(await card.getByRole('button',{name:/dB$/}).count(),0)
      assert.equal(await card.getByText('Room bans',{exact:true}).count(),0)
      assert.equal(confirms.length,3,'Each Reconnect from an admin hold asks once')
      await click('Kick');await awaitRequest(4)
      await card.getByLabel('Ban N0QA',{exact:true}).selectOption('15m');await awaitRequest(5)
      assert.equal(confirms.length,3,'Kick and Ban must not ask for confirmation')
      assert.equal(requests[4].rule,'N0QA')
      assert.equal(requests[4].duration,'15m')
      assert.equal(requests[4].header,'global-ban-control')
      await page.getByRole('button',{name:'Manage Kicks & Bans',exact:true}).click()
      await page.getByRole('tab',{name:'Bans',exact:true}).click()
      const globalRow=page.locator('.allscan-connection-ban-list > div').filter({has:page.getByText('N0QA',{exact:true})})
      await globalRow.getByRole('button',{name:'Unban',exact:true}).click();await awaitRequest(6)
      assert.equal(requests[5].header,'global-ban-control')
      assert.equal(requests[5].rule,'N0QA')
      await page.getByRole('button',{name:'Close Manage Kicks & Bans'}).click()
      assert.deepEqual(requests.map(r=>r.verb),['disconnect','connect','connect','kick','ban','unban'])
      assert(requests.slice(0,4).every(r=>r.bridgeId==='beacon'&&r.method==='POST'&&r.header==='beacon-control'))
      assert.equal(requests[3].callsign,callsign)
      stale=true
      await page.waitForFunction(()=>{const card=[...document.querySelectorAll('.allscan-bridge-card')].find(c=>c.querySelector('.allscan-bridge-head-title')?.textContent==='Beacon Bridge');return card&&[...card.querySelectorAll('button')].some(b=>b.textContent.trim()==='Disconnect'&&b.disabled)},null,{timeout:15000})
      console.log('Beacon dashboard standard card, hold/reconnect, exact moderation and stale controls: PASS')
    }finally{await page.close()}
  }
}finally{await browser?.close();vite.kill('SIGTERM')}
