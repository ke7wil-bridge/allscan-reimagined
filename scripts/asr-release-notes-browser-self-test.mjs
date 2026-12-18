#!/usr/bin/env node
// Read-only browser qualification for #159, against a local mock ASR app.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'
import { createServer } from 'node:net'
import { parseReleaseCategories, parseReleaseUpgradeNotes } from '../src/lib/releaseNotes.js'

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const version = JSON.parse(read('../package.json')).version
const markdown = read(`../release-notes/v${version}.md`)
const categories = parseReleaseCategories(markdown)
const actualChanges = categories.reduce((n, c) => n + c.items.length, 0)
const advisories = parseReleaseUpgradeNotes(markdown)
const listener = createServer()
await new Promise((resolve, reject) => {
  listener.once('error', reject)
  listener.listen(0, '127.0.0.1', resolve)
})
const vitePort = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = `http://127.0.0.1:${vitePort}/asr/`
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(vitePort), '--strictPort'],
  { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  let serverReady = false
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(url, { signal: AbortSignal.timeout(2000) })).ok) { serverReady = true; break }
    } catch { /* Vite is starting. */ }
    await delay(100)
  }
  assert.ok(serverReady, 'Mock ASR server unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  const themes = [
    ['standard', 'dark'], ['standard', 'light'], ['deep-ocean-animated', 'dark'],
    ['matrix', 'dark'], ['lcars-frame', 'dark'],
  ]
  const viewports = [['desktop', 1280, 800], ['phone-portrait', 390, 844], ['phone-landscape', 844, 390]]
  for (const [theme, mode] of themes) {
    for (const [viewport, width, height] of viewports) {
      if (theme === 'lcars-frame' && width < 1200) continue // ASR falls back to standard on mobile.
      const name = `${theme}/${mode}/${viewport}`
      const context = await browser.newContext({ viewport: { width, height }, isMobile: width < 1000 })
      await context.addInitScript(({ theme, mode }) => {
        localStorage.setItem('asrThemeSettings.v1', JSON.stringify({ theme, mode }))
        localStorage.removeItem('asrWhatsNewSeenVersion.v1')
      }, { theme, mode })
      await context.route('**/asr-api.php?*', route => new URL(route.request().url()).searchParams.get('action') === 'update-check'
        ? route.fulfill({json:{ok:true,installedVersion:version,availableVersion:version,updateAvailable:false}}) : route.continue())
      const page = await context.newPage()
      const evalJs = expression => page.evaluate(expression)
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 20000 })
      await page.locator('.asr-whats-new').waitFor({ timeout: 15000 })
      const ready = await evalJs(`document.documentElement.dataset.asrTheme === ${JSON.stringify(theme)}
        && document.documentElement.dataset.asrMode === ${JSON.stringify(mode)}`)
      assert.ok(ready, `${name}: post-update popup did not open automatically in mock ASR`)
      // Check the same renderer when switching away and reopening the What's New tab.
      await evalJs("document.querySelector('.asr-update-view-tabs button:first-child').click()")
      await evalJs("document.querySelector('.asr-update-view-tabs button:last-child').click()")
      assert.deepEqual(await page.locator('.asr-whats-new-category:not(.asr-whats-new-advisories) > h4').allTextContents(), categories.map(c => c.title), `${name}: category order changed`)
      assert.deepEqual(await page.locator('.asr-whats-new-advisories li').allTextContents(), advisories, `${name}: missing upgrade advice`)
      const topicEntries = categories.flatMap(c => c.items).filter(item => item.includes(' — '));
      assert.deepEqual(await page.locator('.asr-whats-new-topic').allTextContents(), topicEntries.map(item => item.split(' — ')[0]), `${name}: topic labels not emphasized`);
      assert.deepEqual(await page.locator('.asr-whats-new-category:not(.asr-whats-new-advisories) li').allTextContents(), categories.flatMap(c => c.items), `${name}: release text changed`);
      const emphasis = await page.locator('.asr-whats-new-topic').first().evaluate(el => ({weight: Number(getComputedStyle(el).fontWeight), bodyWeight: Number(getComputedStyle(el.parentElement).fontWeight)}));
      assert.ok(emphasis.weight >= 700 && emphasis.weight > emphasis.bodyWeight, `${name}: topic not bold`);
      const colors = await page.locator('.asr-whats-new').evaluate(el => ({heading: getComputedStyle(el.querySelector('h3')).color, category: getComputedStyle(el.querySelector('.asr-whats-new-category > h4')).color, shadow: getComputedStyle(document.querySelector('.asr-update-view-tabs button[aria-selected="true"]')).boxShadow}));
      assert.equal(colors.heading, colors.category, `${name}: inconsistent accent`);
      assert.ok(colors.shadow.includes(colors.heading), `${name}: accent does not match tab`);
      if (theme !== 'lcars-frame') assert.equal(colors.heading, 'rgb(245, 201, 77)');
      const result = await evalJs(`(() => {
        const dialog = document.querySelector('.asr-update-dialog--whats-new');
        const scroller = dialog.querySelector('.asr-whats-new');
        const list = [...scroller.querySelectorAll('.asr-whats-new-category:not(.asr-whats-new-advisories) ul')].at(-1);
        const close = dialog.querySelector('.asr-update-head button');
        const footer = dialog.querySelector('footer');
        const original = scroller.querySelectorAll('.asr-whats-new-category:not(.asr-whats-new-advisories) li').length;
        const sections = [...scroller.querySelectorAll('.asr-whats-new-category, .asr-whats-new-callout')];
        const typography = sections.map(section => {
          const heading = section.querySelector('h4');
          const body = heading.nextElementSibling.matches('ul') ? heading.nextElementSibling.firstElementChild : heading.nextElementSibling;
          // The first callout opens the panel, so it has no earlier section to be separated from.
          const previous = section.previousElementSibling;
          const previousText = previous && (previous.querySelector('li:last-child') || previous);
          const titleStyle = getComputedStyle(heading);
          const bodyStyle = getComputedStyle(body);
          return {
            title: heading.textContent,
            sectionGap: previousText ? heading.getBoundingClientRect().top - previousText.getBoundingClientRect().bottom : null,
            bodyGap: body.getBoundingClientRect().top - heading.getBoundingClientRect().bottom,
            titleSize: parseFloat(titleStyle.fontSize), bodySize: parseFloat(bodyStyle.fontSize),
            titleWeight: parseInt(titleStyle.fontWeight, 10), bodyWeight: parseInt(bodyStyle.fontWeight, 10),
          };
        });
        list.innerHTML = Array.from({length:43}, (_, i) => '<li>Released change ' + (i + 1) + ' with a short explanation.</li>').join('');
        list.lastElementChild.scrollIntoView({block: 'end'});
        const bounds = dialog.getBoundingClientRect();
        const area = scroller.getBoundingClientRect();
        const last = list.lastElementChild.getBoundingClientRect();
        const btn = close.getBoundingClientRect();
        const foot = footer.getBoundingClientRect();
        return {
          typography, original, total: list.children.length, scrollTop: scroller.scrollTop,
          canScroll: scroller.scrollHeight > scroller.clientHeight,
          lastAccessible: last.bottom <= area.bottom + 2 && last.top >= area.top - 2,
          closeAccessible: btn.top >= -1 && btn.bottom <= innerHeight + 1,
          footerAccessible: foot.top >= -1 && foot.bottom <= innerHeight + 1,
          dialogFits: bounds.top >= -1 && bounds.bottom <= innerHeight + 1,
          overflow: getComputedStyle(scroller).overflowY, tabIndex: scroller.tabIndex,
        };
      })()`)
      assert.ok(result.typography.length > 1, `${name}: expected multiple sections`)
      assert.deepEqual(result.typography.slice(0, 3).map(style => style.title), ['💛 Help Keep ASR Growing', '🚀 Developers & Vibe Coders Wanted!', '🐞 Report Issues, Ideas, or Feedback'],
        `${name}: donation, help and feedback callouts must open What's New in that order`)
      assert.equal(result.typography[0].sectionGap, null, `${name}: donation callout is not first`)
      assert.ok(result.typography.slice(1).every(style => style.sectionGap !== null), `${name}: only the first callout may lack a preceding section`)
      for (const style of result.typography) {
        assert.ok(style.bodyGap >= 0 && (style.sectionGap === null || (style.sectionGap >= 16 && style.bodyGap < style.sectionGap)),
          `${name}: insufficient section separation ${JSON.stringify(style)}`)
        assert.ok(style.titleSize >= style.bodySize * 1.1 && style.titleWeight >= 700 && style.titleWeight > style.bodyWeight,
          `${name}: heading is not larger and bolder ${JSON.stringify(style)}`)
      }
      assert.equal(result.original, actualChanges, `${name}: rendered changes differ from the release file`)
      assert.equal(result.total, 43, `${name}: long release fixture not rendered`)
      assert.ok(result.canScroll && result.scrollTop > 0, `${name}: long list cannot scroll ${JSON.stringify(result)}`)
      assert.ok(result.lastAccessible, `${name}: final change clipped ${JSON.stringify(result)}`)
      assert.ok(result.dialogFits && result.closeAccessible && result.footerAccessible,
        `${name}: fixed controls offscreen ${JSON.stringify(result)}`)
      assert.equal(result.overflow, 'scroll')
      assert.equal(result.tabIndex, 0)
      await evalJs("(() => {const el = document.querySelector('.asr-whats-new'); el.scrollTop = 0; el.focus()})()")
      await page.keyboard.press('End')
      await delay(250)
      const keyboardPosition = await evalJs("document.querySelector('.asr-whats-new').scrollTop")
      assert.ok(keyboardPosition > 0, `${name}: End key did not scroll the focused release notes`)
      console.log(`${name}: PASS ${width}x${height}, section spacing, heading hierarchy, 43 changes, final entry, fixed controls and keyboard scrolling`)
      await context.close()
    }
  }
  // #480: use real React with a synthetic newer offer, complete note list and package identity.
  const context = await browser.newContext()
  await context.addInitScript(version => localStorage.setItem('asrWhatsNewSeenVersion.v1',version),version)
  const offer = {version:'1.0.0-beta.99',sha256:'a'.repeat(64)}
  const offeredMarkdown = '# Future release\n## Changes — Features\n- Future feature\n## Changes — General Improvements\n' + Array.from({length:40},(_,i)=>`- Future change ${i+1}`).join('\n') + '\n## Upgrade Notes\n- Future upgrade advisory.\n## Installation / update\n- Future install instruction.'
  let response = {ok:true,installedVersion:version,availableVersion:offer.version,updateAvailable:true,updateMode:'native',offer,releaseNotes:{...offer,markdown:offeredMarkdown}}
  let queueCalls=0
  await context.route('**/asr-api.php?*',route=>{
    const action=new URL(route.request().url()).searchParams.get('action')
    if(action==='update-check') return route.fulfill({json:response})
    if(action==='update-queue'){queueCalls++;assert.deepEqual(route.request().postDataJSON(),offer);return route.fulfill({status:409,json:{ok:false,error:'Fixture refuses installation'}})}
    return route.continue()
  })
  const page = await context.newPage()
  await page.goto(url+'?updateAsr=1')
  const dialog=page.getByRole('dialog',{name:'Update ASR'})
  await dialog.getByRole('button',{name:'Update Now',exact:true}).waitFor()
  await dialog.getByRole('tab',{name:'What’s New'}).click()
  await dialog.getByRole('heading',{name:`What’s New in ASR ${offer.version}`}).waitFor()
  assert.deepEqual(await dialog.locator('.asr-whats-new-category:not(.asr-whats-new-advisories) > h4').allTextContents(),['Features','General Improvements'])
  assert.equal(await dialog.locator('.asr-whats-new-category:not(.asr-whats-new-advisories) li').count(),41)
  assert.deepEqual(await dialog.locator('.asr-whats-new-advisories li').allTextContents(),['Future upgrade advisory.'])
  await dialog.getByText('Complete release document (including installation instructions)',{exact:true}).click()
  assert.equal(await dialog.locator('pre').textContent(),offeredMarkdown)
  // Install request carries the precise reviewed package. Fixture rejects it.
  await dialog.getByRole('tab',{name:'Update',exact:true}).click()
  await dialog.getByRole('button',{name:'Update Now',exact:true}).click()
  await dialog.getByText('Fixture refuses installation',{exact:true}).waitFor()
  assert.equal(queueCalls,1)
  // Same-version replacement or missing notes must never show installed notes as the offer.
  for(const invalid of [{...response.releaseNotes,sha256:'b'.repeat(64)},null,{...response.releaseNotes,version}]) {
    response={...response,releaseNotes:invalid}
    await dialog.getByRole('button',{name:'Check for Update'}).click()
    await dialog.getByText(/Verified release notes are unavailable for this package/).waitFor()
    assert.equal(await dialog.getByRole('button',{name:'Update Now',exact:true}).isEnabled(),false)
    await dialog.getByRole('tab',{name:'What’s New'}).click()
    await dialog.getByText(/installed release notes will not be substituted/).waitFor()
    assert.equal(await dialog.locator('.asr-whats-new-category > h4').count(),0)
    await dialog.getByRole('tab',{name:'Update',exact:true}).click()
  }
  assert.equal(queueCalls,1)
  await context.close()
  console.log('PASS #480 target notes, category order, full document, advisories, pinned queue and mismatched/missing notes')
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
}
