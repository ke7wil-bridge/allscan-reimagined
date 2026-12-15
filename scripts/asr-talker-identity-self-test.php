#!/usr/bin/env php
<?php
require_once dirname(__DIR__) . '/compat/allscan-v1.02/astapi/asrTalkerIdentity.php';

function check($condition, $message) {
	if(!$condition) throw new RuntimeException($message);
}

$events = [
	['event'=>'tx_start','mode'=>'YSF','callsign'=>'KQ6K','module'=>'A','epoch'=>1791321974],
	['event'=>'tx_stop','mode'=>'YSF','callsign'=>'KQ6K','module'=>'A','epoch'=>1791322050],
	['event'=>'tx_start','mode'=>'YSF','callsign'=>'KQ6K','module'=>'A','epoch'=>1791322063],
	['event'=>'tx_stop','mode'=>'YSF','callsign'=>'KQ6K','module'=>'A','epoch'=>1791322068],
];
$astdb = tempnam(sys_get_temp_dir(), 'asr-talker-astdb-');
file_put_contents($astdb, "497170|KQ6K|145.585|Moorpark, CA\n497171|KQ6K|446.02|Moorpark, CA\n3100001|KO6LUZ|DMR|Mesa, Arizona\n3100002|SRVPROBA|YSF|Belgrade, Serbia\n");

$nodeDatabase = [
	'63916' => ['63916', 'NY7S', '147.300', 'Sun City West, Arizona'],
	'53430' => ['53430', 'KE7WIL', 'Full-Duplex 4 Life', 'Phoenix, Arizona'],
];
$echo = asrSelectCurrentTalker([
    ['node'=>'3069556', 'info'=>'*HAM* [EchoLink 69556]', 'keyed'=>'yes'],
], '674982', '', ['3069556'=>['3069556','WRONG','Wrong','Wrong']], 100);
check($echo['info'] === '*HAM*' && $echo['source'] === 'EchoLink' && $echo['network_node'] === '69556' && $echo['description'] === 'EchoLink 69556', 'EchoLink conference attribution failed');
check(asrEnrichAllStarTalker($echo, []) === $echo, 'EchoLink enrichment is not idempotent');
$unknownEcho = asrEnrichAllStarTalker(['node'=>'3069556','info'=>'WRONG [EchoLink 123]','source'=>'AllStar'], []);
check($unknownEcho['info'] === 'Unknown EchoLink', 'unverified EchoLink identity accepted');
$echoState = asrAdvanceTalkerState(null, $echo, [], 100);
$echoState = asrAdvanceTalkerState($echoState['current'], null, [], 105);
check($echoState['history'][0]['duration'] === 5 && $echoState['history'][0]['source'] === 'EchoLink', 'EchoLink duration or history source lost');

$ordinaryCurrent = asrEnrichAllStarTalker([
	'node'=>'63916', 'info'=>'NY7S 147.300 Sun City West, Arizona',
	'source'=>'AllStar', 'started_epoch'=>1791322064,
], $nodeDatabase);
check($ordinaryCurrent['info'] === 'NY7S', 'ordinary AllStar callsign was not separated from its node metadata');
check($ordinaryCurrent['description'] === '147.300', 'ordinary AllStar description was not restored from ASTDB');
check($ordinaryCurrent['location'] === 'Sun City West, Arizona', 'ordinary AllStar location was not restored from ASTDB');

$ordinaryHistory = asrEnrichAllStarTalkers(json_decode(json_encode([
	['node'=>'63916', 'info'=>'NY7S 147.300 Sun City West, Arizona', 'source'=>'AllStar', 'event_epoch'=>1791322067],
	['node'=>'53430', 'info'=>'KE7WIL Full-Duplex 4 Life  Phoenix, Arizona', 'source'=>'AllStar', 'event_epoch'=>1791322050],
]), true), $nodeDatabase);
check(count($ordinaryHistory) === 2, 'ordinary AllStar history events were lost or deduplicated');
check($ordinaryHistory[0]['description'] === '147.300' && $ordinaryHistory[0]['location'] === 'Sun City West, Arizona', 'persisted 63916 history metadata was not repaired');
check($ordinaryHistory[1]['description'] === 'Full-Duplex 4 Life' && $ordinaryHistory[1]['location'] === 'Phoenix, Arizona', 'persisted 53430 history metadata was not repaired');

$unknown = ['node'=>'7654321', 'info'=>'UNKNOWN Mixed Metadata', 'source'=>'AllStar'];
check(asrEnrichAllStarTalker($unknown, $nodeDatabase) === $unknown, 'unknown-node fallback metadata was modified without an exact ASTDB match');
$privateTransport = ['node'=>'1999', 'info'=>'KQ6K', 'source'=>'YSF', 'transport'=>'Net Bridge'];
check(asrEnrichAllStarTalker($privateTransport, $nodeDatabase) === $privateTransport, 'Net Bridge identity was modified by ordinary AllStar enrichment');

$localCos = asrSelectCurrentTalker([
	['node'=>'1', 'info'=>'COS-Detected', 'keyed'=>'', 'cos_keyed'=>1, 'tx_keyed'=>1],
	['node'=>'53430', 'info'=>'KE7WIL Full-Duplex 4 Life Phoenix, Arizona', 'keyed'=>'no', 'cos_keyed'=>0, 'tx_keyed'=>0],
], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, 1791834000);
check($localCos['node'] === '63916', 'local COS was not attributed to the configured local node');
check($localCos['info'] === 'NY7S', 'local COS did not resolve the repeater callsign');
check($localCos['description'] === '147.300' && $localCos['location'] === 'Sun City West, Arizona', 'local COS card metadata was not separated');
check($localCos['started_epoch'] === 1791834000, 'local COS talker start time was not retained');

