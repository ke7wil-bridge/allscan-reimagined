#!/usr/bin/env node
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
const buildVersion=readFileSync('src/lib/allscanLive.ts','utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const assert = (v,m) => { if (!v) throw new Error(m) }
const delay = ms => new Promise(r => setTimeout(r,ms))
const listener = createServer()
await new Promise((resolve,reject) => {listener.once('error',reject);listener.listen(0,'127.0.0.1',resolve)})
const port = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = `http://127.0.0.1:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite',['--host','127.0.0.1','--port',String(port),'--strictPort'],{env:{...process.env,ASR_MOCK:'1'},stdio:'ignore'})
let browser
try {
  let ready=false
  for(let i=0;i<120;i++){try{if((await fetch(url,{signal:AbortSignal.timeout(2000)})).ok){ready=true;break}}catch{} await delay(100)}
  assert(ready,'Vite unavailable')
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  for (const [width,height] of [[1440,900],[1024,768],[390,844],[780,360]]) {
    const context=await browser.newContext({viewport:{width,height},...(width<851?{userAgent:"Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36"}:{})})
    // The generic mock intentionally advertises an old version. Exercise the
    // dashboard's actual menu, not the unrelated upgrade refresh alert.
    await context.route('**/asr-api.php?action=runtime-config',async route=>{
      const response=await route.fetch()
      await route.fulfill({response,json:{...await response.json(),versionLabel:buildVersion}})
    })
    const page=await context.newPage()
    await page.goto(url)
    await page.locator('.allscan-header').waitFor()
    const themes=[['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]
    for(const [theme,mode] of themes.filter(([theme])=>width>=851||theme!=='lcars-frame')){
      await page.evaluate(([theme,mode])=>{
        localStorage.setItem('asrThemeSettings.v1',JSON.stringify({theme,mode}))
        localStorage.removeItem('asr.stickyHeader')
      },[theme,mode])
      await page.reload({waitUntil:"domcontentloaded"})
      const header=page.locator('.allscan-header')
      await header.waitFor()
      await page.waitForFunction(theme=>document.documentElement.dataset.asrTheme===theme,theme)
      await page.evaluate(()=>{window.scrollTo(0,0);document.querySelector('.allscan-app').style.minHeight='2500px'})
      const initial=await header.boundingBox()
      const mainTop=await page.locator('.allscan-app main').evaluate(e=>e.getBoundingClientRect().top)
      assert(await page.locator('.allscan-app').getAttribute('data-sticky-header')==='on','default')
      await page.evaluate(()=>window.scrollTo(0,600))
      await delay(100)
      assert(Math.abs((await header.boundingBox()).y-initial.y)<2,'sticky '+theme+' '+width)
      await page.evaluate(()=>window.scrollTo(0,0))
      const openTheme=async()=>{
        const direct=page.locator('.allscan-lcars-access-theme')
        if(await direct.isVisible())await direct.click()
        else {
          await page.locator('.allscan-menu-button').click()
          await page.locator('.allscan-menu-proxy-row').filter({hasText:/^Theme$/}).click()
        }
      }
      await openTheme()
      const toggle=page.getByRole('menuitemcheckbox',{name:'Sticky Header'})
      assert(await toggle.getAttribute('aria-checked')==='true','default toggle')
      await toggle.click()
      assert(await page.locator('.allscan-app').getAttribute('data-sticky-header')==='off','toggle off')
      const off=await header.boundingBox()
      assert(Math.abs(off.y-initial.y)<2,'header moved at top '+theme+' '+width+' '+JSON.stringify({initial,off}))
      assert(Math.abs(await page.locator('.allscan-app main').evaluate(e=>e.getBoundingClientRect().top)-mainTop)<2,'content jump')
      await page.evaluate(()=>window.scrollTo(0,600))
      await delay(100)
      assert(await header.evaluate(e=>e.getBoundingClientRect().bottom)<0,'header did not scroll '+theme+' '+width)
      await page.reload({waitUntil:"domcontentloaded"})
      await header.waitFor()
      assert(await page.locator('.allscan-app').getAttribute('data-sticky-header')==='off','reload persistence')
      await page.evaluate(()=>window.scrollTo(0,0))
      await openTheme()
      assert(await toggle.getAttribute('aria-checked')==='false','persisted toggle')
      await toggle.click()
      await page.reload({waitUntil:"domcontentloaded"})
      await header.waitFor()
      assert(await page.locator('.allscan-app').getAttribute('data-sticky-header')==='on','re-enabled persistence')
      console.log('PASS',width,theme,mode)
    }
    await context.close()
  }
} finally {
  await browser?.close()
  vite.kill()
}
