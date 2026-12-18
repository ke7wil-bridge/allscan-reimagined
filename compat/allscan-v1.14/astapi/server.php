<?php
error_reporting(E_ERROR | E_WARNING | E_PARSE);
header('Content-Type: text/event-stream');
header('Cache-Control: no-cache');
header('X-Accel-Buffering: no');
date_default_timezone_set('America/New_York');

// The local service shares the same collector and lock as browser clients.
$asrHeadless = PHP_SAPI === 'cli' && ($argv[1] ?? '') === '--asr-collector';
if ($asrHeadless) {
    chdir(__DIR__);
    set_include_path(__DIR__ . "/../include" . PATH_SEPARATOR . get_include_path());
    $_SERVER['DOCUMENT_ROOT'] = dirname(__DIR__, 2);
    $_SERVER['SCRIPT_NAME'] = '/' . basename(dirname(__DIR__)) . '/astapi/server.php';
    require_once(__DIR__ . '/../include/common.php');
    $msg = [];
    asInit($msg);
    $db = dbInit();
    $cfgModel = new CfgModel($db);
    if (!getAmiCfg($msg)) exit(1);
    $_GET['nodes'] = (string) $amicfg->node;
} else {
    require_once(__DIR__ . '/../include/apiInit.php');
}
require_once(__DIR__ . '/../include/scheduleUtils.php');
require_once(__DIR__ . '/AMI.php');
require_once(__DIR__ . '/nodeInfo.php');
require_once(__DIR__ . '/asrEchoLink.php');
require_once(__DIR__ . '/asrAmiGuard.php');
require_once(__DIR__ . '/asrTalkerIdentity.php');

if(!$asrHeadless && !readOk()) {
	statErr('Insufficient user permission to retrieve data.');
	exit();
}

// Validate request
if(empty($_GET['nodes'])) {
	statErr('Unknown request');
	exit();
}

// Read parms
$passedNodes = explode(',', trim(strip_tags($_GET['nodes'])));

chdir('..');

$msg = [];
if(!getAmiCfg($msg)) {
	statErr('AMI credentials not found');
	exit();
}

// Load ASL DB
$astdb = readAstDb2();
$asrAstDbState = [];

$node = $passedNodes[0];
if((string) $node !== (string) $amicfg->node) {
	statErr("Node $node not in AMI Configs");
	exit();
}

// Do not time out
set_time_limit(0);

$sharedDir = '/run/allscan-reimagined';
$sharedLock = $sharedDir . '/astapi-' . $node . '.lock';
$sharedCache = $sharedDir . '/astapi-' . $node . '.json';
$guardPath = $sharedDir . '/astapi-' . $node . '.breaker';
$sharedHandle = is_dir($sharedDir) ? @fopen($sharedLock, 'c') : false;
$sharedLeader = $sharedHandle !== false && @flock($sharedHandle, $asrHeadless ? LOCK_EX : LOCK_EX | LOCK_NB);
if($sharedHandle !== false && !$sharedLeader) {
	if ($asrHeadless) exit(0);
	$sharedLeader = streamSharedStatus($sharedHandle, $sharedCache);
}

if ($asrHeadless && !$sharedLeader) exit(1);
$ami = new AMI();
$asrEchoLinkOfficialCache = [];
$fp = [];
$chandriver = 'Unknown';
$amicd = '';
$rxstatssupported = false;
$host = $amicfg->host;
$port = $amicfg->port;

$s = "Connecting to Asterisk Manager $node $host:$port...";
$fp[$node] = $ami->connect($host, $port);
if($fp[$node] === false) {
	statErr($s . 'Failed. Check AMI host/port Configs.');
	exit();
}

// Log in
if($ami->login($fp[$node], $amicfg->user, $amicfg->pass, false) !== false) {
	statMsg($s . 'Login OK');
} else {
	unset($fp[$node]);
	statErr($s . 'Login Failed. Check AMI Configs.');
	exit();
}

$asteriskBootId = $ami->coreStartupId($fp[$node]);
$guardState = asrAmiGuardLoad($guardPath);
if(asrAmiGuardBlocks($guardState, $asteriskBootId)) {
	@fclose($fp[$node]);
	streamGuardedStatus($sharedCache, $guardPath, $asteriskBootId,
		$host, $port, $amicfg->user, $amicfg->pass, '', $node);
	exit();
}
if(!empty($guardState))
	asrAmiGuardClear($guardPath);
$ami->detectAslVersion($fp[$node]);

// Log version info
$s = "ASL Ver: $ami->aslver, AllScan Ver: "	. substr($AllScanVersion, 1);
// Check if rxaudiostats supported
$msg = checkRxStatsSupport($ami, $fp[$node]);
if(_count($msg))
	$s .= BR . implode(BR, $msg);
statMsg($s);

