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
let browser
try {
  for(let i=0;i<100;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok)break}catch{} await new Promise(r=>setTimeout(r,100))}
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  const themes=[['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]
  const args=process.argv.slice(2)
  if(args.length){
    assert.equal(process.env.GITHUB_ACTIONS,'true','Theme sharding is CI-only')
    assert.equal(args.length,2)
    assert.equal(args[0],'--ci-theme')
    assert.match(args[1],/^[0-4]$/)
    assert.notEqual(process.env.ASR_SORT_SMOKE,'1','CI must use all widths')
  }
  const selected=args.length?themes.filter((_,i)=>i===Number(args[1])):themes
  for(const [theme,mode] of selected){
    const page=await browser.newPage({viewport:{width:390,height:844}})
    await page.addInitScript(({theme,mode,version})=>{
      localStorage.setItem('asrThemeSettings.v1',JSON.stringify({theme,mode}))
      localStorage.setItem('asrWhatsNewSeenVersion.v1',version)
      window.EventSource=class extends EventTarget {
        constructor(url){super();this.url=url;this.readyState=1; if(String(url).includes('astapi/server.php'))window.__source=this}
        close(){this.readyState=2}
      }
    },{theme,mode,version})
    let readOnly=false
    await page.route('**/asr-api.php?*',async route=>{
      const action=new URL(route.request().url()).searchParams.get('action')
      if(action==='runtime-config'){
        const response=await route.fetch()
        const data=await response.json()
        data.versionLabel=asrBuildVersion
        return route.fulfill({response,json:data})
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
    let lockedWidths
    for(const width of (process.env.ASR_SORT_SMOKE==='1'?[390,1440]:[320,360,390,412,430,768,850,851,1024,1440,1920,2560])){
      await page.setViewportSize({width,height:844})
      await page.goto(url,{waitUntil:'domcontentloaded'})
      await table.waitFor()
      await page.waitForFunction(()=>!!window.__source && !document.querySelector('#allscan-connection-node-box')?.disabled)
      await feed(1)
      await page.waitForTimeout(150)
      await feed(1)
      await table.getByText('1234567',{exact:true}).waitFor()
      const compact=width<=850
      const ratios=await table.evaluate(t=>{const w=t.getBoundingClientRect().width;return [...t.tHead.rows[0].cells].map(c=>100*c.getBoundingClientRect().width/w)})
      const expected=[16,45,19,20]
      if(compact) assert.ok(ratios.every((v,i)=>Math.abs(v-expected[i])<=1.1),theme+' '+width+' ASRPlus column proportions '+JSON.stringify(ratios))

      assert.equal(await table.locator('thead th').count(),compact?4:7)
      assert.equal(await toolbar.count(),compact?1:0)
      const commands=page.getByRole('form',{name:'Connection commands'})
      assert.equal(await commands.getByLabel('Connection action').textContent(),'Connect')
      await commands.getByLabel('Connection action').click()
      assert.deepEqual(await commands.getByRole('menuitemradio').allTextContents(),['Connect','Disconnect','Monitor','Local Mon','Send DTMF','Add Fav','Delete Fav'])
      await commands.getByRole('menuitemradio').first().press('Escape')
      const clipped=await commands.evaluate(form=>{const r=form.getBoundingClientRect();return [...form.querySelectorAll('input,select,button,label')].some(el=>{const b=el.getBoundingClientRect();return b.left<r.left-1||b.right>r.right+1})})
      assert.equal(clipped,false,'command toolbar clipping')
      const messageLayout=await page.evaluate(()=>{
        const r=s=>document.querySelector(s).getBoundingClientRect()
        const frame=r('.allscan-connection-controls'),left=r('.allscan-connection-command-bar'),right=r('.allscan-connection-secondary-toolbar'),mid=r('.allscan-connection-message-row')
        return {wide:frame.width>=1140,left:mid.left-left.right,right:right.left-mid.right,center:mid.width,summary:r('.allscan-connection-messages').width}
      })
      if(!compact){
        const expectedPalette=mode==='light'?['rgb(220, 227, 231)','rgb(0, 85, 119)']:
          theme==='lcars-frame'?['rgb(48, 54, 70)','rgb(61, 191, 230)']:
          ['rgb(48, 52, 58)',theme==='matrix'?'rgb(0, 255, 102)':theme==='deep-ocean-animated'?'rgb(131, 219, 245)':'rgb(85, 199, 255)']
        const palette=await table.locator('thead button.is-active').evaluate(b=>{
          const badge=b.querySelector('.allscan-sort-badge'),icon=badge.querySelector('svg')
          return [getComputedStyle(badge).backgroundColor,getComputedStyle(icon).stroke,getComputedStyle(b).color,getComputedStyle(badge).borderColor]
        })
        assert.deepEqual(palette,[expectedPalette[0],expectedPalette[1],expectedPalette[1],expectedPalette[1]],theme+' '+mode+' active sort palette')
      }
      const rowPalette=await table.evaluate(t=>[...t.tBodies[0].rows].filter(r=>r.classList.contains('allscan-connection-row-normal')).slice(0,4).map(r=>getComputedStyle(r).backgroundColor))
      assert.ok(new Set(rowPalette).size===2,theme+' '+mode+' alternating normal rows '+JSON.stringify(rowPalette))
      if(messageLayout.wide) assert.ok(Math.abs(messageLayout.left-8)<=1&&Math.abs(messageLayout.right-8)<=1&&Math.abs(messageLayout.center-messageLayout.summary)<=1,theme+' '+width+' Node Messages fill '+JSON.stringify(messageLayout))


      const geometry=await table.evaluate(t=>{
        const outer=t.closest('.allscan-status-table-wrap'), r=t.getBoundingClientRect()
        const cells=[...t.querySelectorAll('th,td')].filter(e=>e.getBoundingClientRect().width>0)
        return {table:r.width,wrapper:outer.clientWidth,scroll:outer.scrollWidth,viewport:innerWidth,doc:document.documentElement.scrollWidth,
          overflow:cells.filter(e=>e.scrollWidth>e.clientWidth+2).map(e=>({text:e.textContent.slice(0,45),scroll:e.scrollWidth,width:e.clientWidth}))}
      })
      assert.equal(await table.getByRole('button',{name:'Disconnect 1234567'}).count(),1)
      assert.equal(await table.getByRole('button',{name:'Ban 1234567'}).count(),1)
      assert.equal(await table.locator('.allscan-connection-more').count(),0)
      if(width>=1440){
        const metrics=await table.evaluate(t=>({width:t.getBoundingClientRect().width,columns:[...t.querySelectorAll('thead th')].map(h=>{const r=h.getBoundingClientRect();return {width:r.width,fits:[...h.querySelectorAll('button > span')].filter(c=>c.getBoundingClientRect().width>0).every(c=>{const b=c.getBoundingClientRect();return b.left>=r.left-1&&b.right<=r.right+1&&getComputedStyle(c).whiteSpace==='nowrap'})}})}))
        assert.ok(metrics.width<=(theme==='lcars-frame'?1453:1281),JSON.stringify(metrics))
        assert.ok(metrics.columns.every(c=>c.fits),JSON.stringify(metrics))
        if(theme!=='lcars-frame'){
          assert.ok(metrics.width>=1275,JSON.stringify(metrics))
          if(lockedWidths) assert.ok(metrics.columns.every((c,i)=>Math.abs(c.width-lockedWidths[i])<=1))
          else lockedWidths=metrics.columns.map(c=>c.width)
        }
      }
      if(compact){
        assert.ok(geometry.scroll<=geometry.wrapper+1&&geometry.overflow.length===0,theme+' '+width+' '+JSON.stringify(geometry))
        assert.deepEqual(await table.locator('thead th').allTextContents(),['Node','Node Info','Times','Actions'])
        const target=table.locator('tr').filter({has:page.getByText('1234567',{exact:true})})
        assert.ok((await target.textContent()).includes('Received'))
        assert.ok((await target.textContent()).includes('Connected'))
        const cells=await target.locator('td').allTextContents()
        assert.match(cells[0],/1234567.*Transceive.*IN/)
        assert.match(cells[1],/LONGCALLSIGN.*Arizona, United States/)
        assert.match(cells[2],/00:00:01.*123:45:01/)
        assert.equal(await table.locator('tbody tr').filter({has:page.locator('.allscan-compact-times')}).count(),12)
        assert.equal(await target.getByRole('button',{name:'Manage connection 1234567'}).count(),0)
        assert.equal(await target.getByRole('button',{name:'Disconnect 1234567'}).count(),1)
        assert.equal(await target.getByRole('button',{name:'Ban 1234567'}).count(),1)
        const nodeCenter=await target.evaluate(row=>{
          const cell=row.cells[0].getBoundingClientRect(), label=row.querySelector('.allscan-connection-node-cell > span').getBoundingClientRect()
          return Math.abs((cell.left+cell.right-label.left-label.right)/2)
        })
        assert.ok(nodeCenter<=1,'node number not centered')
        await sort.click()
        const sortItems=page.getByRole('menu',{name:'Connection sorting'}).getByRole('menuitemradio')
        const labels=await sortItems.allTextContents()
        assert.equal(labels.length,12)
        for(const label of labels) {
          await sortItems.getByText(label,{exact:true}).click()
          await sort.click()
          assert.equal(await sortItems.filter({hasText:label}).getAttribute('aria-checked'),'true')
        }
        await sortItems.getByText('Node ↓',{exact:true}).click()
        const readNodes=()=>table.locator('tbody .allscan-connection-node-cell > span:first-child').allTextContents()
        const descending=(await readNodes()).map(Number)
        assert.equal(descending.length,12)
        assert.deepEqual(descending,[...descending].sort((a,b)=>b-a))
        await sort.click()
        await sortItems.getByText('Node ↑',{exact:true}).click()
        assert.deepEqual((await readNodes()).map(Number),[...descending].reverse())
        await sort.click()
        await sortItems.getByText('Node ↓',{exact:true}).click()
        await input.fill('55553')
        await input.focus()
        const original=await input.elementHandle()
        for(let epoch=2;epoch<=5;epoch++){await feed(epoch);await page.waitForTimeout(90)}
        assert.equal(await input.inputValue(),'55553')
        assert.equal(await original.evaluate(el=>document.activeElement===el),true)
        await sort.click()
        assert.equal(await sortItems.filter({hasText:'Node ↓'}).getAttribute('aria-checked'),'true')
        await sortItems.filter({hasText:'Node ↓'}).press('Escape')
        await sort.focus()
        const y=await page.evaluate(()=>scrollY)
        await feed(6)
        await page.waitForTimeout(100)
        assert.equal(await sort.evaluate(el=>document.activeElement===el),true)
        assert.equal(await page.evaluate(()=>scrollY),y)
        if(evidence&&width===390)await page.locator('[data-dashboard-module="connections"]').screenshot({path:evidence+'/'+theme+'-'+mode+'-390.png'})
      }
      console.log(theme,mode,width,'PASS')
    }
    await page.setViewportSize({width:390,height:844})
    readOnly=true
    await page.reload({waitUntil:'domcontentloaded'})
    await table.waitFor()
    await page.waitForFunction(()=>!!window.__source && !!document.querySelector('#allscan-connection-node-box')?.disabled)
    await feed(1)
    await table.getByText('1234567',{exact:true}).waitFor()
    assert.equal(await table.locator('.allscan-connection-actions button').count(),0)
    assert.equal(await table.locator('thead th').count(),3)
    assert.ok(await input.isDisabled())
    assert.ok(await sort.isEnabled(),'read-only users must retain sorting')
    assert.ok(await page.getByRole('form',{name:'Connection commands'}).getByRole('button',{name:'Go',exact:true}).isDisabled())
    await feed(2,0)
    await page.waitForFunction(()=>!document.querySelector('.allscan-connection-table')?.textContent.includes('1234567'))
    await page.close()
  }
  console.log('Responsive connection table #384 PASS')
} finally {await browser?.close();vite.kill()}
