#!/usr/bin/env php
<?php
declare(strict_types=1);

$root = dirname(__DIR__);
$settingsDir = $root . '/compat/allscan-v1.02/asr-settings';
chdir($settingsDir);
define('ASR_SETTINGS_FUNCTIONS_ONLY', true);
$wwwroot = '/var/www/html';
$asdir = 'allscan';
$urlbase = '/allscan';
// The isolated controller test omits common.php; its URL migration helper
// is irrelevant to bridge setup but is called when a real config is present.
function asrRebaseLegacyWebPath($path, $defaultPath = '') {
    return (string) ($path ?: $defaultPath);
}
require $settingsDir . '/index.php';

$settingsSource = file_get_contents($settingsDir . '/settings-controller.php');
if(!is_string($settingsSource)
	|| !str_contains($settingsSource, 'str_ends_with((string)$asrAction, \'-install\')')
	|| !str_contains($settingsSource, "allscan-reimagined-friendly-names --once"))
	throw new RuntimeException('Guided provisioning does not reconcile private-node friendly names.');

function check(bool $condition, string $message): void {
	if(!$condition) throw new RuntimeException($message);
}

// Same-ASR rollback must retain the helper's distinct stock target, not ordinary duplicates.
$rollbackRows = [
    ['id'=>'20261214-134833','version'=>'1.0.0-beta.8.9','label'=>'Beta 8.9 — AllScan v1.07','backendVersion'=>'v1.07'],
    ['id'=>'20261214-134832','version'=>'1.0.0-beta.8.9','label'=>'Duplicate','backendVersion'=>'v1.07'],
    ['id'=>'20261214-134831','version'=>'1.0.0-beta.8.9','label'=>'No stock change'],
    ['id'=>'20261214-134830','version'=>'1.0.0-beta.8.9','label'=>'Invalid stock','backendVersion'=>'bad'],
    ['id'=>'20261214-134829','version'=>'1.0.0-beta.8.8.3','label'=>'Beta 8.8.3'],
];
$filtered = asrSettingsFilterRollbackCandidates(['current_version'=>'1.0.0-beta.8.9','backups'=>$rollbackRows], 'v1.0.0 Beta 8.9');
check(array_column($filtered, 'id') === ['20261214-134833','20261214-134829'], 'Settings hides the same-version stock rollback or allows duplicates.');
check(str_contains($filtered[0]['label'], 'AllScan v1.07'), 'Settings loses the stock rollback label.');

foreach(['v1.02', 'v1.03', 'v1.04', 'v1.05', 'v1.06', 'v1.07', 'v1.08', 'v1.09', 'v1.10', 'v1.14'] as $compatVersion) {
	$controllerSource = file_get_contents($root . '/compat/allscan-' . $compatVersion . '/asr-settings/settings-controller.php');
	check(is_string($controllerSource), "Unable to read $compatVersion Settings controller.");
	// A DMR Net Bridge has its own suggested ID (never the Standard bridge's dmr_<network>) and no talkgroup question.
	check(str_contains($controllerSource, "'_' + dmrNetwork + (path === 'net' ? '_net' : '')"), "$compatVersion DMR Net Bridge ID can clash with a Standard bridge.");
	check(str_contains($controllerSource, 'function asrSettingsZelloUnavailable()')
		&& str_contains($controllerSource, "strpos((string)\$action, 'zello-') === 0 && asrSettingsZelloUnavailable()")
		&& str_contains($controllerSource, "<option value=\"zello\"<?php echo asrSettingsZelloUnavailable() ? ' disabled' : ''; ?>>"),
		"$compatVersion offers Zello on a Docker node, where the host cannot install it.");
	check(str_contains($controllerSource, "hidden = !isDigital || (mode === 'dmr' && path === 'net');"), "$compatVersion asks for a talkgroup on a DMR Net Bridge.");
	check(str_contains($controllerSource, "!(\$payload['bridgeRole'] === 'net' && \$payload['destination'] === 0)"), "$compatVersion requires a talkgroup for a DMR Net Bridge.");
	// Unified Net setup uses attribute-based input styling; implicit text inputs
	// render without the visible control styling in the actual Settings UI.
	// Wizard validation must not intercept ordinary bridge Settings submits.
	$wizardStart = strpos($controllerSource, '<div class="asr-bridge-setup-panel" data-bridge-setup-panel hidden>');
	$wizardEnd = strpos($controllerSource, '<p class="asr-settings-inline-note">After saving bridge changes', $wizardStart);
	check($wizardStart !== false && $wizardEnd !== false, "$compatVersion missing bridge setup wizard.");
	$wizard = substr($controllerSource, $wizardStart, $wizardEnd - $wizardStart);
	preg_match_all('/<(?:input|select|textarea|button)\b[^<>]*/', $wizard, $wizardControls);
	check(count($wizardControls[0]) > 40, "$compatVersion missing setup controls.");
	foreach($wizardControls[0] as $control) {
		check(str_contains($control, 'form="asrBridgeSetupControls"'), "$compatVersion wizard control can block Settings save.");
	}
	check(str_contains($controllerSource, '<form id="asrBridgeSetupControls" hidden></form>')
		&& str_contains($controllerSource, "setupControls.addEventListener('submit', function(event) { event.preventDefault(); })"),
		"$compatVersion missing independent wizard form guard.");
	$netStart = strpos($controllerSource, '<div class="asr-net-bridge-setup-fields"');
	$netEnd = strpos($controllerSource, 'data-bridge-setup-note>', $netStart);
	check($netStart !== false && $netEnd !== false, "$compatVersion Net setup markup is missing.");
	$netMarkup = substr($controllerSource, $netStart, $netEnd - $netStart);
	preg_match_all('/<input\s+[^<>]*/', $netMarkup, $netInputs);
	check(count($netInputs[0]) > 10, "$compatVersion Net setup inputs are missing.");
	foreach($netInputs[0] as $input) {
		check(preg_match('/\btype="/', $input) === 1, "$compatVersion Net setup input lacks explicit type: $input");
	}
	check(!str_contains($netMarkup, 'data-net-dmr-destination'), "$compatVersion Net DMR setup still requires a default talkgroup.");
	// Issue #194: missing/stale runtime client rosters must not block saves.
	$localJsonBlockStart = strpos($controllerSource, "if(\$rawClientSource === 'local_json')");
	$localJsonBlockEnd = strpos($controllerSource, "} elseif(\$rawClientSource === 'http_api')", $localJsonBlockStart);
	check($localJsonBlockStart !== false && $localJsonBlockEnd !== false, "$compatVersion local JSON validation missing.");
	$localJsonBlock = substr($controllerSource, $localJsonBlockStart, $localJsonBlockEnd - $localJsonBlockStart);
	check(str_contains($localJsonBlock, "strpos(\$rawClientUrl, '..')")
		&& !str_contains($localJsonBlock, 'is_file(')
		&& !str_contains($localJsonBlock, 'is_readable(')
		&& !str_contains($localJsonBlock, 'filemtime('),
		"$compatVersion runtime client-roster availability blocks settings saves or path security check was removed.");
	$adminCss = file_get_contents($root . '/compat/allscan-' . $compatVersion . '/css/asr-admin.css');
	check(is_string($adminCss)
		&& str_contains($adminCss, '.asr-net-bridge-setup-fields fieldset select { padding-right: 2.25rem; }')
		&& str_contains($adminCss, 'grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr));')
		&& str_contains($adminCss, '.asr-net-bridge-setup-fields fieldset input,'),
		"$compatVersion Net Bridge fields do not reserve enough width for complete select labels.");
	check(substr_count($adminCss, '{') === substr_count($adminCss, '}'),
		"$compatVersion admin stylesheet has unbalanced rule braces.");
	foreach(['updateRecoveryCheck' => 'asrUpdateRecoveryCheck', 'updateRecoveryStatus' => 'asrUpdateRecoveryStatus'] as $variable => $elementId) {
		$declaration = "var $variable = document.getElementById('$elementId');";
		check(substr_count($controllerSource, $declaration) === 1, "$compatVersion Settings does not declare $variable exactly once.");
		check(strpos($controllerSource, $declaration) < strpos($controllerSource, "if(updateRecoveryCheck)"), "$compatVersion Settings uses $variable before declaration.");
	}
	check(str_contains($controllerSource, "setupButton.addEventListener('click', function () {")
		&& str_contains($controllerSource, 'delete setupPanel.dataset.editingManagedDmr;')
		&& str_contains($controllerSource, 'updateSetupMode();'),
		"$compatVersion Settings does not initialize the selected bridge mode when the setup wizard opens.");

	check(str_contains($controllerSource, "'bridgePath' => strtolower(asrSettingsCleanText(\$_POST['setupBridgePath']")
		&& str_contains($controllerSource, 'data-bridge-setup-direct-dmr')
		&& str_contains($controllerSource, 'data-edit-direct-dmr')
		&& (str_contains($controllerSource, "setupPanel.dataset.editingManagedDmr='1'") || str_contains($controllerSource, "setupPanel.dataset.editingManagedDmr = '1'")),
		"$compatVersion Settings does not expose managed direct-DMR install/edit controls.");
}

// #130: the current manual hold wins over an older form, but never
// migrates across a changed doorway, protocol, or Net Bridge identity.
$holdBase = ['id'=>'ysf','mode'=>'ysf','node'=>'1002','cardType'=>'standard'];
$held = ['bridges'=>[array_merge($holdBase, ['manualDisconnect'=>true])]];
$oldForm = ['bridges'=>[array_merge($holdBase, ['manualDisconnect'=>false,'title'=>'Updated'])]];
$merged = asrSettingsPreserveManualHolds($oldForm, $held)['bridges'][0];
check($merged['manualDisconnect'] === true && $merged['title'] === 'Updated', 'Stale Settings form lost a newer manual hold.');
$released = ['bridges'=>[array_merge($holdBase, ['manualDisconnect'=>false])]];
check(asrSettingsPreserveManualHolds($held, $released)['bridges'][0]['manualDisconnect'] === false, 'Stale Settings form restored a cleared hold.');
foreach([['node'=>'1003'], ['mode'=>'dmr'], ['cardType'=>'ysf_net'], ['id'=>'other']] as $change) {
    $changed = ['bridges'=>[array_merge($holdBase, ['manualDisconnect'=>true], $change)]];
    check(!array_key_exists('manualDisconnect', asrSettingsPreserveManualHolds($changed, $held)['bridges'][0]), 'Manual hold moved to a different bridge identity.');
}
check(!array_key_exists('manualDisconnect', asrSettingsPreserveManualHolds($held, ['bridges'=>[]])['bridges'][0]), 'Deleted bridge hold was resurrected.');
foreach(['v1.02','v1.03','v1.04','v1.05','v1.06','v1.07','v1.08','v1.09','v1.10','v1.14'] as $compatVersion) {
    $controller = file_get_contents($root . '/compat/allscan-' . $compatVersion . '/asr-settings/settings-controller.php');
    check(str_contains($controller, 'asrSettingsPreserveManualHolds($config, $current)') && str_contains($controller, 'flock($lock, LOCK_EX | LOCK_NB)'), "$compatVersion missing synchronized Settings hold preservation.");
}

// #903: a stale Settings page posting a removed Net Bridge row gets a refresh message, not an ABInfo path prompt.
foreach(['v1.02','v1.03','v1.04','v1.05','v1.06','v1.07','v1.08','v1.09','v1.10','v1.14'] as $version) {
    $source = file_get_contents($root . '/compat/allscan-' . $version . '/asr-settings/settings-controller.php');
    check(str_contains($source, 'This Settings page is out of date. Refresh it and try again.') && strpos($source, 'This Settings page is out of date.') < strpos($source, 'needs an ABInfo path'), "$version missing stale-page message for removed Net Bridge rows (#903).");
}

// #342: a reordered save preserves only the latest same-instance qualification.
$standard = ['id'=>'m17_standard','node'=>'1005','mode'=>'m17','cardType'=>'standard','backendMode'=>'managed',
    'm17AudioQualified'=>true,'m17QualificationState'=>'qualified','m17QualificationEvidence'=>['inboundAudioEpoch'=>10,'outboundAudioEpoch'=>11]];
$net = array_replace($standard, ['id'=>'m17_net','node'=>'1999','cardType'=>'m17_net',
    'm17AudioQualified'=>false,'m17QualificationState'=>'qualifying','m17QualificationStartedEpoch'=>20]);
unset($net['m17QualificationEvidence']);
$current = ['node'=>'123456','bridges'=>[$standard,$net]];
$posted = ['node'=>'123456','bridges'=>[$net,$standard]];
$posted['bridges'][0]['m17AudioQualified'] = true;
$posted['bridges'][1]['m17AudioQualified'] = false;
$actual = asrSettingsPreserveM17Qualification($posted,$current)['bridges'];
check($actual === [$net,$standard] || ($actual[0] == $net && $actual[1] == $standard), 'Reorder changed independent M17 qualification.');
foreach(['m17Callsign'=>'N1TEST','m17UsrpRxPort'=>50001,'m17Module'=>'B','digitalToAslGainDb'=>3,'node'=>'1006','id'=>'new'] as $key=>$value) {
    $changed = ['node'=>'123456','bridges'=>[array_replace($standard,[$key=>$value])]];
    $result = asrSettingsPreserveM17Qualification($changed,$current)['bridges'][0];
    check($result['m17AudioQualified'] === false && $result['m17QualificationState'] === 'not_qualified' && !isset($result['m17QualificationEvidence']), "M17 qualification survived changed $key.");
}
foreach(['v1.02','v1.03','v1.04','v1.05','v1.06','v1.07','v1.08','v1.09','v1.10','v1.14'] as $version) {
    $source = file_get_contents($root . '/compat/allscan-' . $version . '/asr-settings/settings-controller.php');
    check(str_contains($source, '$config = asrSettingsPreserveM17Qualification($config, $current);'), "$version missing locked M17 qualification preservation.");
}