$txOnly = asrSelectCurrentTalker([
	['node'=>'1', 'info'=>'TX-Detected', 'keyed'=>'', 'cos_keyed'=>0, 'tx_keyed'=>1],
], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, 1791834001);
check($txOnly === null, 'transmitter-only activity was incorrectly shown as a local RF talker');

$remoteWins = asrSelectCurrentTalker([
	['node'=>'1', 'info'=>'COS-Detected', 'keyed'=>'', 'cos_keyed'=>1, 'tx_keyed'=>1],
	['node'=>'53430', 'info'=>'KE7WIL Full-Duplex 4 Life Phoenix, Arizona', 'keyed'=>'yes', 'last_keyed'=>'00:00:03'],
], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, 1791834002);
check($remoteWins['node'] === '53430' && $remoteWins['info'] === 'KE7WIL', 'a keyed linked node did not retain priority over the local COS fallback');
check($remoteWins['description'] === 'Full-Duplex 4 Life' && $remoteWins['location'] === 'Phoenix, Arizona', 'linked AllStar metadata regressed during talker selection');

$idle = asrSelectCurrentTalker([
	['node'=>'1', 'info'=>'NO CONNECTION', 'keyed'=>'', 'cos_keyed'=>0, 'tx_keyed'=>0],
	['node'=>'53430', 'info'=>'KE7WIL Full-Duplex 4 Life Phoenix, Arizona', 'keyed'=>'no'],
], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, 1791834003);
check($idle === null, 'idle status produced a false talker');

$state = asrAdvanceTalkerState(null, $localCos, [], 1791834000);
check($state['current']['started_epoch'] === 1791834000 && !$state['history_changed'], 'local COS did not start a new current-talker event');
$steadyLocal = asrSelectCurrentTalker([
	['node'=>'1', 'info'=>'COS-Detected', 'cos_keyed'=>1, 'tx_keyed'=>1],
], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, 1791834004);
$state = asrAdvanceTalkerState($state['current'], $steadyLocal, $state['history'], 1791834004);
check($state['current']['started_epoch'] === 1791834000 && count($state['history']) === 0, 'steady local COS reset duration or created duplicate history');
$state = asrAdvanceTalkerState($state['current'], null, $state['history'], 1791834007);
check($state['current'] === null && $state['history_changed'], 'local COS release did not close the current-talker event');
check($state['history'][0]['node'] === '63916' && $state['history'][0]['duration'] === 7 && $state['history'][0]['event_epoch'] === 1791834007, 'local COS history lost node, duration, or event time');

for($event = 1; $event <= 14; $event++) {
	$start = 1791834010 + ($event * 30);
	$next = asrSelectCurrentTalker([
		['node'=>'1', 'info'=>'COS-Detected', 'cos_keyed'=>1, 'tx_keyed'=>1],
	], '63916', 'NY7S 147.300 Sun City West, Arizona', $nodeDatabase, $start);
	$state = asrAdvanceTalkerState($state['current'], $next, $state['history'], $start);
	$state = asrAdvanceTalkerState($state['current'], null, $state['history'], $start + $event);
}
check(count($state['history']) === 12, 'talker history did not remain capped at twelve transmission events');
check(array_slice(array_column($state['history'], 'duration'), 0, 4) === [14, 13, 12, 11], 'repeated local transmissions were lost, deduplicated, or misordered');

// Every observed release/re-key is a distinct transmission.
$allstar = ['node'=>'674981', 'info'=>'KN4EWT', 'source'=>'AllStar'];
$rekey = asrAdvanceTalkerState(null, $allstar, [], 1791835000);
$rekey = asrAdvanceTalkerState($rekey['current'], null, $rekey['history'], 1791835010);
$rekey = asrAdvanceTalkerState($rekey['current'], $allstar, $rekey['history'], 1791835012);
check(count($rekey['history']) === 1 && $rekey['current']['started_epoch'] === 1791835012 && !$rekey['history_changed'],
	'a quick re-key did not reset the clock and preserve history');
$rekey = asrAdvanceTalkerState($rekey['current'], null, $rekey['history'], 1791835020);
check(array_column($rekey['history'], 'duration') === [8, 10], 'separate transmission durations were lost');
$rekey = asrAdvanceTalkerState($rekey['current'], $allstar, $rekey['history'], 1791835030);
check(count($rekey['history']) === 2 && $rekey['current']['started_epoch'] === 1791835030, 'a separate re-key was merged');
check(count(array_unique(array_column($state['history'], 'info'))) === 1 && $state['history'][0]['info'] === 'NY7S', 'local callsign did not survive repeated talker history events');

$latched = asrEnrichBridgeTalker([
	'node'=>'1001', 'info'=>'KQ6K', 'source'=>'YSF', 'transport'=>'Bridge',
	'started_epoch'=>1791322064, 'event_epoch'=>1791322067,
], [], $astdb);
check($latched['info'] === 'KQ6K' && $latched['source'] === 'YSF', 'real identity regressed without ephemeral event data');
check($latched['description'] === 'Multi-Mode Bridge' && $latched['location'] === 'Moorpark, CA', 'latched identity metadata was not restored after refresh');



$genericUrf = asrEnrichBridgeTalker([
	'node'=>'1001', 'info'=>'URFWIL Multi-Mode Bridge', 'source'=>'AllStar',
	'started_epoch'=>1791500000, 'event_epoch'=>1791500002,
], [], $astdb);
check($genericUrf === null, 'unproven node 1001 transport leaked into Talker history');
$genericNet = asrEnrichBridgeTalker([
	'node'=>'1999', 'info'=>'Unified Net Bridge', 'source'=>'AllStar',
	'started_epoch'=>1791500000, 'event_epoch'=>1791500002,
], [], $astdb);
check($genericNet === null, 'unproven node 1999 transport leaked into Talker history');

