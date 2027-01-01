<?php
declare(strict_types=1);
// Exercise the actual API functions with temporary runtime files and no node IO.
$source = $argv[1] ?? dirname(__DIR__) . '/asr-api.php';
$api = file_get_contents($source);
function load_api_range(string $api, string $start, string $end): void {
    $a = strpos($api, 'function ' . $start . '(');
    $b = strpos($api, 'function ' . $end . '(', $a ?: 0);
    if ($a === false || $b === false) throw new RuntimeException('API test boundary missing');
    eval(substr($api, $a, $b - $a));
}
function check(bool $ok, string $message): void { if (!$ok) throw new RuntimeException($message); }
$dir = sys_get_temp_dir() . '/asr-zello-count-' . bin2hex(random_bytes(8));
mkdir($dir, 0700);
function asrRuntimeFilePath($name) { return $GLOBALS['dir'] . '/' . $name; }
function asr_standard_bridge_live_statuses() { return []; }
function asr_dmr_net_live_statuses() { return []; }
function asr_ysf_net_live_statuses() { return []; }
function asr_next_mode_statuses() { return ['live'=>[], 'controls'=>[]]; }
// Capability probing is a host boundary; keep this API test independent of
// installed helpers, Asterisk, and the Docker broker.
function asr_standard_link_control_available(): bool { return false; }
function asr_runtime_config() { return ['bridges'=>[
    ['id'=>'zello','mode'=>'zello','node'=>'1006','cardType'=>'standard','manualDisconnect'=>true,'zelloRuntimeProfile'=>$GLOBALS['profile'] ?? ''],
    ['id'=>'ysf','mode'=>'ysf','node'=>'1002','cardType'=>'standard'],
    ['id'=>'ysf_net','mode'=>'ysf','node'=>'1999','cardType'=>'ysf_net'],
]]; }
function asr_display_only_bridge_link_statuses($config) { return []; }
function asrPublicBridgeLiveStatuses($bridge, $config) { return $bridge; }
function asrPublicBridgeControls($controls) { return $controls; }
function asr_dmr_net_control_statuses() { return []; }
function asr_ysf_net_control_statuses() { return []; }
function asr_secure_service_runtime_json($path, $directory) {
    if ($path === '/opt/allscan-reimagined-bridges/zello/dashboard/external-dashboard.json')
        return $GLOBALS['external'] ?? null;
    if ($path === '/run/allscan-reimagined-bridge-control/zello-dashboard.json')
        return $GLOBALS['published'] ?? null;
    return null;
}
function asr_zello_connection_evidence($runtime, $now) { return true; }
function asr_bridge_mode($row) { return $row['mode'] ?? $row['id']; }
function asr_tgif_node_status() { return []; }
function asr_bridge_path_kicked($bridge) { return []; }  // no Kick filter on this fixture host (#708)
function asrClientIdentityKeys($row) { return isset($row['name']) ? ['name:' . strtolower($row['name'])] : []; }
load_api_range($api, 'asr_decode_json_payload', 'asr_extract_callsign');
load_api_range($api, 'asr_bridge_status_payload', 'asr_fast_standard_activity_payload');
load_api_range($api, 'asr_zello_fast_relay_payload', 'asr_valid_ysf_net_config');
load_api_range($api, 'asr_pcm_audio_meter', 'asr_bridge_audio_pcm');
try {
    $now = time();
    $old = ['name'=>'N0OLD','last_seen_epoch'=>$now-115200];
    $old2 = ['name'=>'N0OLD2','last_seen_epoch'=>$now-129600];
    $fresh = ['name'=>'N0NEW','last_tx_epoch'=>$now-10];
    $recent = ['name'=>'N0RECENT','last_seen_epoch'=>$now-3500];
    $overAnHour = ['name'=>'N0HOUR','last_seen_epoch'=>$now-3700];
    $future = ['name'=>'N0FUTURE','last_tx_epoch'=>$now+1000];
    $event = ['name'=>'N0OLD','epoch'=>$now-115200,'duration_seconds'=>4];
    file_put_contents($dir.'/connected-clients.json', json_encode(['zello'=>[$fresh], 'ysf'=>[['name'=>'N0YSF','last_seen_epoch'=>$now-10]], '_asr_meta'=>['zello'=>['kind'=>'recent','mode'=>'zello'],'ysf'=>['kind'=>'current','mode'=>'ysf']]]));
    $payload = asr_bridge_status_payload();
    check($payload['clientCounts']['zello'] === 0 && $payload['clientCounts']['ysf'] === 1, 'fallback talker rows counted as connected, or YSF count changed');
    check(($payload['controls']['zello']['manualDisconnect'] ?? null) === true, 'saved Zello hold not exposed');
    check(($payload['controls']['ysf']['manualDisconnect'] ?? null) === false, 'manual hold leaked to another Standard Bridge');
    check(($payload['controls']['zello']['standardLinkControl'] ?? null) === false && ($payload['controls']['ysf']['standardLinkControl'] ?? null) === false, 'control advertised without host capability');
    check(!array_key_exists('manualDisconnect', $payload['controls']['ysf_net'] ?? []), 'Standard hold exposed on Net Bridge');
    $write = function(array $rows) use ($dir,$event) { file_put_contents($dir.'/zello-talkers.json',json_encode(['recent_users'=>$rows,'tx_events'=>[$event],'last_user'=>'N0OLD','active'=>false])); };
    $write([$old,$old2]); $payload=asr_bridge_status_payload();
    check($payload['clientCounts']['zello'] === 0 && $payload['clients']['zello'] === [] && $payload['bridge']['zello']['recent_users'] === [], 'stale Zello records survived or counted');
    check($payload['bridge']['zello']['last_source_epoch'] === $event['epoch'] && count($payload['bridge']['zello']['tx_events']) === 1, 'history/activity evidence altered');
    $write([$fresh,$recent,$overAnHour,$old,$future,['name'=>'N0UNKNOWN'],['last_tx_epoch'=>$now]]); $payload=asr_bridge_status_payload();
    check($payload['clientCounts']['zello'] === 0 && count($payload['clients']['zello']) === 2, 'fresh talkers must remain history, not connected users');
    check($payload['clients']['zello'] === $payload['bridge']['zello']['recent_users'] && $payload['clientMeta']['zello']['kind'] === 'recent', 'history provenance or card rows differ');
    check($payload['bridge']['zello']['online'] === true && $payload['clientCounts']['ysf'] === 1, 'online state or other bridge count changed');
    // Opt-in external profile must not accept legacy fallback, even if newer.
    $GLOBALS['profile'] = 'external-isolated-v1';
    file_put_contents($dir.'/zello-relay.json', json_encode(['active'=>true,'updated_epoch_ms'=>(int)(microtime(true)*1000)]));
    $payload = asr_bridge_status_payload();
    check($payload['bridge']['zello']['online'] === null && !$payload['bridge']['zello']['active'], 'missing secure feed not fail-closed');
    check($payload['clients']['zello'] === [] && !$payload['bridge']['zello']['tx_events'], 'legacy history leaked into external profile');
    check(!asr_zello_fast_relay_payload()['active'], 'legacy fast relay leaked');
    check(asr_bridge_clients_payload()['zello'] === [], 'legacy clients endpoint leaked');
    $sample = microtime(true);
    $GLOBALS['external'] = ['schema'=>1, 'sampleEpoch'=>$sample,
        'status'=>['channelReady'=>true], 'talkers'=>['active'=>true,'current_user'=>'N0FIXTURE',
            'last_user'=>'N0FIXTURE','recent_users'=>[['name'=>'N0FIXTURE','last_tx_epoch'=>$now]],'tx_events'=>[]],
        'relay'=>['active'=>false,'updated_epoch_ms'=>(int)($sample*1000)],
        'pcm'=>['inboundAudioEpoch'=>$sample,'inboundAudioPeak'=>16384,'inboundAudioRms'=>8192]];
    $payload=asr_bridge_status_payload();
    check($payload['bridge']['zello']['role']==='source' && $payload['bridge']['zello']['current_user']==='N0FIXTURE', 'external incoming talker missing');
    check($payload['bridge']['zello']['audio_meter']['inboundpeak']===.5 && $payload['clientCounts']['zello']===0, 'external PCM or count wrong');
    check(count(asr_bridge_clients_payload()['zello']) === 1, 'external clients endpoint missing recent talker');
    $GLOBALS['external']['talkers']['active']=false;
    $GLOBALS['external']['relay']['active']=true;
    $payload=asr_bridge_status_payload();
    check($payload['bridge']['zello']['role']==='relay' && asr_zello_fast_relay_payload()['active'], 'external relay missing');
    $GLOBALS['external']['sampleEpoch']=$sample-2;
    $payload=asr_bridge_status_payload();
    check($payload['bridge']['zello']['online']===null && !$payload['bridge']['zello']['active'], 'stale external evidence accepted');
    check(!asr_zello_fast_relay_payload()['active'], 'stale fast relay accepted');
    check(count($payload['bridge']['zello']['recent_users'])===1 && $payload['bridge']['zello']['audio_meter']===null
        && count(asr_bridge_clients_payload()['zello'])===1, 'one late sample blanked the recent talkers');
    $GLOBALS['external']['sampleEpoch']=$sample-61;
    check(asr_zello_external_dashboard()===null, 'abandoned feed still used');
    // Docker: the published host file is used, so no broker call is needed.
    $GLOBALS['published']=['schema'=>1,'sampleEpoch'=>microtime(true)] + $GLOBALS['external'];
    $GLOBALS['published']['sampleEpoch']=microtime(true); $GLOBALS['external']=null;
    check((asr_zello_external_dashboard()['status']['channelReady'] ?? null)===true, 'published host snapshot ignored');
    $GLOBALS['external']=$GLOBALS['published']; $GLOBALS['published']=null;
    $GLOBALS['external']['sampleEpoch']=$sample+60;
    check(asr_zello_external_dashboard()===null, 'future external sample accepted');
    echo "Zello connected-count and external dashboard API regression: PASS\n";
} finally { foreach (glob($dir.'/*') as $file) unlink($file); rmdir($dir); }