// Issue #136: verify the v1.05 bridge editor persists validated directional gains.
$gainController = file_get_contents($root . '/compat/allscan-v1.05/asr-settings/settings-controller.php');
check(is_string($gainController)
    && str_contains($gainController, 'name="bridgeGainInDb[]"')
    && str_contains($gainController, 'name="bridgeGainOutDb[]"')
    && str_contains($gainController, "'gainInDb' => (float)\$gainIn")
    && str_contains($gainController, "'gainOutDb' => (float)\$gainOut")
    && str_contains($gainController, '(float)$gainValue < -20')
    && str_contains($gainController, '(float)$gainValue > 12'),
    'Bridge gain fields are not saved with bounded validation.');
check(str_contains($gainController, "'dmrToAslGainDb', 'digitalToAslGainDb'")
    && str_contains($gainController, "'aslToDmrGainDb', 'aslToDigitalGainDb'")
    && str_contains($gainController, "'dmr' => ['dmrToAslGainDb', 'aslToDmrGainDb']")
    && str_contains($gainController, "'m17' => ['digitalToAslGainDb', 'aslToDigitalGainDb']")
    && str_contains($gainController, "'zello' => ['zelloToAslGainDb', 'aslToZelloGainDb']")
    && str_contains($gainController, "asrSettingsBridgeGainValue(\$existingGain, 'in')"),
    'Legacy bridge gain fallback or installer synchronization is missing.');

// Exercise the gain lookup itself, including installer changes made after
// an older generic gain value was saved by the dashboard.
$gainStart = strpos($gainController, 'function asrSettingsBridgeGainValue(');
$gainEnd = strpos($gainController, 'function asrSettingsBridgeRowsFromPost(', $gainStart);
check($gainStart !== false && $gainEnd !== false, 'Bridge gain helper missing.');
if (!function_exists('asrSettingsBridgeGainValue'))
    eval(substr($gainController, $gainStart, $gainEnd - $gainStart));

check(substr_count($settingsSource, '<option value="net_bridge">Net Bridge</option>') === 1,
	'Add Bridge does not expose exactly one unified Net Bridge choice.');

check(!str_contains($settingsSource, '<option value="net">Net Bridge</option>'),
	'Add Bridge still exposes per-mode Net Bridge installation.');
foreach(['dmr','ysf','p25','nxdn','m17'] as $mode)
	check(str_contains($settingsSource, "'{$mode}' =>") || str_contains($settingsSource, "'{$mode}'=>"), "Unified setup is missing $mode.");
check(!str_contains($settingsSource, 'm17.example.net'), 'Fake M17 host default remains in Settings.');
$helperSource = file_get_contents($root . '/scripts/asr-bridge-setup-helper.py');
check(is_string($helperSource) && str_contains($helperSource, '"net-bridge-plan"')
	&& str_contains($helperSource, 'allscan-reimagined-net-bridge-mode-control'),
	'Unified setup can bypass the constrained lifecycle controller.');
$savedPost = $_POST;
$_POST = [
	'setupNetModes' => ['dmr','ysf'], 'setupCallsign' => 'KE7WIL', 'setupDigitalId' => '3224939',
	'setupMainNode' => '641890', 'setupNetTgifEssid' => '2', 'setupTgifAuthMode' => 'secured',
	'setupNetYsfDestination' => '64189', 'setupNetYsfName' => 'US-KE7WIL-YSF',
	'setupNetYsfHost' => '127.0.0.1', 'setupNetYsfPort' => '42000',
];
$selectiveError = '';
$selectivePayload = asrSettingsNetBridgeSetupPayload(false, $selectiveError);
check($selectiveError === '' && array_keys($selectivePayload['modes']) === ['dmr','ysf'],
	'DMR/YSF-only Net Bridge setup did not ignore unselected mode fields.');
check(!array_key_exists('destination', $selectivePayload['modes']['dmr']), 'Net DMR setup still submits a default talkgroup.');
check(($selectivePayload['modes']['dmr']['hotspotEssid'] ?? '') === '2',
	'DMR Net Bridge setup did not preserve the selected TGIF hotspot ESSID.');
foreach(['', '0', '100'] as $invalidEssid) {
	$_POST['setupNetTgifEssid'] = $invalidEssid;
	asrSettingsNetBridgeSetupPayload(false, $selectiveError);
	check(str_contains($selectiveError, 'ESSID'), 'DMR Net Bridge accepted a missing or invalid TGIF hotspot ESSID.');
}
$_POST = $savedPost;
$reapplySource = file_get_contents($root . '/scripts/asr-reapply.sh');
check(is_string($reapplySource)
	&& str_contains($reapplySource, 'asr-bridge-setup-helper.py net-bridge-plan')
	&& str_contains($reapplySource, 'asr-bridge-setup-helper.py net-bridge-install'),
	'Web provisioning lacks constrained sudo access to the unified Net Bridge helper.');

$unified = [];
foreach(['dmr','ysf','p25','nxdn','m17'] as $mode)
	$unified[] = ['id'=>$mode . '_net', 'mode'=>$mode, 'node'=>'1999', 'cardType'=>$mode . '_net', 'title'=>strtoupper($mode) . ' Net Bridge'];
ob_start();
asrSettingsUnifiedNetBridgePanel($unified, 'dmr');
$unifiedHtml = (string)ob_get_clean();
check(substr_count($unifiedHtml, 'asr-unified-net-bridge-settings') === 1
	&& substr_count($unifiedHtml, 'class="asr-net-mode-settings"') === 5
	&& substr_count($unifiedHtml, 'asr-bridge-drag-handle') === 1
	&& substr_count($unifiedHtml, 'class="asr-bridge-delete" disabled') === 5,
	'Existing unified configuration did not render as one Settings bridge with five modes.');
$soleNet = ['id'=>'dmr_tgif_net','mode'=>'dmr','node'=>'1999','cardType'=>'dmr_net',
    'backendMode'=>'managed','managedNetControl'=>true,'title'=>'DMR Net Bridge'];
$netPreview = ['bridgeId'=>'dmr_tgif_net','owned'=>true,'creationId'=>str_repeat('a',32),
    'manifestDigest'=>str_repeat('b',64),'deletionToken'=>str_repeat('c',64),
    'resources'=>['Dedicated DMR services'],'willNotTouch'=>['Other bridges']];
$netLifecycle = ['available'=>true,'bridges'=>['dmr_tgif_net'=>$netPreview]];
ob_start();
asrSettingsUnifiedNetBridgePanel([$soleNet], 'dmr', [], [], $netLifecycle);
$soleHtml = (string)ob_get_clean();
check(str_contains($soleHtml, 'class="asr-bridge-delete">Remove DMR Net Bridge and Managed Resources'),
    'Sole owned DMR Net removal control missing.');
foreach([[[$soleNet],'ysf',$netLifecycle],[[$soleNet],'dmr',['available'=>false]],
        [[$soleNet,$unified[1]],'dmr',$netLifecycle]] as [$rows,$active,$ownership]) {
    ob_start(); asrSettingsUnifiedNetBridgePanel($rows,$active,[],[],$ownership);
    $html = (string)ob_get_clean();
    check(!str_contains($html,'class="asr-bridge-delete">'), 'Unsafe shared or unknown removal enabled.');
}
// The Net Bridge header Remove (top right) is the same Remove Net Bridge action, not the Zello opener.
check(substr_count($soleHtml, 'class="asr-net-remove-all asr-bridge-delete-style"') === 2
    && !str_contains($soleHtml, 'asr-bridge-open-removal'),
    'Net Bridge header Remove is not wired to Remove Net Bridge.');
$netConfirmation = json_encode([array_intersect_key($netPreview,array_flip(['bridgeId','creationId','manifestDigest','deletionToken','owned']))]);
$error = '';
check(asrSettingsValidateDeletionPlan([$soleNet],[],$netConfirmation,$netLifecycle,$error)['missingIds'] === ['dmr_tgif_net'],
    'Exact sole DMR deletion not accepted: '.$error);
check(asrSettingsValidateDeletionPlan([$soleNet,$unified[1]],[$unified[1]],$netConfirmation,$netLifecycle,$error) === null,
    'Shared mode retirement incorrectly accepted.');
check(asrSettingsValidateDeletionPlan([$soleNet],[$unified[1]],$netConfirmation,$netLifecycle,$error) === null,
    'Replacing active shared transport in one save accepted.');
check(asrSettingsValidateDeletionPlan([$soleNet],[],$netConfirmation,['available'=>true,'bridges'=>[]],$error) === null,
    'Unowned Net removal accepted.');
// Issue 864: six DMR network Net rows on shared node 1999 (a real 641893 layout).
$multiNames = ['dmrplus'=>'DMR+ / IPSC2','systemx'=>'System X (FreeSTAR)','amcomm'=>'AmComm','vkdmr'=>'VKDMR','custom'=>'Custom DMR Network','freedmr'=>'FreeDMR'];
$multiRows = []; $multiPreviews = []; $multiConfirm = [];
foreach($multiNames as $network => $title) {
    $mid = 'dmr_' . $network . '_net';
    $multiRows[] = ['id'=>$mid,'mode'=>'dmr','cardType'=>'dmr_net','node'=>'1999','dmrNetwork'=>$network,
        'backendMode'=>'managed','managedNetControl'=>true,'title'=>$title . ' Net Bridge'];
    $multiPreviews[$mid] = ['bridgeId'=>$mid,'owned'=>true,'creationId'=>str_repeat('a',32),'manifestDigest'=>str_repeat('b',64),
        'deletionToken'=>str_repeat('c',64),'resources'=>['Dedicated DMR services'],'willNotTouch'=>['Other bridges']];
    $multiConfirm[$mid] = ['bridgeId'=>$mid,'creationId'=>str_repeat('a',32),'manifestDigest'=>str_repeat('b',64),'deletionToken'=>str_repeat('c',64),'owned'=>true];
}
$multiLifecycle = ['available'=>true,'bridges'=>$multiPreviews];
$standardRow = ['id'=>'dmr_tgif','mode'=>'dmr','cardType'=>'standard','node'=>'1001','title'=>'TGIF'];
ob_start(); asrSettingsUnifiedNetBridgePanel($multiRows, 'dmr', [], [], $multiLifecycle);
$multiHtml = (string)ob_get_clean();
foreach(array_keys($multiPreviews) as $mid)
    check(str_contains($multiHtml, 'data-saved-bridge-id="' . $mid . '"'), "Net row $mid is not drawn, so Save would treat it as removed.");
check(substr_count($multiHtml, 'class="asr-bridge-delete">Remove') === 6, 'Each owned DMR Net row needs its own Remove button.');
$all = array_merge([$standardRow], $multiRows);
$confirmAll = json_encode(array_values($multiConfirm));
$plan = asrSettingsValidateDeletionPlan($all, [$standardRow], $confirmAll, $multiLifecycle, $error);
check(is_array($plan) && count($plan['queue']) === 6, 'Removing all six DMR Net rows at once was refused: ' . $error);
$two = asrSettingsValidateDeletionPlan($all, array_merge([$standardRow], array_slice($multiRows, 2)),
    json_encode([$multiConfirm['dmr_dmrplus_net'],$multiConfirm['dmr_systemx_net']]), $multiLifecycle, $error);
check(is_array($two) && $two['missingIds'] === ['dmr_dmrplus_net','dmr_systemx_net'], 'Removing two Net rows was refused: ' . $error);
// A saved row absent from the post with no confirmation is never silently removed; the message names it.
check(asrSettingsValidateDeletionPlan($all, [$standardRow], '[]', $multiLifecycle, $error) === null
    && str_contains($error, 'FreeDMR Net Bridge') && str_contains($error, 'nothing was saved'), 'Unposted Net rows must be refused by name: ' . $error);
check(asrSettingsValidateDeletionPlan($all, array_merge([$standardRow], array_slice($multiRows, 1)),
    json_encode([$multiConfirm['dmr_systemx_net']]), $multiLifecycle, $error) === null, 'A confirmation for the wrong row was accepted.');
// Issue 902: YSF, P25, NXDN and M17 Net rows stay while DMR networks are removed.
$ysfRow = ['id'=>'ysf_net','mode'=>'ysf','cardType'=>'ysf_net','node'=>'1999','title'=>'YSF Net Bridge'];
$withYsf = array_merge($all, [$ysfRow]);
check(is_array(asrSettingsValidateDeletionPlan($withYsf, array_merge([$standardRow,$ysfRow], array_slice($multiRows, 1)),
    json_encode([$multiConfirm['dmr_dmrplus_net']]), $multiLifecycle, $error, 'custom')),
    'Removing an inactive DMR network beside a YSF Net row was refused: ' . $error);