$netLatched = asrEnrichBridgeTalker([
	'node'=>'1999', 'info'=>'KQ6K', 'source'=>'YSF', 'transport'=>'Net Bridge',
	'started_epoch'=>1791322064, 'event_epoch'=>1791322067,
], [], $astdb);
check($netLatched['info'] === 'KQ6K' && $netLatched['source'] === 'YSF', 'node 1999 real identity regressed after refresh');
check($netLatched['transport'] === 'Net Bridge', 'node 1999 transport context was not restored after refresh');
check($netLatched['location'] === 'Moorpark, CA', 'node 1999 latched metadata was not restored after refresh');

$bridgeEvidence = asrBridgeTalkerEvidenceFromPayloads([
	'bridges' => [
		['id'=>'dmr', 'mode'=>'dmr', 'node'=>'1883', 'title'=>'DMR Bridge'],
		['id'=>'ysf', 'mode'=>'ysf', 'node'=>'1889', 'title'=>'YSF Bridge'],
		['id'=>'p25', 'mode'=>'p25', 'node'=>'1887', 'title'=>'P25 Bridge'],
		['id'=>'zello', 'mode'=>'zello', 'node'=>'1001', 'title'=>'Zello Bridge'],
	],
], [[
	'bridges' => [
		'dmr' => ['node'=>'1883', 'role'=>'idle', 'tx_events'=>[
			['callsign'=>'KO6LUZ', 'start_epoch'=>1791834557, 'epoch'=>1791834559, 'duration_seconds'=>2],
		]],
		'ysf' => ['node'=>'1889', 'role'=>'source', 'current_user'=>'SRVPROBA', 'active_start_epoch'=>1791834600],
		'p25' => ['node'=>'1887', 'recentTalkers'=>[
			['callsign'=>'N0CALL', 'startEpoch'=>1791834700, 'eventEpoch'=>1791834704, 'duration'=>4],
		]],
	],
]], [
	'active'=>false,
	'recent_users'=>[['name'=>'ny2us', 'last_seen_epoch'=>1791834800]],
]);
check(count($bridgeEvidence['nodes']) === 4, 'configured bridge transport map is incomplete');

$dmrHistory = asrEnrichBridgeTalker([
	'node'=>'1883', 'info'=>'DMR Bridge', 'description'=>'Bridge', 'source'=>'AllStar',
	'duration'=>1, 'started_epoch'=>1791834558, 'event_epoch'=>1791834559,
], [], $astdb, $bridgeEvidence);
check($dmrHistory['info'] === 'KO6LUZ', 'DMR transport did not resolve to its evidence-backed callsign');
check($dmrHistory['source'] === 'DMR', 'DMR protocol provenance was not retained');
check($dmrHistory['description'] === 'DMR Bridge', 'DMR transport description was not normalized');
check($dmrHistory['location'] === 'Mesa, Arizona', 'DMR callsign location was not resolved');
check($dmrHistory['duration'] === 1 && $dmrHistory['started_epoch'] === 1791834558 && $dmrHistory['event_epoch'] === 1791834559, 'DMR card timing fields regressed');
check($dmrHistory['identity_provenance'] === 'bridge_runtime', 'DMR runtime provenance was not recorded');

$ysfCurrent = asrEnrichBridgeTalker([
	'node'=>'1889', 'info'=>'YSF Bridge', 'source'=>'AllStar', 'started_epoch'=>1791834600,
], [], $astdb, $bridgeEvidence);
check($ysfCurrent['info'] === 'SRVPROBA' && $ysfCurrent['source'] === 'YSF', 'active YSF transport did not resolve to its caller');
check($ysfCurrent['description'] === 'YSF Bridge' && $ysfCurrent['location'] === 'Belgrade, Serbia', 'active YSF card metadata regressed');

$p25History = asrEnrichBridgeTalker([
	'node'=>'1887', 'info'=>'P25 Bridge', 'source'=>'AllStar',
	'started_epoch'=>1791834700, 'event_epoch'=>1791834704, 'duration'=>4,
], [], $astdb, $bridgeEvidence);
check($p25History['info'] === 'N0CALL' && $p25History['source'] === 'P25', 'P25 recent-talker evidence was not applied');

$zelloHistory = asrEnrichBridgeTalker([
	'node'=>'1001', 'info'=>'Zello Bridge', 'source'=>'AllStar',
	'started_epoch'=>1791834800, 'event_epoch'=>1791834800, 'duration'=>0,
], [], $astdb, $bridgeEvidence);
check($zelloHistory['info'] === 'NY2US' && $zelloHistory['source'] === 'ZELLO', 'Zello recent-talker evidence was not applied');

$unprovenConfigured = asrEnrichBridgeTalker([
	'node'=>'1883', 'info'=>'DMR Bridge', 'source'=>'AllStar',
	'started_epoch'=>1791834900, 'event_epoch'=>1791834902,
], [], $astdb, $bridgeEvidence);
check($unprovenConfigured === null, 'unproven configured bridge transport leaked into Talker history');

