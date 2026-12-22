#!/usr/bin/env php
<?php
declare(strict_types=1);

require_once __DIR__ . '/../compat/allscan-v1.02/include/asrBridgeStatus.php';

function assertPrivacy(bool $condition, string $message): void {
    if (!$condition) throw new RuntimeException($message);
}

$controls = asrPublicBridgeControls([
    'dmr_net' => [
        'ready' => false,
        'linked' => true,
        'digitalLinked' => true,
        'allstarLinked' => false,
        'currentTg' => '3100',
        'currentDestination' => '3100',
        'currentDestinationLabel' => 'Example',
        'reason' => 'DMR backend not ready: private detail.',
        'missing' => ['private detail'],
        'abinfoAvailable' => true,
    ],
    '../invalid' => ['reason' => 'must not survive'],
]);
assertPrivacy(isset($controls['dmr_net']), 'valid bridge control was removed');
assertPrivacy(($controls['dmr_net']['ready'] ?? true) === false, 'ready state was not preserved');
assertPrivacy(($controls['dmr_net']['linked'] ?? false) === true, 'linked state was not preserved');
assertPrivacy(($controls['dmr_net']['currentTg'] ?? '') === '3100', 'current destination was not preserved');
assertPrivacy(!array_key_exists('reason', $controls['dmr_net']), 'backend reason reached the public payload');
assertPrivacy(!array_key_exists('missing', $controls['dmr_net']), 'missing readiness details reached the public payload');
assertPrivacy(!array_key_exists('abinfoAvailable', $controls['dmr_net']), 'internal availability flag reached the public payload');
assertPrivacy(!isset($controls['../invalid']), 'invalid bridge ID reached the public payload');

$live = asrPublicBridgeLiveStatuses([
    'standard' => ['warning' => 'Standard runtime warning.'],
    'dmr_net' => ['warning' => 'Detailed backend path failure.'],
    'ysf_net' => ['warning' => '-'],
], [
    ['id' => 'standard', 'cardType' => 'standard'],
    ['id' => 'dmr_net', 'cardType' => 'dmr_net'],
    ['id' => 'ysf_net', 'cardType' => 'ysf_net'],
]);
assertPrivacy(($live['standard']['warning'] ?? '') === 'Standard runtime warning.', 'standard warning was changed');
assertPrivacy(
    ($live['dmr_net']['warning'] ?? '') === 'Bridge status needs attention. Review Bridge Settings.',
    'Net Bridge warning was not made generic',
);
assertPrivacy(($live['ysf_net']['warning'] ?? 'unexpected') === '', 'empty Net Bridge warning was not normalized');

if (is_file(__DIR__ . '/../asr-api.php')) {
$api = file_get_contents(__DIR__ . '/../asr-api.php');
$start = strpos($api, "if (\$action === 'standard-bridge-link') {");
$end = strpos($api, "if (\$action === 'standard-bridge-repair') {", $start);
assertPrivacy($start !== false && $end !== false, 'standard link action missing');
$route = substr($api, $start, $end - $start);
foreach (['asr_require_post()', 'asr_require_same_origin()', 'asr_require_admin()', 'asr-standard-link', 'escapeshellarg($verb)', 'escapeshellarg($bridgeId)'] as $guard) {
    assertPrivacy(str_contains($route, $guard), 'standard link action missing guard: ' . $guard);
}
assertPrivacy(!str_contains($route, 'asr_require_modify()'), 'standard link control must be admin-only (#685)');
$start = strpos($api, "if (\$action === 'beacon-control') {");
$end = strpos($api, "if (\$action === 'standard-bridge-link') {", $start);
assertPrivacy($start !== false && $end !== false, 'Beacon control action missing');
$route = substr($api, $start, $end - $start);
// #685: every Beacon verb, connect and disconnect included, needs an administrator.
assertPrivacy(str_contains($route, 'asr_require_admin();') && !str_contains($route, 'asr_require_modify()'), 'Beacon control must be admin-only (#685)');
}
$api = file_get_contents(__DIR__ . '/../server/asr-api.php');
$start = strpos($api, 'function asr_beacon_card_entry(');
$end = strpos($api, 'function asr_standard_bridge_live_statuses()', $start);
assertPrivacy($start !== false && $end !== false, 'Beacon card sanitizer missing');
eval(substr($api, $start, $end - $start));
$now = time();
$entry = ['online'=>true, 'linked'=>true, 'transport_linked'=>true, 'role'=>'relay',
    'current_user'=>'N0RELAY', 'last_source_user'=>'N0QA', 'last_source_epoch'=>$now-2,
    'roster_authoritative'=>true, 'beacon_participants'=>[
        ['callsign'=>'N0QA/P', 'joined_epoch'=>$now-20, 'id'=>'private-id'],
        ['callsign'=>'N0QA/P', 'joined_epoch'=>$now-20]],
    'audio_meter'=>['inboundpeak'=>0.5, 'outboundrms'=>0.1, 'secret'=>999],
    'key'=>'synthetic-secret'];
