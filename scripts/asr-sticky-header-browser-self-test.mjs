#!/usr/bin/env node
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { readFileSync } from 'node:fs'
const buildVersion=readFileSync('src/lib/allscanLive.ts','utf8').match(/ASR_BUILD_VERSION_LABEL = '([^']+)'/)[1]
const settingsJS=readFileSync('public/js/asr-settings-modern.js','utf8')
const settingsPHP=readFileSync('compat/allscan-v1.06/asr-settings/settings-controller.php','utf8')
const settingsRow=settingsPHP.match(/<label class="asr-settings-check asr-option-row">\s*<input id="asrStickyHeader"[\s\S]*?<\/label>/)[0]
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
    let accountPreference = true
    await context.route('**/asr-api.php?action=sticky-header',async route=>{
      if(route.request().method()==='POST') {
        const body=route.request().postDataJSON()
        assert(Object.keys(body).length===1 && typeof body.stickyHeader==='boolean','account preference payload')
        accountPreference=body.stickyHeader
      }
      await route.fulfill({json:{ok:true,stickyHeader:accountPreference}})
    })
    await context.route('**/asr-api.php?action=auth-status',async route=>{
      const response=await route.fetch()
      await route.fulfill({response,json:{...await response.json(),stickyHeader:accountPreference}})
    })
    await context.route('**/asr-api.php?action=runtime-config',async route=>{
      const response=await route.fetch()
      await route.fulfill({response,json:{...await response.json(),versionLabel:buildVersion}})
    })
    await context.route('**/asr/asr-settings/**', route=>route.fulfill({contentType:'text/html',body:
      '<!doctype html><title>Settings</title><a href="?section=appearance">Appearance &amp; Display</a><section data-settings-section="header"><h2>Header</h2>'+settingsRow+'</section><script>'+settingsJS+'</script>'
    }))
    const page=await context.newPage()
    await page.goto(url)
    await page.locator('.allscan-header').waitFor()
    const themes=[['standard','dark'],['standard','light'],['deep-ocean-animated','dark'],['matrix','dark'],['lcars-frame','dark']]
    for(const [theme,mode] of themes.filter(([theme])=>width>=851||theme!=='lcars-frame')){
      accountPreference = true
      await page.evaluate(([theme,mode])=>{
        localStorage.setItem('asrThemeSettings.v1',JSON.stringify({theme,mode}))
        localStorage.setItem('asr.stickyHeader','0') // obsolete browser value must be ignored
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
      const settings=await context.newPage()
      if(width===1440 && theme==='standard' && mode==='dark'){
        await settings.goto(url)
        await settings.locator('.allscan-header').waitFor()
        await settings.locator('.allscan-menu-button').click()
        await settings.locator('.allscan-menu-proxy-row').filter({hasText:/^Admin$/}).click()
        await settings.getByRole('menuitem',{name:'Settings',exact:true}).click()
        await settings.getByRole('link',{name:'Appearance & Display'}).click()
      }else await settings.goto(url+'asr-settings/?section=appearance')
      const toggle=settings.locator('#asrStickyHeader')
      await toggle.waitFor()
      await settings.waitForFunction(()=>!document.querySelector('#asrStickyHeader').disabled)
      assert(await toggle.isChecked(),'default checkbox')
      await toggle.uncheck()
      await page.waitForFunction(()=>document.querySelector('.allscan-app')?.dataset.stickyHeader==='off')
      const off=await header.boundingBox()
      assert(Math.abs(off.y-initial.y)<2,'header moved at top '+theme+' '+width+' '+JSON.stringify({initial,off}))
      assert(Math.abs(await page.locator('.allscan-app main').evaluate(e=>e.getBoundingClientRect().top)-mainTop)<2,'content jump')
      await page.evaluate(()=>window.scrollTo(0,600))
      await delay(100)
      assert(await header.evaluate(e=>e.getBoundingClientRect().bottom)<0,'header did not scroll '+theme+' '+width)
      await page.evaluate(()=>localStorage.setItem('asr.stickyHeader','1'))
      await page.reload({waitUntil:"domcontentloaded"})
      await header.waitFor()
      await page.waitForFunction(()=>document.querySelector('.allscan-app')?.dataset.stickyHeader==='off')
      assert(await page.locator('.allscan-app').getAttribute('data-sticky-header')==='off','reload persistence')
      await page.evaluate(()=>window.scrollTo(0,0))
      await settings.reload()
      await settings.waitForFunction(()=>!document.querySelector('#asrStickyHeader').disabled)
      assert(!(await toggle.isChecked()),'persisted checkbox')
      await toggle.check()
      await settings.waitForFunction(()=>!document.querySelector('#asrStickyHeader').disabled)
      assert(accountPreference===true,'saved server preference')
      await settings.close()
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
