#!/usr/bin/env node
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
const listener=createServer()
await new Promise((resolve,reject)=>{listener.once('error',reject);listener.listen(0,'127.0.0.1',resolve)})
const port=listener.address().port
await new Promise(resolve=>listener.close(resolve))
const url='http://127.0.0.1:'+port+'/asr/'
const vite=spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
const version=JSON.parse(readFileSync('package.json','utf8')).version
let browser
try {
  for(let i=0;i<100;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(1000)})).ok)break}catch{}await new Promise(r=>setTimeout(r,100))}
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  let count=0
  for(const [theme,mode] of [['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]){
    const page=await browser.newPage()
    await page.addInitScript(({theme,mode,version})=>{
      localStorage.setItem('asrThemeSettings.v1',JSON.stringify({theme,mode}))
      localStorage.setItem('asrWhatsNewSeenVersion.v1',version)
      window.EventSource=class extends EventTarget {
        constructor(url){super();this.url=url;this.readyState=1;if(String(url).includes('astapi/server.php'))window.__source=this}
        close(){this.readyState=2}
      }
    },{theme,mode,version})
    for(const [width,height] of (process.env.ASR_TALKER_SMOKE === "1" ? [[390,844],[1440,900]] : [[320,800],[390,844],[520,900],[600,900],[768,1024],[844,390],[1024,768],[1200,900],[1440,900]])){
      await page.setViewportSize({width,height})
      await page.goto(url,{waitUntil:'domcontentloaded'})
      await page.waitForFunction(()=>!!window.__source)
      const cards=page.locator('.allscan-talker-card')
      await cards.first().waitFor()
      assert.equal(await cards.count(),6)
      await page.evaluate(()=>{
        const now=Math.floor(Date.now()/1000)
        const rows=Array.from({length:7},(_,i)=>({node:String(55550+i),info:'N0TEST'+i,source:'AllStar',duration:3,event_epoch:now-20-i*20,started_epoch:now-23-i*20}))
        rows.push({...rows[0]})
        window.__source.dispatchEvent(new MessageEvent('nodes',{data:JSON.stringify({100000:{remote_nodes:[{node:'1',info:'LOCAL',keyed:'no',mode:'T',lnodes:[]}],last_talkers:rows}})}))
      })
      await page.waitForFunction(()=>document.querySelectorAll('.allscan-talker-card')[5]?.textContent.includes('N0TEST4'))
      const geometry=await cards.evaluateAll(nodes=>{
        const rects=nodes.map(e=>e.getBoundingClientRect())
        const rows=[]
        for(const r of rects){let row=rows.find(a=>Math.abs(a[0].top-r.top)<2);if(!row){row=[];rows.push(row)}row.push(r)}
        return {rows:rows.map(row=>row.length),widths:rects.map(r=>r.width),overflow:rects.some(r=>r.left<-1||r.right>innerWidth+1),edge:getComputedStyle(nodes[5]).borderTopColor,title:nodes[5].querySelector('.allscan-talker-card-title').textContent}
      })
      const compact=width<1200&&!(width>=701&&height>width)&&!(width>=901&&height<=width)
      assert.deepEqual(geometry.rows,compact?[3,3]:[6],theme+' '+width+' '+JSON.stringify(geometry))
      assert.ok(Math.max(...geometry.widths)-Math.min(...geometry.widths)<2)
      assert.equal(geometry.overflow,false)
      assert.match(geometry.title,/Last Talker 5/)
      if(theme==='lcars-frame')assert.notEqual(geometry.edge,'rgba(0, 0, 0, 0)')
      console.log('PASS',theme,mode,width+'x'+height,geometry.rows.join('+'))
      count++
    }
    await page.close()
  }
  console.log('PASS',count,'six-card layout and fifth historical talker scenarios')
}finally{await browser?.close();vite.kill()}
