// Real HTTP authorization and recovery against the isolated Docker QA web tier.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { chromium } from 'playwright'
const base = process.env.ASR_QA_WEB
const password = process.env.ASR_QA_PASSWORD
const source = process.env.ASR_QA_FAVORITES_SOURCE
const container = process.env.ASR_QA_CONTAINER
assert(/^asr408-qa-[0-9]+$/.test(container || ''))
assert(/^http:\/\/172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+$/.test(base || '') && password && source?.startsWith('/var/lib/allscan-reimagined/migrations/favorites-legacy-sample-before-'))
const api = base + '/asr/asr-api.php?action='
const headers = { 'X-ASR-Requested-With': 'favorites-recovery', Origin: base }
const form = { operation: 'preview-recovery', favsfile: 'favorites.ini', source }
const browser = await chromium.launch({ headless: true })
try {
  const context = await browser.newContext()
  await context.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort())
  let response = await context.request.post(api + 'favorites-recovery', { headers, form })
  assert.equal(response.status(), 403, 'anonymous preview must be rejected')
  response = await context.request.get(api + 'favorites-download&favsfile=favorites.ini')
  assert.equal(response.status(), 403, 'anonymous download must be rejected')
  assert.equal(response.headers()['content-disposition'], undefined)

  const page = await context.newPage()
  await page.goto(base + '/asr/user/')
  await page.locator('input[name=name]').fill('asrqa')
  await page.locator('input[name=pass]').fill(password)
  await page.locator('input[type=submit]').first().click()
  await page.waitForLoadState('domcontentloaded')
  const auth = await (await context.request.get(api + 'auth-status')).json()
  assert.equal(auth.isAdmin, true)
  response = await context.request.get(api + 'favorites-recovery')
  assert.equal(response.status(), 405)
  response = await context.request.post(api + 'favorites-recovery', { form })
  assert.equal(response.status(), 403)
  response = await context.request.post(api + 'favorites-recovery', { headers: {...headers, Origin:'https://example.invalid'}, form })
  assert.equal(response.status(), 403)
  const diagnostics = await (await context.request.get(api + 'favorites-diagnostics')).json()
  assert(diagnostics.files.some(f => f.path === source && f.recoverable && f.entryCount === 19))
  const preview = await (await context.request.post(api + 'favorites-recovery', { headers, form })).json()
  assert.equal(preview.entryCount, 19)
  assert.equal(preview.existingBytes, 0)
  response = await context.request.post(api + 'favorites-recovery', {headers, form:{...form, operation:'restore-backup', token:'wrong'}})
  assert.equal(response.status(), 400)
  const restored = await (await context.request.post(api + 'favorites-recovery', {headers, form:{...form, operation:'restore-backup', token:preview.token}})).json()
  assert(restored.ok && restored.changed && restored.backup)
  const favorites = await (await context.request.get(api + 'favorites&favsfile=favorites.ini')).json()
  assert.equal(favorites.rows.length, 19)
  assert.equal(favorites.filePath, '/etc/allscan/favorites.ini')
  const raw = execFileSync('docker', ['exec', container, 'cat', '/etc/allscan/favorites.ini'])
  response = await context.request.get(api + 'favorites-download&favsfile=favorites.ini', {maxRedirects:0})
  assert.equal(response.status(), 200)
  assert.equal(response.headers()['content-disposition'], 'attachment; filename="favorites.ini"')
  assert.equal(response.headers()['content-type'], 'text/plain; charset=utf-8')
  assert.equal(response.headers()['x-content-type-options'], 'nosniff')
  const cache = response.headers()['cache-control'].split(',').map(value => value.trim())
  assert.ok(cache.includes('private') && cache.includes('no-store') && !cache.includes('public'))
  assert.deepEqual(await response.body(), raw, 'authenticated download did not match restored source')
  response = await context.request.get(api + 'favorites-download&favsfile=favorites-missing.ini')
  assert.equal(response.status(), 404)
  assert.equal(response.headers()['content-disposition'], undefined)
  console.log('PASS actual authenticated Favorites attachment, exact bytes, no missing-file fallback')

  // Call unmodified stock PHP's actual source resolver and parser as its
  // web-server account. The fixture intentionally has no Asterisk/AMI, so
  // the entire stock dashboard cannot be qualified here.
  const stockPhp = '$_SERVER["DOCUMENT_ROOT"]="/var/www/html";$_SERVER["SCRIPT_NAME"]="/allscan/index.php";chdir("/var/www/html/allscan");require_once("include/common.php");$msg=[];asInit($msg);$db=dbInit();$cfgModel=new CfgModel($db);$f="";findFavsFiles($f);$data=getFavsData($f,100001,[],$msg);echo json_encode(["real"=>realpath($f),"favorites"=>array_values($data["favs"]),"error"=>$data["error"]]);'
  const stock = JSON.parse(execFileSync('docker', ['exec', '-u', 'www-data', container, 'php', '-r', stockPhp], { encoding: 'utf8' }))
  assert.equal(stock.real, '/etc/allscan/favorites.ini')
  assert.equal(stock.error, '')
  assert.equal(stock.favorites.length, 19)
  assert.deepEqual(stock.favorites.map(f => String(f.node)), favorites.rows.map(f => String(f.node)))
  assert.equal(stock.favorites[0].label, 'Custom QA favorite 10000')
  const rollbackForm = {...form, source: restored.backup}
  const rollback = await (await context.request.post(api + 'favorites-recovery', {headers, form:rollbackForm})).json()
  assert.equal(rollback.entryCount, 0)
  const rolledBack = await (await context.request.post(api + 'favorites-recovery', {headers, form:{...rollbackForm, operation:'restore-backup', token:rollback.token}})).json()
  assert(rolledBack.ok && rolledBack.changed)
  const after = await (await context.request.get(api + 'favorites&favsfile=favorites.ini')).json()
  assert.equal(after.rows.length, 0)
  console.log('PASS actual HTTP anonymous/admin, method/header/origin, stale token, 19 Favorites in ASR HTTP and stock PHP parser, explicit empty rollback')
} finally { await browser.close() }