$cardFeed = asrSanitizeTalkerFeed(['674982'=>[
	'current_talker'=>['node'=>'1889', 'info'=>'YSF Bridge', 'source'=>'AllStar', 'started_epoch'=>1791834600],
	'last_talkers'=>[
		['node'=>'1883', 'info'=>'DMR Bridge', 'description'=>'Bridge', 'source'=>'AllStar', 'duration'=>1, 'started_epoch'=>1791834558, 'event_epoch'=>1791834559],
		['node'=>'63916', 'info'=>'NY7S', 'description'=>'147.300', 'location'=>'Sun City West, Arizona', 'source'=>'AllStar', 'duration'=>5, 'started_epoch'=>1791834500, 'event_epoch'=>1791834505],
	],
]], [], $astdb, $bridgeEvidence);
check($cardFeed['674982']['current_talker']['info'] === 'SRVPROBA', 'current card lost the bridge callsign');
check(count($cardFeed['674982']['last_talkers']) === 2, 'valid bridge or AllStar card history was lost');
check($cardFeed['674982']['last_talkers'][0]['info'] === 'KO6LUZ', 'last card lost the DMR callsign');
check($cardFeed['674982']['last_talkers'][1]['location'] === 'Sun City West, Arizona', 'ordinary AllStar location regressed while enriching bridges');

$staleFeed = asrSanitizeTalkerFeed(['641890' => [
	'current_talker' => ['node'=>'1999', 'info'=>'Unified Net Bridge', 'source'=>'AllStar'],
	'last_talkers' => [
		['node'=>'1001', 'info'=>'URFWIL Multi-Mode Bridge', 'source'=>'AllStar'],
		['node'=>'1999', 'info'=>'Unified Net Bridge', 'source'=>'AllStar'],
		['node'=>'1999', 'info'=>'KQ6K', 'source'=>'YSF', 'transport'=>'Net Bridge'],
	],
]], [], $astdb);
check($staleFeed['641890']['current_talker'] === null, 'stale ASTAPI cache revived the active node 1999 transport');
check(count($staleFeed['641890']['last_talkers']) === 1, 'stale ASTAPI history revived a generic private transport');
check($staleFeed['641890']['last_talkers'][0]['info'] === 'KQ6K', 'cache sanitization discarded proven digital identity');
check($staleFeed['641890']['last_talkers'][0]['source'] === 'YSF', 'cache sanitization discarded protocol provenance');
check($staleFeed['641890']['last_talkers'][0]['location'] === 'Moorpark, CA', 'cache sanitization discarded known location');

// Exercise the bridge-only dashboard path, not an AllStar transport row.
$apiPath = dirname(__DIR__) . '/asr-api.php';
if (!is_file($apiPath)) $apiPath = dirname(__DIR__) . '/server/asr-api.php';
$api = file_get_contents($apiPath);
$a = strpos($api, 'function asr_dmr_talker_locations(');
$b = strpos($api, 'function asr_bridge_status_payload(', $a);
check($a !== false && $b !== false, 'DMR location API missing');
eval(substr($api, $a, $b-$a));
$locations = asr_dmr_talker_locations(['role'=>'source', 'current_user'=>'KO6LUZ', 'tx_events'=>[
    ['callsign'=>'KQ6K','direction'=>'incoming','source_protocol'=>'DMR','epoch'=>100],
    ['callsign'=>'SRVPROBA','direction'=>'outgoing','source_protocol'=>'DMR','epoch'=>101],
    ['callsign'=>'N0NONE','direction'=>'incoming','source_protocol'=>'DMR','epoch'=>102],
]], $astdb);
check($locations === ['KO6LUZ'=>'Mesa, Arizona','KQ6K'=>'Moorpark, CA'], 'DMR caller locations missing or relay/unknown identity leaked');
check(asr_dmr_talker_locations(['role'=>'relay','current_user'=>'KO6LUZ'], $astdb) === [], 'relay current location leaked');
unlink($astdb);

echo "PASS: persisted bridge talker identity\n";

// Beacon's room/transport label was previously latched as a station.
$beaconConfig = ['bridges'=>[['id'=>'beacon','mode'=>'beacon','node'=>'1006','title'=>'Beacon','friendlyName'=>'Beacon Netoholics Room Bridge']]];
$beaconEntry = ['node'=>'1006','active'=>true,'role'=>'relay','current_user'=>'N0BAD', 'tx_events'=>[
    ['callsign'=>'BEACON NETOHOLICS ROOM BRIDGE','identity_available'=>true,'direction'=>'incoming','source_protocol'=>'BEACON','start_epoch'=>100,'epoch'=>104],
    ['callsign'=>'N0BAD','identity_available'=>true,'direction'=>'outgoing','source_protocol'=>'BEACON','start_epoch'=>100,'epoch'=>104],
    ['callsign'=>'N0BAD','identity_available'=>false,'direction'=>'incoming','source_protocol'=>'BEACON','start_epoch'=>100,'epoch'=>104],
    ['callsign'=>'KN4EWT','identity_available'=>true,'direction'=>'incoming','source_protocol'=>'BEACON','start_epoch'=>100,'epoch'=>104],
]];
$beaconEvidence = asrBridgeTalkerEvidenceFromPayloads($beaconConfig, [['bridges'=>['beacon'=>$beaconEntry]]]);
check(count($beaconEvidence['transmissions']) === 1, 'Beacon accepted relay/room/unverified evidence');
$beaconRow = ['node'=>'1006','info'=>'BEACON NETOHOLICS ROOM BRIDGE','source'=>'BEACON','started_epoch'=>101,'event_epoch'=>104];
$repaired = asrEnrichBridgeTalker($beaconRow, [], '/dev/null', $beaconEvidence);
check($repaired['info'] === 'KN4EWT' && $repaired['source'] === 'BEACON', 'Beacon room label was not repaired from matching incoming event');
check(asrEnrichBridgeTalker($beaconRow, [], '/dev/null', ['nodes'=>$beaconEvidence['nodes']]) === null, 'unverified Beacon room label leaked into talkers');
$beaconEntry['role']='source'; $beaconEntry['current_user']='N0QA/7'; $beaconEntry['active_start_epoch']=200;
$beaconEvidence=asrBridgeTalkerEvidenceFromPayloads($beaconConfig,[['bridges'=>['beacon'=>$beaconEntry]]]);
$live=asrEnrichBridgeTalker(['node'=>'1006','info'=>'Beacon Netoholics Room Bridge','source'=>'AllStar','started_epoch'=>200], [], '/dev/null', $beaconEvidence);
check($live['info']==='N0QA/7', 'Beacon incoming current callsign lost');
echo "Beacon authoritative identity cases PASS\n";

