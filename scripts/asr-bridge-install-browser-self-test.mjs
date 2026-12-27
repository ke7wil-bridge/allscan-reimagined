#!/usr/bin/env node

import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const root = resolve(import.meta.dirname, '..')
// Issue #136 meter direction labels run with every release-gate pass of this test.
await import('./asr-bridge-meter-labels-self-test.mjs')
const compat = process.argv.find(arg => arg.startsWith('--compat='))?.split('=')[1] || '1.14'
if (!['1.02','1.03','1.04','1.05','1.06','1.07','1.08','1.09','1.10','1.14'].includes(compat)) throw new Error('Unsupported Settings compatibility version.')
const source = await readFile(join(root, 'compat/allscan-v'+compat+'/asr-settings/settings-controller.php'), 'utf8')
const match = source.match(/<script>\s*(\(function \(\) \{[\s\S]*?\}\)\(\);)\s*<\/script>/)
if (!match) throw new Error('Settings browser controller was not found.')
const controller = match[1]
  .replace('window.location.replace(refreshUrl.href); // bridge setup refresh (GET, never replay a previous POST)', 'window.__setupReloads++;')
  .replace(/'<\?php[\s\S]*?\?>'/g, "'ROLLBACK'")
  .replace(/<\?php[\s\S]*?\?>/g, '"N1YKT"')