// Main loop - build $data array and output as a json object
$current = [];
$saved = [];
$nodeTime = [];
$talkerHistoryPath = asrPersistentTalkerHistoryPath($node);
$asrTalkerHistory = asrRestoreTalkerHistory($talkerHistoryPath, $sharedDir . '/talkers-' . $node . '.json');
$bridgeTalkerEvidence = asrBridgeTalkerEvidence();
$enrichedTalkerHistory = asrEnrichAllStarTalkers($asrTalkerHistory, $astdb);
$enrichedTalkerHistory = asrEnrichBridgeTalkers($enrichedTalkerHistory, [], '/var/lib/asterisk/astdb.txt', $bridgeTalkerEvidence);
if(asrEchoLinkSessionAuthorityEnabled()) {
	$initialSessionState = asrEchoLinkSessionState(['current'=>null,'history'=>$enrichedTalkerHistory,'history_changed'=>false], asrEchoLinkSessionFeed(), $node, time());
	$enrichedTalkerHistory = $initialSessionState['history'];
}
if($enrichedTalkerHistory !== $asrTalkerHistory) {
	$asrTalkerHistory = $enrichedTalkerHistory;
	writeTalkerHistory($talkerHistoryPath, $asrTalkerHistory);
}
$asrCurrentTalker = null;
$asrTalkerSourceInstance = hash('sha256', $asteriskBootId . ':' . getmypid() . ':' . microtime(true));
$asrTalkerEventSequence = 0;
$asrOriginEvents = [];
//$n = 0;
while(!empty($fp[$node])) {
	// Refresh only directory metadata, never restart AMI or reset talker clocks.
	if(asrRefreshAstDb($astdb, $asrAstDbState, $astdbtxt, $asdbfile2, hrtime(true) / 1e9)) {
		$refreshIdentity = static function($row) use ($astdb) {
			return is_array($row) && strcasecmp((string)($row['source'] ?? ''), 'AllStar') === 0
				? asrEnrichAllStarTalker($row, $astdb) : $row;
		};
		$history = array_map($refreshIdentity, $asrTalkerHistory);
		if($history !== $asrTalkerHistory) {
			$asrTalkerHistory = $history;
			writeTalkerHistory($talkerHistoryPath, $asrTalkerHistory);
		}
		$asrCurrentTalker = $refreshIdentity($asrCurrentTalker);
	}
	$nodeResult = getNode($fp[$node], $node);
	if(empty($nodeResult['ok'])) {
		$reason = (string) ($nodeResult['error'] ?? 'Asterisk status request failed');
		asrAmiGuardOpen($guardPath, $asteriskBootId, $reason);
		@fclose($fp[$node]);
		streamGuardedStatus($sharedCache, $guardPath, $asteriskBootId,
			$host, $port, $amicfg->user, $amicfg->pass, $reason, $node);
		exit();
	}
	$connectedNodes = $nodeResult['nodes'];
    if(asrEchoLinkSessionAuthorityEnabled()) {
        $echoConnectionFeed = asrEchoLinkSessionFeed();
        $echoConnectionNow = time();
        foreach($connectedNodes as &$echoConnection) {
            $echoConnection = asrEchoLinkSessionConnectionRow($echoConnection, $echoConnectionFeed, $node, $echoConnectionNow);
        }
        unset($echoConnection);
    }
	$sortedConnectedNodes = sortNodes($connectedNodes);
	$info = getAstInfo($fp[$node], $node);
	// Build array of time values
	$nodeTime[$node]['node'] = $node;
	$nodeTime[$node]['info'] = $info;
	// Build array
	$current[$node]['node'] = $node;
	$current[$node]['info'] = $info;
	// Save remote nodes
	$nodeTime[$node]['remote_nodes'] = [];
	$current[$node]['remote_nodes'] = [];
	$i = 0;
	foreach($sortedConnectedNodes as $arr) {
		// Store remote nodes time values
		$nodeTime[$node]['remote_nodes'][$i]['node'] = $arr['node'] ?? '';
		$nodeTime[$node]['remote_nodes'][$i]['elapsed'] = $arr['elapsed'] ?? 0;
		$nodeTime[$node]['remote_nodes'][$i]['last_keyed'] = $arr['last_keyed'];
		// Store remote nodes other than time values
		// Array key of remote_nodes is not node number to prevent javascript (for in) sorting
		$current[$node]['remote_nodes'][$i]['node'] = $arr['node'] ?? '';
		$current[$node]['remote_nodes'][$i]['info'] = $arr['info'] ?? '';
        foreach(['source','network_node','callsign','identity_authority','identity_provenance'] as $identityField) {
            if(array_key_exists($identityField, $arr)) $current[$node]['remote_nodes'][$i][$identityField] = $arr[$identityField];
        }
		$current[$node]['remote_nodes'][$i]['link'] = ucwords(strtolower($arr['link'] ?? ''));
		$current[$node]['remote_nodes'][$i]['ip'] = $arr['ip'] ?? '';
		$current[$node]['remote_nodes'][$i]['direction'] = $arr['direction'] ?? '';
		$current[$node]['remote_nodes'][$i]['keyed'] = $arr['keyed'] ?? '';
		$current[$node]['remote_nodes'][$i]['mode'] = $arr['mode'] ?? '';
		$current[$node]['remote_nodes'][$i]['elapsed'] = '&nbsp;';
		$current[$node]['remote_nodes'][$i]['last_keyed'] = $arr['last_keyed'] === 'Never' ? 'Never' : NBSP;
		$current[$node]['remote_nodes'][$i]['cos_keyed'] = $arr['cos_keyed'] ?? 0;
		$current[$node]['remote_nodes'][$i]['tx_keyed'] = $arr['tx_keyed'] ?? 0;
		$current[$node]['remote_nodes'][$i]['lnodes'] = $arr['lnodes'] ?? [];
		$current[$node]['remote_nodes'][$i]['num_links'] = $arr['num_links'] ?? '';
		$current[$node]['remote_nodes'][$i]['num_alinks'] = $arr['num_alinks'] ?? '';
		$i++;
	}
	// Maintain a small, process-local talker history so ASR can render a
	// stable Current + 4 Last Talkers strip without another Asterisk poller.
	$nextCurrentTalker = asrSelectCurrentTalker(
		$current[$node]['remote_nodes'], $node, $info, $astdb
	);
	if($nextCurrentTalker !== null) {
		$nextCurrentTalker = asrEnrichBridgeTalker($nextCurrentTalker, [], '/var/lib/asterisk/astdb.txt', asrBridgeTalkerEvidence());
	}
    $localM17Enabled = asrEchoLinkTrustedRead('/etc/asr-talker-authority/m17-ingress-authority-enabled', 16) === "1\n";
    $standardNow = time();
    $standardNeeded = in_array($nextCurrentTalker['source'] ?? '', ['YSF','P25','NXDN'], true)
        || ($asrCurrentTalker['timing_provenance'] ?? '') === 'asr_standard_bridge_start'
        || count(array_filter($asrTalkerHistory, static fn($row) => ($row['timing_provenance'] ?? '') === 'asr_standard_bridge_pending')) > 0;
    // No additional config/runtime reads on ordinary AllStar or idle polls.
    $standardConfig = ($standardNeeded || $localM17Enabled) ? asrTalkerJson('/etc/allscan-reimagined/config.json') : [];
    $standardRuntime = ($standardNeeded || $localM17Enabled) ? asrM17TrustedRuntime() : [];
    if($standardNeeded)
        $nextCurrentTalker = asrStandardTimingCurrent($nextCurrentTalker, $asrCurrentTalker, $standardConfig, $standardRuntime, $standardNow, $asrTalkerHistory);
    if($localM17Enabled) {
        $localM17Now = $standardNow;
        $localM17Config = $standardConfig;
        $localM17Runtime = $standardRuntime;
        $nextCurrentTalker = asrM17IncomingCurrent($nextCurrentTalker, $current[$node]['remote_nodes'], $localM17Config, $localM17Runtime, $localM17Now);
    }
	// History is transmission-event history, not unique-station history.
	// If the same node keys three separate times, keep all three events.
	$talkerState = asrAdvanceTalkerState($asrCurrentTalker, $nextCurrentTalker, $asrTalkerHistory);
	$completedTalker = $talkerState['history_changed'];
    $pendingBridgeCompletion = $completedTalker && in_array($talkerState['history'][0]['timing_provenance'] ?? '', ['asr_m17_completion_pending','asr_standard_bridge_pending'], true);
    $talkerState = asrStandardTimingHistoryState($talkerState, $standardConfig, $standardRuntime, $standardNow);
    if($localM17Enabled)
        $talkerState = asrM17ManagedHistoryState($talkerState, $localM17Config, $localM17Runtime, $localM17Now);
	if(asrEchoLinkSessionAuthorityEnabled())
		$talkerState = asrEchoLinkSessionState($talkerState, asrEchoLinkSessionFeed(), $node, time());
    $externalEnabled = (string)$node === '674982' && asrEchoLinkTrustedRead('/etc/asr-talker-authority/m17-external-authority-enabled', 16) === "1\n";
    if($externalEnabled) {
        $externalFeed = asrM17ExternalOriginFeed();
        $externalNow = time();
        $externalRows = $current[$node]['remote_nodes'];
        $talkerState = asrM17ExternalHistoryState($talkerState, $externalFeed, $node, $externalRows, $externalNow);
    }
	$asrCurrentTalker = $talkerState['current'];
	$asrTalkerHistory = $talkerState['history'];
	if($talkerState['history_changed']) writeTalkerHistory($talkerHistoryPath, $asrTalkerHistory);
    $finishedTalkers = array_reverse(array_merge($talkerState['standard_finalized'] ?? [], $talkerState['m17_finalized'] ?? []));
    if($completedTalker && !$pendingBridgeCompletion && is_array($asrTalkerHistory[0] ?? null))
        $finishedTalkers[] = $asrTalkerHistory[0];
    foreach($finishedTalkers as $finished) {
		$asrTalkerEventSequence++;
		$asrOriginEvents[] = [
			'sequence' => $asrTalkerEventSequence,
			'node' => (string)($finished['node'] ?? ''),
			'source' => (string)($finished['source'] ?? ''),
			'started_epoch' => (int)($finished['started_epoch'] ?? 0),
			'event_epoch' => (int)($finished['event_epoch'] ?? 0),
		];
		$asrOriginEvents = array_slice($asrOriginEvents, -100);
	}
	$current[$node]['current_talker'] = $asrCurrentTalker;
	$current[$node]['last_talkers'] = asrM17VisibleHistory($asrTalkerHistory);
    // Current identity remains a projection; only completed corroborated
    // events are retained in history.
    if($externalEnabled)
        $current[$node]['current_talker'] = asrM17ExternalOrigin($asrCurrentTalker, true, $externalFeed, $node, $externalRows, $externalNow);

	// Send current nodes only when data changes
	$nodesChanged = $current !== $saved;
	if($nodesChanged) {
		sendData($current, 'nodes');
		// if($n++ == 5)
		//	logToFile($current, 'log.txt');
		$saved = $current;
	}
	// Keep displayed timers authoritative. This event is lightweight; the
	// adaptive AMI polling delay and shared feed still provide the load savings.
	sendData($nodeTime, 'nodetimes');
	checkScheduleActivity();
	if($sharedLeader)
		writeSharedStatus($sharedCache, $current, $nodeTime, $asrTalkerSourceInstance,
			$asrTalkerEventSequence, $asrOriginEvents);
	if(connection_aborted())
		break;
	usleep(asrPollDelayUs($current, $node));
}