// Direction markers must never become station identities, regardless of protocol.
foreach(['OUTBOUND','INBOUND','RELAY'] as $marker) {
    $bad = asrEnrichAllStarTalker(['node'=>'3939269','info'=>$marker.' [EchoLink 939269]','source'=>'AllStar'], []);
    check($bad['info'] === 'Unknown EchoLink', 'EchoLink direction marker accepted');
    foreach(['DMR','YSF','P25','M17','NXDN','ZELLO','BEACON'] as $mode) {
        $config = ['bridges'=>[['id'=>'test','mode'=>strtolower($mode),'node'=>'1883']]];
        $badEvent = ['node'=>'1883','role'=>'relay','active'=>true,'current_user'=>$marker,'active_start_epoch'=>100,
            'tx_events'=>[
                ['callsign'=>$marker,'direction'=>'incoming','source_protocol'=>$mode,'identity_available'=>true,'start_epoch'=>100,'epoch'=>104],
                ['callsign'=>'N0OUT','direction'=>'outgoing','source_protocol'=>$mode,'identity_available'=>true,'start_epoch'=>100,'epoch'=>104],
                ['callsign'=>'N0BAD','direction'=>'incoming','source_protocol'=>$mode,'identity_available'=>false,'start_epoch'=>100,'epoch'=>104]
            ]];
        $evidence = asrBridgeTalkerEvidenceFromPayloads($config,[['bridges'=>['test'=>$badEvent]]]);
        check(count($evidence['transmissions'])===0, "$mode accepted invalid or outgoing evidence");
        $row=['node'=>'1883','info'=>$marker,'source'=>$mode,'started_epoch'=>100,'event_epoch'=>104];
        check(asrEnrichBridgeTalker($row, [], '/dev/null', $evidence)===null, "$mode preserved invalid marker");
    }
}
echo "All protocol direction-marker fixtures PASS\n";

// Local M17 producer authority is scoped to one configured, connected bridge.
$now=2000000;
$m17Config=['bridges'=>[['id'=>'m17','mode'=>'m17','node'=>'1004']]];
$m17Rows=[['node'=>'1004','link'=>'Established']];
$m17Entry=['node'=>'1004','role'=>'source','active'=>true,'online'=>true,'linked'=>true,'active_start_epoch'=>$now-10,'current_user'=>'N0REAL-A'];
$m17Runtime=['updated_epoch'=>$now,'bridges'=>['m17'=>$m17Entry]];
$m17=asrM17IncomingCurrent(null,$m17Rows,$m17Config,$m17Runtime,$now);
check($m17['info']==='N0REAL' && $m17['identity_authority']==='asr_m17_ingress_v1' && $m17['started_epoch']===$now-10,'M17 native source not preserved');
$state=asrAdvanceTalkerState(null,$m17,[],$now);
check($state['current']['started_epoch']===$now-10,'M17 native start replaced');
$other=['node'=>'63916','source'=>'AllStar','info'=>'NY7S'];
check(asrM17IncomingCurrent($other,$m17Rows,$m17Config,$m17Runtime,$now)===$other,'unrelated ingress overwritten');
foreach([['role'=>'relay'],['active'=>false],['linked'=>false],['current_user'=>'OUTBOUND'],['node'=>'1005'],['active_start_epoch'=>$now+1]] as $change) {
    $bad=['updated_epoch'=>$now,'bridges'=>['m17'=>array_replace($m17Entry,$change)]];
    check(asrM17IncomingCurrent(null,$m17Rows,$m17Config,$bad,$now)===null,'bad M17 source accepted');
}
check(asrM17IncomingCurrent(null,[],$m17Config,$m17Runtime,$now)===null,'unconnected M17 accepted');
check(asrM17IncomingCurrent(null,$m17Rows,$m17Config,array_replace($m17Runtime,['updated_epoch'=>$now-6]),$now)===null,'stale M17 accepted');
echo "Local M17 native ingress fixtures PASS\n";
// Reproduce 641890 live timing failure: integer epoch span 7 seconds,
// native elapsed 6 seconds, ASR poll completion 8 seconds.
$managedConfig=['bridges'=>[['id'=>'m17','mode'=>'m17','node'=>'1004','backendMode'=>'managed']]];
$managed=asrM17IncomingCurrent(null,$m17Rows,$managedConfig,$m17Runtime,$now);
check($managed['timing_provenance']==='asr_m17_managed_start','managed start provenance missing');
$pending=asrAdvanceTalkerState($managed,null,[],$now-2);
check($pending['history'][0]['duration']===8 && $pending['history'][0]['timing_provenance']==='asr_m17_completion_pending','poll completion not marked pending');
$event=['event'=>'transmit','direction'=>'incoming','source_protocol'=>'M17','identity_available'=>true,'callsign'=>'N0REAL','start_epoch'=>$now-10,'epoch'=>$now-3,'duration_seconds'=>6.0];
$complete=['updated_epoch'=>$now,'bridges'=>['m17'=>['node'=>'1004','role'=>'idle','tx_events'=>[$event]]]];
$empty=asrM17ManagedHistoryState($pending,$managedConfig,['updated_epoch'=>$now,'bridges'=>[]],$now);
check($empty['history']===$pending['history'] && $empty['m17_finalized']===[],'missing proof finalized');
check(asrM17VisibleHistory($empty['history'])===[],'pending poll estimate exposed as completed history');
$duplicate=$pending;$duplicate['history'][]=$pending['history'][0];
check(asrM17ManagedHistoryState($duplicate,$managedConfig,$complete,$now)['m17_finalized']===[],'ambiguous observed interval accepted');

