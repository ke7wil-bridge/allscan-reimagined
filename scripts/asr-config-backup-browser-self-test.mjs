// Render the actual Settings backup section from every compatibility version.
// This is a browser markup/behavior fixture, not installed-server auth acceptance.
import { readFileSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import { constants, generateKeyPairSync, privateDecrypt, publicEncrypt, randomBytes } from 'node:crypto'
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const versions = ['v1.02','v1.03','v1.04','v1.05','v1.06','v1.07','v1.08','v1.09','v1.10','v1.11','v1.12']
const root = new URL('../', import.meta.url)
const read = path => readFileSync(new URL(path, root), 'utf8')
const transportKeys = generateKeyPairSync('rsa', {modulusLength:2048})
const transportJwk = transportKeys.publicKey.export({format:'jwk'})
const modulus = transportJwk.n

// Exercise the real PHP envelope decoder and password/action checks using
// an ephemeral synthetic key; the installed key metadata is checked separately.
const fixture = mkdtempSync(join(tmpdir(), 'asr-backup-transport-'))
try {
  const keyPath = join(fixture, 'key.pem')
  writeFileSync(keyPath, transportKeys.privateKey.export({type:'pkcs8',format:'pem'}), {mode:0o600})
  const wrap = bundle => {
    const raw = Buffer.from(JSON.stringify(bundle))
    const transaction = randomBytes(16).toString('base64url')
    const count = Math.ceil(raw.length / 160)
    return Array.from({length:count}, (_, i) => publicEncrypt({
      key:transportKeys.publicKey, padding:constants.RSA_PKCS1_OAEP_PADDING, oaepHash:'sha1'
    }, Buffer.concat([Buffer.from('ASR1|' + transaction + '|' + (i + 1) + '|' + count + '|'), raw.subarray(i * 160,(i + 1) * 160)])).toString('base64url')).join('.')
  }
  const valid = {asrAction:'create-encrypted-backup',backupCreatePassphrase:'synthetic fixture passphrase',backupCreateRepeat:'synthetic fixture passphrase',adminPassword:'Fixture-123'}
  const wrong = {...valid,adminPassword:'Incorrect-123'}
  const inspect = {asrAction:'inspect-encrypted-backup',backupInspectPassphrase:valid.backupCreatePassphrase,adminPassword:valid.adminPassword}
  const tests = [
    ['valid', wrap(valid), false, valid.asrAction, {}, true],
    ['wrong admin', wrap(wrong), false, valid.asrAction, {}, false],
    ['wrong action', wrap(valid), false, inspect.asrAction, {}, false],
    ['inspect', wrap(inspect), false, inspect.asrAction, {}, true],
    ['tampered', wrap(valid).slice(0,-12), false, valid.asrAction, {}, false],
    ['plain HTTP', '', false, valid.asrAction, valid, false],
    ['plain HTTPS', '', true, valid.asrAction, valid, true],
    ['wrapped HTTPS', wrap(valid), true, valid.asrAction, {}, true],
    ['large UTF-8 request', wrap({...valid,backupCreatePassphrase:'x'.repeat(1024),backupCreateRepeat:'x'.repeat(1024)}), false, valid.asrAction, {}, true],
  ]
  for (const version of versions) {
    const source = read('compat/allscan-' + version + '/asr-settings/settings-controller.php')
    const start = source.indexOf('function asrSettingsBackupDecryptEnvelope(')
    const end = source.indexOf('function asrSettingsInspectBackupUpload(', start)
    assert.ok(start >= 0 && end > start)
    const php = '<?php function asrSettingsBackupTransportKeyPath() { return ' + JSON.stringify(keyPath) + '; }\n'
      + source.slice(start,end)
      + '$tests=json_decode(stream_get_contents(STDIN),true); $user=(object)["hash"=>password_hash("Fixture-123", PASSWORD_BCRYPT)]; $out=[];'
      + 'foreach($tests as $test){[$label,$envelope,$https,$action,$plain,$expected]=$test;$error="";$result=asrSettingsBackupPostedSecrets($plain,$envelope,$https,$action,$user,$error);$out[]=[$label,is_array($result),is_array($result)&&isset($result["adminPassword"])];} echo json_encode($out);'
    const decoded = spawnSync('php', ['-r',php.slice(6)], {input:JSON.stringify(tests),encoding:'utf8'})
    assert.equal(decoded.status,0,decoded.stderr)
    assert.deepEqual(JSON.parse(decoded.stdout),tests.map(t=>[t[0],t[5],false]),version)
  }
} finally { rmSync(fixture,{recursive:true,force:true}) }
console.log('ASR PHP backup transport fixture: PASS (8 compatibility versions)')
const render = (version, enabled, preview, feedback) => {
  const source = read('compat/allscan-' + version + '/asr-settings/settings-controller.php')
  const start = source.indexOf('<section class="asr-settings-section" data-settings-section="configuration-backup"')
  const end = source.indexOf('</section>', start) + '</section>'.length
  const formStart = source.indexOf('<form id="asrBackupCreateForm"')
  const formEnd = source.indexOf('<form id="asrRollbackForm"', formStart)
  assert(start >= 0 && end > start && formStart > end && formEnd > formStart)
  const php = '<?php function asrSettingsH($v) { return htmlspecialchars((string)$v, ENT_QUOTES | ENT_SUBSTITUTE, "UTF-8"); }'
    + 'function asrSettingsModernHidden($a,$b) { return ""; }'
    + 'function asrSettingsBackupFavoriteNames() { return ["favorites.ini","favorites[2].ini"]; }'
    + '$modernSettingsSection="system"; $saveCsrfToken="fixture-only"; $backupInspection=' + (feedback === 'success' ? '["asrVersion"=>"fixture","bridgeCount"=>3]' : 'null') + ';'
    + '$backupInspectionError=' + (feedback === 'error' ? '"Backup could not be validated."' : '""') + '; $backupRestoreSuccess=""; $backupInspectionAvailable=' + (enabled ? 'true' : 'false') + ';'
    + '$backupRequestIsHttps=false; $backupTransportPublicKey=["modulus"=>"' + modulus + '","exponent"=>"' + transportJwk.e + '"];'
    + '$backupDisplayPlan=' + (preview ? '["changedFields"=>["headerTitle","lowPowerMode"],"confirmation"=>str_repeat("a",64)]' : 'null') + '; ?>'
    + '<form id="asrReimaginedSettingsForm" class="asr-reimagined-settings-form"><input name="ordinary" type="hidden" value="unchanged">'
    + source.slice(start,end) + '</form>' + source.slice(formStart,formEnd)
  const rendered = spawnSync('php', [], { input:php, encoding:'utf8' })
  assert.equal(rendered.status, 0, rendered.stderr)
  return '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">'
    + '<style>' + read('compat/allscan-' + version + '/css/asr-admin.css') + '</style></head>'
    + '<body class="asr-admin-page-settings-modern"><div class="asr-settings-modern-shell" data-settings-category="system">'
    + '<nav class="asr-settings-modern-nav">Settings</nav><main class="asr-settings-modern-content">'
    + rendered.stdout + '</main></div></body></html>'
}
const browser = await chromium.launch({ headless:true, ...(process.env.CHROME ? {executablePath:process.env.CHROME} : {}), args:['--no-sandbox','--disable-dev-shm-usage'] })
let cases = 0
try {
  for (const version of versions) {
    for (const viewport of [{width:1440,height:900},{width:390,height:844},{width:844,height:390}]) {
      const page = await browser.newPage({viewport})
      for (const scenario of [{enabled:true,preview:false},{enabled:true,preview:true},{enabled:false,preview:false},{enabled:true,preview:false,feedback:"error"},{enabled:true,preview:false,feedback:"success"}]) {
        await page.setContent(render(version, scenario.enabled, scenario.preview, scenario.feedback))
        await page.addScriptTag({content:read('public/js/asr-backup-transport.js')})
        const result = await page.evaluate(({enabled,preview,feedback}) => {
          const section = document.querySelector('[data-settings-section="configuration-backup"]')
          const ordinary = document.getElementById('asrReimaginedSettingsForm')
          const create = document.getElementById('asrBackupCreateForm')
          const inspect = document.getElementById('asrBackupInspectForm')
          const passwords = [...section.querySelectorAll('input[type=password]')]
          const buttons = [...section.querySelectorAll('button[type=submit]')]
          const errors = []
          if (!section || !create || !inspect) errors.push('missing section or forms')
          if ([...ordinary.elements].some(e => e.name && e.name.startsWith('backup'))) errors.push('ordinary Settings includes backup input')
          if (passwords.length !== (enabled ? 5 : 0)) errors.push('password visibility')
          if (passwords.some(e => e.hasAttribute('value') || e.value)) errors.push('prefilled password')
          if (buttons.length !== (enabled ? (preview ? 4 : 3) : 0)) errors.push('action visibility')
          if (enabled) {
            if (section.querySelector('[data-backup-secret="backupCreatePassphrase"]')?.form !== create) errors.push('create form ownership')
            if (inspect.elements.namedItem('backupInspectArchive')?.form !== inspect || inspect.enctype !== 'multipart/form-data') errors.push('upload form ownership')
            if (inspect.elements.namedItem('backupDisplayDigest')?.value !== (preview ? 'a'.repeat(64) : undefined)) errors.push('preview confirmation')
            if (preview && inspect.elements.namedItem('backupDisplayConfirmed').checked) errors.push('preconfirmed restore')
            if (create.elements.namedItem('backupCreateCsrf')?.value !== 'fixture-only' || inspect.elements.namedItem('backupInspectCsrf')?.value !== 'fixture-only') errors.push('CSRF form ownership')
          }
          if (feedback) {
            const result = section.querySelector('.asr-backup-feedback--' + feedback)
            const style = result && getComputedStyle(result)
            const expected = feedback === 'error' ? ['rgb(255, 180, 183)', 'rgb(53, 25, 29)', 'alert'] : ['rgb(167, 243, 193)', 'rgb(20, 45, 35)', 'status']
            if (!result || style.color !== expected[0] || style.backgroundColor !== expected[1] || result.getAttribute('role') !== expected[2] || parseFloat(style.borderLeftWidth) < 4 || Number(style.fontWeight) < 700) errors.push('backup feedback prominence')
          }
          if (document.documentElement.scrollWidth > innerWidth + 1) errors.push('horizontal viewport overflow')
          return errors
        }, scenario)
        assert.deepEqual(result, [], version + ' ' + viewport.width + ' ' + JSON.stringify(scenario))
        if (scenario.enabled && !scenario.preview && !scenario.feedback) {
          const transport = await page.evaluate(() => {
            const form = document.getElementById('asrBackupCreateForm')
            const first = document.querySelector('[data-backup-secret="backupCreatePassphrase"]')
            const second = document.querySelector('[data-backup-secret="backupCreateRepeat"]')
            first.value = second.value = 'synthetic browser passphrase'
            document.querySelector('[form="asrBackupCreateForm"][data-backup-secret="adminPassword"]').value = 'Test-1'
            form.addEventListener('submit', event => event.preventDefault())
            form.requestSubmit()
            const envelopes = [...form.querySelectorAll('[data-backup-transport="1"]')]
            return {names:[first.name, second.name], values:[first.value, second.value],
              fields:envelopes.map(input => input.name), ciphertext:envelopes.map(input => input.value)}
          })
          assert.deepEqual(transport.names, ['', ''])
          assert.deepEqual(transport.values, ['', ''])
          assert.deepEqual(transport.fields, ['backupSecretEnvelope'])
          assert.equal(transport.ciphertext.length, 1)
          assert.ok(transport.ciphertext.every(value => value.length > 300 && !value.includes('synthetic')))
          let transaction = null
          const payload = transport.ciphertext[0].split('.').map((block, index, blocks) => {
            const plain = privateDecrypt({key:transportKeys.privateKey, padding:constants.RSA_PKCS1_OAEP_PADDING, oaepHash:'sha1'}, Buffer.from(block, 'base64url')).toString()
            const match = plain.match(/^ASR1\|([A-Za-z0-9_-]{22})\|(\d+)\|(\d+)\|/)
            assert.ok(match)
            assert.equal(Number(match[2]), index + 1)
            assert.equal(Number(match[3]), blocks.length)
            transaction ??= match[1]
            assert.equal(match[1], transaction)
            return plain.slice(match[0].length)
          }).join('')
          assert.deepEqual(JSON.parse(payload), {asrAction:'create-encrypted-backup',
            backupCreatePassphrase:'synthetic browser passphrase',
            backupCreateRepeat:'synthetic browser passphrase', adminPassword:'Test-1'})
        }
        cases++
      }
      await page.close()
    }
  }
} finally {
  await browser.close()
}
console.log('ASR backup Settings browser fixture: PASS (' + cases + ' cases)')