exit();

function statMsg($s) {
	sendData(['status' => $s], 'connection');
}
// Forward new native scheduler activity without disturbing ASR's connection feed.
function checkScheduleActivity() {
	global $schedPos;
	clearstatcache(true, SCHED_ACTIVITY);
	$size = file_exists(SCHED_ACTIVITY) ? filesize(SCHED_ACTIVITY) : 0;
	if(!isset($schedPos)) {
		$schedPos = $size;
		return;
	}
	if($size < $schedPos)
		$schedPos = 0;
	if($size == $schedPos)
		return;
	$fh = fopen(SCHED_ACTIVITY, 'r');
	if(!$fh)
		return;
	fseek($fh, $schedPos);
	$new = fread($fh, $size - $schedPos);
	fclose($fh);
	$schedPos = $size;
	foreach(explode("\n", trim($new)) as $line) {
		if($line !== '')
			statMsg(htmlspecialchars($line));
	}
}
function statErr($s) {
	sendData(['status' => 'Error: ' . $s]);
}

function checkRxStatsSupport($ami, $fp) {
	global $chandriver, $amicd, $rxstatssupported;
	$res = $ami->command($fp, "susb tune menu-support Y");
	if(strpos($res, 'RxAudioStats') === 0) {
		$rxstatssupported = true;
		$chandriver = 'Simpleusb';
		$amicd = 'susb';
	}
	if(!$rxstatssupported) {
		$res = $ami->command($fp, "radio tune menu-support Y");
		if(strpos($res, 'RxAudioStats') === 0) {
			$rxstatssupported = true;
			$chandriver = 'Usbradio';
			$amicd = 'radio';
		}
	}
	if(!$rxstatssupported) {
		$msg[] = "ASL version does not support RxAudioStats";
	} else {
		$msg[] = "RxAudioStats supported, $chandriver driver";
		$res = $ami->command($fp, "$amicd show settings");
		if(preg_match('/Card is ([-0-9]{1,2})/', $res, $m) == 1 && $m[1] >= 0) {
			$msg[] = "Channel driver settings:";
			$ra = explode(NL, $res);
			foreach($ra as $m) {
				if(strposa($m, ['Output ', 'Rx ', 'Tx ']))
					$msg[] = $m;
			}
		}
	}
	return $msg;
}