$late=asrM17ManagedHistoryState($empty,$managedConfig,$complete,$now);
check($late['history_changed'] && count($late['m17_finalized'])===1 && $late['history'][0]['event_epoch']===$now-3
    && $late['history'][0]['duration']===6 && $late['history'][0]['timing_provenance']==='asr_m17_connector_final','connector completion not preserved');
check($late['history'][0]['callsign']==='N0REAL' && $late['history'][0]['identity_authority']==='asr_m17_ingress_v1','native identity changed');
check(asrM17VisibleHistory($late['history'])===$late['history'],'finalized completion hidden');
$replay=asrM17ManagedHistoryState(['current'=>null,'history'=>$late['history'],'history_changed'=>false],$managedConfig,$complete,$now);
check(!$replay['history_changed'] && $replay['m17_finalized']===[] && $replay['history']===$late['history'],'final completion replayed');
foreach([['callsign'=>'N0OTHER'],['direction'=>'outgoing'],['source_protocol'=>'YSF'],['identity_available'=>false],['start_epoch'=>$now-9],['epoch'=>$now+1],['epoch'=>$now-11],['duration_seconds'=>8.5],['duration_seconds'=>-1],['duration_seconds'=>99],['duration_seconds'=>'6']] as $change) {
    $bad=$complete;
    $bad['bridges']['m17']['tx_events']=[array_replace($event,$change)];
    $out=asrM17ManagedHistoryState($pending,$managedConfig,$bad,$now);
    check($out['m17_finalized']===[] && $out['history']===$pending['history'],'invalid native completion accepted');
}
foreach([[$event,$event],[$event,array_replace($event,['callsign'=>'N0OTHER'])]] as $ambiguous) {
    $bad=$complete;$bad['bridges']['m17']['tx_events']=$ambiguous;
    check(asrM17ManagedHistoryState($pending,$managedConfig,$bad,$now)['m17_finalized']===[],'ambiguous completion accepted');
}
check(asrM17ManagedHistoryState($pending,$managedConfig,array_replace($complete,['updated_epoch'=>$now-6]),$now)['m17_finalized']===[],'stale completion accepted');
check(asrM17ManagedHistoryState($pending,$m17Config,$complete,$now)['m17_finalized']===[],'legacy bridge completion accepted');
$wrong=$complete;$wrong['bridges']['m17']['node']='1005';
check(asrM17ManagedHistoryState($pending,$managedConfig,$wrong,$now)['m17_finalized']===[],'wrong bridge node accepted');
check(asrM17ManagedHistoryState(['current'=>null,'history'=>[],'history_changed'=>false],$managedConfig,$complete,$now)['history']===[],'unobserved completion replayed');
$nextManaged=array_replace($managed,['started_epoch'=>$now-1,'callsign'=>'N0NEXT','info'=>'N0NEXT']);
$rekeyPending=asrAdvanceTalkerState($managed,$nextManaged,[],$now);
$rekeyFinal=asrM17ManagedHistoryState($rekeyPending,$managedConfig,$complete,$now);
check($rekeyFinal['current']===$nextManaged && $rekeyFinal['history'][0]['duration']===6,'native rekey completion corrupted next current');
$zero=$complete;$zero['bridges']['m17']['tx_events']=[array_replace($event,['epoch'=>$now-10,'duration_seconds'=>0.0])];
check(asrM17ManagedHistoryState($pending,$managedConfig,$zero,$now)['history'][0]['duration']===0,'same-second completed interval lost');
echo "Managed M17 connector completion, delay, rekey, ambiguity and replay fixtures PASS\n";


