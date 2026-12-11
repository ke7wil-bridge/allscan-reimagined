// Render the actual Settings backup section from every compatibility version.
// This is a browser markup/behavior fixture, not installed-server auth acceptance.
import { readFileSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { chromium } from 'playwright'
import assert from 'node:assert/strict'

const versions = ['v1.02','v1.03','v1.04','v1.05','v1.06']
const root = new URL('../', import.meta.url)
const read = path => readFileSync(new URL(path, root), 'utf8')
const render = (version, enabled, preview) => {
  const source = read('compat/allscan-' + version + '/asr-settings/settings-controller.php')
  const start = source.indexOf('<section class="asr-settings-section" data-settings-section="configuration-backup"')
  const end = source.indexOf('</section>', start) + '</section>'.length
  const formStart = source.indexOf('<form id="asrBackupCreateForm"')
  const formEnd = source.indexOf('<form id="asrRollbackForm"', formStart)
  assert(start >= 0 && end > start && formStart > end && formEnd > formStart)
  const php = '<?php function asrSettingsH($v) { return htmlspecialchars((string)$v, ENT_QUOTES | ENT_SUBSTITUTE, "UTF-8"); }'
    + 'function asrSettingsModernHidden($a,$b) { return ""; }'
    + 'function asrSettingsBackupFavoriteNames() { return ["favorites.ini","favorites[2].ini"]; }'
    + '$modernSettingsSection="system"; $saveCsrfToken="fixture-only"; $backupInspection=null;'
    + '$backupInspectionError=""; $backupRestoreSuccess=""; $backupInspectionAvailable=' + (enabled ? 'true' : 'false') + ';'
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
      for (const scenario of [{enabled:true,preview:false},{enabled:true,preview:true},{enabled:false,preview:false}]) {
        await page.setContent(render(version, scenario.enabled, scenario.preview))
        const result = await page.evaluate(({enabled,preview}) => {
          const section = document.querySelector('[data-settings-section="configuration-backup"]')
          const ordinary = document.getElementById('asrReimaginedSettingsForm')
          const create = document.getElementById('asrBackupCreateForm')
          const inspect = document.getElementById('asrBackupInspectForm')
          const passwords = [...section.querySelectorAll('input[type=password]')]
          const buttons = [...section.querySelectorAll('button[type=submit]')]
          const errors = []
          if (!section || !create || !inspect) errors.push('missing section or forms')
          if ([...ordinary.elements].some(e => e.name && e.name.startsWith('backup'))) errors.push('ordinary Settings includes backup input')
          if (passwords.length !== (enabled ? 3 : 0)) errors.push('password visibility')
          if (passwords.some(e => e.hasAttribute('value') || e.value)) errors.push('prefilled password')
          if (buttons.length !== (enabled ? (preview ? 4 : 3) : 0)) errors.push('action visibility')
          if (enabled) {
            if (create.elements.namedItem('backupCreatePassphrase')?.form !== create) errors.push('create form ownership')
            if (inspect.elements.namedItem('backupInspectArchive')?.form !== inspect || inspect.enctype !== 'multipart/form-data') errors.push('upload form ownership')
            if (inspect.elements.namedItem('backupDisplayDigest')?.value !== (preview ? 'a'.repeat(64) : undefined)) errors.push('preview confirmation')
            if (preview && inspect.elements.namedItem('backupDisplayConfirmed').checked) errors.push('preconfirmed restore')
            if (create.elements.namedItem('backupCreateCsrf')?.value !== 'fixture-only' || inspect.elements.namedItem('backupInspectCsrf')?.value !== 'fixture-only') errors.push('CSRF form ownership')
          }
          if (document.documentElement.scrollWidth > innerWidth + 1) errors.push('horizontal viewport overflow')
          return errors
        }, scenario)
        assert.deepEqual(result, [], version + ' ' + viewport.width + ' ' + JSON.stringify(scenario))
        cases++
      }
      await page.close()
    }
  }
} finally {
  await browser.close()
}
console.log('ASR backup Settings browser fixture: PASS (' + cases + ' cases)')