check(asrSettingsValidateDeletionPlan($withYsf, array_merge([$standardRow,$ysfRow], array_slice($multiRows, 0, 4), array_slice($multiRows, 5)),
    json_encode([$multiConfirm['dmr_custom_net']]), $multiLifecycle, $error, 'custom') === null
    && str_contains($error, 'Switch the Net Bridge to another network first'),
    'Removing the active DMR network while others remain must ask to switch first: ' . $error);
check(asrSettingsNetActiveRemovalProblem($multiRows, [], $multiRows[4], 'custom') === ''
    && asrSettingsNetActiveRemovalProblem($multiRows, [$ysfRow], $multiRows[4], 'custom') !== ''
    && asrSettingsNetActiveRemovalProblem($multiRows, [$ysfRow], $multiRows[0], 'custom') === '',
    'The active DMR network may only go with the last Net row of any mode.');
ob_start(); asrSettingsUnifiedNetBridgePanel(array_merge($multiRows, [$ysfRow]), 'dmr', [], [], $multiLifecycle, 'custom');
$ysfHtml = (string)ob_get_clean();
check(substr_count($ysfHtml, 'class="asr-bridge-delete">Remove') === 5 && str_contains($ysfHtml, 'Switch to another network first.'),
    'With YSF on the Net Bridge, every inactive DMR network must be removable and the active one must say to switch first.');
$ysfOnly = asrSettingsValidateDeletionPlan([$standardRow,$ysfRow], [$standardRow], '[{"bridgeId":"ysf_net","owned":false}]',
    ['available'=>true,'bridges'=>['ysf_net'=>['bridgeId'=>'ysf_net','owned'=>true,'creationId'=>str_repeat('a',32),'manifestDigest'=>str_repeat('b',64),'deletionToken'=>str_repeat('c',64)]]], $error);
check($ysfOnly === null && str_contains($error, 'YSF, P25, NXDN and M17'), 'YSF Net removal must stay refused in plain words: ' . $error);
check(asrSettingsValidateDeletionPlan($all, [$standardRow], $confirmAll, ['available'=>true,'bridges'=>array_diff_key($multiPreviews,['dmr_vkdmr_net'=>1])], $error) === null
    && str_contains($error, 'VKDMR'), 'An unowned Net row was not refused by name: ' . $error);
$ordered = asrSettingsOrderDeletionQueue(array_map(static fn($r) => ['bridgeId'=>$r['id']], $multiRows), $all, 'custom');
check(end($ordered)['bridgeId'] === 'dmr_custom_net' && count($ordered) === 6, 'The active Net network must be queued last.');
// Issue 866: renumbering saved bridges from Settings.
$renumberBefore = [
    ['id'=>'ysf_1002','mode'=>'ysf','cardType'=>'standard','node'=>'1002','title'=>'YSF'],
    ['id'=>'dmr_freedmr','mode'=>'dmr','cardType'=>'standard','node'=>'1007','title'=>'FreeDMR'],
    ['id'=>'dstar_1006','mode'=>'dstar','cardType'=>'standard','node'=>'1006','title'=>'D-Star'],
    ['id'=>'zello','mode'=>'zello','cardType'=>'standard','node'=>'1010','title'=>'Zello'],
    ['id'=>'beacon','mode'=>'beacon','cardType'=>'standard','node'=>'1977','title'=>'Beacon'],
    ['id'=>'dmr_net','mode'=>'dmr','cardType'=>'dmr_net','node'=>'1999','title'=>'DMR Net'],
];
$renumberAfter = static function(array $changes) use ($renumberBefore) {
    return array_map(static function($row) use ($changes) { if(isset($changes[$row['id']])) $row['node'] = $changes[$row['id']]; return $row; }, $renumberBefore);
};
check(asrSettingsRenumberMoves($renumberBefore, $renumberBefore, $error) === [], 'Unchanged numbers must not renumber.');
check(asrSettingsRenumberMoves($renumberBefore, $renumberAfter(['ysf_1002'=>'1008','dmr_freedmr'=>'1002']), $error)
    === ['ysf_1002'=>'1008','dmr_freedmr'=>'1002'], 'Renumber moves were not detected: ' . $error);
check(asrSettingsRenumberMoves($renumberBefore, $renumberAfter(['dstar_1006'=>'1012']), $error) === ['dstar_1006'=>'1012'], 'D-Star renumber was refused: ' . $error);
foreach([['zello','Zello'],['beacon','Beacon'],['dmr_net','1999']] as [$rid, $needle]) {
    check(asrSettingsRenumberMoves($renumberBefore, $renumberAfter([$rid=>'1020']), $error) === null
        && str_contains($error, $needle) && str_contains($error, 'Nothing was saved'), "Renumber of $rid was not refused plainly: $error");
}
check(str_contains($settingsSource, "closest('.asr-bridge-settings-row, .asr-net-mode-settings-row')")
    && str_contains($settingsSource, "if(group && !group.querySelector('.asr-net-mode-settings-row')) group.remove()"),
    'Unified mode removal does not remove the empty Settings group.');
check(str_contains($settingsSource, "function orderRows()")
	&& str_contains($settingsSource, "closest('.asr-bridge-order-item')")
	&& str_contains($settingsSource, '$lastNetBridgeIndex'),
	'Unified Net Bridge ordering is not wired into the shared drag controls.');
check(str_contains($settingsSource, 'TGIF device DMR ID/ESSID:')
	&& str_contains($settingsSource, 'TGIFSTG1')
	&& str_contains($settingsSource, 'short hexadecimal Token ID'),
	'DMR security guidance does not distinguish the exact device ID and full TGIF secret.');
check(str_contains($settingsSource, 'data-net-bridge-reset-button')
	&& str_contains($settingsSource, "'net-bridge-reset'")
	&& str_contains($settingsSource, 'Other bridges and saved settings will not be changed.'),
	'Settings does not expose the confirmed, isolated Net Bridge runtime reset.');

$ysfHosts = tempnam(sys_get_temp_dir(), 'asr-ysf-hosts-');
check(is_string($ysfHosts), 'Unable to create temporary YSF catalog.');
file_put_contents($ysfHosts, "32453;KC-WIDE;test;example.net;42000\n");
$duplicateError = '';
$duplicateAccepted = asrSettingsValidateCustomYsfCatalog([[
	'cardType'=>'ysf_net', 'ysfHostsPath'=>$ysfHosts,
	'ysfCustomReflectors'=>[['id'=>'32453','name'=>'OTHER-NAME','host'=>'remote.example','port'=>42000]],
]], $duplicateError);
$wizardError = '';
$wizardAccepted = asrSettingsValidateCustomYsfCatalog([[
	'cardType'=>'ysf_net', 'ysfHostsPath'=>$ysfHosts,
	'ysfCustomReflectors'=>[['id'=>'32453','name'=>'kc-wide','host'=>'example.net','port'=>42000]],
]], $wizardError);
unlink($ysfHosts);
check($wizardAccepted === true, 'The YSF Net wizard reflector (same ID and name as the installed row) blocked Settings Save (#912).');
check($duplicateAccepted === false && str_contains($duplicateError, 'catalog destination 32453'),
	'Duplicate custom YSF reflector was not rejected before save.');

function expectFailure(callable $operation, string $needle): void {
	try {
		$operation();
		throw new RuntimeException('Expected Settings validation to fail.');
	} catch(RuntimeException $error) {
		check(strpos($error->getMessage(), $needle) !== false, 'Unexpected validation error: ' . $error->getMessage());
	}
}

function postedBridge(array $values, array $existing = [], string $mainNode = '123456'): array {
	$defaults = [
		'bridgeId' => [''], 'bridgeMode' => ['dmr'], 'bridgeNode' => ['4321'],
		'bridgeTitle' => [''], 'bridgeDetailTitle' => [''], 'bridgeFriendlyName' => [''],
		'bridgeClientSource' => ['auto'], 'bridgeClientUrl' => [''], 'bridgeClientUsername' => [''],
		'bridgeClientPassword' => [''], 'bridgeCardType' => ['standard'], 'bridgeFixedRecovery' => ['0'],
		'bridgeBackendMode' => ['managed'], 'bridgePermission' => [''], 'bridgeApprovedDestinations' => [''],
		'bridgeAbinfoPath' => [''], 'bridgeDvswitchScript' => [''], 'bridgeAnalogConfig' => [''],
		'bridgeYsfGatewayConfig' => [''], 'bridgeMmdvmConfig' => [''], 'bridgeYsfGatewayService' => [''],
		'bridgeMmdvmService' => [''], 'bridgeAnalogBridgeService' => [''], 'bridgeEmulatorService' => [''],
		'bridgeYsfHostsPath' => [''], 'bridgeYsfCustomReflectors' => [''], 'bridgeAllowTune' => ['0'],
		'bridgeInstance' => [''], 'bridgeGatewayConfig' => [''], 'bridgeGatewayService' => [''],
		'bridgeDigitalMmdvmService' => [''], 'bridgeDigitalAnalogService' => [''], 'bridgeDigitalEmulatorService' => [''],
		'bridgeMqttName' => [''], 'bridgeMmdvmMqttName' => [''], 'bridgeFixedDestination' => [''],
		'bridgeM17Callsign' => [''], 'bridgeM17BindPort' => [''], 'bridgeM17UsrpRxPort' => [''],
		'bridgeM17UsrpTxPort' => [''], 'bridgeM17Reflector' => [''], 'bridgeM17Host' => [''],
		'bridgeM17Port' => [''], 'bridgeM17Module' => [''],
	];
	$_POST = array_replace($defaults, $values);
	$error = '';
	$rows = asrSettingsBridgeRowsFromPost($error, $existing, $mainNode);
	if($error !== '') throw new RuntimeException($error);
	check(count($rows) === 1, 'Expected exactly one bridge row.');
	return $rows[0];
}

// Existing Beacon setup must default to the saved label, not reset it.
check(asrSettingsBeaconDefaultTitle(['bridges'=>[['id'=>'beacon','mode'=>'beacon','title'=>'Custom Beacon']]]) === 'Custom Beacon', 'Beacon default loses saved title.');
check(asrSettingsBeaconDefaultTitle(['bridges'=>[]]) === 'Beacon Bridge', 'Fresh Beacon default changed.');
// Beacon credentials must never leave the browser during preview.
$_POST = ['setupBeaconLinkKey' => 'synthetic-preview-secret', 'setupTitle' => 'Beacon Bridge'];
$preview = asrSettingsBeaconSetupPayload(false, $error);
check($error === '' && $preview['bridgeNode'] === '1977' && !isset($preview['linkKey']), 'Beacon preview leaked a credential or default node.');
$_POST = ['setupPlanDigest' => str_repeat('a', 64), 'setupBeaconLinkKey' => 'QL1-123456-synthetic-fixture', 'setupBeaconRestartApproved' => '1'];
$apply = asrSettingsBeaconSetupPayload(true, $error);
check($error === '' && $apply['allowRestart'] === true && $apply['vendorDownloadApproved'] === false, 'Beacon approval flags are not independent.');
// Only the exact official AllStar installer command or a bare key is accepted.
$fixtureKey = 'QL1-123456-synthetic-fixture';
$official = 'curl -fsSL https://tiles.qso1.net/beacon-link/install.sh | sudo sh -s -- ' . $fixtureKey;
foreach([$fixtureKey, $official, $official . ' -panel asr', str_replace('sudo sh', 'sh', $official)] as $input) {
    check(asrSettingsBeaconLinkKey($input, $error) === $fixtureKey && $error === '', 'Valid Beacon input not normalized.');
}
foreach([$official . '; id', $official . ' && id', $official . "\nid", $official . ' -panel other', str_replace('tiles.qso1.net', 'example.org', $official), str_replace('sh -s', 'bash -s', $official), $official . ' dvswitch', $official . ' $(id)', ['invalid']] as $input) {
    check(asrSettingsBeaconLinkKey($input, $error) === '' && $error !== '' && !str_contains($error, $fixtureKey), 'Unsafe Beacon input accepted or echoed.');
}
$_POST['setupBeaconLinkKey'] = $official;
$apply = asrSettingsBeaconSetupPayload(true, $error);
check($error === '' && $apply['linkKey'] === $fixtureKey, 'Pasted command was not reduced to the key.');
$_POST['setupBridgeNode'] = '1999';
asrSettingsBeaconSetupPayload(true, $error);
check($error !== '', 'Beacon reserved node accepted.');
$beacon = ['id'=>'beacon', 'mode'=>'beacon', 'node'=>'1006', 'cardType'=>'standard', 'backendMode'=>'managed', 'setupPorts'=>['usrp_rx'=>34001,'usrp_tx'=>32001]];
$row = postedBridge(['bridgeId'=>['beacon'],'bridgeMode'=>['beacon'],'bridgeNode'=>['1006'],'bridgeFixedRecovery'=>['1']], [$beacon]);
check($row['setupPorts'] === $beacon['setupPorts'] && !$row['fixedBridgeRecovery'], 'Beacon settings lost runtime metadata or enabled generic recovery.');
expectFailure(fn() => postedBridge(['bridgeId'=>['beacon'],'bridgeMode'=>['beacon'],'bridgeNode'=>['1007']], [$beacon]), 'Beacon setup wizard');
check(!asrSettingsValidateOwnedBridgeMutations([$beacon], [], [], ['available'=>true], $error), 'Beacon removal allowed without lifecycle controls.');
check(asrSettingsValidateOwnedBridgeMutations([$beacon], [$row], ['beacon'], ['available'=>true], $error), 'Ordinary Beacon settings save blocked.');