// Get status for this $node
function getNode($fp, $node, $amiClient=null, $parse=true) {
	global $ami;
	$amiClient = $amiClient ?? $ami;
	$rptStatus = [];
	$sawStatus = [];
	$actionRand = mt_rand(); // AMI actionID
	$actionID = 'xstat' . $actionRand;
	if(fwrite($fp, "ACTION: RptStatus\r\nCOMMAND: XStat\r\nNODE: $node\r\nActionID: $actionID\r\n\r\n") !== false) {
		$rptStatus = $amiClient->getResponse($fp, $actionID);
	} else {
		return ['ok' => false, 'error' => 'XStat write failed'];
	}
	if(!asrAmiGuardResponseOk($rptStatus, $actionID))
		return ['ok' => false, 'error' => 'XStat response timed out'];
	// format of Conn lines: Node# isKeyed lastKeySecAgo lastUnkeySecAgo
	$actionID = 'sawstat' . $actionRand;
	if(fwrite($fp, "ACTION: RptStatus\r\nCOMMAND: SawStat\r\nNODE: $node\r\nActionID: $actionID\r\n\r\n") !== false) {
		$sawStatus = $amiClient->getResponse($fp, $actionID);
	} else {
		return ['ok' => false, 'error' => 'SawStat write failed'];
	}
	if(!asrAmiGuardResponseOk($sawStatus, $actionID))
		return ['ok' => false, 'error' => 'SawStat response timed out'];
	if(!$parse)
		return ['ok' => true, 'nodes' => []];
	// Returns an array of currently connected nodes
	$current = parseNode($fp, $rptStatus, $sawStatus);
	return ['ok' => true, 'nodes' => $current];
}

