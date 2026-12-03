#!/usr/bin/env node
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'

const listener = createServer()
await new Promise((resolve, reject) => { listener.once('error', reject); listener.listen(0, '127.0.0.1', resolve) })
const port = listener.address().port
await new Promise(resolve => listener.close(resolve))
const url = 'http://127.0.0.1:' + port + '/asr/'
const origin = new URL(url).origin
const vite = spawn('./node_modules/.bin/vite', ['--host', '127.0.0.1', '--port', String(port), '--strictPort'], { env: { ...process.env, ASR_MOCK: '1' }, stdio: 'ignore' })
const version = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8')).version
const legacy = '/var/www/html/allscan.bak.1.01/favorites-Sample.ini'
const other = '/var/lib/allscan-reimagined/migrations/favorites-legacy-stock-before-test.ini'
const target = '/etc/allscan/favorites.ini'
let browser
try {
  let ready = false
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(url, { signal: AbortSignal.timeout(1000) })).ok) { ready = true; break } } catch {}
    await new Promise(r => setTimeout(r, 100))
  }
  assert(ready, 'Local Vite fixture unavailable')
  browser = await chromium.launch({ headless: true, ...(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : {}) })
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } })
    const operations = []
    try {
      await page.addInitScript(version => {
        localStorage.setItem('asrFavoritesOpen.v1', '1')
        localStorage.setItem('asrWhatsNewSeenVersion.v1', version)
      }, version)
      await page.route('**/*', async route => {
        const req = route.request(), u = new URL(req.url())
        if (u.origin !== origin) return route.abort()
        const action = u.searchParams.get('action')
        if (u.pathname.endsWith('/asr-api.php') && action === 'favorites') {
          return route.fulfill({ json: { ok: true, selectedFile: 'favorites.ini', files: [{ value: 'favorites.ini', label: 'Favorites', selected: true }], filePath: target, fileExists: true, fileReadable: true, fileBytes: 30, rows: [] } })
        }
        if (u.pathname.endsWith('/asr-api.php') && action === 'favorites-diagnostics') {
          return route.fulfill({ json: { ok: true, files: [legacy, other].map((path, i) => ({ path, exists: true, symlink: false, readable: true, bytes: 1000, recoverable: true, entryCount: i ? 3 : 19, modified: '2026-12-03T12:00:00Z' })) } })
        }
        if (u.pathname.endsWith('/asr-api.php') && action === 'favorites-recovery') {
          const form = Object.fromEntries(new URLSearchParams(req.postData() || ''))
          operations.push(form)
          assert.equal(req.method(), 'POST')
          assert.equal(req.headers()['x-asr-requested-with'], 'favorites-recovery')
          assert.equal(form.favsfile, 'favorites.ini')
          assert.equal(form.source, legacy)
          if (form.operation === 'preview-recovery') {
            return route.fulfill({ json: { ok: true, target, bytes: 1000, existingBytes: 30, modified: '2026-12-03T12:00:00Z', entryCount: 19, entries: Array.from({ length: 19 }, (_, i) => ({ section: 'general', label: 'Custom favorite ' + (i + 1), command: 'rpt cmd %node% ilink 3 ' + (10000 + i) })), token: 'fixture-confirmation' } })
          }
          assert.equal(form.operation, 'restore-backup')
          assert.equal(form.token, 'fixture-confirmation')
          return route.fulfill({ json: { ok: true, changed: true, backup: target + '.asr-backup-fixture' } })
        }
        if (!['GET', 'HEAD', 'OPTIONS'].includes(req.method()) && u.pathname !== '/asr/stats/stats.php') return route.fulfill({ status: 403, json: { ok: false } })
        return route.continue()
      })
      await page.goto(url, { waitUntil: 'domcontentloaded' })
      await page.getByRole('button', { name: 'Find backups', exact: true }).click({ timeout: 20000 })
      const row = page.locator('.allscan-favorites-inventory-list li').filter({ hasText: legacy })
      await row.getByRole('button', { name: 'Preview recovery…' }).click()
      const preview = page.getByRole('region', { name: 'Favorites recovery preview' })
      await preview.waitFor()
      assert.match(await preview.innerText(), /19 entries/)
      assert.match(await preview.innerText(), /Custom favorite 19/)
      assert.deepEqual(operations.map(x => x.operation), ['preview-recovery'])
      await preview.getByRole('button', { name: 'Skip recovery' }).click()
      await preview.waitFor({ state: 'hidden' })
      assert.equal(operations.length, 1)
      await row.getByRole('button', { name: 'Preview recovery…' }).click()
      await preview.getByRole('button', { name: 'Restore selected backup' }).click()
      await page.getByText('Favorites restored; previous file saved at', { exact: false }).waitFor()
      assert.deepEqual(operations.map(x => x.operation), ['preview-recovery', 'preview-recovery', 'restore-backup'])
      console.log('PASS #408 preview, skip, confirmation and 19 entries at width', width)
    } finally { await page.close() }
  }
} finally { await browser?.close(); vite.kill('SIGTERM') }

