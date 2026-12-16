#!/usr/bin/env node
// Execute each real Settings controller in Chrome with synthetic API responses.
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
const root = resolve(import.meta.dirname, '..')
const modern = await readFile(join(root,'public/js/asr-settings-modern.js'),'utf8')
const dirtyGuard = modern.match(/^  function dirtyState\(\) \{[\s\S]*?^  \}/m)?.[0]
if (!dirtyGuard) throw Error('Missing actual Settings dirty guard')
const temp = await mkdtemp(join(tmpdir(), 'asr-zello-browser-'))
try {
  for (const version of ['1.02','1.03','1.04','1.05','1.06','1.07','1.08','1.09','1.10','1.11','1.12']) {
    const source = await readFile(join(root,'compat/allscan-v'+version,'asr-settings/settings-controller.php'),'utf8')
    if (!source.includes('data-bridge-setup-zello-username type="text" maxlength="80" autocomplete="off"') ||
        !source.includes('Use the dedicated Zello bridge account admitted to this channel.'))
      throw new Error('Unsafe Zello username autofill or missing account guidance '+version)
    const match = source.match(/<script>\s*(\(function \(\) \{[\s\S]*?\}\)\(\);)\s*<\/script>/)
    if (!match) throw new Error('Missing controller '+version)
    const controller=match[1].replace('window.location.replace(refreshUrl.href); // bridge setup refresh (GET, never replay a previous POST)','window.setupReloads++;').replace(/'<\?php[\s\S]*?\?>'/g,"'ROLLBACK'").replace(/<\?php[\s\S]*?\?>/g,'"N0CALL"').replace(
      /if\(form\) form.dispatchEvent\(new Event\('asr:settings-discard-confirmed'\)\);\s*window.location.reload\(\);/,
      "if(form) form.dispatchEvent(new Event('asr:settings-discard-confirmed')); window.removalReloads++;")
    const html=`<!doctype html><html><body>
<form class="asr-reimagined-settings-form" data-max-bridges="16">
<input name="settingsSaveCsrf" value="fixture-csrf">
<input name="fixtureSetting" value="original">
<div class="asr-bridge-panel-body">
<button type="button" data-zello-retire-preview>Check Removal</button>
<button type="button" data-zello-retire-apply hidden disabled>Remove Zello Bridge</button>
<pre data-zello-retire-output hidden></pre>
</div><div data-bridge-setup-panel>
<select data-bridge-setup-mode><option value="zello" selected>Zello</option></select>
<select data-bridge-setup-path><option value="standard" selected>Standard</option></select>
<input data-bridge-setup-id value="zello">
<input data-bridge-setup-title value="Zello">
<input data-bridge-setup-node value="">
<label><input data-bridge-setup-zello-username value="fixture" autocomplete="off"><small>Use the dedicated Zello bridge account admitted to this channel.</small></label>
<input data-bridge-setup-zello-channel value="fixture">
<input data-bridge-setup-zello-issuer value="fixture">
<input data-bridge-setup-zello-ws-endpoint value="wss://zello.io/ws">
<input type="password" data-bridge-setup-zello-password value="">
<textarea data-bridge-setup-zello-private-key></textarea>
<button type="button" data-bridge-setup-preview>Check Setup</button>
<button type="button" data-bridge-setup-install disabled hidden>Install Bridge</button>
<button type="button" data-bridge-setup-cancel>Cancel</button>
<div data-bridge-setup-output hidden></div></div></form>
<pre id="result">RUNNING</pre>
<script>
let confirmations=[]; window.confirm=message=>{confirmations.push(String(message));return true;};
let requests=[], rejectInstall=true, blocked=false, rejectRemoval=false, acceptRemoval=false; window.removalReloads=0; window.setupReloads=0; window.alert=()=>{};
window.fetch=(url,options)=>{
 const body=new URLSearchParams(options.body), action=body.get('asrAction');
 requests.push({action,body});
 const result=action==='zello-retire-plan'
   ? (rejectRemoval ? {ok:false,error:'Ownership changed'} : {ok:true,result:{bridgeId:'zello',bridgeNode:1001,digest:'b'.repeat(64)}})
   : action==='zello-retire'
   ? (acceptRemoval ? {ok:true,result:{retired:true,bridgeId:'zello'}} : {ok:false,error:'Administrator recovery required'})
   : action==='zello-plan'
   ? {ok:true,result:{digest:'a'.repeat(64),bridgeNode:1001,activationBlocked:blocked,runtime:{contract:'external-isolated-v1',source:'local fixture',version:'fixture',path:'local',dependencies:['Docker','nftables']},ports:{usrp_rx:63620,usrp_tx:63621}}}
   : rejectInstall ? {ok:false,error:'Isolated Zello setup failed. auth_not_authorized'}
   : {ok:true,result:{bridgeNode:1001,provisioningVerified:true,liveAudioVerified:false}};
 return Promise.resolve({ok:result.ok,json:()=>Promise.resolve(result)});
};
${controller}
(function(){var form=document.querySelector('.asr-reimagined-settings-form'); ${dirtyGuard}; dirtyState();})();
</script><script>
(async()=>{
 const find=s=>document.querySelector('[data-bridge-setup-'+s+']');
 const preview=find('preview'), install=find('install'), output=find('output'), username=find('zello-username'), password=find('zello-password'), key=find('zello-private-key'), channel=find('zello-channel');
 const settle=()=>new Promise(r=>setTimeout(r,50));
 const check=(v,msg)=>{if(!v)throw Error(msg)};
 try{
   check(username.getAttribute('autocomplete')==='off','Zello username may be replaced by browser login autofill');
   check(username.closest('label').textContent.includes('dedicated Zello bridge account'),'missing Zello account eligibility guidance');
   const samplePassword='  fixture+'+String.fromCharCode(34,92,38,37,36)+'= end  '; const sampleKey='-----BEGIN PRIVATE KEY-----'+String.fromCharCode(10)+'fixture+/='+String.fromCharCode(10)+'-----END PRIVATE KEY-----'; password.value=samplePassword; key.value=sampleKey;
   preview.click(); await settle();
   check(requests.at(-1).action==='zello-plan','preview action');
   check(!requests.at(-1).body.has('setupZelloPassword')&&!requests.at(-1).body.has('setupZelloPrivateKey'),'preview leaked install-only fields');
   check(!install.disabled&&!install.hidden,'valid local image plan did not enable install');
   check(output.textContent.includes('Locally supplied isolated Zello images')&&output.textContent.includes('nftables'),'missing prerequisites');
   channel.value='new fixture'; channel.dispatchEvent(new Event('input',{bubbles:true}));
   check(install.disabled,'changed channel did not invalidate plan');
   preview.click(); await settle();
   password.dispatchEvent(new Event('input',{bubbles:true})); key.dispatchEvent(new Event('input',{bubbles:true}));
   check(!install.disabled,'install-only input invalidated plan');
   install.click(); await settle();
   const request=requests.at(-1);
   check(confirmations.at(-1).includes('Zello account "fixture"'),'install confirmation omitted Zello identity');
   check(request.action==='zello-install'&&request.body.get('setupPlanDigest')==='a'.repeat(64),'missing install digest');
   check(request.body.get('setupZelloPassword')===samplePassword&&request.body.get('setupZelloPrivateKey')===sampleKey,'incorrect install-only fields');
   check(output.getAttribute('role')==='alert'&&output.textContent.includes('auth_not_authorized'),'failure not shown');
   blocked=true; preview.click(); await settle();
   check(install.disabled&&output.textContent.includes('Installation is disabled'),'blocked plan enabled installation');
   blocked=false; preview.click(); await settle();
   const setting=document.querySelector('[name="fixtureSetting"]');
   setting.value='unsaved'; setting.dispatchEvent(new Event('input',{bubbles:true}));
   const previousCount=requests.length;
   install.click(); await settle();
   check(requests.length===previousCount&&setting.value==='unsaved','install discarded unrelated changes or dispatched dirty form');
   setting.value='original'; setting.dispatchEvent(new Event('input',{bubbles:true}));
   rejectInstall=false; install.click(); await settle();
   check(output.textContent.includes('committed successfully')&&output.textContent.includes('still pending'),'missing provisioning-only qualification');
   check(!password.value&&!key.value,'successful setup did not clear fields');
   check(window.setupReloads===1&&install.disabled&&preview.disabled,'successful setup did not refresh or retained stale controls');
   setting.value='changed during refresh'; setting.dispatchEvent(new Event('input',{bubbles:true}));
   window.confirm=()=>false;
   const staleSubmit=new Event('submit',{bubbles:true,cancelable:true});
   check(!document.querySelector('form').dispatchEvent(staleSubmit),'stale form could submit');
   check(window.setupReloads===1&&setting.value==='changed during refresh','declined refresh discarded unsaved setting');
   const dirtyAfterBlocked=new Event('beforeunload',{cancelable:true}); window.dispatchEvent(dirtyAfterBlocked);
   check(dirtyAfterBlocked.defaultPrevented,'blocked save cleared dirty warning');
   window.confirm=()=>true;
   output.querySelector('[data-bridge-reload-settings]').click();
   check(window.setupReloads===2,'confirmed refresh did not reload');
   const removePreview=document.querySelector('[data-zello-retire-preview]'), remove=document.querySelector('[data-zello-retire-apply]'), removeOutput=document.querySelector('[data-zello-retire-output]');
   check(remove.hidden&&remove.disabled,'removal enabled without preview');
   removePreview.click(); await settle();
   check(!remove.hidden&&!remove.disabled&&removeOutput.textContent.includes('restarts Asterisk'),'missing removal preview');
   check(requests.at(-1).action==='zello-retire-plan'&&!requests.at(-1).body.has('setupZelloPassword'),'removal preview request');
   window.confirm=()=>false;
   const dirty=()=>{const e=new Event('beforeunload',{cancelable:true}); window.dispatchEvent(e); return e.defaultPrevented;};
   setting.value += ' edit'; setting.dispatchEvent(new Event('change',{bubbles:true}));
   check(dirty(),'ordinary settings changes must warn');
   channel.value='independent wizard change'; channel.dispatchEvent(new Event('change',{bubbles:true}));
   const count=requests.length; remove.click(); await settle();
   check(requests.length===count,'cancelled removal sent request');
   check(dirty()&&window.removalReloads===0,'cancelled removal cleared warning');
   window.confirm=()=>true; remove.click(); await settle();
   check(requests.at(-1).action==='zello-retire'&&requests.at(-1).body.get('setupPlanDigest')==='b'.repeat(64)&&requests.at(-1).body.get('confirmation')==='REMOVE ZELLO','removal binding');
   check(remove.hidden&&remove.disabled&&removeOutput.textContent.includes('Administrator recovery'),'failed removal did not invalidate preview');
   check(dirty()&&window.removalReloads===0,'failed removal cleared warning');
   rejectRemoval=true; removePreview.click(); await settle();
   check(remove.hidden&&remove.disabled&&removeOutput.textContent.includes('Ownership changed'),'invalid removal preview enabled apply');
   rejectRemoval=false; acceptRemoval=true; removePreview.click(); await settle();
   remove.click(); await settle();
   check(window.removalReloads===1&&removeOutput.textContent.includes('removed successfully'),'verified removal did not request reload');
   check(!dirty(),'verified removal caused redundant unsaved changes warning');
   channel.value='another wizard change'; channel.dispatchEvent(new Event('change',{bubbles:true}));
   check(!dirty(),'Independent setup changes caused redundant Settings warning');
   setting.value += ' edit'; setting.dispatchEvent(new Event('change',{bubbles:true}));
   check(dirty(),'ordinary dirty warning not restored for later changes');
   document.getElementById('result').textContent='PASS';
 }catch(e){document.getElementById('result').textContent='FAIL: '+e.message;}
})();
</script></body></html>`
    const fixture=join(temp,'fixture.html')
    await writeFile(fixture,html,{mode:0o600})
    const run=spawnSync(process.env.ASR_CHROME_BIN || '/usr/bin/google-chrome',['--headless=new','--no-sandbox','--disable-gpu','--disable-network','--user-data-dir='+join(temp,'profile-'+version),'--virtual-time-budget=2500','--dump-dom','file://'+fixture],{encoding:'utf8',timeout:45000})
    if(run.error)throw run.error
    const result=run.stdout?.match(/<pre id="result">([^<]+)<\/pre>/)?.[1]
    if(run.status!==0||result!=='PASS')throw Error(version+': '+(result||'browser failed'))
    console.log('Zello Settings Chrome flow '+version+': PASS (synthetic backend)')
  }
} finally {await rm(temp,{recursive:true,force:true})}
