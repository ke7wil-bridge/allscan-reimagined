#!/usr/bin/env node
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
const asrBuildVersion=readFileSync('src/lib/allscanLive.ts','utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1] // match the build so no version-refresh banner covers controls
const listener=createServer()
await new Promise(resolve=>listener.listen(0,'127.0.0.1',resolve))
const port=listener.address().port
await new Promise(resolve=>listener.close(resolve))
const url='http://127.0.0.1:'+port+'/asr/'
const vite=spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
let browser
try {
  for(let i=0;i<100;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok)break}catch{} await new Promise(r=>setTimeout(r,100))}
  browser=await chromium.launch({headless:true})
  for(const width of [390,1440]){
    const page=await browser.newPage({viewport:{width,height:900}})
    // #593: Disconnect asks first. Record every confirmation; decline when asked.
    const confirms=[]; let declineConfirm=false
    page.on('dialog',dialog=>{confirms.push(dialog.message());void (declineConfirm?dialog.dismiss():dialog.accept())})
    const version=JSON.parse(readFileSync(new URL('../package.json',import.meta.url),'utf8')).version
    await page.addInitScript(version=>{
      localStorage.setItem('asrWhatsNewSeenVersion.v1',version)
      window.EventSource=class extends EventTarget{constructor(url){super();this.readyState=1;if(String(url).includes('astapi/server.php'))window.__source=this}close(){this.readyState=2}}
    },version)
    let clients=[], drops=[], nodeCommands=[], readOnly=false, legacyPolicy=false, explicitOwnerService=false, beforeList
    await page.route('**/asr-api.php?*',async route=>{
      const action=new URL(route.request().url()).searchParams.get('action')
      if(action==='runtime-config'){const response=await route.fetch();const data=await response.json();data.versionLabel=asrBuildVersion;data.protectedBanIdentities=['KE7WIL','N0SVC'];if(legacyPolicy)delete data.protectedDisconnectIdentities;else data.protectedDisconnectIdentities=explicitOwnerService?['N0SVC','KE7WIL']:['N0SVC'];return route.fulfill({response,json:data})}
      if(readOnly&&action==='auth-status')return route.fulfill({json:{ok:true,loggedIn:true,username:'reader',permission:1,publicPermission:0,canRead:true,canModify:false,canWrite:false,isAdmin:false}})
      if(action==='drop-clients'){if(beforeList){const callback=beforeList;beforeList=undefined;await callback()}return route.fulfill({json:{ok:true,clients}})}
      if(action==='drop-client'){drops.push(new URLSearchParams(route.request().postData()).get('channel'));return route.fulfill({json:{ok:true,message:'Dropped test channel.'}})}
      return route.continue()
    })
    await page.route('**/astapi/connect.php',async route=>{nodeCommands.push(Object.fromEntries(new URLSearchParams(route.request().postData()||'')));return route.fulfill({status:200,body:'Test command accepted'})})
    const feed=async names=>page.evaluate(names=>{
      const rows=names.map(node=>({node,info:node==='53430'?'KE7WIL Full-Duplex 4 Life Phoenix, Arizona':node==='53431'?'N0SVC Protected service':node.endsWith('iax')||node.endsWith('-IAX')?'IaxRpt / Web Transceiver client':'Test client',keyed:'no',mode:'T',direction:node==='53430'?'OUT':'IN',elapsed:'00:01:01',last_keyed:'00:01:01',lnodes:[]}))
      window.__source.dispatchEvent(new MessageEvent('nodes',{data:JSON.stringify({100000:{remote_nodes:[{node:'1',info:'LOCAL',keyed:'no',mode:'T',num_alinks:rows.length,lnodes:names},...rows]}})}))
    },names)
    const connect=async()=>{await page.goto(url);await page.waitForFunction(()=>!!window.__source&&!document.querySelector('#allscan-connection-node-box')?.disabled);await feed(['K1ABC','K1ABCD']);await page.getByRole('button',{name:'Disconnect K1ABC',exact:true}).waitFor()}
    await connect()
    const button=page.getByRole('button',{name:'Disconnect K1ABC',exact:true})
    assert.equal(await button.innerText(),width>850&&width<1200?'Disc':'Disconnect')
    const dialog=page.locator('.allscan-drop-client-box')
    const target='IAX2/allstar-public-1234'
    const other={label:'K1ABCD (Web Transceiver)',channel:'IAX2/allstar-public-5678'}
    clients=[other,{label:'k1abc (Web Transceiver)',channel:target}]
    declineConfirm=true
    await button.click()
    await page.waitForTimeout(300)
    assert.deepEqual([drops,confirms],[[],['Disconnect K1ABC?']],'declined Disconnect must ask and then do nothing')
    declineConfirm=false
    await button.click()
    await page.waitForFunction(()=>document.querySelector('.allscan-row-disconnect')?.disabled===false)
    assert.deepEqual(drops,[target])
    assert.equal(await dialog.count(),0)
    clients=[{label:'K1ABC',channel:'IAX2/K1ABC-1'}]
    await button.click()
    await page.waitForFunction(()=>document.querySelector('.allscan-row-disconnect')?.disabled===false)
    assert.deepEqual(drops,[target,'IAX2/K1ABC-1'])
    // AppAuth-adjacent boundary: never drop a channel with a trailing newline.
    // JavaScript $ can otherwise match before the final line terminator.
    clients=[{label:'K1ABC (Web Transceiver)',channel:target+'\n'}]
    await button.click()
    await dialog.waitFor()
    assert.match(await dialog.locator('.allscan-drop-client-status').innerText(),/nothing was disconnected/)
    assert.equal(drops.length,2)
    await dialog.getByRole('button',{name:'Close',exact:true}).click()
    for(const list of [[other],[],[{label:'K1ABC',channel:'IAX2/K1ABC-1'},{label:'K1ABC (Web Transceiver)',channel:target}],[{label:'K1ABC',channel:'SIP/K1ABC-1'}]]){
      clients=list
      await button.click()
      await dialog.waitFor()
      assert.match(await dialog.locator('.allscan-drop-client-status').innerText(),/nothing was disconnected/)
      assert.equal(drops.length,2)
      await dialog.getByRole('button',{name:'Close',exact:true}).click()
    }
    clients=[{label:'K1ABC',channel:target}]
    beforeList=async()=>{await feed(['K1ABCD']);await page.waitForFunction(()=>!document.querySelector('[aria-label="Disconnect K1ABC"]'))}
    await button.click()
    await dialog.waitFor()
    assert.equal(drops.length,2)
    await dialog.getByRole('button',{name:'Close',exact:true}).click()
    // Explicit IAX account suffix is not a reason to hide Disconnect.
    await feed(['K1ABC-IAX'])
    const alias=page.getByRole('button',{name:'Disconnect K1ABC-IAX',exact:true})
    await alias.waitFor()
    clients=[{label:'K1ABC (Web Transceiver)',channel:target}]
    await alias.click()
    await page.waitForFunction(()=>document.querySelector('.allscan-row-disconnect')?.disabled===false)
    assert.deepEqual(drops,[target,'IAX2/K1ABC-1',target])
    await feed(['K1ABC-IAX','K1ABC'])
    await page.getByRole('button',{name:'Disconnect K1ABC',exact:true}).waitFor()
    await alias.click()
    await page.waitForTimeout(100)
    assert.equal(drops.length,3,'duplicate alias must not cause a hangup')
    // Regression: a distinct numbered node sharing the owner's callsign
    // is disconnectable, while its Ban action and actual service protections stay intact.
    await feed(['53430','KE7WIL-IAX','53431','N0SVC-IAX'])
    const ownerNode=page.getByRole('button',{name:'Disconnect 53430',exact:true})
    const ownerAlias=page.getByRole('button',{name:'Disconnect KE7WIL-IAX',exact:true})
    await ownerNode.waitFor()
    await ownerAlias.waitFor()
    for(const name of ['Ban 53430','Ban KE7WIL-IAX','Disconnect 53431','Disconnect N0SVC-IAX','Ban 53431','Ban N0SVC-IAX']){
      assert.equal(await page.getByRole('button',{name,exact:true}).count(),0,name+' must not be exposed')
    }
    await ownerNode.click()
    await page.waitForFunction(()=>!document.querySelector('[aria-label="Disconnect 53430"]')?.disabled)
    assert.equal(nodeCommands.length,1)
    assert.ok(Object.values(nodeCommands[0]).includes('53430'),'must disconnect the distinct remote node')
    clients=[{label:'KE7WIL (Web Transceiver)',channel:target}]
    await ownerAlias.click()
    await page.waitForFunction(()=>!document.querySelector('[aria-label="Disconnect KE7WIL-IAX"]')?.disabled)
    assert.deepEqual(drops,[target,'IAX2/K1ABC-1',target,target])
    for(const legacy of [false,true]){
      explicitOwnerService=!legacy
      legacyPolicy=legacy
      await page.reload()
      await page.waitForFunction(()=>!!window.__source&&!document.querySelector('#allscan-connection-node-box')?.disabled)
      await feed(['53430','KE7WIL-IAX','53431','N0SVC-IAX'])
      await page.locator('.allscan-connection-table').getByText('53430',{exact:true}).waitFor()
      assert.equal(await ownerNode.count(),0,'explicit service protection or legacy conservative fallback must remain')
      assert.equal(await ownerAlias.count(),0)
    }
    legacyPolicy=false
    explicitOwnerService=false
    readOnly=true
    await page.reload()
    await page.waitForFunction(()=>!!window.__source&&!!document.querySelector('#allscan-connection-node-box')?.disabled)
    await feed(['K1ABC'])
    await page.locator('.allscan-connection-table').getByText('K1ABC',{exact:true}).waitFor()
    assert.equal(await button.count(),0)
    assert.equal(drops.length,4)
    await page.close()
    console.log(width+'px: same-callsign numbered and IAX disconnect, Ban protection, service/legacy protection, exact and stale/ambiguous/read-only cases PASS')
  }
} finally {await browser?.close();vite.kill()}
