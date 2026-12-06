#!/usr/bin/env node
// #456: execute the actual PHP download action and source resolver in a
// disposable fixture. The surrounding login/database bootstrap is stubbed.
import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs'
import { createServer as netServer } from 'node:net'
import { createServer as httpsServer } from 'node:https'
import { request } from 'node:http'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { chromium } from 'playwright'

const root = mkdtempSync(join(tmpdir(), 'asr456-'))
const source = readFileSync(new URL('../asr-api.php', import.meta.url), 'utf8')
const serverSource = readFileSync(new URL('../server/asr-api.php', import.meta.url), 'utf8')
assert.equal(source, serverSource, 'API copies differ')
const action = source.slice(source.indexOf("if ($action === 'favorites-download') {"), source.indexOf("if ($action === 'favorites') {"))
assert.ok(action.includes('asr_require_read();') && action.includes('readfile($file);'))
const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
assert.ok(app.includes("asrPath('asr-api.php')}?action=favorites-download&favsfile=${encodeURIComponent(selectedFavoriteFile)}"), 'download must use the current ASR origin')
const fixture = Buffer.from('; original comment\r\n[general]\r\nlabel[] = "Café 12345"\r\ncmd[] = "rpt cmd %node% ilink 3 12345"\r\nlabel[] = "Second 54321"\r\ncmd[] = "rpt cmd %node% ilink 3 54321"')
const name = 'favorites-QA[1].ini'
const helper = resolve('compat/allscan-v1.06/include/asrFavorites.php')
const phpQuote = s => "'" + s.replaceAll('\\', '\\\\').replaceAll("'", "\\'") + "'"
mkdirSync(join(root,'etc')); mkdirSync(join(root,'web'))
writeFileSync(join(root,'etc',name),fixture)
writeFileSync(join(root,'web',name),'wrong duplicate')
writeFileSync(join(root,'etc','favorites.ini'),'wrong fallback')
writeFileSync(join(root,'etc','favorites-empty.ini'),'')
writeFileSync(join(root,'web','asr-api.php'), '<?php\nrequire ' + phpQuote(helper) + ';\n' + `
const ETC = ${phpQuote(join(root,'etc'))};
function asr_error($message,$status=400) { http_response_code($status); header('Content-Type: application/json'); echo json_encode(['ok'=>false,'error'=>$message]); exit; }
function asr_require_read() { if (($_COOKIE['fixture_read'] ?? '') !== 'yes') asr_error('Login required.',403); }
function asr_favorites_files() { return asrFavoritesFiles(ETC,__DIR__); }
function asr_safe_favorites_file($requested) { return asrFavoritesFile($requested,ETC,__DIR__,ETC.'/favorites.ini',true); }
$action = $_GET['action'] ?? '';
` + action)
writeFileSync(join(root,'web','index.html'), '<a download="'+name+'" href="/asr-api.php?action=favorites-download&amp;favsfile='+encodeURIComponent(name)+'">Download file</a>')
const listener = netServer()
await new Promise((resolve,reject)=>{listener.once('error',reject);listener.listen(0,'127.0.0.1',resolve)})
const port = listener.address().port
await new Promise(resolve=>listener.close(resolve))
const base = 'http://127.0.0.1:'+port
const php = spawn('php',['-S','127.0.0.1:'+port,'-t',join(root,'web')],{stdio:'ignore'})
let browser
const proxies = []
const api = origin => origin+'/asr-api.php?action=favorites-download&favsfile='
const cookie = {Cookie:'fixture_read=yes'}
async function verifyDownload(browser, origin) {
  const context = await browser.newContext({acceptDownloads:true})
  try {
    await context.addCookies([{name:'fixture_read',value:'yes',url:origin}])
    const page = await context.newPage()
    await page.goto(origin)
    const link = page.getByRole('link',{name:'Download file'})
    assert.equal(await link.evaluate(a=>new URL(a.href).origin),origin)
    const [download] = await Promise.all([page.waitForEvent('download'),link.click()])
    assert.equal(download.suggestedFilename(),name)
    assert.equal(await download.failure(),null)
    const downloaded = await download.path()
    assert.deepEqual(readFileSync(downloaded),fixture,'download altered original bytes')
    // Exercise the actual compatible import parser on the downloaded artifact.
    const preview = JSON.parse(execFileSync('python3',['-c',`
import runpy,sys,json
from pathlib import Path
m=runpy.run_path(sys.argv[1])
print(json.dumps(m["preview_import"](Path(sys.argv[2]),Path(sys.argv[3]))))
`,resolve('scripts/asr-favorites-manager.py'),join(root,'etc','favorites-empty.ini'),downloaded],{encoding:'utf8'}))
    assert.equal(preview.detected,2)
    assert.deepEqual(preview.additions.map(x=>x.node),['12345','54321'])
    assert.deepEqual(readFileSync(join(root,'etc',name)),fixture)
  } finally { await context.close() }
}
function openssl(...args) { execFileSync('openssl',args,{cwd:root,stdio:'ignore'}) }
async function proxy(cert,key) {
  const server = httpsServer({cert:readFileSync(join(root,cert)),key:readFileSync(join(root,key))},(req,res)=>{
    const upstream = request(base+req.url,{method:req.method,headers:req.headers},r=>{res.writeHead(r.statusCode,r.headers);r.pipe(res)})
    upstream.on('error',()=>{res.writeHead(502);res.end()})
    req.pipe(upstream)
  })
  proxies.push(server)
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve)})
  return 'https://127.0.0.1:'+server.address().port
}
try {
  let ready=false
  for(let i=0;i<100;i++){try{if((await fetch(base)).ok){ready=true;break}}catch{}await new Promise(r=>setTimeout(r,100))}
  assert.ok(ready,'PHP fixture unavailable')
  let response=await fetch(api(base)+encodeURIComponent(name))
  assert.equal(response.status,403)
  assert.equal(response.headers.get('content-disposition'),null)
  for(const missing of ['','favorites-missing.ini','../../'+name]) {
    response=await fetch(api(base)+encodeURIComponent(missing),{headers:cookie})
    assert.equal(response.status,404)
    assert.equal(response.headers.get('content-disposition'),null)
  }
  response=await fetch(api(base)+encodeURIComponent(name),{headers:cookie,redirect:'manual'})
  assert.equal(response.status,200)
  assert.equal(response.headers.get('location'),null)
  assert.equal(response.headers.get('content-type'),'text/plain; charset=utf-8')
  assert.equal(response.headers.get('content-disposition'),'attachment; filename="'+name+'"')
  assert.equal(response.headers.get('x-content-type-options'),'nosniff')
  assert.equal(response.headers.get('cache-control'),'private, no-store')
  assert.deepEqual(Buffer.from(await response.arrayBuffer()),fixture)
  response=await fetch(api(base)+'favorites-empty.ini',{headers:cookie})
  assert.equal(response.status,200)
  assert.equal((await response.arrayBuffer()).byteLength,0)
  browser=await chromium.launch({headless:true,...(process.env.CHROME_BIN?{executablePath:process.env.CHROME_BIN}:{})})
  await verifyDownload(browser,base)
  await browser.close();browser=undefined
  console.log('PASS real PHP action: permission hook, exact selection, headers, no redirects, empty file, browser download, byte integrity and import preview')
  // Opt-in real Chrome TLS comparison. Trust only the disposable test CA
  // in an isolated HOME; never change the machine/profile trust store.
  if(process.env.ASR_TEST_CERTUTIL && process.env.CHROME_BIN) {
    const home=join(root,'home'), nss=join(home,'.local/share/pki/nssdb')
    mkdirSync(nss,{recursive:true});mkdirSync(join(home,'.pki'),{recursive:true})
    const certutil=process.env.ASR_TEST_CERTUTIL
    execFileSync(certutil,['-N','-d','sql:'+nss,'--empty-password'])
    openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout','ca.key','-out','ca.pem','-days','2','-subj','/CN=ASR isolated QA CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign')
    openssl('req','-new','-newkey','rsa:2048','-nodes','-keyout','leaf.key','-out','leaf.csr','-subj','/CN=127.0.0.1')
    writeFileSync(join(root,'ext'),'subjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n')
    openssl('x509','-req','-in','leaf.csr','-CA','ca.pem','-CAkey','ca.key','-CAcreateserial','-out','leaf.pem','-days','2','-extfile','ext')
    openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout','self.key','-out','self.pem','-days','2','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1')
    execFileSync(certutil,['-A','-d','sql:'+nss,'-n','ASR isolated QA CA','-t','C,,','-i',join(root,'ca.pem')])
    // Chrome older Linux builds use ~/.pki/nssdb.
    const {symlinkSync}=await import('node:fs')
    symlinkSync(nss,join(home,'.pki/nssdb'))
    const trusted=await proxy('leaf.pem','leaf.key'),untrusted=await proxy('self.pem','self.key')
    browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_BIN,env:{...process.env,HOME:home,XDG_DATA_HOME:join(home,'.local/share'),XDG_CONFIG_HOME:join(home,'.config')}})
    await verifyDownload(browser,trusted)
    const context=await browser.newContext()
    try {
      const page=await context.newPage()
      await assert.rejects(page.goto(untrusted),/ERR_CERT_AUTHORITY_INVALID/)
    } finally { await context.close() }
    console.log('PASS Chrome trusted HTTPS exact download; untrusted self-signed HTTPS rejected at TLS navigation (no bypass)')
  } else console.log('SKIP optional installed-Chrome TLS trust comparison (set CHROME_BIN and ASR_TEST_CERTUTIL)')
} finally {
  await browser?.close()
  for(const server of proxies) {server.closeAllConnections();await new Promise(resolve=>server.close(resolve))}
  php.kill('SIGTERM')
  rmSync(root,{recursive:true,force:true})
}