function streamGuardedStatus($cachePath, $guardPath, $bootId, $host, $port, $user, $pass, $reason='', $node='') {
	if($reason === '') {
		$state = asrAmiGuardLoad($guardPath);
		$reason = (string) ($state['reason'] ?? 'Asterisk status request timed out');
	}
	statMsg('Status polling paused to protect Asterisk; showing last confirmed connections. ' . $reason);
	$payload = [];
	if(is_readable($cachePath)) {
		$payload = json_decode((string) @file_get_contents($cachePath), true);
		if(!is_array($payload))
			$payload = [];
	}
	if(!empty($payload['current'])) {
		$payload['current'] = asrStatusForAmiAvailability($payload['current'], true);
		// Publish the loss of AMI evidence to every consumer, including the
		// bridge watchdog which reads this cache directly instead of SSE.
		writeSharedStatus($cachePath, $payload['current'], $payload['nodeTime'] ?? []);
		sendData($payload['current'], 'nodes');
	}
	if(!empty($payload['nodeTime']))
		sendData($payload['nodeTime'], 'nodetimes');
	$lastProbe = 0;
	$recoverySuccesses = 0;
	while(!connection_aborted()) {
		$now = time();
		if($now - $lastProbe >= 15) {
			$lastProbe = $now;
			$state = asrAmiGuardLoad($guardPath);
			$probeDue = asrAmiGuardRecoveryDue($state);
			$probe = new AMI();
			$probeFp = $probe->connect($host, $port);
			$probeConnected = $probeFp !== false;
			$currentBootId = '';
			$probeLoggedIn = $probeConnected && $probe->login($probeFp, $user, $pass, false) !== false;
			if($probeLoggedIn)
				$currentBootId = $probe->coreStartupId($probeFp);
			if($currentBootId !== '' && $bootId !== '' && !hash_equals($bootId, $currentBootId)) {
				if(is_resource($probeFp)) @fclose($probeFp);
				if(asrAmiGuardClear($guardPath))
					return;
				continue;
			}
			$probeOk = false;
			$result = null;
			if($probeDue && $probeLoggedIn && $node !== '' && $currentBootId !== '' &&
				$bootId !== '' && hash_equals($bootId, $currentBootId)) {
				$result = getNode($probeFp, $node, $probe, false);
			}
			if(is_resource($probeFp)) @fclose($probeFp);
			if($probeDue) {
				$attempt = asrAmiGuardClassifyRecoveryAttempt($probeConnected, $probeLoggedIn, $node, $bootId, $currentBootId, $result);
				$probeOk = $attempt['outcome'] === 'success';
				if($attempt['outcome'] === 'failure')
					asrAmiGuardRecordProbeFailure($guardPath, $state, $attempt['error']);
			}
			$recoverySuccesses = asrAmiGuardRecoveryAdvance($recoverySuccesses, $probeOk);
			if(asrAmiGuardRecoveryReady($recoverySuccesses)) {
				if(asrAmiGuardClear($guardPath)) {
					statMsg('Asterisk status recovered; resuming live connection status.');
					return;
				}
				$recoverySuccesses = 0;
			}
		}
		echo ": status polling circuit breaker active\n\n";
		@ob_flush();
		flush();
		sleep(5);
	}
}

function sendData($data, $event='errMsg') {
	global $sharedLeader, $sharedCache, $asrHeadless;
	if (!$asrHeadless) {
	echo "event: $event\n";
	echo 'data: ' . json_encode($data) . "\n\n";
	ob_flush();
	flush();
	}
	if($sharedLeader && in_array($event, ['connection', 'errMsg'], true))
		writeSharedMessage($sharedCache, $event, $data);
}

function writeSharedMessage($path, $event, $data) {
	if($path === '')
		return;
	$messagePath = $path . '.messages';
	$record = json_encode([
		'time' => microtime(true),
		'event' => $event,
		'data' => $data,
	]);
	if($record !== false) {
        clearstatcache(true, $messagePath);
        if(is_file($messagePath) && @filesize($messagePath) > 1048576) {
            $tmp = $messagePath . '.' . getmypid() . '.tmp';
            if(@file_put_contents($tmp, $record . "\n", LOCK_EX) !== false) {
                @chmod($tmp, 0644);
                @rename($tmp, $messagePath);
            } else @unlink($tmp);
        } else @file_put_contents($messagePath, $record . "\n", FILE_APPEND | LOCK_EX);
    }
}


