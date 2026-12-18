#!/usr/bin/env node
// #612: a bridge removed in Settings must leave an open dashboard tab — its
// card, its Connection Status label — and must never relabel the local node's
// own status row. Mock data only; no node, VM or container is touched.
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'

const socket = createServer()
await new Promise((resolve) => socket.listen(0, '127.0.0.1', resolve))
const port = socket.address().port
await new Promise((resolve) => socket.close(resolve))
const url = `http://127.0.0.1:${port}/asr/`
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
let browser
try {
  let ready = false
  for (let i = 0; i < 150; i++) {
    try { if ((await fetch(url, { signal: AbortSignal.timeout(1000) })).ok) { ready = true; break } } catch { /* starting */ }
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  assert(ready, 'Vite unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } })
  // Phase: 'initial' -> 'capabilities' (status-only change) -> 'removed'.
  let phase = 'initial'
  let configFetches = 0
  await page.route('**/*', async (route) => {
    const requestUrl = new URL(route.request().url())
    if (requestUrl.origin !== new URL(url).origin) return route.abort()
    if (requestUrl.searchParams.get('action') !== 'runtime-config') return route.continue()
    configFetches += 1
    const response = await route.fetch()
    const payload = await response.json()
    // The Zello bridge uses the feed's private node 100011, and a stale DMR card
    // shares the main node number: both shapes reported in #612.
    payload.bridges = payload.bridges.map((bridge) => bridge.id === 'zello' ? { ...bridge, node: '100011' } : bridge)
    payload.bridges.push({ id: 'dmr_local', mode: 'dmr', node: payload.node, title: 'DMR Node/Bridge', detailTitle: 'Connected Clients', cardType: 'standard' })
    // Status-only changes: capabilities and the server's Net Bridge ordering.
    if (phase !== 'initial') payload.bridges = payload.bridges.map((bridge) => ({ ...bridge, adminCapabilities: { bridgeControl: [], clientAdmin: [], activity: [], lifecycle: [] } })).reverse()
    if (phase === 'removed') payload.bridges = payload.bridges.filter((bridge) => bridge.id !== 'zello' && bridge.id !== 'dmr_local')
    return route.fulfill({ response, json: payload })
  })
  const cardTitles = () => page.$$eval('.allscan-bridge-card', (cards) => cards.map((card) => card.textContent || ''))
  const rowInfo = (node) => page.$$eval('.allscan-connection-row', (rows, wanted) => rows
    .map((row) => Array.from(row.querySelectorAll('td'), (cell) => (cell.textContent || '').trim()))
    .filter((cells) => cells.includes(wanted)), node)
  // Read through a function: the count changes in a request handler.
  const fetchCount = () => configFetches
  const refocusAfterThrottle = async () => {
    const before = fetchCount()
    await page.waitForTimeout(15_500)
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    for (let i = 0; i < 50 && fetchCount() === before; i++) await page.waitForTimeout(100)
    assert(configFetches > before, 'dashboard did not re-check the runtime configuration on focus')
    await page.waitForTimeout(1500)
  }

  await page.goto(url)
  await page.waitForSelector('.allscan-bridge-card')
  await page.waitForSelector('.allscan-connection-row-local')
  await page.waitForTimeout(1000)
  assert((await cardTitles()).some((text) => text.includes('Zello Bridge')), 'fixture Zello card missing before removal')
  assert.deepEqual((await page.$$eval('.allscan-connection-row-local td', (cells) => cells.map((cell) => cell.textContent.trim()))).slice(0, 2),
    ['100000', 'Idle'], 'a bridge sharing the main node number replaced the local Idle status')
  assert((await rowInfo('100011')).some((cells) => cells.some((cell) => cell.includes('Zello Bridge'))), 'fixture Zello connection label missing')

  // A status-only change (capabilities) must not rebuild the dashboard.
  await page.$eval('.allscan-bridge-card', (card) => { card.dataset.asr612Marker = 'kept' })
  phase = 'capabilities'
  await refocusAfterThrottle()
  assert.equal(await page.$eval('.allscan-bridge-card', (card) => card.dataset.asr612Marker || ''), 'kept', 'a status-only configuration change rebuilt the dashboard')

  phase = 'removed'
  await refocusAfterThrottle()
  const after = await cardTitles()
  assert(!after.some((text) => text.includes('Zello Bridge')), 'removed Zello bridge card stayed on the open dashboard')
  assert(after.some((text) => text.includes('DMR Bridge')), 'remaining bridge cards disappeared')
  const zelloRows = await rowInfo('100011')
  assert(zelloRows.length > 0 && zelloRows.every((cells) => !cells.some((cell) => cell.includes('Zello Bridge'))),
    'removed Zello bridge name stayed on its Connection Status row')
  assert.deepEqual((await page.$$eval('.allscan-connection-row-local td', (cells) => cells.map((cell) => cell.textContent.trim()))).slice(0, 2), ['100000', 'Idle'])
  console.log('#612 bridge removal dashboard browser self-test: PASS')
} finally {
  await browser?.close()
  vite.kill()
}