// Recorded 641890 YSF poll discrepancies and equivalent standard P25/NXDN
// fixtures. Raw AMI-observed identity is required before anchoring a start.
foreach(['YSF','P25','NXDN'] as $protocol) {
    $id = strtolower($protocol).'_1002';
    $cfg = ['bridges'=>[['id'=>$id,'mode'=>strtolower($protocol),'node'=>'1002',
        'backendMode'=>'managed','architecture'=>'direct-dvswitch','cardType'=>'standard']]];
    foreach([[1796769801,1796769804,2.5,2,0],[1796769817,1796769828,11.7,2,1],[1796769835,1796769846,11.2,1,1]] as [$start,$end,$duration,$pollStart,$pollEnd]) {
        $raw = ['node'=>'1002','source'=>$protocol,'info'=>'KE7WIL','identity_provenance'=>'bridge_runtime','started_epoch'=>$start+$pollStart];
        $entry = ['node'=>'1002','role'=>'source','active'=>true,'online'=>true,'linked'=>null,
            'active_start_epoch'=>$start,'current_user'=>'KE7WIL'];
        $at = $start+$pollStart;
        $feed = ['updated_epoch'=>$at,'bridges'=>[$id=>$entry]];
        $anchored = asrStandardTimingCurrent($raw,null,$cfg,$feed,$at);
        check(($anchored['timing_provenance'] ?? '')==='asr_standard_bridge_start' && $anchored['started_epoch']===$start,'standard source anchor missing');
        check(asrStandardTimingCurrent(null,null,$cfg,$feed,$at)===null,'unobserved transport created');
        $active = asrAdvanceTalkerState(null,$anchored,[],$at);
        check($active['current']['started_epoch']===$start,'standard source start overwritten');
        $kept = asrStandardTimingCurrent($raw,$anchored,$cfg,[],$at+1);
        check($kept['started_epoch']===$start && $kept['timing_provenance']==='asr_standard_bridge_start','temporary stale feed lost anchor');
        foreach([['role'=>'relay'],['online'=>false],['linked'=>false],['active'=>false],['current_user'=>'N0OTHER'],['active_start_epoch'=>$at-10]] as $change) {
            $bad=$feed;$bad['bridges'][$id]=array_replace($entry,$change);
            check(asrStandardTimingCurrent($raw,null,$cfg,$bad,$at)===$raw,'untrusted source timing accepted');
        }
        $ambiguous=$cfg;$ambiguous['bridges'][]=array_replace($cfg['bridges'][0],['id'=>'other']);
        check(asrStandardTimingCurrent($raw,null,$ambiguous,$feed,$at)===$raw,'shared node timing accepted');
        $pending=asrAdvanceTalkerState($anchored,null,[],$end+$pollEnd);
        check($pending['history'][0]['timing_provenance']==='asr_standard_bridge_pending' && asrM17VisibleHistory($pending['history'])===[],'poll estimate published');
        $event=['event'=>'transmit','direction'=>'incoming','source_protocol'=>$protocol,'identity_available'=>true,
            'callsign'=>'KE7WIL','start_epoch'=>$start,'epoch'=>$end,'duration_seconds'=>$duration];
        $finished=['updated_epoch'=>$end+$pollEnd,'bridges'=>[$id=>['node'=>'1002','role'=>'idle','tx_events'=>[$event]]]];
        $when=$end+$pollEnd;
        $final=asrStandardTimingHistoryState($pending,$cfg,$finished,$when);
        check(count($final['standard_finalized'])===1 && $final['history'][0]['duration']===$duration
            && $final['history'][0]['event_epoch']===$end && $final['history'][0]['started_epoch']===$start
            && $final['history'][0]['timing_provenance']==='asr_standard_bridge_final','recorded exact timing not preserved');
        check(asrM17VisibleHistory($final['history'])===$final['history'],'final history hidden');
        // The actual restart path enriches the loaded rows from ASTDB first,
        // then from bridge evidence, which may have expired during downtime.
        $transportDb=['1002'=>['1002','YSF REF 64189 / US-KE7WIL BRIDGE','Bridge','Phoenix, Arizona']];
        $bridgeRoster=['nodes'=>['1002'=>['mode'=>$protocol,'title'=>$protocol.' Bridge']],'transmissions'=>[]];
        $stored=json_decode(json_encode($final['history']),true);
        $restored=asrEnrichAllStarTalkers($stored,$transportDb);
        check($restored===$stored,'restart directory overwrote confirmed Standard origin');
        foreach([['identity_provenance'=>'asl_node_database'],['source'=>'AllStar'],['info'=>'OUTBOUND'],['duration'=>-1],['event_epoch'=>$start-1],['duration'=>301],['duration'=>'10']] as $invalid) {
            $badRow=array_replace($stored[0],$invalid);
            check(asrEnrichAllStarTalker($badRow,$transportDb)['info']===$transportDb['1002'][1],'invalid Standard provenance bypassed directory resolution');
        }

        $visible=asrEnrichBridgeTalkers($restored,[],$astdb,$bridgeRoster);
        check($visible[0]['info']==='KE7WIL' && $visible[0]['started_epoch']===$start && $visible[0]['event_epoch']===$end && $visible[0]['duration']===$duration,'restart lost exact Standard origin or timing');
        $pendingStored=json_decode(json_encode($pending['history']),true);
        $pendingRestored=asrEnrichAllStarTalkers($pendingStored,$transportDb);
        check($pendingRestored===$pendingStored,'restart directory overwrote pending Standard origin');
        $pendingRestored=asrEnrichBridgeTalkers($pendingRestored,[],$astdb,$bridgeRoster);
        check(count(asrStandardTimingHistoryState(['current'=>null,'history'=>$pendingRestored,'history_changed'=>false],$cfg,$finished,$when)['standard_finalized'])===1,'restart pending origin cannot finalize');
        $ordinary=['node'=>'1002','source'=>'AllStar','info'=>'OLD','started_epoch'=>$start];
        check(asrEnrichAllStarTalker($ordinary,$transportDb)['info']===$transportDb['1002'][1],'ordinary AllStar directory resolution regressed');

        $replay=asrStandardTimingHistoryState(['current'=>null,'history'=>$final['history'],'history_changed'=>false],$cfg,$finished,$when);
        check(!$replay['history_changed'] && $replay['standard_finalized']===[],'completion duplicated');
        check(asrStandardTimingCurrent($raw,null,$cfg,$feed,$at,$final['history'])===$raw,'already observed start reused');
        $persisted=json_decode(json_encode($pending),true);
        check(asrStandardTimingHistoryState($persisted,$cfg,$finished,$when)['history'][0]['duration']===$duration,'persisted pending not finalized');
        foreach([['direction'=>'outgoing'],['callsign'=>'N0OTHER'],['source_protocol'=>'M17'],['identity_available'=>false],['start_epoch'=>$start+1],
            ['epoch'=>$when+1],['duration_seconds'=>-1],['duration_seconds'=>100],['duration_seconds'=>'2.5']] as $change) {
            $bad=$finished;$bad['bridges'][$id]['tx_events']=[array_replace($event,$change)];
            check(asrStandardTimingHistoryState($pending,$cfg,$bad,$when)['standard_finalized']===[],'invalid completion accepted');
        }
        $bad=$finished;$bad['bridges'][$id]['tx_events']=[$event,$event];
        check(asrStandardTimingHistoryState($pending,$cfg,$bad,$when)['standard_finalized']===[],'ambiguous completion accepted');
        check(asrStandardTimingHistoryState($pending,$cfg,array_replace($finished,['updated_epoch'=>$when-6]),$when)['standard_finalized']===[],'stale completion accepted');
        check(asrStandardTimingHistoryState(['current'=>null,'history'=>[],'history_changed'=>false],$cfg,$finished,$when)['history']===[],'unobserved completion replayed');
        $next=array_replace($anchored,['started_epoch'=>$end+1]);
        $rekey=asrAdvanceTalkerState($anchored,$next,[],$end+1);
        check($rekey['current']['started_epoch']===$end+1 && $rekey['history'][0]['timing_provenance']==='asr_standard_bridge_pending','standard rekey lost completion');
    }
}
echo "Standard exact YSF recorded timing and P25/NXDN completion fixtures PASS\n";