$clean = asr_beacon_card_entry($entry, $now);
assertPrivacy($clean['role'] === 'relay' && $clean['current_user'] === '' && $clean['last_source_user'] === 'N0QA', 'Beacon relay identity incorrect');
assertPrivacy(count($clean['beacon_participants']) === 1 && $clean['beacon_participants'][0]['connected_since_epoch'] === $now-20, 'Beacon roster or join time incorrect');
assertPrivacy(!str_contains(json_encode($clean), 'private-id') && !str_contains(json_encode($clean), 'synthetic-secret'), 'Beacon private metadata leaked');
assertPrivacy($clean['audio_meter'] === ['inboundpeak'=>0.5, 'outboundrms'=>0.1], 'Beacon meter validation failed');
$entry['online'] = false; $entry['roster_authoritative'] = false;
$clean = asr_beacon_card_entry($entry, $now);
assertPrivacy($clean['role'] === 'idle' && $clean['audio_meter'] === null && !$clean['beacon_participants'], 'Beacon offline data not suppressed');

// Exercise the actual full dashboard and fast collector API during a
// recurring watcher outage, not just the root snapshot freshness check.
function loadWatcherApiRange(string $api, string $first, string $last): void {
    $start = strpos($api, 'function ' . $first . '(');
    $end = strpos($api, 'function ' . $last . '(', $start + 1);
    assertPrivacy($start !== false && $end !== false, 'watcher API boundary missing');
    eval(substr($api, $start, $end - $start));
}
function asrRuntimeFilePath($name) { return $GLOBALS['watcherDir'] . '/' . $name; }
function asr_secure_root_json($path) { return $GLOBALS['watcherFixture']; }
function asr_raw_runtime_config() { return ['bridges'=>[
    ['id'=>'ysf','mode'=>'ysf','node'=>'1002','cardType'=>'standard'],
    ['id'=>'m17','mode'=>'m17','node'=>'1004','cardType'=>'standard'],
    ...($GLOBALS['extraBridges'] ?? []),
]]; }
function asr_runtime_config() { return asr_raw_runtime_config(); }
function asr_bridge_mode($bridge) { return $bridge['mode']; }
function asr_bridge_audio_pcm($id) { return null; }
function asr_dmr_net_live_statuses() { return []; }
function asr_ysf_net_live_statuses() { return []; }
function asr_next_mode_statuses() { return $GLOBALS['watcherBackend']; }
function asr_display_only_bridge_link_statuses($config) { return ['ysf'=>['active'=>false,'role'=>'idle','state'=>'AllStar linked','allstar_linked'=>true]]; }
function asr_dmr_net_control_statuses() { return []; }
function asr_ysf_net_control_statuses() { return []; }
function asr_standard_link_control_available() { return false; }
function asr_bridge_clients_state() { return []; }
function asr_bridge_path_kicked($bridge) { return []; }  // no Kick filter on this fixture host (#708)
loadWatcherApiRange($api, 'asr_standard_bridge_live_statuses', 'asr_zello_connection_evidence');
loadWatcherApiRange($api, 'asr_bridge_status_payload', 'asr_fast_ysf_net_activity_payload');
$watcherDir = sys_get_temp_dir() . '/asr-watcher-api-' . bin2hex(random_bytes(8));
mkdir($watcherDir, 0700);
try {
    $legacy = ['ysf'=>['active'=>true,'role'=>'source','current_user'=>'N0OLD','last_source_user'=>'N0OLD'],
        'm17'=>['active'=>true,'role'=>'source','current_user'=>'N0OLD']];
    $file = asrRuntimeFilePath('bridge-live.json');
    file_put_contents($file, json_encode($legacy));
    touch($file, time()-60); clearstatcache(true, $file);
    $watcherBackend = ['live'=>['m17'=>['active'=>true,'role'=>'source','current_user'=>'N0LIVE']], 'controls'=>[]];
    foreach ([0, 3, 11, 30, 0] as $i=>$age) {
        $call = $i===4 ? 'N0NEW' : 'N0FRESH';
        $watcherFixture = ['updated_epoch'=>time()-$age, 'bridges'=>['ysf'=>['node'=>'1002','role'=>'source','current_user'=>$call]]];
        $full = asr_bridge_status_payload()['bridge'];
        $fast = asr_fast_standard_activity_payload()['cards'];
        if ($age <= 10) {
            assertPrivacy($full['ysf']['current_user'] === $call && $fast['ysf']['callsign'] === $call, 'fresh collector identity lost');
        } else {
            assertPrivacy(!isset($fast['ysf']) && empty($full['ysf']['active']) && empty($full['ysf']['current_user']), 'expired stock fallback resurrected stale Standard TX');
            assertPrivacy(($full['ysf']['allstar_linked'] ?? false) === true, 'independent link evidence lost during collector outage');
            assertPrivacy(($full['ysf']['health_severity'] ?? '') === 'warning', 'collector outage not visible');
        }
        assertPrivacy($full['m17']['current_user'] === 'N0LIVE', 'fresh independent backend evidence suppressed');
    }
    // Fresh legacy producer remains a supported fallback; no global stock
    // AllScan runtime mutation or protocol-specific ownership change.
    touch($file, time()); clearstatcache(true, $file);
    $watcherFixture = null;
    $full = asr_bridge_status_payload()['bridge'];
    assertPrivacy($full['ysf']['current_user'] === 'N0OLD', 'fresh legacy fallback lost');
} finally { unlink($file); rmdir($watcherDir); }

