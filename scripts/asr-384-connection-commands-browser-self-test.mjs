#!/usr/bin/env node
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { mkdirSync, readFileSync } from 'node:fs'
const asrBuildVersion=readFileSync('src/lib/allscanLive.ts','utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1] // match the build so no version-refresh banner covers controls
const listener = createServer()
await new Promise((resolve,reject)=>{listener.once('error',reject);listener.listen(0,'127.0.0.1',resolve)})
const port=listener.address().port
await new Promise(resolve=>listener.close(resolve))
const url='http://127.0.0.1:'+port+'/asr/'
const vite=spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
const version=JSON.parse(readFileSync(new URL('../package.json',import.meta.url),'utf8')).version
const evidence=process.env.ASR_EVIDENCE_DIR
if(evidence) mkdirSync(evidence,{recursive:true})
let browser, activePage
try {
  for(let i=0;i<100;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok)break}catch{} await new Promise(r=>setTimeout(r,100))}
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  for(const [theme,mode] of [['standard','dark'],['lcars-frame','dark']]){
    const page=await browser.newPage({viewport:{width:390,height:844},...(process.env.ASR_TOUCH_TEST==='1'?{hasTouch:true,isMobile:true,deviceScaleFactor:2.75,userAgent:'Mozilla/5.0 (Linux; Android 17; Pixel 9a) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Mobile Safari/537.36'}:{})})
    activePage = page
    await page.addInitScript(({theme,mode,version})=>{
      localStorage.setItem('asrNodeControlAction.v1','dropclient')
      localStorage.setItem('asrDashboardModuleOrder.v1',JSON.stringify(['talkers','controls','favorites','connections','bridges']))
      localStorage.setItem('asrThemeSettings.v1',JSON.stringify({theme,mode}))
      localStorage.setItem('asrWhatsNewSeenVersion.v1',version)
      window.__commandTrace=[]
      document.addEventListener('submit',event=>{
        window.__commandTrace.push({
          form:event.target.getAttribute('aria-label'),
          action:document.querySelector('.allscan-connection-action-trigger')?.textContent,
          node:document.querySelector('#allscan-connection-node-box')?.value,
          submitter:event.submitter?.textContent,
        })
      },true)
      window.EventSource=class extends EventTarget {
        constructor(url){super();this.url=url;this.readyState=1; if(String(url).includes('astapi/server.php'))window.__source=this}
        close(){this.readyState=2}
      }
    },{theme,mode,version})
    let readOnly=false
    const configResponse=await fetch(url+'asr-api.php?action=runtime-config')
    assert.ok(configResponse.ok,'mock runtime-config unavailable')
    const fixtureConfig=await configResponse.json()
    fixtureConfig.versionLabel=asrBuildVersion
    await page.route('**/asr-api.php?*',async route=>{
      const action=new URL(route.request().url()).searchParams.get('action')
      if(action==='runtime-config'){
        return route.fulfill({json:fixtureConfig})
      }
      if(readOnly&&action==='auth-status')
        return route.fulfill({json:{ok:true,loggedIn:true,username:'reader',permission:1,publicPermission:0,canRead:true,canModify:false,canWrite:false,isAdmin:false}})
      return route.continue()
    })
    const table=page.locator('.allscan-connection-table')
    const toolbar=page.locator('.allscan-mobile-connection-toolbar')
    const input=page.locator('#allscan-connection-node-box')
    const sort=page.getByLabel('Sort connections')
    const feed=async (epoch,count=12)=>page.evaluate(({epoch,count})=>{
      const rows=Array.from({length:count},(_,i)=>({node:i===0?'1234567':String(200000+i),info:i===0?'LONGCALLSIGN ExtraordinarilyLongUnbrokenStationDescription — Long location name, Arizona, United States':'Station '+i,keyed:i===0&&epoch%2?'yes':'no',mode:'T',direction:i%2?'OUT':'IN',elapsed:'123:45:'+String(epoch).padStart(2,'0'),last_keyed:'00:00:'+String(epoch).padStart(2,'0'),lnodes:[]}))
      window.__source.dispatchEvent(new MessageEvent('nodes',{data:JSON.stringify({100000:{remote_nodes:[{node:'1',info:'LOCAL',keyed:'no',mode:'T',num_alinks:count,lnodes:rows.map(r=>r.node)},...rows]}})}))
    },{epoch,count})

    const commands=page.getByRole('form',{name:'Connection commands'})
    const select=commands.getByLabel('Connection action')
    const go=commands.getByRole('button',{name:'Go',exact:true})
    const sent=[]
    await page.route('**/astapi/connect.php',async route=>{
      sent.push(Object.fromEntries(new URLSearchParams(route.request().postData()||'')))
      await route.fulfill({status:200,body:'Test command accepted'})
    })
    await page.route('**/astapi/cmd.php',async route=>{
      sent.push(Object.fromEntries(new URLSearchParams(route.request().postData()||'')))
      await route.fulfill({status:200,body:'Test DTMF accepted'})
    })
    await page.route('**/asr-api.php?action=favorite-command',async route=>{
      sent.push(Object.fromEntries(new URLSearchParams(route.request().postData()||'')))
      await route.fulfill({json:{ok:true,message:'Test favorite accepted'}})
    })
    for(const width of (process.env.ASR_TOUCH_TEST==='1'?[320,360,375,390,412,430,768]:[320,390,768,1440])){
      await page.setViewportSize({width,height:900})
      await page.goto(url)
      await page.waitForFunction(()=>!!window.__source&&!document.querySelector('#allscan-connection-node-box')?.disabled)
      await feed(1)
      await table.getByText('1234567',{exact:true}).waitFor()
      assert.equal(await select.textContent(),'Connect')
      assert.equal(await page.locator('[data-dashboard-module="connections"] .allscan-module-title-text').textContent(),'Command Center')
      assert.ok(await page.locator('[data-dashboard-module="connections"] h2').getAttribute('data-lcars-title').then(s=>s.startsWith('COMMAND CENTER - NODE ')))
      assert.equal(await page.locator('[data-dashboard-module="controls"]').count(),0)
      assert.equal(await page.locator('#allscan-action-select').count(),0)
      const secondary=page.locator('.allscan-connection-secondary-toolbar')
      const messages=page.locator('.allscan-connection-messages')
      await messages.waitFor()
      assert.equal(await messages.count(),1)
      assert.deepEqual(await commands.locator('.allscan-connection-command-options label').allTextContents(),[' Perm',' Disc before Conn'])
      const widths=await page.evaluate(()=>{
        const span=elements=>{const r=elements.map(e=>e.getBoundingClientRect());return Math.max(...r.map(b=>b.right))-Math.min(...r.map(b=>b.left))}
        const top=span([...document.querySelector('.allscan-connection-command-bar').children])
        const bottom=span([...document.querySelector('.allscan-connection-secondary-toolbar').children])
        return {top,bottom,messages:document.querySelector('.allscan-connection-message-row').getBoundingClientRect().width}
      })
      console.log(theme,mode,width,'control widths',JSON.stringify(widths))
      if(width>=768){
        assert.ok(Math.abs(widths.top-widths.bottom)<=3,'control rows should be naturally balanced')
        if(await page.locator('.allscan-connection-controls').evaluate(e=>e.clientWidth<1140)) assert.ok(Math.abs(widths.messages-widths.top)<=3&&Math.abs(widths.messages-widths.bottom)<=3,'message bar should align with controls')
      }

      const layout=await page.evaluate(()=>{
        const r=s=>document.querySelector(s).getBoundingClientRect()
        const frame=r('.allscan-connection-controls'), left=r('.allscan-connection-command-bar'), right=r('.allscan-connection-secondary-toolbar'), center=r('.allscan-connection-message-row'), table=r('.allscan-status-shell')
        const wide=frame.width>=1140
        const ordered=wide ? left.right<=center.left+1&&center.right<=right.left+1&&Math.abs((left.top+left.bottom)-(center.top+center.bottom))<=4&&Math.abs((right.top+right.bottom)-(center.top+center.bottom))<=4 : left.bottom<=right.top+1&&right.bottom<=center.top+1
        return {wide,ordered,contained:Math.abs(frame.left-table.left)<=2&&Math.abs(frame.right-table.right)<=2&&frame.bottom<=table.top+1,outside:!document.querySelector('.allscan-status-shell').contains(document.querySelector('.allscan-connection-controls')),frameWidth:frame.width}
      })
      assert.ok(layout.ordered&&layout.contained&&layout.outside,JSON.stringify(layout))
      if(layout.wide){
        const metrics=await page.evaluate(()=>{
          const r=s=>document.querySelector(s).getBoundingClientRect()
          const left=r('.allscan-connection-command-bar'),right=r('.allscan-connection-secondary-toolbar'),mid=r('.allscan-connection-message-row'),detail=r('.allscan-connection-messages')
          return {left:mid.left-left.right,right:right.left-mid.right,detail:Math.abs(mid.width-detail.width)}
        })
        assert.ok(Math.abs(metrics.left-8)<=1&&Math.abs(metrics.right-8)<=1&&metrics.detail<=1,'Node Messages must fill available desktop space: '+JSON.stringify(metrics))
      }

      if(!layout.wide){
        const edges=await page.evaluate(()=>{
          const form=document.querySelector('.allscan-connection-command-bar'), secondary=document.querySelector('.allscan-connection-secondary-toolbar'), msg=document.querySelector('.allscan-connection-message-row')
          const span=items=>{const rects=[...items].map(el=>el.getBoundingClientRect());return {left:Math.min(...rects.map(r=>r.left)),right:Math.max(...rects.map(r=>r.right)),sameLine:Math.max(...rects.map(r=>r.top))<Math.min(...rects.map(r=>r.bottom))}}
          const a=span(form.children),b=span(secondary.children),r=msg.getBoundingClientRect()
          const clipped=[form,secondary].flatMap(el=>[...el.querySelectorAll('button,input,label')].filter(x=>{const a=x.getBoundingClientRect(), b=el.getBoundingClientRect();return a.left<b.left-2||a.right>b.right+2}).map(x=>x.textContent))
          return {a,b,msg:{left:r.left,right:r.right},clipped}
        })
        console.log('mobile edges',JSON.stringify(edges))
        assert.ok(edges.a.sameLine&&edges.b.sameLine&&edges.clipped.length===0,'controls must not wrap or clip: '+JSON.stringify(edges))
        for(const row of [edges.a,edges.b]) assert.ok(Math.abs(row.left-edges.msg.left)<=3&&Math.abs(row.right-edges.msg.right)<=3,'row edges must align with Node Messages: '+JSON.stringify(edges))
      }
      const weights=await page.evaluate(()=>({action:getComputedStyle(document.querySelector('.allscan-connection-action-trigger')).fontWeight,commands:getComputedStyle(document.querySelector('.allscan-connection-secondary-toolbar .allscan-custom-commands-button')).fontWeight}))
      assert.equal(weights.action,weights.commands)

      if(width===1440) assert.ok(layout.wide,'desktop must use a single toolbar row')
      if(width<=768) assert.ok(!layout.wide,'mobile/tablet must retain stacked controls')
      assert.equal(await sort.count(),width<=850?1:0)
      if(width<=850){
        const placement=await toolbar.evaluate(el=>{
          const r=el.getBoundingClientRect(), row=el.parentElement.getBoundingClientRect(), msg=el.previousElementSibling.getBoundingClientRect()
          return !el.closest('.allscan-status-shell')&&Math.abs(r.right-row.right)<=1&&Math.abs(msg.left-row.left)<=1&&msg.right<r.left&&Math.abs((msg.top+msg.bottom)-(r.top+r.bottom))<=2
        })
        assert.ok(placement,'Sort must share the Node Messages row')
        await sort.click()
        const sortMenu=page.getByRole('menu',{name:'Connection sorting'})
        const sortItems=sortMenu.getByRole('menuitemradio')
        assert.equal(await sortItems.count(),12)
        await sortItems.getByText('Node ↓',{exact:true}).click()
        await sort.click()
        assert.equal(await sortItems.filter({hasText:'Node ↓'}).getAttribute('aria-checked'),'true')
        await sortItems.filter({hasText:'Node ↓'}).press('Escape')
        assert.equal(await sortMenu.count(),0)
      }
      if(process.env.ASR_TOUCH_TEST==='1'){
        assert.equal(await page.evaluate(()=>matchMedia('(pointer: coarse)').matches),true)
        const maxOverhang=await page.evaluate(()=>{
          const m=document.querySelector('.allscan-connection-message-row').getBoundingClientRect()
          return Math.max(...[...document.querySelectorAll('.allscan-connection-command-bar label,.allscan-connection-command-entry > *,.allscan-connection-secondary-toolbar > *')].map(e=>e.getBoundingClientRect().right-m.right))
        })
        assert.ok(maxOverhang<=1,'touch controls exceed the message bar: '+maxOverhang)
        console.log(theme,mode,width,'touch layout PASS')
        continue
      }
      await secondary.getByRole('button',{name:'Manage Kicks & Bans',exact:true}).click()
      await page.getByRole('dialog',{name:'Manage Kicks & Bans'}).waitFor()
      await page.getByRole('button',{name:'Named Client Channels',exact:true}).click()
      await page.locator('.allscan-drop-client-box').waitFor()
      await page.locator('.allscan-drop-client-box').getByRole('button',{name:'Close',exact:true}).click()
      await secondary.getByRole('button',{name:'Commands',exact:true}).click()
      const menu=secondary.locator('.allscan-custom-commands-menu')
      await menu.waitFor()
      await menu.getByRole('button',{name:'Manage Commands…',exact:true}).click()
      await menu.getByText('Manage Custom Cmd Buttons',{exact:true}).waitFor()
      const popupFits=await menu.evaluate(el=>{const r=el.getBoundingClientRect();return r.left>=-1&&r.right<=innerWidth+1&&document.elementFromPoint(r.left+r.width/2,r.top+Math.min(r.height/2,10))?.closest('.allscan-custom-commands-menu')===el})
      assert.ok(popupFits,'Commands popup clipped or obscured')
      await secondary.getByRole('button',{name:'Commands',exact:true}).click()
      const talkers=secondary.getByLabel('Show Talker Cards')
      const favs=secondary.getByLabel('Favs',{exact:true})
      await talkers.uncheck(); assert.equal(await page.locator('[data-dashboard-module="talkers"]').count(),0)
      await talkers.check(); await page.locator('[data-dashboard-module="talkers"]').waitFor()
      await favs.uncheck(); assert.equal(await page.locator('[data-dashboard-module="favorites"]').count(),0)
      await favs.check(); await page.locator('[data-dashboard-module="favorites"]').waitFor()
      await messages.scrollIntoViewIfNeeded()
      const tableGeometry=()=>page.evaluate(()=>{const r=document.querySelector('.allscan-status-table-wrap').getBoundingClientRect();return {top:r.top+scrollY,height:r.height,width:r.width}})
      const beforeMessages=await tableGeometry()
      await messages.locator('summary').click(); assert.equal(await messages.getAttribute('open'),'')
      assert.deepEqual(await tableGeometry(),beforeMessages,'opening message history moved the table')
      const history=messages.locator('.allscan-node-messages-body')
      await history.scrollIntoViewIfNeeded()
      assert.ok(await history.evaluate(el=>{const r=el.getBoundingClientRect(),s=el.closest('details').getBoundingClientRect();return Math.abs(r.top-s.bottom)<=2 && document.elementFromPoint(r.left+r.width/2,r.top+8)?.closest('.allscan-node-messages-body')===el}),'history must overlay the table')
      await messages.locator('summary').click(); assert.equal(await messages.getAttribute('open'),null)
      assert.deepEqual(await tableGeometry(),beforeMessages,'closing message history moved the table')
      assert.equal(await page.locator('.allscan-connection-command-bar').evaluate(el=>getComputedStyle(el).borderBottomWidth),'0px')
      assert.equal(await secondary.evaluate(el=>getComputedStyle(el).borderBottomWidth),'0px')

      await select.click()
      const actions=commands.getByRole('menu',{name:'Connection actions'})
      const items=actions.getByRole('menuitemradio')
      assert.deepEqual(await items.allTextContents(),['Connect','Disconnect','Monitor','Local Mon','Send DTMF','Add Fav','Delete Fav'])
      assert.equal(await items.first().getAttribute('aria-checked'),'true')
      assert.equal(await items.first().evaluate(el=>getComputedStyle(el).fontWeight),weights.commands)
      await items.first().press('ArrowDown')
      assert.equal(await items.nth(1).evaluate(el=>el===document.activeElement),true)
      await items.nth(1).press('Escape')
      assert.equal(await actions.count(),0)
      assert.ok(await select.evaluate(el=>el===document.activeElement))
      assert.ok((await input.boundingBox()).width<=68)
      assert.ok((await select.boundingBox()).width<=84)
      const clipped=await commands.evaluate(form=>{const r=form.getBoundingClientRect();return [...form.querySelectorAll('input,select,button,label')].some(el=>{const b=el.getBoundingClientRect();return b.left<r.left-1||b.right>r.right+1})})
      assert.equal(clipped,false,'command toolbar clipping')
      await commands.getByLabel('Permanent',{exact:true}).check()
      await commands.getByLabel('Disc. before Connect',{exact:true}).uncheck()
      for(const [action,label] of [['connect','Connect'],['disconnect','Disconnect'],['monitor','Monitor'],['localmonitor','Local Mon'],['dtmf','Send DTMF'],['addfav','Add Fav'],['delfav','Delete Fav']]){
        await page.evaluate(()=>{window.__commandTrace=[]})
        const n=sent.length
        await select.click()
        await actions.getByRole('menuitemradio',{name:label,exact:true}).click()
        assert.equal(await select.textContent(),label)
        assert.ok(await select.evaluate(el=>{const text=el.querySelector('span').getBoundingClientRect(),icon=el.querySelector('svg').getBoundingClientRect(),r=el.getBoundingClientRect();return text.right<=icon.left+1&&icon.right<=r.right+1}),'selected action text must fit: '+label)
        assert.equal(await actions.count(),0)
        await input.fill(action==='dtmf'?'*123':'55553')
        await go.click()
        await page.waitForFunction(()=>!document.querySelector('.allscan-connection-command-entry button[type=submit]')?.disabled)
        const trace=await page.evaluate(()=>window.__commandTrace)
        const evidence=JSON.stringify({theme,width,action,requests:sent.slice(n),trace})
        assert.equal(sent.length,n+1,evidence)
        assert.deepEqual(trace,[{form:'Connection commands',action:label,node:action==='dtmf'?'*123':'55553',submitter:'Go'}],evidence)
        const last=sent.at(-1)
        if(action==='dtmf'){assert.equal(last.button,'dtmf');assert.equal(last.cmd,'*123')}
        else if(action.endsWith('fav')){assert.equal(last.favoriteAction,action);assert.equal(last.node,'55553')}
        else {assert.equal(last.button,action,evidence);assert.equal(last.remotenode,'55553',evidence);assert.equal(last.perm,'true',evidence)}
      }
      console.log(theme,mode,width,'all seven commands PASS')
    }
    await page.unrouteAll({behavior:'wait'})
    await page.close()
    activePage = undefined
  }
} finally {
  try {
    if(activePage && !activePage.isClosed()) await activePage.unrouteAll({behavior:'wait'})
  } finally {await browser?.close();vite.kill()}
}