foreach (['dmr', 'ysf', 'p25', 'nxdn', 'm17', 'zello'] as $mode) {
    foreach (['1999', '01999'] as $reserved) {
        expectFailure(fn() => postedBridge(['bridgeMode'=>[$mode], 'bridgeNode'=>[$reserved]]), 'reserved for the Unified Net Bridge');
    }
}
$legacy1999 = ['id'=>'dmr_legacy', 'mode'=>'dmr', 'node'=>'1999', 'cardType'=>'standard', 'title'=>'Legacy DMR'];
$legacySaved = postedBridge(['bridgeId'=>['dmr_legacy'], 'bridgeMode'=>['dmr'], 'bridgeNode'=>['1999']], [$legacy1999]);
check($legacySaved['node'] === '1999', 'Existing legacy Standard node 1999 was silently renumbered.');
foreach(['dmr', 'ysf', 'zello'] as $mode) {
	$row = postedBridge(['bridgeMode' => [$mode], 'bridgeBackendMode' => ['managed']]);
	check($row['cardType'] === 'standard' && $row['clientSource'] === 'auto', "$mode Standard card did not preserve simple Auto behavior.");
}
$existingP25 = [[
	'id'=>'p25_net', 'mode'=>'p25', 'node'=>'1999', 'cardType'=>'p25_net',
	'backendMode'=>'managed', 'digitalMode'=>'p25', 'bridgeRole'=>'net',
	'instance'=>'p25_net', 'gatewayConfig'=>'/opt/P25Gateway_p25_net/P25Gateway.ini',
	'gatewayService'=>'p25gateway-p25_net.service', 'mmdvmService'=>'mmdvm-bridge-p25_net.service',
	'analogBridgeService'=>'analog-bridge-p25_net.service', 'mqttHost'=>'127.0.0.1',
	'mqttPort'=>39971, 'mqttName'=>'p25_p25_net', 'mmdvmMqttName'=>'mmdvm_p25_p25_net',
	'bridgePermission'=>'self_owned', 'fixedDestination'=>'64189',
	'approvedDestinations'=>['64189'], 'allowTune'=>true,
	'setupPorts'=>['mqtt'=>39971, 'usrp_rx'=>52000, 'usrp_tx'=>52001],
]];
$savedP25 = postedBridge([
	'bridgeId'=>['p25_net'], 'bridgeMode'=>['p25'], 'bridgeNode'=>['1999'],
	'bridgeCardType'=>['p25_net'], 'bridgeBackendMode'=>['managed'],
	'bridgePermission'=>['self_owned'], 'bridgeInstance'=>['p25_net'],
	'bridgeGatewayConfig'=>['/opt/P25Gateway_p25_net/P25Gateway.ini'],
	'bridgeGatewayService'=>['p25gateway-p25_net.service'],
	'bridgeDigitalMmdvmService'=>['mmdvm-bridge-p25_net.service'],
	'bridgeDigitalAnalogService'=>['analog-bridge-p25_net.service'],
	'bridgeMqttName'=>['p25_p25_net'], 'bridgeMmdvmMqttName'=>['mmdvm_p25_p25_net'],
	'bridgeFixedDestination'=>['64189'], 'bridgeApprovedDestinations'=>['64189'],
], $existingP25);
check(($savedP25['mqttPort'] ?? null) === 39971
	&& ($savedP25['setupPorts']['mqtt'] ?? null) === 39971,
	'P25 Settings save replaced the provisioned MQTT port with the legacy default.');
check(asrSettingsDefaultDetailTitle('zello') === 'Recent Talkers', 'Zello detail default is not mode-aware.');
check(asrSettingsDefaultDetailTitle('p25') === 'Linked Clients', 'P25 detail default is not mode-aware.');
check(asrSettingsClientPayloadHasSupportedShape([]), 'An authoritative empty client list was rejected.');
check(asrSettingsClientPayloadHasSupportedShape(['clients' => []]), 'A grouped client list was rejected.');
check(!asrSettingsClientPayloadHasSupportedShape(['status' => 'ok']), 'An unrelated JSON object was accepted as a client feed.');
$filterError = '';
check(asrSettingsCleanFilteredStations("n0call\nSRV_custom,n0call", $filterError) === ['N0CALL', 'SRV_CUSTOM'], 'Custom station filters were not normalized and deduplicated.');
check($filterError === '', 'Valid custom station filters reported an error.');
$filterError = '';
check(asrSettingsCleanFilteredStations('BAD*', $filterError) === [] && $filterError !== '', 'Invalid custom station filter was accepted.');
check(asrSettingsDefaultConfig()['filterServiceStations'] === true, 'Built-in station filtering is not enabled by default.');

check(str_contains($settingsSource, '$next[\'bridgeOrderVersion\'] = 2;'), 'Bridge saves do not mark the explicit unified order schema.');
check(str_contains($settingsSource, 'if($bridgeOrderVersion < 2)'), 'Legacy bridge ordering does not migrate standard cards ahead of the unified group.');

ob_start();
asrSettingsBridgePanel(['id'=>'zello','mode'=>'zello','cardType'=>'standard','node'=>'1003','title'=>'Zello'], [], [], ['available'=>true,'bridges'=>[]]);
$zelloMarkup = (string)ob_get_clean();
check(strpos($zelloMarkup, 'data-bridge-tab-label="Recent Talkers"') !== false, 'Zello talker tab was not named for its real data.');
check(strpos($zelloMarkup, 'not a list of signed-in Zello users') !== false && strpos($zelloMarkup, 'does not kick or disconnect Zello accounts') !== false, 'Zello talker capability is misleading.');

ob_start();
asrSettingsBridgePanel(['id'=>'dmr','mode'=>'dmr','cardType'=>'standard','node'=>'1002','title'=>'DMR'], [], [], ['available'=>true,'bridges'=>[]]);
$dmrMarkup = (string)ob_get_clean();
check(strpos($dmrMarkup, 'data-bridge-tab-label="TGIF Account"') !== false, 'DMR does not expose the authoritative TGIF session workflow.');
check((bool)preg_match('/asr-connected-client-settings"[^>]* hidden/', $dmrMarkup), 'DMR still exposes the duplicate generic client-source path.');

// 865: TGIF account content only on TGIF cards; Edit DMR on every managed DMR card.
function dmrCardMarkup($network) {
	$id = 'dmr_' . $network;
	$lifecycle = ['available'=>true,'bridges'=>[$id=>['bridgeId'=>$id,'owned'=>true,'creationId'=>str_repeat('a',32),'manifestDigest'=>str_repeat('b',64),'deletionToken'=>str_repeat('c',64),'resources'=>['x'],'willNotTouch'=>['y']]]];
	ob_start();
	asrSettingsBridgePanel(['id'=>$id,'mode'=>'dmr','cardType'=>'standard','node'=>'1002','title'=>'Test','dmrNetwork'=>$network,'architecture'=>'direct-dvswitch','backendMode'=>'managed'], [], [], $lifecycle);
	return (string)ob_get_clean();
}
foreach(['tgif', 'freedmr', 'dmrplus', 'systemx'] as $network) {
	$card = dmrCardMarkup($network);
	check((bool)preg_match('/asr-standard-dmr-edit" data-bridge-tab-label="Edit DMR">/', $card) && strpos($card, 'data-edit-direct-dmr=') !== false, "$network card has no Edit DMR place.");
	$tgifHidden = (bool)preg_match('/asr-standard-dmr-tgif" data-bridge-tab-label="TGIF Account" data-dmr-network="' . $network . '" hidden>/', $card);
	check($network === 'tgif' ? !$tgifHidden : $tgifHidden, "TGIF Account visibility is wrong on the $network card.");
	check(strpos($card, 'TGIF Sessions') === false || $network === 'tgif', "$network card still shows TGIF Sessions.");
}
check(strpos($settingsSource, "/dmr/i.test(t) ? t + ' Bridge' : t + ' DMR Bridge'") !== false, 'Default DMR card title can still repeat DMR.');
check(strpos($settingsSource, 'The bridge is already saved: you do not need to press Save All Bridge Changes.') !== false, 'Install result does not say the bridge is already saved.');
check(strpos($settingsSource, 'Waiting to be removed:') !== false, 'Add Bridge refusal does not name the pending change.');
ob_start();
asrSettingsBridgePanel(['id'=>'zello','mode'=>'zello','cardType'=>'standard','node'=>'1010','title'=>'Zello','zelloRuntimeProfile'=>'external-isolated-v1'], [], [], ['available'=>true,'bridges'=>[]]);
check(strpos((string)ob_get_clean(), 'asr-bridge-open-removal') !== false, 'Zello card has no Remove in the same place as other cards.');
ob_start();
asrSettingsBridgePanel(['id'=>'beacon','mode'=>'beacon','cardType'=>'standard','node'=>'1000','title'=>'Beacon'], [], [], ['available'=>false,'bridges'=>[]]);
$beaconCard = (string)ob_get_clean();
check(!preg_match('/<button class="asr-bridge-delete" type="button" disabled/', $beaconCard), 'Beacon Remove in the header is still disabled.');
ob_start();
asrSettingsBridgePanel(['id'=>'dmr_x','mode'=>'dmr','cardType'=>'standard','node'=>'1002','title'=>'X'], [], [], ['available'=>false,'bridges'=>[]]);
$beaconCard = (string)ob_get_clean();
check(strpos($beaconCard, 'asr-bridge-removal-reason') !== false && strpos($beaconCard, 'Remove is unavailable') !== false, 'A blocked Remove does not say why.');
check(strpos($dmrMarkup, 'name="bridgeDetailTitle[]"') !== false, 'Advanced client/talker heading lost its round-trip field name.');

$display = postedBridge(['bridgeMode' => ['p25'], 'bridgeBackendMode' => ['display_only']]);
check($display['backendMode'] === 'display_only' && !isset($display['gatewayConfig']), 'P25 display-only card gained managed resources.');
$displayM17 = postedBridge(['bridgeMode' => ['m17'], 'bridgeBackendMode' => ['display_only']]);
check($displayM17['backendMode'] === 'display_only' && !isset($displayM17['m17BindPort']), 'M17 display-only card gained managed resources.');

$p25 = postedBridge([
	'bridgeMode' => ['p25'], 'bridgeBackendMode' => ['managed'], 'bridgePermission' => ['approved'],
	'bridgeFixedDestination' => ['10200'],
]);
check($p25['gatewayConfig'] === '/opt/P25Gateway_p25/P25Gateway.ini', 'P25 resources were not derived.');
check(($p25['emulatorService'] ?? '') === '', 'P25 retained an irrelevant NXDN emulator.');