// A configured D-Star Standard Bridge must reach the dashboard (#638):
// the runtime bridge list and the live-status sanitizer both keep it.
foreach (['asr_bridge_mode', 'asr_is_supported_bridge'] as $real) {
    $start = strpos($api, 'function ' . $real . '(');
    $end = strpos($api, "\n}\n", $start);
    assertPrivacy($start !== false && $end !== false, $real . ' missing');
    assertPrivacy(strpos(substr($api, $start, $end - $start), "'dstar'") !== false,
        $real . ' does not list the D-Star mode; the dashboard would drop the D-Star bridge');
}
$extraBridges = [['id'=>'dstar','mode'=>'dstar','node'=>'1006','cardType'=>'standard']];
$watcherFixture = ['updated_epoch'=>time(), 'bridges'=>['dstar'=>['node'=>'1006','role'=>'idle','linked'=>true,
    'reflector'=>'XLX641','module'=>'A','link_protocol'=>'DCS','online'=>true]]];
$standard = asr_standard_bridge_live_statuses();
assertPrivacy(isset($standard['dstar']) && $standard['dstar']['linked'] === true
    && $standard['dstar']['reflector'] === 'XLX641' && $standard['dstar']['module'] === 'A'
    && $standard['dstar']['link_protocol'] === 'DCS', 'D-Star live status dropped or link state lost');
$extraBridges = [];

echo "ASR bridge-status privacy self-test: ok\n";