// External relay proof is scoped to one configured route, with matching
// independent intervals and unique events. No persistence of provisional rows.
$relay=['node'=>'53430','source'=>'AllStar','info'=>'KE7WIL','started_epoch'=>$now-10,'event_epoch'=>$now-1];
$event=['callsign'=>'N0REAL','start'=>$now-11,'end'=>$now-1,'relayStart'=>$now-10,'relayEnd'=>$now-1,'current'=>false];
$feed=['schema'=>1,'origin'=>'641890','bridge'=>'1005','relay'=>'53430','generated'=>$now,'events'=>[$event]];
$links=[['node'=>'53430','link'=>'Established']];
$resolved=asrM17ExternalOrigin($relay,false,$feed,'674982',$links,$now);
check($resolved['node']==='53430' && $resolved['info']==='N0REAL' && $resolved['source']==='M17' && $resolved['origin_node']==='641890' && $resolved['origin_bridge']==='1005','authenticated external M17 origin lost');
check($resolved['started_epoch']===$relay['started_epoch'] && $resolved['event_epoch']===$relay['event_epoch'],'external projection changed relay timing');
foreach([['generated'=>$now-9],['origin'=>'641893'],['events'=>[$event,$event]],['events'=>[array_replace($event,['relayEnd'=>$now+2])]],['events'=>[array_replace($event,['callsign'=>'OUTBOUND'])]]] as $bad)
    check(asrM17ExternalOrigin($relay,false,array_replace($feed,$bad),'674982',$links,$now)===$relay,'invalid external origin accepted');
check(asrM17ExternalOrigin($relay,false,$feed,'674985',$links,$now)===$relay,'wrong hub accepted external origin');
check(asrM17ExternalOrigin($relay,false,$feed,'674982',[],$now)===$relay,'missing transport accepted');
$local=array_replace($relay,['originated_locally'=>true]);
check(asrM17ExternalOrigin($local,false,$feed,'674982',$links,$now)===$local,'local ingress overwritten');
$active=array_replace($event,['current'=>true,'end'=>0,'relayEnd'=>0]);
$activeFeed=array_replace($feed,['events'=>[$active]]);
check(asrM17ExternalOrigin($relay,true,$activeFeed,'674982',$links,$now)['info']==='N0REAL','active external origin lost');
check(asrM17ExternalOrigin($relay,false,$activeFeed,'674982',$links,$now)===$relay,'provisional identity became completed history');
check(asrM17ExternalOrigin($relay,true,array_replace($activeFeed,['events'=>[$active,$active]]),'674982',$links,$now)===$relay,'ambiguous active origin accepted');
echo "Authenticated external M17 relay projection fixtures PASS\n";

// Preserve corroborated completion across collector restart and feed expiry.
$rawState=['current'=>$relay,'history'=>[$relay],'history_changed'=>false];
$state=asrM17ExternalHistoryState($rawState,$feed,'674982',$links,$now);
check($state['history_changed'] && asrM17FinalExternalRow($state['history'][0]),'external completion not persisted');
$final=$state['history'][0];
check(asrEnrichAllStarTalker($final,['53430'=>['53430','KE7WIL','Relay','Arizona']])===$final,'directory refresh erased external origin');
$state['history_changed']=false;
check(asrM17ExternalHistoryState($state,[],'674982',[],$now+100)===$state,'final identity lost on feed expiration');
check(asrM17ExternalHistoryState($rawState,$activeFeed,'674982',$links,$now)===$rawState,'current-only proof persisted');
check(asrM17ExternalHistoryState($rawState,array_replace($feed,['events'=>[$event,$event]]),'674982',$links,$now)===$rawState,'ambiguous history persisted');
// Native M17 re-key on the same transport must make another history event.
$nextM17=array_replace($m17,['started_epoch'=>$now-2,'info'=>'N0NEW','callsign'=>'N0NEW']);
$rekey=asrAdvanceTalkerState($m17,$nextM17,[],$now);
check($rekey['history_changed'] && count($rekey['history'])===1 && $rekey['history'][0]['event_epoch']===$now-2 && $rekey['current']['info']==='N0NEW','same-node native re-key collapsed');
echo "M17 completion retention and native re-key fixtures PASS\n";