$p25Net = postedBridge([
	'bridgeMode' => ['p25'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
	'bridgeApprovedDestinations' => ['10200 10201'],
]);
check($p25Net['cardType'] === 'p25_net' && $p25Net['approvedDestinations'] === ['10200', '10201'], 'P25 Net defaults were not preserved.');

$nxdn = postedBridge([
	'bridgeMode' => ['nxdn'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['self_owned'],
	'bridgeApprovedDestinations' => ['65000'],
]);
check($nxdn['cardType'] === 'nxdn_net' && $nxdn['approvedDestinations'] === ['65000'], 'NXDN Net defaults were not preserved.');

$dmr = postedBridge([
	'bridgeMode' => ['dmr'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
	'bridgeApprovedDestinations' => [''], 'bridgeAbinfoPath' => ['/tmp/ABInfo_12345.json'],
	'bridgeDvswitchScript' => ['/opt/MMDVM_Bridge_Test/dvswitch.sh'],
	'bridgeAnalogConfig' => ['/opt/Analog_Bridge_Test/Analog_Bridge.ini'],
]);
check(!isset($dmr['linkAlias']) && $dmr['approvedDestinations'] === [], 'DMR Net manual-entry card retained a non-routable link alias or required an approved TG list.');

$managedDmrExisting = [
	'id'=>'dmr_tgif_net', 'mode'=>'dmr', 'node'=>'1999', 'cardType'=>'dmr_net',
	'backendMode'=>'managed', 'managedNetControl'=>true,
	'managedTargetFile'=>'/opt/allscan-reimagined-bridges/dmr_tgif_net/tgif-run/net-target',
	'bridgePermission'=>'self_owned', 'approvedDestinations'=>['86753'], 'fixedDestination'=>'86753',
];
$managedDmr = postedBridge([
	'bridgeId'=>['dmr_tgif_net'], 'bridgeMode'=>['dmr'], 'bridgeNode'=>['1999'],
	'bridgeCardType'=>['dmr_net'], 'bridgePermission'=>['self_owned'],
	'bridgeApprovedDestinations'=>['86753'], 'bridgeFixedDestination'=>['86753'],
], [$managedDmrExisting]);
check(!empty($managedDmr['managedNetControl']) && ($managedDmr['abinfoPath'] ?? '') === '',
	'Native managed DMR runtime could not round-trip Settings without legacy DVSwitch paths.');

expectFailure(static function (): void {
	postedBridge([
		'bridgeMode' => ['dmr'], 'bridgeCardType' => ['net'], 'bridgePermission' => [''],
		'bridgeApprovedDestinations' => [''], 'bridgeAbinfoPath' => ['/tmp/ABInfo_12345.json'],
		'bridgeDvswitchScript' => ['/opt/MMDVM_Bridge_Test/dvswitch.sh'],
		'bridgeAnalogConfig' => ['/opt/Analog_Bridge_Test/Analog_Bridge.ini'],
	]);
}, 'requires confirmed permission');

expectFailure(static function (): void {
	postedBridge([
		'bridgeMode' => ['ysf'], 'bridgeCardType' => ['net'], 'bridgePermission' => [''],
		'bridgeApprovedDestinations' => [''], 'bridgeAllowTune' => ['1'],
		'bridgeYsfGatewayConfig' => ['/opt/YSFGateway_test/YSFGateway.ini'],
		'bridgeMmdvmConfig' => ['/opt/MMDVM_Bridge_test/MMDVM_Bridge.ini'],
		'bridgeYsfGatewayService' => ['ysfgateway_test.service'],
		'bridgeMmdvmService' => ['mmdvm_test.service'],
	]);
}, 'requires confirmed permission');

$ysf = postedBridge([
	'bridgeMode' => ['ysf'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
	'bridgeApprovedDestinations' => [''], 'bridgeAllowTune' => ['1'],
	'bridgeYsfGatewayConfig' => ['/opt/YSFGateway_test/YSFGateway.ini'],
	'bridgeMmdvmConfig' => ['/opt/MMDVM_Bridge_test/MMDVM_Bridge.ini'],
	'bridgeYsfGatewayService' => ['ysfgateway_test.service'], 'bridgeMmdvmService' => ['mmdvm_test.service'],
]);
check($ysf['approvedDestinations'] === [], 'YSF Net manual-entry card required an approved reflector list.');

$m17 = postedBridge([
	'bridgeMode' => ['m17'], 'bridgeBackendMode' => ['managed'], 'bridgePermission' => ['self_owned'],
	'bridgeM17Callsign' => ['N0CALL'], 'bridgeM17Reflector' => ['M17-TST'],
	'bridgeM17Host' => ['127.0.0.1'], 'bridgeM17Port' => ['17000'], 'bridgeM17Module' => ['A'],
]);
check($m17['m17AudioQualified'] === false && $m17['m17BindPort'] > 0, 'M17 qualification remained editable or ports were not assigned.');
check(($m17['m17BindAddress'] ?? '') === '0.0.0.0', 'M17 network socket cannot reach external reflectors.');

$m17Net = postedBridge([
	'bridgeMode' => ['m17'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
	'bridgeM17Callsign' => ['N0CALL'],
	'bridgeApprovedDestinations' => ['M17-TST | 127.0.0.1 | 17000 | A'],
]);
check($m17Net['cardType'] === 'm17_net' && count($m17Net['approvedDestinations']) === 1, 'M17 Net approved target was not preserved.');

// #342: re-posting an existing Net target must not add it to the allowlist.
$existingNet = array_replace($m17Net, ['m17Reflector'=>'M17-NET','m17Host'=>'127.0.0.2','m17Port'=>17001,'m17Module'=>'A']);
$repostedNet = postedBridge([
    'bridgeId'=>[$existingNet['id']], 'bridgeMode'=>['m17'], 'bridgeCardType'=>['net'],
    'bridgePermission'=>['approved'], 'bridgeM17Callsign'=>['N0CALL'],
    'bridgeM17BindPort'=>[(string)$existingNet['m17BindPort']],
    'bridgeM17UsrpRxPort'=>[(string)$existingNet['m17UsrpRxPort']],
    'bridgeM17UsrpTxPort'=>[(string)$existingNet['m17UsrpTxPort']],
    'bridgeM17Reflector'=>['M17-NET'], 'bridgeM17Host'=>['127.0.0.2'],
    'bridgeM17Port'=>['17001'], 'bridgeM17Module'=>['A'],
    'bridgeApprovedDestinations'=>['M17-TST | 127.0.0.1 | 17000 | A'],
], [$existingNet]);
check($repostedNet['approvedDestinations'] == $existingNet['approvedDestinations'], 'Reordering expanded the existing M17 Net allowlist.');

$preserved = postedBridge([
	'bridgeId' => ['p25_primary'], 'bridgeMode' => ['p25'], 'bridgeBackendMode' => ['display_only'],
	'bridgeTitle' => ['My P25 Card'], 'bridgeDetailTitle' => ['My Linked Clients'],
], [['id' => 'p25_primary', 'mode' => 'p25', 'node' => '4321', 'title' => 'My P25 Card']]);
check($preserved['id'] === 'p25_primary' && $preserved['title'] === 'My P25 Card' && $preserved['detailTitle'] === 'My Linked Clients', 'Existing card identity or labels were not preserved.');

expectFailure(static function (): void {
	postedBridge([
		'bridgeMode' => ['dmr'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
		'bridgeApprovedDestinations' => ['4000'], 'bridgeAbinfoPath' => ['/tmp/ABInfo_12345.json'],
		'bridgeDvswitchScript' => ['/opt/MMDVM_Bridge_Test/dvswitch.sh'],
		'bridgeAnalogConfig' => ['/opt/Analog_Bridge_Test/Analog_Bridge.ini'],
	]);
}, 'cannot use disconnect TG 4000');

expectFailure(static function (): void {
	postedBridge([
		'bridgeMode' => ['ysf'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
		'bridgeApprovedDestinations' => ['00000'],
	]);
}, 'exact reflector names or five-digit IDs');

$p25NetWithoutDefaults = postedBridge([
	'bridgeMode' => ['p25'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
]);
check($p25NetWithoutDefaults['approvedDestinations'] === [], 'P25 Net Bridge unexpectedly required a destination allowlist.');

expectFailure(static function (): void {
	postedBridge([
		'bridgeMode' => ['m17'], 'bridgeCardType' => ['net'], 'bridgePermission' => ['approved'],
		'bridgeM17Callsign' => ['N0CALL'], 'bridgeApprovedDestinations' => ['not a target'],
	]);
}, 'REFLECTOR | HOST | PORT | MODULE');

expectFailure(static function (): void {
	postedBridge(['bridgeMode' => ['dstar'], 'bridgeCardType' => ['net']]);
}, 'Standard Bridge card only');
expectFailure(static function (): void {
	postedBridge(['bridgeMode' => ['dstar'], 'bridgeNode' => ['1007']]);
}, 'Use + Add Bridge to install a D-Star bridge');
expectFailure(static function (): void {
	postedBridge(['bridgeMode' => ['dstar9'], 'bridgeCardType' => ['standard']]);
}, 'Choose a supported Digital Mode');

expectFailure(static function (): void {
	postedBridge(['bridgeMode' => ['zello'], 'bridgeCardType' => ['net']]);
}, 'Standard Bridge card only');

$ownedExisting = [[
	'id' => 'p25_primary', 'mode' => 'p25', 'cardType' => 'standard',
	'backendMode' => 'managed', 'node' => '4321',
]];
$preview = [
	'bridgeId' => 'p25_primary',
	'creationId' => str_repeat('1', 32),
	'manifestDigest' => str_repeat('2', 64),
	'deletionToken' => str_repeat('3', 64),
	'owned' => true,
	'resources' => ['Service p25gateway-p25_primary.service'],
	'willNotTouch' => ['Manual services'],
];
$lifecycle = ['available' => true, 'bridges' => ['p25_primary' => $preview]];
$error = '';
$confirmation = json_encode([[
	'bridgeId' => 'p25_primary', 'creationId' => $preview['creationId'],
	'manifestDigest' => $preview['manifestDigest'], 'deletionToken' => $preview['deletionToken'],
	'owned' => true,
]]);
$plan = asrSettingsValidateDeletionPlan($ownedExisting, [], $confirmation, $lifecycle, $error);
check($error === '' && count($plan['queue']) === 1, 'Exact managed deletion was not queued.');

foreach([
	['raw' => '[]', 'lifecycle' => $lifecycle, 'needle' => 'one exact deletion confirmation'],
	['raw' => json_encode([['bridgeId' => 'p25_primary', 'creationId' => str_repeat('1', 32), 'manifestDigest' => str_repeat('2', 64), 'deletionToken' => str_repeat('0', 64), 'owned' => true]]), 'lifecycle' => $lifecycle, 'needle' => 'forged'],
	['raw' => $confirmation, 'lifecycle' => ['available' => false, 'bridges' => []], 'needle' => 'ownership is unknown'],
	['raw' => json_encode([['bridgeId' => 'p25_primary'], ['bridgeId' => 'p25_primary']]), 'lifecycle' => $lifecycle, 'needle' => 'invalid'],
] as $case) {
	$error = '';
	$result = asrSettingsValidateDeletionPlan($ownedExisting, [], $case['raw'], $case['lifecycle'], $error);
	check($result === null && stripos($error, $case['needle']) !== false, 'Deletion authorization regression was not rejected: ' . $case['needle']);
}

$error = '';
$external = asrSettingsValidateDeletionPlan(
	$ownedExisting, [], json_encode([['bridgeId' => 'p25_primary', 'owned' => false]]),
	['available' => true, 'bridges' => []], $error
);
check($error === '' && $external['queue'] === [], 'External/display-only deletion created managed cleanup intent.');

$error = '';
$mutated = [[
	'id' => 'nxdn', 'mode' => 'nxdn', 'cardType' => 'standard',
	'backendMode' => 'managed', 'node' => '4321',
]];
check(!asrSettingsValidateOwnedBridgeMutations(
	$ownedExisting, $mutated, ['p25_primary'], $lifecycle, $error
) && strpos($error, 'cannot change Digital Mode') !== false, 'Owned Digital Mode mutation was accepted.');

$error = '';
$roleChanged = [[
	'id' => 'p25_primary', 'mode' => 'p25', 'cardType' => 'p25_net',
	'backendMode' => 'managed', 'node' => '4321',
]];
check(!asrSettingsValidateOwnedBridgeMutations(
	$ownedExisting, $roleChanged, ['p25_primary'], $lifecycle, $error
), 'Owned role mutation was accepted.');

$_SERVER = ['HTTP_SEC_FETCH_SITE' => 'cross-site'];
check(!asrSettingsRollbackPostIsSameOrigin(true), 'Cross-site Settings Save was accepted.');
$_SERVER = ['HTTP_SEC_FETCH_SITE' => 'same-origin'];
check(asrSettingsRollbackPostIsSameOrigin(true), 'Positive same-origin browser evidence was rejected.');
$_SERVER = [
	'HTTP_SEC_FETCH_SITE' => 'same-origin', 'HTTP_ORIGIN' => 'https://node.example',
	'HTTPS' => 'on', 'HTTP_HOST' => 'node.example',
];
check(asrSettingsRollbackPostIsSameOrigin(true), 'Matching Settings origin was rejected.');
$_SERVER['HTTP_ORIGIN'] = 'https://attacker.example';
check(!asrSettingsRollbackPostIsSameOrigin(true), 'Forged Settings origin was accepted.');
// My Account changes use a separate per-user, per-login CSRF token and the
// same verified-origin contract as other Settings writes.
$savedCookie = $_COOKIE;
$savedPost = $_POST;
$savedServer = $_SERVER;
$account = (object)['user_id' => 42];
$_COOKIE = ['cpass' => 'fixture-only-session'];
$_SERVER = ['REQUEST_METHOD'=>'POST', 'HTTP_SEC_FETCH_SITE'=>'same-origin',
    'HTTP_ORIGIN'=>'https://node.example', 'HTTPS'=>'on', 'HTTP_HOST'=>'node.example'];
$accountToken = asrSettingsAccountCsrfToken($account);
check(strlen($accountToken) === 64 && $accountToken !== asrSettingsSaveCsrfToken($account), 'Account token missing or shared with Settings.');
$_POST = ['asrAccountCsrf'=>$accountToken];
check(asrSettingsAccountPostValid($account), 'Valid account confirmation rejected.');
check(!asrSettingsAccountPostValid((object)['user_id'=>43]), 'Different user accepted account token.');
$_SERVER['REQUEST_METHOD'] = 'GET';
check(!asrSettingsAccountPostValid($account), 'Account GET mutation accepted.');
$_SERVER['REQUEST_METHOD'] = 'POST';
$_SERVER['HTTP_SEC_FETCH_SITE'] = 'cross-site';
check(!asrSettingsAccountPostValid($account), 'Cross-site account mutation accepted.');
$_SERVER['HTTP_SEC_FETCH_SITE'] = 'same-origin';
$_SERVER['HTTP_ORIGIN'] = 'https://attacker.example';
check(!asrSettingsAccountPostValid($account), 'Mismatched account origin accepted.');
$_SERVER['HTTP_ORIGIN'] = 'https://node.example';
$_POST = [];
check(!asrSettingsAccountPostValid($account), 'Missing account token accepted.');
$_POST = ['asrAccountCsrf'=>[$accountToken]];
check(!asrSettingsAccountPostValid($account), 'Malformed account token accepted.');
$_POST = ['asrAccountCsrf'=>$accountToken];
$_COOKIE = ['cpass'=>'different-fixture-session'];
check(!asrSettingsAccountPostValid($account), 'Stale account session token accepted.');
$_COOKIE = [];
check(!asrSettingsAccountPostValid($account), 'Missing account session accepted.');
foreach(['v1.02', 'v1.03', 'v1.04', 'v1.05', 'v1.06', 'v1.07', 'v1.08', 'v1.09', 'v1.10', 'v1.14'] as $version) {
    $accountSource = file_get_contents($root . '/compat/allscan-' . $version . '/asr-settings/settings-controller.php');
    check(substr_count($accountSource, 'name="asrAccountCsrf"') === 2
        && str_contains($accountSource, '&& !asrSettingsAccountPostValid($user)')
        && strpos($accountSource, '&& !asrSettingsAccountPostValid($user)') < strpos($accountSource, '$userModel->update($newUser)'),
        "$version account forms or pre-mutation guard missing.");
}
$_COOKIE = $savedCookie;
$_POST = $savedPost;
$_SERVER = $savedServer;

// TLS termination must be explicitly enabled for the exact loopback host.
$proxy = ['REMOTE_ADDR'=>'127.0.0.1', 'HTTP_HOST'=>'node.example', 'HTTP_X_FORWARDED_PROTO'=>'https'];
check(asrSettingsRequestScheme($proxy, ['node.example']) === 'https', 'Opted-in loopback TLS rejected.');
check(asrSettingsRequestScheme($proxy, []) === 'http', 'Unconfigured proxy trusted.');
check(asrSettingsRequestScheme(array_replace($proxy, ['REMOTE_ADDR'=>'192.0.2.2']), ['node.example']) === 'http', 'Remote forwarded TLS spoof trusted.');
check(asrSettingsRequestScheme(array_replace($proxy, ['HTTP_HOST'=>'other.example']), ['node.example']) === 'http', 'Unlisted proxy host trusted.');
check(asrSettingsRequestScheme(array_replace($proxy, ['HTTP_X_FORWARDED_PROTO'=>'https,http']), ['node.example']) === 'http', 'Ambiguous forwarded scheme trusted.');
check(asrSettingsRequestScheme(array_replace($proxy, ['HTTP_X_FORWARDED_PROTO'=>'http']), ['node.example']) === 'http', 'Plain HTTP treated as TLS.');
check(asrSettingsRequestScheme(['HTTPS'=>'on'], []) === 'https', 'Direct TLS rejected.');
// Docker: the Tailscale Serve proxy arrives from the exact bridge gateway listed in the root-owned file.
$dockerProxy = array_replace($proxy, ['REMOTE_ADDR'=>'172.21.0.1']);
check(asrSettingsRequestScheme($dockerProxy, ['node.example'], ['172.21.0.1']) === 'https', 'Listed Docker gateway TLS rejected.');
check(asrSettingsRequestScheme(array_replace($proxy, ['HTTP_HOST'=>'node.example:8443']), ['node.example:8443']) === 'https', 'Listed Serve port rejected.');
check(asrSettingsRequestScheme(array_replace($proxy, ['HTTP_HOST'=>'node.example:8443']), ['node.example']) === 'http', 'Unlisted Serve port trusted.');
check(asrSettingsRequestScheme($dockerProxy, ['node.example'], []) === 'http', 'Unlisted Docker gateway trusted.');
check(asrSettingsRequestScheme($dockerProxy, ['node.example'], ['172.21.0.2']) === 'http', 'Neighbouring address trusted.');
check(asrSettingsRequestScheme($dockerProxy, ['node.example'], ['172.21.0.0/16']) === 'http', 'Address range trusted.');
check(asrSettingsRequestScheme($dockerProxy, [], ['172.21.0.1']) === 'http', 'Gateway trusted for an unlisted host.');
check(asrSettingsRequestScheme(array_replace($dockerProxy, ['HTTP_X_FORWARDED_PROTO'=>'http']), ['node.example'], ['172.21.0.1']) === 'http', 'Gateway plain HTTP treated as TLS.');
check(asrSettingsRequestScheme(array_replace($dockerProxy, ['REMOTE_ADDR'=>'not-an-ip']), ['node.example'], ['not-an-ip']) === 'http', 'Invalid address trusted.');
// Every compat overlay carries the same proxy trust code as the one under test.
$schemeCode = static function(string $file): string {
	$source = (string) file_get_contents($file);
	preg_match('/function asrSettingsRootOwnedLines.*?\nfunction asrSettingsRequestScheme.*?\n}\n/s', $source, $match);
	return $match[0] ?? '';
};
$reference = $schemeCode($settingsDir . '/settings-controller.php');
check($reference !== '' && str_contains($reference, 'trusted-proxies'), 'Proxy trust code missing.');
foreach(glob($root . '/compat/allscan-v*/asr-settings/settings-controller.php') ?: [] as $overlay)
	check($schemeCode($overlay) === $reference, 'Proxy trust code differs in ' . basename(dirname(dirname($overlay))) . '.');


$_POST = [
	'setupBridgeId' => 'm17_test', 'setupTitle' => 'Test M17',
	'setupCallsign' => 'n0call', 'setupReflector' => 'm17-tst',
	'setupHost' => '127.0.0.1', 'setupPort' => '17000', 'setupModule' => 'a',
];
$setupError = '';
$setup = asrSettingsM17SetupPayload($setupError);
check($setupError === '' && $setup['callsign'] === 'N0CALL' && $setup['module'] === 'A', 'Valid M17 setup request was not normalized.');
$_POST['setupHost'] = 'bad host';
asrSettingsM17SetupPayload($setupError);
check(strpos($setupError, 'hostname') !== false, 'Invalid M17 setup host was accepted.');

$_POST = [
	'setupBridgeId' => 'p25_test', 'setupTitle' => 'Test P25',
	'setupCallsign' => 'n0call', 'setupDigitalId' => '1234567',
	'setupDestination' => '64189', 'setupHost' => '127.0.0.1', 'setupPort' => '41000',
];
$setup = asrSettingsDigitalSetupPayload('p25', $setupError);
check($setupError === '' && $setup['callsign'] === 'N0CALL' && $setup['destination'] === 64189, 'Valid P25 setup request was not normalized.');

$_POST = [
	'setupBridgeId' => 'dmr_tgif', 'setupTitle' => 'DMR Bridge',
	'setupCallsign' => 'ke7wil', 'setupDigitalId' => '3224939',
	'setupDestination' => '86753', 'setupTgifEssid' => '50',
];
$dmrSetup = asrSettingsDmrSetupPayload(false, $setupError);

$dmrInstall = asrSettingsDmrSetupPayload(true, $setupError);
check($setupError === '' && $dmrInstall['authMode'] === 'legacy' && !isset($dmrInstall['tgifPassword']), 'Legacy TGIF install unexpectedly required a key.');
$_POST['setupTgifAuthMode'] = 'secured';
unset($_POST['setupTgifPassword']);
$dmrPreview = asrSettingsDmrSetupPayload(false, $setupError);
check($setupError === '' && !isset($dmrPreview['tgifPassword']), 'Secured DMR preview unexpectedly required or exposed the TGIF hotspot key.');
asrSettingsDmrSetupPayload(true, $setupError);
check(strpos($setupError, 'hotspot key') !== false, 'Secured DMR install without a hotspot key reached the helper boundary.');
$_POST['setupTgifPassword'] = 'secret-123';
$dmrInstall = asrSettingsDmrSetupPayload(true, $setupError);
check($setupError === '' && $dmrInstall['tgifPassword'] === 'secret-123', 'Secured TGIF hotspot key was not accepted.');
$_POST['setupTgifPassword'] = "bad\npassword";
asrSettingsDmrSetupPayload(true, $setupError);
check(strpos($setupError, 'hotspot key') !== false, 'Unsafe TGIF hotspot key was accepted.');
$_POST['setupTgifPassword'] = 'secret-123';
$_POST['setupTgifEssid'] = '100';
asrSettingsDmrSetupPayload(true, $setupError);
check(strpos($setupError, 'ESSID') !== false, 'Unsafe TGIF hotspot ESSID was accepted.');
$_POST['setupDigitalId'] = '314133';
$_POST['setupTgifEssid'] = '50';
asrSettingsDmrSetupPayload(true, $setupError);
check(strpos($setupError, 'repeater DMR IDs') !== false, 'Six-digit repeater DMR ID accepted a hotspot ESSID.');

$_POST = [
	'setupBridgeId' => 'zello', 'setupTitle' => 'Zello Bridge',
	'setupZelloUsername' => 'bridge-user', 'setupZelloChannel' => 'My Channel',
	'setupZelloIssuer' => 'issuer-1', 'setupZelloWsEndpoint' => 'wss://zello.io/ws',
];
$zelloSetup = asrSettingsZelloSetupPayload(false, $setupError);
check($setupError === '' && $zelloSetup['username'] === 'bridge-user' && !isset($zelloSetup['password']) && !isset($zelloSetup['privateKey']), 'Valid Zello preview was not normalized or leaked secrets.');
$_POST['setupZelloPassword'] = 'secret';
$_POST['setupZelloPrivateKey'] = "-----BEGIN PRIVATE KEY-----
TEST
-----END PRIVATE KEY-----";
$zelloInstall = asrSettingsZelloSetupPayload(true, $setupError);
check($setupError === '' && $zelloInstall['password'] === 'secret' && str_contains($zelloInstall['privateKey'], 'PRIVATE KEY-----'), 'Valid Zello install secrets were rejected.');
$_POST['setupZelloWsEndpoint'] = 'http://unsafe.example';
asrSettingsZelloSetupPayload(false, $setupError);
check(strpos($setupError, 'wss://') !== false, 'Unsafe Zello WebSocket endpoint was accepted.');

$settingsSource = file_get_contents($settingsDir . '/settings-controller.php');
check(strpos($settingsSource, "mode === 'net_bridge' ? 'net-bridge-plan' : mode + '-plan'") !== false, 'Bridge setup preview is not wired to the selected helper endpoint.');
check(strpos($settingsSource, "mode === 'net_bridge' ? 'net-bridge-install' : mode + '-install'") !== false, 'Bridge setup install is not wired to the selected helper endpoint.');
check(strpos($settingsSource, "Enter the TGIF hotspot security key before installing.") !== false
	&& strpos($settingsSource, "Check Setup does not send or validate this secret.") !== false,
	'Secured DMR install does not explain its install-only hotspot-key requirement before dispatch.');
check(strpos($settingsSource, "Promise.resolve().then(function() { return bridgeSetupRequest(action); })") !== false
	&& strpos($settingsSource, 'function renderBridgeSetupError(error, fallback)') !== false
	&& strpos($settingsSource, "setupOutput.setAttribute('role', 'alert')") !== false,
	'Bridge setup synchronous or request failures can still bypass visible error reporting.');

check(strpos($settingsSource, 'setupOutput.innerHTML') === false,
	'Bridge installation status still uses a failure-prone HTML sink before request dispatch.');
check(strpos($settingsSource, "[data-bridge-setup-tgif-password], [data-net-tgif-password]") !== false,
	'Entering an install-only bridge secret still invalidates the validated setup plan.');
check(strpos($settingsSource, "'p25-plan', 'p25-install'") !== false, 'P25 helper actions are unavailable.');
check(strpos($settingsSource, "'nxdn-plan', 'nxdn-install'") !== false, 'NXDN helper actions are unavailable.');
check(strpos($settingsSource, "'ysf-plan', 'ysf-install'") !== false, 'YSF helper actions are unavailable.');
check(strpos($settingsSource, "'dstar-plan', 'dstar-install', 'ambe-sticks',") !== false, 'D-Star helper actions are unavailable.');
check(strpos($settingsSource, "asrSettingsRunBridgeSetup('ambe-sticks'") !== false, 'Docker installs cannot list the host USB AMBE sticks.');
foreach(['asr-container-host-client.py', 'asr-container-host-broker.py'] as $brokerFile) {
	check(strpos((string)file_get_contents(__DIR__ . '/' . $brokerFile), '"dstar-plan", "dstar-install", "ambe-sticks",') !== false, "Docker broker path lacks D-Star setup: $brokerFile");
}
check(substr_count($settingsSource, "'dstar-plan', 'dstar-install'") === 2, 'D-Star helper actions are unavailable.');
check(str_contains($settingsSource, '<option value="dstar">D-Star (USB AMBE stick)</option>'), 'Add Bridge has no D-Star choice.');
check(is_string($reapplySource) && str_contains($reapplySource, 'asr-bridge-setup-helper.py dstar-plan')
	&& str_contains($reapplySource, 'asr-bridge-setup-helper.py dstar-install'),
	'Web provisioning lacks constrained sudo access to the D-Star helper.');
$savedPost = $_POST;
$_POST = ['setupBridgeId' => 'dstar', 'setupTitle' => 'D-Star Bridge', 'setupCallsign' => 'KE7WIL',
	'setupDstarModule' => 'b', 'setupReflector' => 'xlx307', 'setupModule' => 'c', 'setupHost' => 'xlx307.example.org',
	'setupAmbeDevice' => '/dev/serial/by-id/not-a-real-stick', 'setupAmbeSpeed' => 'auto'];
$dstarError = '';
$dstarPayload = asrSettingsDStarSetupPayload($dstarError);
check($dstarPayload['reflector'] === 'XLX307' && $dstarPayload['reflectorModule'] === 'C' && $dstarPayload['module'] === 'B',
	'D-Star setup did not normalize the reflector and modules.');
check(str_contains($dstarError, 'USB AMBE stick'), 'D-Star setup accepted a stick that is not plugged in.');
foreach ([['setupReflector', 'XYZ307', 'D-Star reflector'], ['setupModule', '', 'reflector module'],
		['setupDstarModule', 'G', 'other than G'], ['setupCallsign', 'NOCALL', 'callsign']] as [$field, $value, $needle]) {
	$bad = $_POST;
	$_POST[$field] = $value;
	asrSettingsDStarSetupPayload($dstarError);
	check(str_contains($dstarError, $needle), "D-Star setup accepted an invalid $field.");
	$_POST = $bad;
}
$_POST = $savedPost;
check(strpos($settingsSource, "'dmr-plan', 'dmr-install'") !== false, 'DMR helper actions are unavailable.');
check(strpos($settingsSource, "'dmr-security-update'") !== false
	&& strpos($settingsSource, 'data-dmr-security-maintenance') !== false
	&& strpos($settingsSource, 'Save and verify DMR security') !== false
	&& strpos($settingsSource, 'data-dmr-hotspot-key') !== false,
	'Installed DMR Net Bridge credentials cannot be maintained through Settings.');
check(strpos($settingsSource, "'zello-plan', 'zello-install'") !== false, 'Zello helper actions are unavailable.');

check(strpos($settingsSource, 'data-bridge-setup-path') !== false, 'Bridge type selector is missing.');

check(strpos($settingsSource, '<option value="net_bridge">Net Bridge</option>') !== false, 'Unified Net Bridge choice is missing.');

check(strpos($settingsSource, "var isUnifiedNet = mode === 'net_bridge'") !== false, 'Unified Net Bridge mode handling is missing.');
check(strpos($settingsSource, 'data-net-mode-choice="<?php echo $mode; ?>"') !== false
	&& strpos($settingsSource, "values.append('setupNetModes[]', mode)") !== false
	&& strpos($settingsSource, 'Select at least one Net Bridge mode.') !== false,
	'Unified Net Bridge mode selection is not carried through browser and server validation.');
check(strpos($settingsSource, 'Rerun Standard DMR/TGIF setup to change it; Session Talkgroup changes only the displayed TGIF roster.') !== false,
	'Standard TGIF talkgroup change guidance is missing from Settings help.');

check(strpos($settingsSource, '$isBridgeSave = !$modernSettings || $modernSettingsSection === \'bridges\'') !== false,
	'Modern Settings saves do not isolate bridge reconstruction to the Bridges category.');
check(strpos($settingsSource, "\t\$saveError = '';") !== false,
	'Modern non-bridge Settings saves do not initialize their validation result.');
check(strpos($settingsSource, '$next = is_array($storedConfig) ? $storedConfig : $config;') !== false,
	'Settings saves do not preserve the exact stored config before applying category changes.');
check(strpos($settingsSource, 'if(!$modernSettings || $modernSettingsSection === \'appearance\')') !== false,
	'Modern Settings saves do not isolate Appearance fields from unrelated categories.');
check(strpos($settingsSource, 'if(!$modernSettings || $modernSettingsSection === \'lookup\')') !== false,
	'Modern Settings saves do not isolate Lookup secrets from unrelated categories.');
check(strpos($settingsSource, 'data-bridge-setup-zello-private-key') !== false, 'Zello private-key input is missing.');
check(strpos($settingsSource, 'data-bridge-setup-tgif-password') !== false, 'TGIF password input is missing from the guided wizard.');
check(strpos($settingsSource, "p25: {port: '41000'") !== false, 'P25 setup defaults are missing.');
check(strpos($settingsSource, "nxdn: {port: '41400'") !== false, 'NXDN setup defaults are missing.');
check(strpos($settingsSource, "ysf: {port: '42000'") !== false, 'YSF setup defaults are missing.');
check(strpos($settingsSource, "setupPlanDigest") !== false, 'Bridge setup plan digest binding is missing.');
check(strpos($settingsSource, 'data-bridge-setup-install disabled') !== false, 'Install control is not fail-closed before preview.');
check(strpos($settingsSource, "bridge.readiness.state === 'inactive_mode' ? 'Installed, inactive'") !== false,
	'Bridge Diagnostics still reports an unselected Net Bridge mode as a fault.');
check(strpos($settingsSource, 'Installed services (inactive while another Net Bridge mode is selected)') !== false,
	'Bridge Diagnostics does not label intentionally inactive Net Bridge services.');
$apiPath = is_file($root . '/asr-api.php')
	? $root . '/asr-api.php'
	: $root . '/server/asr-api.php';
$apiSource = file_get_contents($apiPath);
check(is_string($apiSource) && strpos($apiSource, "'state' => 'inactive_mode'") !== false
	&& strpos($apiSource, 'is the selected Net Bridge mode.') !== false,
	'API diagnostics do not distinguish intentionally inactive Net Bridge modes.');

// #376: an isolated service must not become an orphan from a generic card
// removal, nor may a stale Settings form silently change its runtime identity.
$iso = ['id'=>'zello','mode'=>'zello','node'=>'1001','cardType'=>'standard',
    'backendMode'=>'managed','title'=>'Zello Bridge','clientSource'=>'auto',
    'clientUrl'=>'','clientUsername'=>'','instance'=>'zello','zelloChannel'=>'fixture',
    'zelloRuntimeProfile'=>'external-isolated-v1','zelloToAslGainDb'=>2.5,
    'aslToZelloGainDb'=>-1.5,'setupPorts'=>['usrp_rx'=>63620,'usrp_tx'=>63621]];
$lifecycle = ['available'=>true,'bridges'=>[]];
$error = '';
check(asrSettingsProtectIsolatedZello([$iso],[array_replace($iso,['title'=>'Renamed'])],$error),
    'Isolated Zello display name change was rejected.');
$postedIso=postedBridge(['bridgeId'=>['zello'],'bridgeMode'=>['zello'],'bridgeNode'=>['1001'],
    'bridgeTitle'=>['Renamed'],'bridgeCardType'=>['standard'],'bridgeBackendMode'=>['managed'],
    'bridgeInstance'=>['zello'],'bridgeGainInDb'=>['2.5'],'bridgeGainOutDb'=>['-1.5']],[$iso]);
check(asrSettingsProtectIsolatedZello([$iso],[$postedIso],$error),
    'Normal isolated Zello Settings save lost runtime identity: '.$error);

foreach(['node'=>'1002','mode'=>'dmr','cardType'=>'net','backendMode'=>'display_only',
    'zelloRuntimeProfile'=>'','zelloToAslGainDb'=>0,'aslToZelloGainDb'=>0,
    'clientSource'=>'local_json','clientUrl'=>'/tmp/other.json','clientUsername'=>'other',
    'zelloChannel'=>'other','instance'=>'other','setupPorts'=>['usrp_rx'=>63623,'usrp_tx'=>63624]] as $key=>$value) {
    $error='';
    check(!asrSettingsProtectIsolatedZello([$iso],[array_replace($iso,[$key=>$value])],$error),
        "Isolated Zello runtime change accepted: $key.");
    check(!asrSettingsValidateOwnedBridgeMutations([$iso],[array_replace($iso,[$key=>$value])],
        ['zello'],$lifecycle,$error),"Isolated Zello form change accepted: $key.");
}
check(!asrSettingsProtectIsolatedZello([$iso],[],$error),'Stale form could remove isolated bridge.');
check(!asrSettingsProtectIsolatedZello([$iso],[$iso,$iso],$error),'Duplicate isolated bridge accepted.');
check(asrSettingsValidateDeletionPlan([$iso],[],'[{"bridgeId":"zello","owned":false}]',$lifecycle,$error)===null,
    'Generic deletion could orphan isolated service.');
ob_start();
asrSettingsBridgePanel($iso,[],[],$lifecycle);
$markup=(string)ob_get_clean();
check(!str_contains($markup,'class="asr-bridge-delete"')
    && str_contains($markup,'name="bridgeGainInDb[]" type="number" readonly')
    && str_contains($markup,'name="bridgeNode[]" readonly')
    && str_contains($markup,'data-zello-retire-preview')
    && str_contains($markup,'data-zello-retire-apply hidden disabled'),
    'Isolated Zello Settings did not expose separate guarded retirement controls.');
foreach(['v1.02','v1.03','v1.04','v1.05','v1.06','v1.07','v1.08','v1.09','v1.10','v1.14'] as $version) {
    $source=file_get_contents($root.'/compat/allscan-'.$version.'/asr-settings/settings-controller.php');
    check(str_contains($source,'function asrSettingsProtectIsolatedZello(')
        && str_contains($source,"asrSettingsProtectIsolatedZello(\$current['bridges']")
        && str_contains($source,'asrSettingsProtectIsolatedZello($existingBridges, $nextBridges, $error)'),
        "$version missing isolated Zello save guard.");
}

// Admins may edit only accounts below their own permission level, and a
// signed-out visitor on a private node receives branding-only runtime config.
$apiSource = file_get_contents($apiPath);
$saveStart = strpos($apiSource, 'function asr_settings_user_save(): array {');
$saveEnd = $saveStart === false ? false : strpos($apiSource, "\n}\n", $saveStart);
check($saveStart !== false && $saveEnd !== false, 'User save handler is missing from the API.');
final class AsrUserSaveStop extends RuntimeException {}
final class AsrUserSaveModelFixture {
    public array $saved = [];
    public string $error = '';
    public function __construct(private array $users) {}
    public function getUserById(int $id, int $permission): ?object { return isset($this->users[$id]) ? clone $this->users[$id] : null; }
    public function validateFields(object $user): bool { return true; }
    public function validatePassword(string $password): bool { return true; }
    public function update(object $user): bool { $this->saved[] = $user; return true; }
    public function add(object $user): bool { $this->saved[] = $user; return true; }
}
if (!defined('PERMISSION_NONE')) define('PERMISSION_NONE', 0);
$asrUserSaveSuper = false;
$asrUserSavePermission = 10;
function superUser(): bool { global $asrUserSaveSuper; return $asrUserSaveSuper; }
function userPermission($target = null): int { global $asrUserSavePermission; return $target === null ? $asrUserSavePermission : (int) $target->permission; }
function parseIntList(string $value): array { return []; }
function asr_error(string $message, int $status = 400): void { throw new AsrUserSaveStop($message, $status); }
function asr_settings_users_payload(): array { return ['ok' => true]; }
eval(substr($apiSource, $saveStart, $saveEnd - $saveStart + 2));
$userSaveAttempt = static function (int $actorPermission, bool $super, int $targetId, int $newPermission) use (&$asrUserSaveSuper, &$asrUserSavePermission): int {
    global $userModel, $user;
    $asrUserSaveSuper = $super;
    $asrUserSavePermission = $actorPermission;
    $user = (object) ['user_id' => 1, 'permission' => $actorPermission];
    $userModel = new AsrUserSaveModelFixture([
        2 => (object) ['user_id' => 2, 'permission' => 12, 'last_login' => 0],
        3 => (object) ['user_id' => 3, 'permission' => 10, 'last_login' => 0],
        4 => (object) ['user_id' => 4, 'permission' => 8, 'last_login' => 0],
    ]);
    $_POST = ['userId' => (string) $targetId, 'permission' => (string) $newPermission, 'name' => 'N0CALL', 'password' => 'changed'];
    try { asr_settings_user_save(); } catch (AsrUserSaveStop $stop) { return $stop->getCode(); }
    return 200;
};
$GLOBALS['asrUserSaveSuper'] = &$asrUserSaveSuper;
$GLOBALS['asrUserSavePermission'] = &$asrUserSavePermission;
check($userSaveAttempt(10, false, 2, 8) === 403, 'Admin could edit a Superuser account.');
check($userSaveAttempt(10, false, 3, 8) === 403, 'Admin could edit another Admin account.');
check($userSaveAttempt(10, false, 4, 2) === 200, 'Admin could not edit a lower-level account.');
check($userSaveAttempt(12, true, 3, 8) === 200, 'Superuser could not edit an Admin account.');
$runtimeStart = strpos($apiSource, "if (\$action === 'runtime-config') {");
$runtimeEnd = $runtimeStart === false ? false : strpos($apiSource, "\n}\n", $runtimeStart);
$runtimeBlock = $runtimeStart === false || $runtimeEnd === false ? '' : substr($apiSource, $runtimeStart, $runtimeEnd - $runtimeStart);
check(str_contains($runtimeBlock, 'if (!readOk())') && str_contains($runtimeBlock, "'bridges' => []")
    && str_contains($runtimeBlock, "'protectedBanIdentities' => []") && str_contains($runtimeBlock, "'resourceWarnings' => []"),
    'Signed-out runtime config on a private node is not limited to branding.');

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $prgFile) {
    $prgSource = (string) file_get_contents($prgFile);
    check(str_contains($prgSource, 'header(\'Location: \' . $prgTarget, true, 303)')
        && str_contains($prgSource, 'asr_settings_saved')
        && str_contains($prgSource, 'if(!empty($saveOk) && ($_SERVER[\'REQUEST_METHOD\'] ?? \'\') === \'POST\''),
        basename(dirname(dirname($prgFile))) . ': a successful Settings save redirects (303) so a refresh cannot resend the form.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $dragFile) {
    $dragSource = (string) file_get_contents($dragFile);
    check(str_contains($dragSource, 'window.scrollBy(0, -Math.ceil((80 - event.clientY) / 4) - 4)')
        && str_contains($dragSource, 'targetIsAbove ? event.clientY >= mid : event.clientY <= mid')
        && str_contains($dragSource, 'Accept the drop everywhere over the list'),
        basename(dirname(dirname($dragFile))) . ': dragging a bridge card accepts drops in gaps, scrolls near the page edge and does not flip between cards.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $keepFile) {
    $keepSource = (string) file_get_contents($keepFile);
    check(str_contains($keepSource, "A save must not erase what the installer recorded")
        && str_contains($keepSource, "'mmdvmService', 'analogBridgeService', 'emulatorService'")
        && str_contains($keepSource, "\$rawCardType !== 'ysf_net'"),
        basename(dirname(dirname($keepFile))) . ': a Settings save can erase the service names the installer recorded.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $serverFile) {
    $serverSource = (string) file_get_contents($serverFile);
    if(!str_contains($serverSource, 'data-bridge-setup-dmr-options-field')) continue;
    check(str_contains($serverSource, 'asr-setup-dmr-net-button') && str_contains($serverSource, 'Add Another DMR Network') && str_contains($serverSource, 'data-bridge-setup-path-note'), 'The Add Another DMR Network button or the greyed-out Net Bridge note is missing.');
    check(str_contains($serverSource, "var optionsDefault = isDmr ? (dmrOptionDefaults[dmrNetwork] || '') : '';") && str_contains($serverSource, "\$payload['host'] = 'hot.vkdmr.com'; \$payload['port'] = 55555;"), 'VKDMR server, port and options must also fill in for a Net Bridge row and when the form sends them blank.');
    check(str_contains($serverSource, "if(serverList.length === 1) { serverSelect.value = '0'") && str_contains($serverSource, "'label' => 'VKDMR hotspots'") && !str_contains($serverSource, 'Hotspots (hot.vkdmr.com)'), 'A network with one server (VKDMR) must pick it automatically and its label must not repeat the host.');
    check(str_contains($serverSource, "path === 'net' && (mode !== 'dmr' || dmrNetwork === 'tgif')) { setupPath.value = 'standard'") && strpos($serverSource, "setupPath.value = 'standard'; path = 'standard'; }\n\t\tif(setupId) setupId.value") !== false, 'The default bridge ID and card title must follow the Bridge Type after Net Bridge is switched off for TGIF.');
    check(str_contains($adminCss, '.asr-unified-net-bridge-header { flex-direction: column') && str_contains($adminCss, '.asr-setup-dmr-net-button:disabled') && str_contains($adminCss, '.asr-net-row-remove:disabled') && str_contains($serverSource, 'asrSettingsNetRemovalShort($rowWhy)'), 'The Net Bridge card header must stack on phones, disabled buttons must look disabled, and a refused Remove must say why next to the button.');
    check(str_contains($serverSource, 'All DMR networks are already on your Net Bridge.') && str_contains($serverSource, 'button.disabled = !left') && str_contains($serverSource, 'That network is already on your Net Bridge. Use Edit DMR on its card to change it.') && str_contains($serverSource, 'data-bridge-restart-note'), 'Add Another DMR Network must disable itself when every network is installed, the server must refuse a duplicate Net entry, and the AllStar-interruption line must be hidden when adding to an existing Net Bridge.');
    check(str_contains($serverSource, 'function asrSettingsDmrServerCatalog()')
        && str_contains($serverSource, 'data-bridge-setup-server-field')
        && str_contains($serverSource, "dmrOptionDefaults = {dmrplus: 'StartRef=4000;RelinkTime=15;UserLink=1;', vkdmr: 'StartRef=4000;RelinkTime=15;UserLink=1;'}")
        && str_contains($serverSource, "dmrNetwork === 'vkdmr') ? '55555'")
        && str_contains($serverSource, "input.value === (input.dataset.auto || '')"),
        basename(dirname(dirname($serverFile))) . ': the DMR form offers each network\'s server list, fills the public password, never replaces a typed value, and pre-fills the DMR+ and VKDMR options and port.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $keepTgFile) {
    $keepTgSource = (string) file_get_contents($keepTgFile);
    if(!str_contains($keepTgSource, 'data-bridge-setup-dmr-options-field')) continue;
    check(str_contains($keepTgSource, 'data-bridge-setup-keep-tg-field')
        && str_contains($keepTgSource, "['freedmr', 'systemx'].indexOf(dmrNetwork) !== -1")
        && str_contains($keepTgSource, "'TS' + slot + '=' + tg + ';'")
        && str_contains($keepTgSource, 'Network Options already has your own text, so it was left alone.'),
        basename(dirname(dirname($keepTgFile))) . ': the Keep my talkgroup connected choice is missing or can replace typed options.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $catalogFile) {
    $catalogSource = (string) file_get_contents($catalogFile);
    $catalogStart = strpos($catalogSource, 'function asrSettingsDmrServerCatalog()');
    $catalogEnd = strpos($catalogSource, 'function asrSettingsValidateDeletionPlan(');
    if($catalogStart === false || $catalogEnd === false) continue;
    $catalogName = basename(dirname(dirname($catalogFile)));
    $catalogCode = substr($catalogSource, $catalogStart, $catalogEnd - $catalogStart);
    check(!preg_match('/brandmeister/i', $catalogCode), $catalogName . ': a BrandMeister server is in the DMR server lists.');
    static $catalogCopy = 0;
    $catalogCopy++;
    $catalogTemp = tempnam(sys_get_temp_dir(), 'asr-catalog-');
    file_put_contents($catalogTemp, "<?php\n" . str_replace('function asrSettingsDmrServerCatalog()', 'function asrSettingsDmrServerCatalogUnderTest' . $catalogCopy . '()', $catalogCode));
    require $catalogTemp;
    unlink($catalogTemp);
    $catalogLists = call_user_func('asrSettingsDmrServerCatalogUnderTest' . $catalogCopy);
    check(array_keys($catalogLists) === array('freedmr', 'vkdmr', 'dmrplus', 'systemx', 'amcomm', 'adn'), $catalogName . ': unexpected networks in the DMR server lists (TGIF and Custom have none).');
    check(($catalogLists['vkdmr'][0]['host'] ?? '') === 'hot.vkdmr.com' && ($catalogLists['vkdmr'][0]['port'] ?? 0) === 55555, $catalogName . ': VKDMR hotspot server is not hot.vkdmr.com:55555.');
    foreach($catalogLists as $catalogNetwork => $catalogEntries) {
        check(count($catalogEntries) >= ($catalogNetwork === 'vkdmr' ? 1 : 10), $catalogName . ': ' . $catalogNetwork . ' server list is too short.');
        foreach($catalogEntries as $catalogEntry) {
            check(preg_match('/^[A-Za-z0-9.-]+$/', $catalogEntry['host']) === 1 && !preg_match('/(^|\.)bm[0-9]*\./i', $catalogEntry['host']), $catalogName . ': bad host in the ' . $catalogNetwork . ' list: ' . $catalogEntry['host']);
            check(trim($catalogEntry['label']) !== '' && $catalogEntry['port'] >= 1 && $catalogEntry['port'] <= 65535, $catalogName . ': bad label or port in the ' . $catalogNetwork . ' list.');
        }
    }
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $keepFile) {
    $keepSource = (string) file_get_contents($keepFile);
    check(str_contains($keepSource, "A save must not erase what the installer recorded")
        && str_contains($keepSource, "'mmdvmService', 'analogBridgeService', 'emulatorService'")
        && str_contains($keepSource, "\$rawCardType !== 'ysf_net'"),
        basename(dirname(dirname($keepFile))) . ': a Settings save can erase the service names the installer recorded.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $dragFile) {
    $dragSource = (string) file_get_contents($dragFile);
    check(str_contains($dragSource, 'window.scrollBy(0, -Math.ceil((80 - event.clientY) / 4) - 4)')
        && str_contains($dragSource, 'targetIsAbove ? event.clientY >= mid : event.clientY <= mid')
        && str_contains($dragSource, 'Accept the drop everywhere over the list'),
        basename(dirname(dirname($dragFile))) . ': dragging a bridge card accepts drops in gaps, scrolls near the page edge and does not flip between cards.');
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $limitFile) {
    $limitSource = (string) file_get_contents($limitFile);
    $limitName = basename(dirname(dirname($limitFile)));
    $limitStart = strpos($limitSource, 'function asrSettingsExpandBridgeRowsPost(');
    $limitEnd = strpos($limitSource, 'function asrSettingsInstallLimitError(');
    check($limitStart !== false && $limitEnd !== false && str_contains($limitSource, "define('ASR_MAX_BRIDGES', 100);")
        && str_contains($limitSource, 'if(!asrSettingsExpandBridgeRowsPost($error)) return [];')
        && str_contains($limitSource, "asrSettingsInstallLimitError(\$payload)"),
        $limitName . ': the bridge limit, the one-field bridge rows post or the install-time limit check is missing.');
    if($limitStart === false || $limitEnd === false) continue;
    static $limitCopy = 0;
    $limitCopy++;
    if(!defined('ASR_MAX_BRIDGES')) define('ASR_MAX_BRIDGES', 100);
    $limitTemp = tempnam(sys_get_temp_dir(), 'asr-limit-');
    file_put_contents($limitTemp, "<?php\n" . str_replace('function asrSettingsExpandBridgeRowsPost(', 'function asrSettingsExpandBridgeRowsPostUnderTest' . $limitCopy . '(', substr($limitSource, $limitStart, $limitEnd - $limitStart)));
    require $limitTemp;
    unlink($limitTemp);
    $expand = 'asrSettingsExpandBridgeRowsPostUnderTest' . $limitCopy;
    $mkRows = static function(int $n): array {
        $fields = ['bridgeId' => [], 'bridgeTitle' => [], 'bridgeMmdvmService' => []];
        for($i = 0; $i < $n; $i++) { $fields['bridgeId'][] = 'row_' . $i; $fields['bridgeTitle'][] = 'Title ' . $i; $fields['bridgeMmdvmService'][] = ''; }
        return ['rows' => $n, 'fields' => $fields];
    };
    foreach([24, 100] as $rowCount) {
        $_POST = ['bridgeRowsJson' => json_encode($mkRows($rowCount))];
        $err = '';
        check($expand($err) === true && $err === '' && count($_POST['bridgeId']) === $rowCount && $_POST['bridgeTitle'][$rowCount - 1] === 'Title ' . ($rowCount - 1) && !isset($_POST['bridgeRowsJson']),
            $limitName . ': ' . $rowCount . ' bridge rows sent as one field were not restored intact.');
    }
    $_POST = ['bridgeRowsJson' => json_encode($mkRows(101))]; $err = '';
    check($expand($err) === false && str_contains($err, 'A maximum of 100 bridge cards'), $limitName . ': 101 rows were not refused with the limit message.');
    $broken = $mkRows(24); $broken['rows'] = 25;
    $_POST = ['bridgeRowsJson' => json_encode($broken)]; $err = '';
    check($expand($err) === false && str_contains($err, 'No settings were saved'), $limitName . ': a row count that does not match was accepted.');
    $_POST = ['bridgeRowsJson' => substr(json_encode($mkRows(24)), 0, 500)]; $err = '';
    check($expand($err) === false && str_contains($err, 'No settings were saved'), $limitName . ': a cut-off bridge list was accepted.');
    $_POST = ['bridgeId' => ['a', 'b'], 'bridgeRowsExpected' => '3']; $err = '';
    check($expand($err) === false, $limitName . ': a plain post with a wrong row count was accepted.');
    $_POST = ['bridgeId' => ['a', 'b']]; $err = '';
    check($expand($err) === true, $limitName . ': a plain short post was refused.');
    $_POST = [];
}

foreach(glob($root . '/compat/allscan-v1.*/asr-settings/settings-controller.php') as $netFile) {
    $netSource = (string) file_get_contents($netFile);
    check(str_contains($netSource, '<option value="net">Net Bridge (shared, node 1999)</option>')
        && str_contains($netSource, "netOption.disabled = mode !== 'dmr' || dmrNetwork === 'tgif'")
        && str_contains($netSource, "values.set('setupBridgePath', 'standard')"),
        basename(dirname(dirname($netFile))) . ': Add Bridge cannot add a DMR network to the Net Bridge.');
}

$limitRows = [];
for($i = 0; $i < 100; $i++) $limitRows[] = ['id' => 'row_' . $i];
check(asrSettingsInstallLimitErrorFor(array_slice($limitRows, 0, 99), ['bridgeId' => 'brand_new']) === '', 'An install under the bridge limit was refused.');
check(str_contains(asrSettingsInstallLimitErrorFor($limitRows, ['bridgeId' => 'brand_new']), 'A maximum of 100 bridge cards') && str_contains(asrSettingsInstallLimitErrorFor($limitRows, []), 'Nothing was installed'), 'A new install past the bridge limit was not refused with a clear message.');
check(asrSettingsInstallLimitErrorFor($limitRows, ['bridgeId' => 'row_7']) === '', 'Re-installing an existing card at the bridge limit was refused.');

echo "ASR bridge Settings self-test passed\n";