const modern = await readFile(join(root, 'public/js/asr-settings-modern.js'), 'utf8')
const dirtyController = modern.match(/  function dirtyState\(\) \{[\s\S]*?\n  \}\n/)[0]
const beacon = process.argv.includes('--beacon')
const autoActivate = process.argv.includes('--auto-activate')
if (beacon && (!source.includes('data-beacon-automatic-update-status')
    || !source.includes('data-beacon-automatic-update-control')
    || !source.includes('allscan-reimagined-beacon-runtime-update.timer'))) {
  throw new Error('Guarded Beacon automatic-update status or controls are missing.')
}
const mode = beacon ? 'beacon' : 'dmr'
// Reuse the real constrained wizard input, not an unconstrained imitation.
const netEssidInput = source.match(/<input[^<>]*data-net-tgif-essid[^<>]*>/)?.[0]
const setupControlsForm = source.match(/<form id="asrBridgeSetupControls" hidden><\/form>/)?.[0] || ''
if (!netEssidInput) throw new Error('Missing real Net ESSID input')
const html = `<!doctype html><html><body>
<form class="asr-reimagined-settings-form" data-max-bridges="16">
  <input name="settingsSaveCsrf" value="test-csrf">
  <input name="bridgeTitle[]" value="Existing bridge">
  <input id="asrBridgeDeletionConfirmations" name="bridgeDeletionConfirmations" value="[]">
  <div class="asr-bridge-settings-table">
    <div class="asr-bridge-settings-row asr-bridge-order-item" data-saved-bridge-id="standard_fixture">
      <input name="bridgeId[]" value="standard_fixture">
    </div>
    <div class="asr-unified-net-bridge-settings asr-bridge-order-item">
      <details class="asr-net-mode-settings" open><summary>DMR configuration</summary>
        <div class="asr-net-mode-settings-row" data-saved-bridge-id="dmr_tgif_net" data-ownership-state="owned" data-delete-preview='{"owned":true,"creationId":"${'a'.repeat(32)}","manifestDigest":"${'b'.repeat(64)}","deletionToken":"${'c'.repeat(64)}","resources":["Dedicated DMR services"],"willNotTouch":["Other bridges"]}'>
          <strong class="asr-bridge-panel-name">DMR Net Bridge</strong>
          <input name="bridgeId[]" value="dmr_tgif_net">
          <button type="button" class="asr-bridge-delete">Remove DMR Net Bridge and Managed Resources</button>
        </div>
      </details>
    </div>
  </div>
  <button type="submit" data-test-save>Save All Bridge Changes</button>
  <div class="asr-bridge-setup-panel" data-bridge-setup-panel>
    <fieldset hidden>${netEssidInput}</fieldset>
    <select data-bridge-setup-mode><option value="${mode}" selected>${mode.toUpperCase()}</option></select>
    <select data-bridge-setup-path><option value="standard" selected>Standard Bridge</option></select>
    <input data-bridge-setup-id value="${mode}">
    <input data-bridge-setup-title value="${mode.toUpperCase()} Bridge">
    <input data-bridge-setup-node value="${beacon ? 1977 : 1001}">
    <input data-bridge-setup-callsign value="N1YKT">
    <input data-bridge-setup-reflector value="">
    <input data-bridge-setup-digital-id value="3205161">
    <input data-bridge-setup-destination value="42450">
    <select data-bridge-setup-tgif-auth-mode><option value="secured" selected>Secured</option></select>
    <input data-bridge-setup-tgif-essid value="">
    <input data-bridge-setup-dmr-username value="N1YKT">
    <input data-bridge-setup-tgif-password type="password" value="">
    <label data-bridge-setup-beacon hidden><input data-bridge-setup-beacon-key type="password" value=""></label>
    <select data-bridge-setup-dmr-network><option value="tgif" selected>TGIF</option></select>
    <input data-bridge-setup-host value="">
    <input data-bridge-setup-port value="">
    <input data-bridge-setup-module value="A">
    <button type="button" data-bridge-setup-preview>Check Setup</button>
    <button type="button" data-bridge-setup-install disabled hidden>Install Bridge</button>
    <button type="button" data-bridge-setup-cancel>Cancel</button>
    <div data-bridge-setup-output hidden></div>
  </div>
  <div class="asr-bridge-panel-body">
    <input data-beacon-update-key type="password">
    <button type="button" data-beacon-lifecycle="check">Check Beacon Status</button>
    <button type="button" data-beacon-lifecycle="update">Update Beacon</button>
    <p data-beacon-lifecycle-result role="status"></p>
  </div>
</form>
${setupControlsForm}
<pre id="result">RUNNING</pre>
<script>
window.__setupReloads = 0;
window.__requests = [];
window.__confirmations = [];
window.__decline = "";
window.__beaconSuccess = false;
window.__beaconTwoStage = false;
window.__beaconVendorInstalled = false;
window.__beaconUpdateAllowed = false;
window.__dmrSuccess = false;
window.alert = function() {};
window.confirm = function(message) { window.__confirmations.push(message); return !window.__decline || !message.includes(window.__decline); };
window.fetch = function(url, options) {
  var body = new URLSearchParams(options && options.body ? options.body : '');
  var action = body.get('asrAction') || '';
  window.__requests.push({action: action, body: body.toString()});
  var response = action === 'beacon-plan'
    ? {ok:true, result:{digest:(window.__beaconVendorInstalled?'d':'b').repeat(64), bridgeNode:1977, iaxPort:4569, runtimePresent:window.__beaconVendorInstalled, vendorStageOnly:window.__beaconTwoStage&&!window.__beaconVendorInstalled, vendorActivationPending:window.__beaconVendorInstalled, asteriskRestartRequired:!window.__beaconTwoStage||window.__beaconVendorInstalled, ports:{usrp_rx:34001, usrp_tx:32001}}}
    : action === 'beacon-install'
      ? (window.__beaconTwoStage&&!window.__beaconVendorInstalled ? (window.__beaconVendorInstalled=true,{ok:true,result:{vendorStageOnly:true}}) : window.__beaconSuccess ? {ok:true,result:{bridgeNode:1977}} : {ok:false, error:'simulated Beacon installation failure'})
    : action === 'beacon-lifecycle'
      ? (body.get('beaconOperation')==='update' ? {ok:true,result:{message:'Beacon update verified.'}} : {ok:true,result:{digest:'c'.repeat(64),runtimeOwned:false,updateAvailable:window.__beaconUpdateAllowed,uninstallAvailable:false,runtimeChangesBlocked:!window.__beaconUpdateAllowed,runtimeReadiness:{version:'1.1.6',versionSupported:false,connected:true,panelAsr:false,configPrivate:true}}})
    : action === 'dmr-plan'
    ? {ok:true, result:{digest:'a'.repeat(64), bridgeNode:1001, dmrNetworkId:'320516101', ports:{usrp_rx:37920, usrp_tx:37921, dmr:37923, tgif_local:37929, tgif_mmdvm:37930}}}
    : action === 'dmr-install'
      ? (window.__dmrSuccess ? {ok:true,result:{bridgeNode:1001}} : {ok:false, error:'simulated privileged helper failure'})
      : action === 'dmr-diagnose'
        ? {ok:true, result:{classification:'missing_runtime_files', runtimePresent:false, services:[]}}
      : {ok:true, result:{}};
  return Promise.resolve({ok:response.ok, json:function(){ return Promise.resolve(response); }});
};
${controller}
(function(){var form=document.querySelector('form');${dirtyController}
dirtyState();})();
window.__wouldWarn=function(){return !window.dispatchEvent(new Event('beforeunload',{cancelable:true}));};
</script>
<script>
(async function() {
  function check(value, message) { if(!value) throw new Error(message); }
  function settle() { return new Promise(function(resolve) { setTimeout(resolve, 25); }); }
  try {
    var preview = document.querySelector('[data-bridge-setup-preview]');
    var install = document.querySelector('[data-bridge-setup-install]');
    var key = document.querySelector('[data-bridge-setup-tgif-password]');
    var output = document.querySelector('[data-bridge-setup-output]');
    var remove = document.querySelector('.asr-net-mode-settings-row .asr-bridge-delete');
    var deletion = document.getElementById('asrBridgeDeletionConfirmations');
    var netGroup = remove.closest('.asr-unified-net-bridge-settings');
    var modePanel = remove.closest('.asr-net-mode-settings');
    var table = netGroup.parentNode;
    remove.disabled = true;
    remove.click();
    check(remove.isConnected && deletion.value==='[]', 'Disabled Net removal changed the form.');
    remove.disabled = false;
    window.__decline = 'Remove';
    remove.click();
    check(remove.isConnected && deletion.value==='[]', 'Cancelled Net removal changed the form.');
    window.__decline = '';
    remove.click();
    check(!document.querySelector('.asr-unified-net-bridge-settings'), 'Empty Net group remains after removal.');
    check(document.querySelector('[data-saved-bridge-id="standard_fixture"]'), 'Net removal removed Standard bridge.');
    check(new FormData(document.querySelector('form')).getAll('bridgeId[]').join(',')==='standard_fixture', 'Removed DMR fields still submit.');
    var confirmed = JSON.parse(deletion.value);
    check(confirmed.length===1 && confirmed[0].bridgeId==='dmr_tgif_net' && confirmed[0].creationId==='a'.repeat(32)
        && confirmed[0].manifestDigest==='b'.repeat(64) && confirmed[0].deletionToken==='c'.repeat(64) && confirmed[0].owned===true,
        'Net removal lost exact ownership confirmation.');
    check(window.__confirmations.some(function(message){return message.includes('Dedicated DMR services') && message.includes('Other bridges');}), 'Removal did not disclose scope.');
    check(window.__wouldWarn(), 'Unsaved Net removal lost navigation protection.');
    // A real submit button must emit a native submit event, even though the
    // separate wizard ESSID is blank and required. Never send a live POST here.
    var settingsForm = document.querySelector('form');
    var essid = document.querySelector('[data-net-tgif-essid]');
    check(essid.required && !essid.validity.valid, 'Fixture lost the real required ESSID constraint.');
    check(essid.form !== settingsForm, 'Hidden wizard input still belongs to Settings.');
    var saveEvents = 0;
    var captureSave = function(event) { event.preventDefault(); saveEvents++; };
    settingsForm.addEventListener('submit', captureSave, true);
    document.querySelector('[data-test-save]').click();
    check(saveEvents === 1, 'Save All Bridge Changes was blocked by the closed wizard.');
    essid.value = '100';
    check(!essid.validity.valid, 'Fixture lost ESSID range constraint.');
    document.querySelector('[data-test-save]').click();
    check(saveEvents === 2, 'Invalid wizard value blocked unrelated Settings save.');
    essid.value = '';
    settingsForm.removeEventListener('submit', captureSave, true);

    // Restore the exact original controls to model discarding the unsaved deletion.
    netGroup.appendChild(modePanel); table.appendChild(netGroup);
    deletion.value = '[]';
    check(!window.__wouldWarn(), 'Discarded deletion remained dirty.');
    if (${beacon}) {
      var beaconKey = document.querySelector('[data-bridge-setup-beacon-key]');
      var updateKey = document.querySelector('[data-beacon-update-key]');
      var checkStatus = document.querySelector('[data-beacon-lifecycle="check"]');
      var update = document.querySelector('[data-beacon-lifecycle="update"]');
      var lifecycleOutput = document.querySelector('[data-beacon-lifecycle-result]');
      updateKey.value = 'synthetic-update-fixture';
      checkStatus.click();
      await settle();
      check(lifecycleOutput.textContent.includes('1.1.6') && lifecycleOutput.textContent.includes('1.1.8') && lifecycleOutput.textContent.includes('Adopted external runtime'), 'Readiness details missing.');
      check(window.__requests.filter(function(item) {return item.action === 'beacon-lifecycle';}).every(function(item) {return !new URLSearchParams(item.body).has('setupBeaconLinkKey');}), 'Readiness preview leaked key.');
      update.click();
      await settle();
      check(lifecycleOutput.textContent.includes('unavailable on this host'), 'Unqualified update was not blocked.');
      check(window.__requests.filter(function(item) {return item.action === 'beacon-lifecycle';}).every(function(item) {return new URLSearchParams(item.body).get('beaconOperation') === 'preview';}), 'Unqualified update dispatched.');

      window.__beaconUpdateAllowed = true;
      window.__decline = 'Update Beacon using the official';
      update.click();
      await settle();
      check(window.__requests.filter(function(r){return r.action==='beacon-lifecycle' && new URLSearchParams(r.body).get('beaconOperation')==='update';}).length===0,'Update proceeded despite denial.');
      window.__decline = '';
      update.click();
      await settle();
      var updateRequest = window.__requests.find(function(r){return r.action==='beacon-lifecycle' && new URLSearchParams(r.body).get('beaconOperation')==='update';});
      check(!!updateRequest,'Approved update was not submitted.');
      var updateBody = new URLSearchParams(updateRequest.body);
      check(updateBody.get('setupBeaconLinkKey')==='synthetic-update-fixture' && updateBody.get('setupBeaconDownloadApproved')==='1' && updateBody.get('setupBeaconRestartApproved')==='0' && updateBody.get('setupPlanDigest')==='c'.repeat(64),'Update approval or request payload wrong.');
      check(updateKey.value==='' && lifecycleOutput.textContent.includes('update verified'),'Update result or credential clearing incorrect.');

      beaconKey.value = 'synthetic-browser-fixture';
      preview.click();
      await settle();
      var plan = window.__requests.find(function(item) { return item.action === 'beacon-plan'; });
      check(plan && !new URLSearchParams(plan.body).has('setupBeaconLinkKey'), 'Beacon preview sent the install-only key.');
      check(!install.hidden && !install.disabled, 'Beacon preview did not enable Install Bridge.');
      check(output.textContent.includes('1977') && output.textContent.includes('34001') && output.textContent.includes('4569'), 'Beacon plan details missing.');
      beaconKey.value = '';
      install.click();
      await settle();
      check(!window.__requests.some(function(item) { return item.action === 'beacon-install'; }), 'Beacon install dispatched without key.');
      beaconKey.value = 'synthetic-browser-fixture';
      beaconKey.dispatchEvent(new Event('input', {bubbles:true}));
      check(!window.__wouldWarn(),'Install-only key triggers browser navigation warning.');
      preview.click();
      await settle();
      window.__decline = 'Download';
      install.click();
      await settle();
      check(!window.__requests.some(function(item) { return item.action === 'beacon-install'; }), 'Beacon ignored download denial.');
      window.__decline = 'Restart Asterisk';
      install.click();
      await settle();
      check(!window.__requests.some(function(item) { return item.action === 'beacon-install'; }), 'Beacon ignored restart denial.');
      window.__decline = '';
      install.click();
      await settle();
      var request = window.__requests.find(function(item) { return item.action === 'beacon-install'; });
      check(request, 'Beacon install did not dispatch.');
      var body = new URLSearchParams(request.body);
      check(body.get('setupBeaconLinkKey') === 'synthetic-browser-fixture' && body.get('setupPlanDigest') === 'b'.repeat(64), 'Beacon install fields missing.');
      check(body.get('setupBeaconRestartApproved') === '1' && body.get('setupBeaconDownloadApproved') === '1', 'Beacon approvals missing.');
      check(output.getAttribute('role') === 'alert' && output.textContent.includes('simulated Beacon installation failure'), 'Beacon failure not displayed.');
      check(beaconKey.value === '', 'Failed install retained key.');
      document.querySelector('[data-bridge-setup-cancel]').click();
      check(beaconKey.value === '', 'Beacon cancel did not clear key.');
      document.querySelector('[data-bridge-setup-panel]').hidden = false;
      beaconKey.value = 'synthetic-browser-fixture';
      window.__beaconSuccess = true;
      window.__beaconTwoStage = true;
      preview.click();
      await settle();
      window.__decline = ${autoActivate} ? '' : 'Restart Asterisk';
      var beforeStages = window.__requests.length;
      install.click();
      await settle();
      var stageRequests = window.__requests.slice(beforeStages);
      check(stageRequests.map(function(r){return r.action;}).join(',') === (${autoActivate}?'beacon-install,beacon-plan,beacon-install':'beacon-install,beacon-plan'), 'Unexpected automatic stage sequence.');
      check(!new URLSearchParams(stageRequests[1].body).has('setupBeaconLinkKey'), 'Post-install preview sent key.');
      if(!${autoActivate}) {
      check(beaconKey.value === '' && window.__setupReloads===0 && !install.disabled && output.textContent.includes('activation deferred'), 'Declined activation lost resume or falsely completed.');
      window.__decline = '';
      // Simulate a browser autofill during the resumed activation.
      beaconKey.value = 'synthetic-autofilled-fixture';
      install.click();
      await settle();
      }
      var activations = window.__requests.filter(function(r){return r.action==='beacon-install';});
      var activation = new URLSearchParams(activations[activations.length-1].body);
      check(!activation.has('setupBeaconLinkKey') && activation.get('setupPlanDigest')==='d'.repeat(64) && activation.get('setupBeaconRestartApproved')==='1' && activation.get('setupBeaconDownloadApproved')==='0', 'Activation retained key, stale plan, or wrong approvals.');
      check(beaconKey.value === '', 'Successful install retained key.');
      check(!!output.querySelector('[data-bridge-reload-settings]'), 'Successful install omitted reload control.');
      check(install.disabled && preview.disabled && window.__setupReloads===1, 'Successful install did not refresh or left stale provisioning controls enabled.');
      check(!window.__wouldWarn(),'Completed Beacon installation triggers a browser navigation warning.');
      document.querySelector('[name="bridgeTitle[]"]').value='Unsaved';
      check(window.__wouldWarn(),'Unrelated unsaved Settings edit lost navigation protection.');
      document.querySelector('[name="bridgeTitle[]"]').value='Existing bridge';
      var staleSubmit = new Event('submit', {bubbles:true,cancelable:true});
      check(!document.querySelector('form').dispatchEvent(staleSubmit), 'Stale Settings form was not blocked after successful install.');

      document.getElementById('result').textContent = 'PASS';
      return;
    }
    preview.click();
    await settle();
    check(window.__requests.some(function(item) { return item.action === 'dmr-plan'; }), 'Check Setup did not dispatch dmr-plan.');
    check(!install.hidden && !install.disabled, 'Validated plan did not enable Install Bridge.');
    key.value = 'browser-test-key';
    key.dispatchEvent(new Event('input', {bubbles:true}));
    check(!install.hidden && !install.disabled, 'Entering the install-only key invalidated the plan.');
    var states = [];
    new MutationObserver(function() { states.push(output.getAttribute('data-state')); }).observe(output, {attributes:true, attributeFilter:['data-state']});
    install.click();
    await settle();
    var request = window.__requests.find(function(item) { return item.action === 'dmr-install'; });
    check(states.indexOf('running') !== -1 && output.getAttribute('data-state') === 'failed', 'Install status did not go from running to failed.');
    check(request, 'Install Bridge did not dispatch dmr-install.');
    check(new URLSearchParams(request.body).get('setupTgifPassword') === 'browser-test-key', 'dmr-install omitted the hotspot key.');
    check(window.__requests.some(function(item) { return item.action === 'dmr-diagnose'; }), 'Failed install did not collect read-only runtime diagnostics.');
    check(output.getAttribute('role') === 'alert' && output.textContent.indexOf('simulated privileged helper failure') !== -1, 'Backend failure was not displayed as a persistent alert.');
    check(output.textContent.indexOf('missing runtime files') !== -1, 'Runtime failure classification was not displayed.');
    window.__dmrSuccess = true;
    preview.click();
    await settle();
    key.value = 'browser-test-key';
    install.click();
    await settle();
    check(window.__setupReloads===1 && key.value==='' && preview.disabled && install.disabled, 'DMR successful provisioning did not refresh Settings.');
    check(output.getAttribute('data-state') === 'success', 'Successful install status was not marked success.');
    var saved = JSON.parse(window.sessionStorage.getItem('asrBridgeInstallResult') || 'null');
    check(saved && saved.label === 'DMR' && saved.node !== 'undefined', 'Install result was not kept for the reloaded page.');
    check(!document.querySelector('form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})), 'DMR stale form submitted.');
    document.getElementById('result').textContent = 'PASS';
  } catch (error) {
    document.getElementById('result').textContent = 'FAIL: ' + (error && error.message ? error.message : String(error));
  }
})();
</script></body></html>`

const temporary = await mkdtemp(join(tmpdir(), 'asr-browser-install-'))
try {
  const fixture = join(temporary, 'fixture.html')
  await writeFile(fixture, html, { mode: 0o600 })
  const run = spawnSync(process.env.ASR_CHROME_BIN || '/usr/bin/google-chrome', [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-network',
    '--user-data-dir='+join(temporary,'chrome-profile'), '--virtual-time-budget=2000', '--dump-dom', `file://${fixture}`,
  ], { encoding: 'utf8', timeout: 45000 })
  if (run.error) throw run.error
  if (run.status !== 0) throw new Error(run.stderr.trim() || `Chrome exited ${run.status}`)
  const result = run.stdout.match(/<pre id="result">([^<]+)<\/pre>/)?.[1] || 'missing result'
  if (result !== 'PASS') throw new Error(result)
  console.log((beacon ? 'Beacon' : 'Standard DMR') + ' Install Bridge browser self-test '+compat+': PASS')
} finally {
  await rm(temporary, { recursive: true, force: true })
}

// Exercise the local-image Zello setup path in every supported Settings controller.
if (!process.argv.some(arg => arg.startsWith("--compat="))) await import("./asr-zello-browser-self-test.mjs")