// The history is durable; live status and current TX remain under /run.
function asrPersistentTalkerHistoryPath($node, $root = '/var/lib/allscan-reimagined/talker-history') {
    if(!preg_match('/^[0-9]{3,7}$/D', (string)$node))
        throw new RuntimeException('Invalid talker history node');
    return $root . '/talkers-' . $node . '.json';
}

function asrRestoreTalkerHistory($path, $legacyPath) {
    // Migrate the previous runtime history once, without changing TX timestamps.
    if(is_file($path) || is_link($path)) return loadTalkerHistory($path);
    $rows = loadTalkerHistory($legacyPath);
    if($rows) writeTalkerHistory($path, $rows);
    return $rows;
}

function loadTalkerHistory($path) {
    if(is_link($path) || !is_file($path) || !is_readable($path)) return [];
    $raw = @file_get_contents($path, false, null, 0, 2097153);
    if(!is_string($raw) || strlen($raw) > 2097152) return [];
    $decoded = json_decode($raw, true);
    if(!is_array($decoded)) return [];
    $rows = $decoded['last_talkers'] ?? $decoded;
    if(!is_array($rows)) return [];
    return array_slice(array_values(array_filter($rows, static function($row) {
        return is_array($row) && trim((string)($row['node'] ?? '')) !== '';
    })), 0, ASR_TALKER_HISTORY_LIMIT);
}

function writeTalkerHistory($path, $rows) {
    $payload = json_encode(['updated_epoch' => time(), 'last_talkers' => array_slice(array_values($rows), 0, ASR_TALKER_HISTORY_LIMIT)]);
    if($payload === false || strlen($payload) > 2097152 || is_link($path)) return false;
    $directory = dirname($path);
    if(!is_dir($directory) || is_link($directory)) {
        error_log('ASR durable talker history directory unavailable');
        return false;
    }
    $tmp = @tempnam($directory, '.talkers-');
    if($tmp === false || dirname($tmp) !== $directory) {
        if(is_string($tmp)) @unlink($tmp);
        error_log('ASR durable talker history staging failed');
        return false;
    }
    $handle = @fopen($tmp, 'wb');
    $ok = $handle !== false;
    if($ok) {
        $ok = fwrite($handle, $payload) === strlen($payload) && fflush($handle);
        if($ok && function_exists('fsync')) $ok = fsync($handle);
        fclose($handle);
    }
    if($ok) $ok = @chmod($tmp, 0640) && @rename($tmp, $path);
    if(!$ok) {
        @unlink($tmp);
        error_log('ASR durable talker history write failed');
    }
    return $ok;
}

function writeSharedStatus($path, $current, $nodeTime, $sourceInstance = '', $eventSequence = 0, $originEvents = []) {
	$payload = json_encode([
		'updated' => microtime(true),
		'current' => $current,
		'nodeTime' => $nodeTime,
		'talker_source_instance' => (string)$sourceInstance,
		'talker_event_sequence' => max(0, (int)$eventSequence),
		'origin_events' => array_slice(array_values((array)$originEvents), -100),
	]);
	if($payload === false)
		return;
	$tmp = $path . '.' . getmypid() . '.tmp';
	if(@file_put_contents($tmp, $payload, LOCK_EX) !== false) {
		// The root status collector accepts explicit ASTAPI evidence only from a
		// regular cache that cannot be changed by its group or other users.
		@chmod($tmp, 0644);
		@rename($tmp, $path);
	} else
		@unlink($tmp);
}

