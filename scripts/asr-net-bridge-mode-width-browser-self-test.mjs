#!/usr/bin/env node
// The Net Bridge Mode box must show the whole mode name (NXDN showed as "NXDI")
// without widening the card. Card geometry itself is locked separately in
// asr-mobile-layout-browser-self-test.mjs.
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'

const listener = createServer()
await new Promise((resolve, reject) => { listener.once('error', reject); listener.listen(0, '127.0.0.1', resolve) })
const port = listener.address().port
await new Promise((resolve) => listener.close(resolve))
const url = `http://127.0.0.1:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  let ready = false
  for (let i = 0; i < 120 && !ready; i++) {
    try { ready = (await fetch(url, { signal: AbortSignal.timeout(2000) })).ok } catch { /* still starting */ }
    if (!ready) await new Promise((resolve) => setTimeout(resolve, 100))
  }
  if (!ready) throw new Error('Vite unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  for (const [width, height] of [[360, 780], [390, 844], [780, 360], [768, 1024], [1024, 768], [1200, 900], [1920, 1080]]) {
    const page = await browser.newPage({ viewport: { width, height } })
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 20000 })
    await page.waitForSelector('.allscan-bridge-grid .allscan-bridge-card', { state: 'attached' })
    const failures = await page.evaluate(() => {
      const modes = ['DMR', 'YSF', 'P25', 'NXDN', 'M17']
      // The real option text the dashboard shows (netBridgeModeOptions).
      const dmrNames = ['DMR – TGIF', 'DMR – FreeDMR', 'DMR – DMR+', 'DMR – System X', 'DMR – AmComm', 'DMR – VKDMR', 'DMR – Custom (ADN)']
      const names = { DMR: 'DMR – Custom (ADN)', YSF: 'Yaesu System Fusion (YSF)', P25: 'P25', NXDN: 'NXDN', M17: 'M17' }
      const optionTexts = [...dmrNames, names.YSF, names.P25, names.NXDN, names.M17]
      const existing = document.querySelector('.allscan-bridge-grid')
      const grid = document.createElement('div')
      grid.className = 'allscan-bridge-grid'
      existing.parentElement.append(grid)
      const failed = []
      for (const mode of modes) {
        const m17 = mode === 'M17'
        const label = { DMR: 'TG', YSF: 'Reflector', M17: 'Ref' }[mode] ?? 'Target'
        const card = document.createElement('article')
        card.className = 'allscan-bridge-card allscan-net-bridge-card'
        card.innerHTML = `<div class="allscan-bridge-controls allscan-net-bridge-controls allscan-net-bridge-${mode.toLowerCase()}">
          <div class="allscan-bridge-tune allscan-net-bridge-mode-row"><label>Mode</label><select>${optionTexts.map((text) => `<option${text === names[mode] ? ' selected' : ''}>${text}</option>`).join('')}</select></div>
          <div class="allscan-bridge-tune allscan-net-bridge-destination-row${m17 ? ' allscan-m17-net-tune' : ''}"><label>${label}</label><input value="64189">${m17 ? '<label>Mod</label><input class="allscan-m17-module-input" value="A">' : ''}</div></div>`
        const standard = document.createElement('article')
        standard.className = 'allscan-bridge-card'
        grid.replaceChildren(standard, card)
        const select = card.querySelector('select')
        const probe = select.cloneNode(true)
        for (const option of [...probe.options]) if (option.textContent !== names[mode]) option.remove()
        probe.style.cssText = 'position:absolute;visibility:hidden;width:max-content!important'
        select.after(probe)
        const needed = probe.getBoundingClientRect().width
        probe.remove()
        const actual = select.getBoundingClientRect().width
        const destination = card.querySelector('.allscan-net-bridge-destination-row input')
        const cardWidth = card.getBoundingClientRect().width
        const standardWidth = standard.getBoundingClientRect().width
        if (actual + 0.5 < needed || Math.abs(cardWidth - standardWidth) > 2
            || (!m17 && (destination.clientWidth < 40 || destination.scrollWidth > destination.clientWidth + 1))) {
          failed.push({ mode, actual, needed, cardWidth, standardWidth, destination: destination.clientWidth })
        }
      }
      grid.remove()
      return failed
    })
    if (failures.length) throw new Error(`${width}x${height}: Net Bridge Mode box ${JSON.stringify(failures)}`)
    await page.close()
  }
  console.log('Net Bridge Mode box: full mode names at the locked card width PASS')
} finally {
  await browser?.close()
  vite.kill('SIGTERM')
}