function streamSharedStatus($lockHandle, $cachePath) {
	$lastUpdate = '';
	$lastCurrent = '';
	$lastUnavailable = null;
	$guardFile = dirname($cachePath) . '/' . basename($cachePath, '.json') . '.breaker';
	$messagePath = $cachePath . '.messages';
	$messageOffset = is_file($messagePath) ? (int) @filesize($messagePath) : 0;
	$messageInode = is_file($messagePath) ? (int) @fileinode($messagePath) : 0;
	sendData(['status' => 'Shared Asterisk status feed connected'], 'connection');
	while(true) {
		$payload = [];
		if(is_readable($cachePath)) {
			$payload = json_decode((string) @file_get_contents($cachePath), true);
			if(!is_array($payload))
				$payload = [];
		}
		$updated = isset($payload['updated']) ? (string) $payload['updated'] : '';
		$guarded = asrAmiGuardBlocks(asrAmiGuardLoad($guardFile), '');
		$cacheChanged = $updated !== '' && $updated !== $lastUpdate;
		$cacheStale = $updated === '' || microtime(true) - (float) $updated > 10;
		$unavailable = $guarded || $cacheStale;
		$availabilityChanged = $lastUnavailable !== null && $lastUnavailable !== $unavailable;
		if($cacheChanged || $availabilityChanged) {
			$cleanCurrent = asrSanitizeTalkerFeed($payload['current'] ?? [], [], '/var/lib/asterisk/astdb.txt', asrBridgeTalkerEvidence());
			$cleanCurrent = asrStatusForAmiAvailability($cleanCurrent, $unavailable);
			$currentHash = md5(json_encode($cleanCurrent));
			if($currentHash !== $lastCurrent) {
				sendData($cleanCurrent, 'nodes');
				$lastCurrent = $currentHash;
			}
			sendData($payload['nodeTime'] ?? [], 'nodetimes');
			if($cacheChanged) $lastUpdate = $updated;
		}
		$lastUnavailable = $unavailable;
		if(is_readable($messagePath)) {
			$messages = @fopen($messagePath, 'r');
			if($messages !== false) {
				$messageStat = fstat($messages);
				$currentInode = (int) ($messageStat['ino'] ?? 0);
				if(($messageInode > 0 && $currentInode !== $messageInode)
					|| $messageOffset > (int) ($messageStat['size'] ?? 0)) $messageOffset = 0;
				$messageInode = $currentInode;
				if($messageOffset > 0)
					@fseek($messages, $messageOffset);
				while(($line = fgets($messages)) !== false) {
					$messageOffset = (int) ftell($messages);
					$record = json_decode(trim($line), true);
					$event = (string) ($record['event'] ?? '');
					if(in_array($event, ['connection', 'errMsg'], true) && array_key_exists('data', $record))
						sendData($record['data'], $event);
				}
				fclose($messages);
			}
		}
		if(connection_aborted())
			exit();

		$cacheAge = is_file($cachePath) ? time() - (int) @filemtime($cachePath) : 99;
		if($cacheAge > 3 && @flock($lockHandle, LOCK_EX | LOCK_NB))
			return true;
		usleep(250000);
	}
}

function asrPollDelayUs($current = [], $node = '') {
	static $checked = 0;
	static $delay = 1000000;
	static $activityUntil = 0.0;
	$nowFloat = microtime(true);
	$rows = $current[$node]['remote_nodes'] ?? [];
	foreach($rows as $row) {
		if(($row['keyed'] ?? '') === 'yes' || !empty($row['cos_keyed']) || !empty($row['tx_keyed'])) {
			$activityUntil = $nowFloat + 3.0;
			break;
		}
	}
	// David's AllScan polls SawStat every 500mS. Keep that cadence during
	// activity and briefly after unkey so short drop/rekey transitions are seen.
	if($nowFloat < $activityUntil)
		return 500000;
	$now = time();
	if($now - $checked < 10)
		return $delay;
	$checked = $now;
	$lowPower = false;
	$configFile = '/etc/allscan-reimagined/config.json';
	if(is_readable($configFile)) {
		$config = json_decode((string) @file_get_contents($configFile), true);
		$lowPower = is_array($config) && !empty($config['lowPowerMode']);
	}
	$delay = $lowPower ? 1250000 : 1000000;
	$load = sys_getloadavg();
	$cpu = asr_cpu_temp_payload();
	$temp = is_numeric($cpu['celsius'] ?? null) ? (float)$cpu['celsius'] : 0;
	if((is_array($load) && ($load[0] ?? 0) >= 4.0) || $temp >= 75)
		$delay = 2000000;
	return $delay;
}

function sortNodes($nodes) {
	$arr = [];
	$notHeard = [];
	$sortedNodes = [];
	// Build arrays of heard and unheard
	foreach($nodes as $nodeNum => $row) {
		if(!isset($row['last_keyed']) || $row['last_keyed'] == '-1') {
			$notHeard[$nodeNum] = 'Never heard';
		} else {
			$arr[$nodeNum] = $row['last_keyed'];
		}
	}
	// Sort nodes that have been heard
	if(count($arr) > 0) {
		asort($arr, SORT_NUMERIC);
	}
	// Add in nodes that have not been heard
	if(count($notHeard) > 0) {
		ksort($notHeard, SORT_NUMERIC);
		foreach($notHeard as $nodeNum => $row) {
			$arr[$nodeNum] = $row;
		}
	}
	// Build sorted node array
	foreach($arr as $nodeNum => $row) {
		// Build last_keyed string. Converts seconds to hours, minutes, seconds.
		if(isset($nodes[$nodeNum]['last_keyed']) && is_numeric($nodes[$nodeNum]['last_keyed']) && $nodes[$nodeNum]['last_keyed'] > -1) {
			$t = (int)$nodes[$nodeNum]['last_keyed'];
			$h = floor($t / 3600);
			$m = floor(($t / 60) % 60);
			$s = $t % 60;
			$nodes[$nodeNum]['last_keyed'] = sprintf("%02d:%02d:%02d", $h, $m, $s);
		} else {
			$nodes[$nodeNum]['last_keyed'] = 'Never';
		}
		$sortedNodes[$nodeNum] = $nodes[$nodeNum];
	}
	return $sortedNodes;
}

function asrGetAstInfo($fp, $node) {
	global $asrEchoLinkOfficialCache;
    // When session authority is armed, never fall back to a directory guess.
    $echoNumber = asrEchoLinkNodeNumber($node);
    if($echoNumber !== '' && asrEchoLinkSessionAuthorityEnabled())
        return 'Unknown EchoLink [EchoLink ' . $echoNumber . ']';
	// chan_echolink's node-table command can block its AMI worker indefinitely.
	$label = asrEchoLinkOfficialLabelCached($asrEchoLinkOfficialCache, $node);
	if($label !== '') return $label;
	return getAstInfo($fp, $node);
}

function parseNode($fp, $rptStatus, $sawStatus) {
	$curNodes = [];
	$conns = []; // Directly connected nodes
	$lnodes = []; // All connected nodes
	$modes = [];
	$rxKeyed = '0';
	$txKeyed = '0';
	$numLinks = 0;
	$numALinks = 0;
	if(!is_array($rptStatus))
		$rptStatus = [];
	if(!is_array($sawStatus))
		$sawStatus = [];
	// Parse 'rptStat Conn:' lines
	foreach($rptStatus as $line) {
		if(preg_match('/Conn: (.*)/', $line, $matches)) {
			$arr = preg_split("/\s+/", trim($matches[1]));
			if(is_numeric($arr[0]) && $arr[0] > 3000000) {
				// No IP w/EchoLink
				$conns[] = [$arr[0], "", $arr[1], $arr[2], $arr[3], $arr[4]];
			} else {
				$conns[] = $arr;
			}
		}
		if(preg_match('/Var: RPT_RXKEYED=(.)/', $line, $matches)) {
			$rxKeyed = $matches[1];
		}
		if(preg_match('/Var: RPT_TXKEYED=(.)/', $line, $matches)) {
			$txKeyed = $matches[1];
		}
		if(preg_match('/Var: RPT_NUMLINKS=(.*)/', $line, $matches)) {
			$numLinks = $matches[1];
		}
		if(preg_match('/Var: RPT_NUMALINKS=(.*)/', $line, $matches)) {
			$numALinks = $matches[1];
		}
		if(preg_match("/LinkedNodes: (.*)/", $line, $matches)) {
			$longRangeLinks = preg_split("/, /", trim($matches[1]));
			foreach($longRangeLinks as $line) {
				$n = substr($line, 1);
				$modes[$n]['mode'] = substr($line, 0, 1);
				if(is_numeric($n) && $n >= 1000 && $n < 1000000)
					$lnodes[] = $n;
			}
		}
	}
	// Parse 'sawStat Conn:' lines
	$keyups = [];
	foreach($sawStatus as $line) {
		if(preg_match('/Conn: (.*)/', $line, $matches)) {
			$arr = preg_split("/\s+/", trim($matches[1]));
			$keyups[$arr[0]] = ['node' => $arr[0], 'isKeyed' => $arr[1], 'keyed' => $arr[2], 'unkeyed' => $arr[3]];
		}
	}
	// Combine above arrays
	if(count($conns)) {
		// Local connects
		foreach($conns as $node) {
			$n = $node[0];
			$curNodes[$n]['node'] = $node[0];
			$curNodes[$n]['info'] = asrGetAstInfo($fp, $node[0]);
			$curNodes[$n]['ip'] = $node[1];
			if(isset($node[5])) {
				$curNodes[$n]['direction'] = $node[3];
				$curNodes[$n]['elapsed'] = $node[4];
				$curNodes[$n]['link'] = $node[5];
			} else {
				$curNodes[$n]['direction'] = $node[2];
				$curNodes[$n]['elapsed'] = $node[3];
				if(isset($modes[$n]['mode']))
					$curNodes[$n]['link'] = ($modes[$n]['mode'] === 'C') ? "Connecting" : "Established";
			}
			$curNodes[$n]['keyed'] = 'N/A';
			$curNodes[$n]['last_keyed'] = 'N/A';
			$curNodes[$n]['mode'] = isset($modes[$n]) ? $modes[$n]['mode'] : 'Local Monitor';
			$n++;
		}
		// Pull in keyed
		foreach($keyups as $node => $arr) {
			$curNodes[$node]['keyed'] = $arr['isKeyed'] ? 'yes' : 'no';
			$curNodes[$node]['last_keyed'] = $arr['keyed'];
		}
		$curNodes[1]['node'] = 1;
	} else {
		$curNodes[1]['info'] = "NO CONNECTION";
	}
	$curNodes[1]['cos_keyed'] = ($rxKeyed === "1") ? 1 : 0;
	$curNodes[1]['tx_keyed'] = ($txKeyed === "1") ? 1 : 0;
	$curNodes[1]['num_links'] = $numLinks;
	$curNodes[1]['num_alinks'] = $numALinks;
	// Add list of all connected nodes
	$curNodes[1]['lnodes'] = $lnodes;
	return $curNodes;
}
