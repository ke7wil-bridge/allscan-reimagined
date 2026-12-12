<?php

require_once __DIR__ . "/asrEchoLink.php";

function asrBridgeIdentityText($value) {
	$value = strtoupper(trim((string)$value));
	return in_array($value, ['', '-', '--', 'UNKNOWN', 'NONE', 'N/A', 'NULL', 'OUTBOUND', 'INBOUND', 'RELAY'], true) ? '' : $value;
}

// Beacon transport/room names must never become station identities.
function asrBeaconStationIdentity($value) {
	$value = asrBridgeIdentityText($value);
	return preg_match('/^(?=.*[A-Z])(?=.*[0-9])[A-Z0-9][A-Z0-9.\/-]{1,31}$/D', $value) ? $value : '';
}

function asrBridgeTalkerEvidenceFromPayloads($config, $payloads, $zello = []) {
	$nodes = [];
	$transmissions = [];
	$seen = [];
	$bridges = [];
	foreach((array)($config['bridges'] ?? []) as $bridge) {
		if(!is_array($bridge)) continue;
		$id = trim((string)($bridge['id'] ?? ''));
		$node = trim((string)($bridge['node'] ?? ''));
		$mode = strtoupper(trim((string)($bridge['mode'] ?? '')));
		if($id === '' || !preg_match('/^[0-9]{3,10}$/D', $node) || $mode === '') continue;
		$title = trim((string)($bridge['title'] ?? $bridge['friendlyName'] ?? ''));
		if($title === '') $title = $mode . ' Bridge';
		$bridges[$id] = ['node'=>$node, 'mode'=>$mode, 'title'=>$title];
		$nodes[$node] = ['mode'=>$mode, 'title'=>$title];
	}
	$append = static function($bridge, $callsign, $start, $end = 0) use (&$transmissions, &$seen) {
		$callsign = $bridge['mode'] === 'BEACON' ? asrBeaconStationIdentity($callsign) : asrBridgeIdentityText($callsign);
		$start = (int)$start;
		$end = (int)$end;
		if($callsign === '' || $start <= 0) return;
		$key = $bridge['node'] . '|' . $callsign . '|' . $start . '|' . $end;
		if(isset($seen[$key])) return;
		$seen[$key] = true;
		$transmissions[] = [
			'node'=>(string)$bridge['node'],
			'mode'=>(string)$bridge['mode'],
			'title'=>(string)$bridge['title'],
			'callsign'=>$callsign,
			'start_epoch'=>$start,
			'event_epoch'=>$end,
		];
	};
	foreach($bridges as $id => $bridge) {
		foreach((array)$payloads as $payload) {
			if(!is_array($payload)) continue;
			$entry = $payload['bridges'][$id] ?? null;
			if(!is_array($entry)) continue;
			$entryNode = trim((string)($entry['node'] ?? ''));
			if($entryNode !== '' && $entryNode !== $bridge['node']) continue;
			foreach((array)($entry['tx_events'] ?? $entry['recentTalkers'] ?? []) as $event) {
				if(!is_array($event)) continue;
				// Reject explicit outgoing/relay and mismatched protocol evidence.
				if(isset($event['direction']) && strtolower((string)$event['direction']) !== 'incoming') continue;
				if(isset($event['source_protocol']) && strtoupper((string)$event['source_protocol']) !== $bridge['mode']) continue;
				if(($event['identity_available'] ?? true) === false) continue;
				if($bridge['mode'] === 'BEACON' && (($event['direction'] ?? '') !== 'incoming'
					|| strtoupper((string)($event['source_protocol'] ?? '')) !== 'BEACON'
					|| ($event['identity_available'] ?? false) !== true)) continue;
				$end = (int)($event['epoch'] ?? $event['event_epoch'] ?? $event['eventEpoch'] ?? $event['last_tx_epoch'] ?? 0);
				$start = (int)($event['start_epoch'] ?? $event['started_epoch'] ?? $event['startEpoch'] ?? 0);
				if($start <= 0 && $end > 0)
					$start = max(1, $end - max(0, (int)round((float)($event['duration_seconds'] ?? $event['duration'] ?? 0))));
				$append($bridge, $event['callsign'] ?? $event['call'] ?? $event['name'] ?? $event['user'] ?? $event['talker'] ?? '', $start, $end);
			}
			$role = strtolower(trim((string)($entry['role'] ?? '')));
			if($bridge['mode'] === 'BEACON' ? ($role === 'source' && ($entry['active'] ?? false) === true) : ($role === 'source' || ($role === '' && !empty($entry['active'])))) {
				$append($bridge, $entry['current_user'] ?? $entry['caller'] ?? $entry['talker'] ?? '', $entry['active_start_epoch'] ?? $entry['inboundStartEpoch'] ?? $entry['activity_epoch'] ?? $entry['eventEpoch'] ?? 0, 0);
			}
			if($bridge['mode'] === 'BEACON') continue; // No roster or last-user inference.
			$lastEpoch = (int)($entry['last_source_epoch'] ?? $entry['last_time_epoch'] ?? 0);
			$append($bridge, $entry['last_source_user'] ?? $entry['last_user'] ?? '', $lastEpoch, $lastEpoch);
			foreach((array)($entry['recent_users'] ?? []) as $recent) {
				if(!is_array($recent)) continue;
				$epoch = (int)($recent['last_tx_epoch'] ?? $recent['last_seen_epoch'] ?? 0);
				$append($bridge, $recent['callsign'] ?? $recent['name'] ?? '', $epoch, $epoch);
			}
		}
		if($bridge['mode'] === 'ZELLO' && is_array($zello)) {
			$current = $zello['current_user'] ?? '';
			foreach((array)($zello['recent_users'] ?? []) as $recent) {
				if(!is_array($recent)) continue;
				$epoch = (int)($recent['last_seen_epoch'] ?? 0);
				$append($bridge, $recent['callsign'] ?? $recent['name'] ?? '', $epoch, $epoch);
				if(!empty($zello['active']) && strcasecmp((string)($recent['name'] ?? ''), (string)$current) === 0)
					$append($bridge, $current, $epoch, 0);
			}
		}
	}
	return ['nodes'=>$nodes, 'transmissions'=>$transmissions];
}

function asrTalkerJson($path) {
	$stat = @stat($path);
	if(is_link($path) || !is_array($stat) || !is_readable($path)
		|| (((int)($stat['mode'] ?? 0)) & 0170000) !== 0100000
		|| (int)($stat['size'] ?? -1) < 0 || (int)($stat['size'] ?? 0) > 2097152) return [];
	$decoded = json_decode((string)@file_get_contents($path), true);
	return is_array($decoded) ? $decoded : [];
}

function asrBridgeTalkerEvidence($configPath = '/etc/allscan-reimagined/config.json') {
	static $cache = null;
	static $cacheSecond = 0;
	$now = time();
	if(is_array($cache) && $cacheSecond === $now) return $cache;
	$paths = [
		'/run/allscan-reimagined-standard-bridge-status/bridge-live.json',
		'/run/allscan-reimagined-bridge-control/bridge-live.json',
		'/run/allscan-reimagined-ysf-bridge-control/ysf-live.json',
		'/run/allscan-reimagined-p25-bridge-control/status.json',
		'/run/allscan-reimagined-nxdn-bridge-control/status.json',
		'/run/allscan-reimagined-m17-bridge-control/status.json',
	];
	$payloads = array_map(static fn($path) => asrTalkerJson($path), $paths);
	$webRoot = dirname(dirname(__DIR__));
	$zello = asrTalkerJson($webRoot . '/allscan/zello-talkers.json');
	$cache = asrBridgeTalkerEvidenceFromPayloads(asrTalkerJson($configPath), $payloads, $zello);
	$cacheSecond = $now;
	return $cache;
}

function asrTalkerCallsignLocation($callsign, $path = '/var/lib/asterisk/astdb.txt') {
	static $cache = [];
	$callsign = strtoupper(trim((string)$callsign));
	$stat = @stat($path);
	if($callsign === '' || !is_array($stat) || !is_readable($path)) return '';
	$key = $path . ':' . (int)($stat['mtime'] ?? 0) . ':' . $callsign;
	if(array_key_exists($key, $cache)) return $cache[$key];
	$locations = [];
	$handle = @fopen($path, 'rb');
	if($handle !== false) {
		while(($line = fgets($handle)) !== false) {
			$parts = explode('|', trim($line), 4);
			if(count($parts) < 4 || strtoupper(trim($parts[1])) !== $callsign) continue;
			$location = trim($parts[3]);
			if($location !== '') $locations[strtoupper($location)] = $location;
		}
		@fclose($handle);
	}
	return $cache[$key] = count($locations) === 1 ? (string)reset($locations) : '';
}

function asrEnrichAllStarTalker($row, $astdb) {
	if(!is_array($row) || !is_array($astdb)) return $row;
	$node = trim((string)($row['node'] ?? ''));
	// These private transport nodes have a separate evidence-based identity
	// path. Never replace their real digital caller with an ASTDB label.
	if($node === '' || in_array($node, ['1001', '1999'], true)) return $row;
	$echoNumber = asrEchoLinkNodeNumber($node);
	if($echoNumber !== '' && in_array(strtoupper(trim((string)($row['source'] ?? ''))), ['', 'ALLSTAR', 'ECHOLINK'], true)) {
		// Final ASR session evidence is a completed event, not a directory label.
		if(($row['identity_provenance'] ?? '') === 'asr_echolink_session_final'
			&& ($row['callsign'] ?? '') === ($row['info'] ?? '')
			&& is_string($row['info'] ?? null)
			&& preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,11}$/D', $row['info'])
			&& preg_match('/[A-Z]/D', $row['info'])
			&& asrBridgeIdentityText($row['info']) !== '') return $row;
		$info = trim(strip_tags((string)($row['info'] ?? '')));
		$label = '';
		if(preg_match('/^([A-Z0-9*][A-Z0-9*\/-]{1,10})\s+\[EchoLink ' . preg_quote($echoNumber, '/') . '\]$/iD', $info, $match)
			&& preg_match('/[A-Z*]/i', $match[1])) $label = strtoupper($match[1]);
		elseif(($row['source'] ?? '') === 'EchoLink' && ($row['identity_provenance'] ?? '') === 'echolink_label'
			&& preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,10}$/iD', $info) && preg_match('/[A-Z*]/i', $info)) $label = strtoupper($info);
		$label = asrBridgeIdentityText($label);
		$row['source'] = 'EchoLink';
		$row['network_node'] = $echoNumber;
		$row['info'] = $label !== '' ? $label : 'Unknown EchoLink';
		$row['description'] = 'EchoLink ' . $echoNumber;
		$row['location'] = '';
		$row['identity_provenance'] = $label !== '' ? 'echolink_label' : 'echolink_transport';
		return $row;
	}
	// Standard timing rows are already tied to an observed incoming digital
	// origin. During restart or directory refresh, ASTDB describes the
	// transport, not that historical station. Pending rows must retain the
	// identity needed for later exact completion matching as well.
	$standardTiming = $row['timing_provenance'] ?? '';
	$start = $row['started_epoch'] ?? null;
	$end = $row['event_epoch'] ?? null;
	$duration = $row['duration'] ?? null;
	if(in_array($standardTiming, ['asr_standard_bridge_pending','asr_standard_bridge_final'], true)
		&& ($row['identity_provenance'] ?? '') === 'bridge_runtime'
		&& in_array($row['source'] ?? '', ['YSF','P25','NXDN'], true)
		&& preg_match('/^[0-9]{3,10}$/D', $node)
		&& is_string($row['info'] ?? null)
		&& preg_match('/^[A-Z0-9][A-Z0-9 \/-]{0,19}$/D', asrBridgeIdentityText($row['info']))
		&& is_int($start) && $start > 0 && is_int($end) && $end >= $start
		&& (is_int($duration) || is_float($duration)) && is_finite((float)$duration) && $duration >= 0
		&& ($standardTiming === 'asr_standard_bridge_pending' || ($duration <= 300 && abs($duration-($end-$start)) <= 2))) return $row;
	// Never re-label a completed, corroborated digital origin as its AllStar transport.
	if(asrM17FinalExternalRow($row) || (($row['identity_authority'] ?? '') === 'asr_m17_ingress_v1'
		&& ($row['source'] ?? '') === 'M17' && ($row['callsign'] ?? '') === ($row['info'] ?? '')
		&& preg_match('/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/D', (string)($row['info'] ?? '')))) return $row;
	$record = $astdb[$node] ?? null;
	if(!is_array($record) || count($record) < 4) return $row;

	$callsign = trim((string)($record[1] ?? ''));
	$description = trim((string)($record[2] ?? ''));
	$location = trim((string)($record[3] ?? ''));
	if($callsign !== '') $row['info'] = $callsign;
	if($description !== '') $row['description'] = $description;
	if($location !== '') $row['location'] = $location;
	if(trim((string)($row['source'] ?? '')) === '') $row['source'] = 'AllStar';
	if($callsign !== '' || $description !== '' || $location !== '')
		$row['identity_provenance'] = 'asl_node_database';
	return $row;
}

function asrEnrichAllStarTalkers($rows, $astdb) {
	return array_map(static fn($row) => asrEnrichAllStarTalker($row, $astdb), (array)$rows);
}

function asrSelectCurrentTalker($rows, $localNode, $localInfo, $astdb, $now = null) {
	$now = is_int($now) ? $now : time();
	$localCos = false;
	foreach((array)$rows as $row) {
		if(!is_array($row)) continue;
		if(($row['keyed'] ?? '') === 'yes') {
			return asrEnrichAllStarTalker([
				'node' => (string)($row['node'] ?? ''),
				'info' => (string)($row['info'] ?? ''),
				'source' => 'AllStar',
				'duration' => (string)($row['last_keyed'] ?? ''),
				'started_epoch' => $now,
			], $astdb);
		}
		if(!empty($row['cos_keyed'])) $localCos = true;
	}

	// rpt stats reports the local receiver as COS on a synthetic status row.
	// It has no remote-node identity, so represent it with the configured local
	// node. TX alone is intentionally insufficient: link audio and telemetry can
	// key the transmitter without a local RF station talking.
	if(!$localCos || trim((string)$localNode) === '') return null;
	return asrEnrichAllStarTalker([
		'node' => (string)$localNode,
		'info' => (string)$localInfo,
		'source' => 'AllStar',
		'duration' => '',
		'started_epoch' => $now,
	], $astdb);
}

// More events than the four Last Talker slots are kept: the dashboard drops
// bridge relay echoes and merges bridge transport events, so a four-event
// history left slots empty while real talkers had already rolled off (#168).
const ASR_TALKER_HISTORY_LIMIT = 12;

// Exact timing from the root-owned Standard Bridge producer is scoped to
// an already observed, keyed, identified managed transport. It does not
// confer identity authority or create a talker from a roster/history alone.
function asrStandardTimingBridges($config) {
    $eligible = [];
    $counts = [];
    foreach((array)($config['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge)) continue;
        $node = (string)($bridge['node'] ?? '');
        if(!preg_match('/^[0-9]{3,10}$/D', $node)) continue;
        $counts[$node] = ($counts[$node] ?? 0) + 1;
        $mode = strtoupper((string)($bridge['mode'] ?? ''));
        $id = (string)($bridge['id'] ?? '');
        if($node !== '1999' && preg_match('/^[a-z][a-z0-9_-]{1,31}$/D', $id)
            && in_array($mode, ['YSF','P25','NXDN'], true)
            && ($bridge['cardType'] ?? 'standard') === 'standard'
            && ($bridge['backendMode'] ?? '') === 'managed'
            && ($bridge['architecture'] ?? '') === 'direct-dvswitch')
            $eligible[$node] = ['id'=>$id,'mode'=>$mode];
    }
    return array_filter($eligible, static fn($key) => ($counts[$key] ?? 0) === 1, ARRAY_FILTER_USE_KEY);
}

function asrStandardTimingCurrent($next, $current, $config, $runtime, $now, $history = []) {
    if(!is_array($next)) return $next;
    $node = (string)($next['node'] ?? '');
    $mode = strtoupper((string)($next['source'] ?? ''));
    $call = asrBridgeIdentityText($next['info'] ?? '');
    $bridge = asrStandardTimingBridges($config)[$node] ?? null;
    if(!is_array($bridge) || $bridge['mode'] !== $mode
        || ($next['identity_provenance'] ?? '') !== 'bridge_runtime'
        || !preg_match('/^[A-Z0-9][A-Z0-9 \/-]{0,19}$/D', $call)) return $next;
    $stamp = $runtime['updated_epoch'] ?? null;
    $entry = $runtime['bridges'][$bridge['id']] ?? null;
    $start = $entry['active_start_epoch'] ?? null;
    if(is_int($stamp) && $stamp <= $now && $now-$stamp <= 5
        && is_array($entry) && (string)($entry['node'] ?? '') === $node
        && ($entry['role'] ?? '') === 'source' && ($entry['active'] ?? null) === true
        && ($entry['online'] ?? null) === true && ($entry['linked'] ?? null) !== false
        && asrBridgeIdentityText($entry['current_user'] ?? '') === $call
        && is_int($start) && $start > 0 && $start <= $now && $now-$start <= 300) {
        // An out-of-order feed must never rewind an already anchored stream.
        $alreadyObserved = array_filter((array)$history, static fn($row) => is_array($row)
            && (string)($row['node'] ?? '') === $node && ($row['started_epoch'] ?? null) === $start
            && in_array($row['timing_provenance'] ?? '', ['asr_standard_bridge_pending','asr_standard_bridge_final'], true));
        $sameTransport = is_array($current) && (string)($current['node'] ?? '') === $node;
        $anchor = $sameTransport ? (int)($current['started_epoch'] ?? $now) : $now;
        $anchored = $sameTransport && ($current['timing_provenance'] ?? '') === 'asr_standard_bridge_start';
        if(!$alreadyObserved && ($anchored ? ($start > $anchor || ($start === $anchor
                && asrBridgeIdentityText($current['info'] ?? '') === $call)) : abs($start-$anchor) <= 3)) {
            $next['started_epoch'] = $start;
            $next['duration'] = $now-$start;
            $next['timing_provenance'] = 'asr_standard_bridge_start';
            return $next;
        }
    }
    // Preserve an already observed start while the transport remains keyed
    // and identified; a transiently stale or idle producer cannot reset it.
    if(($current['timing_provenance'] ?? '') === 'asr_standard_bridge_start'
        && (string)($current['node'] ?? '') === $node
        && ($current['source'] ?? '') === $mode && asrBridgeIdentityText($current['info'] ?? '') === $call) {
        $next['started_epoch'] = $current['started_epoch'];
        $next['duration'] = max(0, $now-$current['started_epoch']);
        $next['timing_provenance'] = 'asr_standard_bridge_start';
    }
    return $next;
}

function asrStandardTimingHistoryState($state, $config, $runtime, $now) {
    $state['standard_finalized'] = [];
    $stamp = $runtime['updated_epoch'] ?? null;
    if(!is_int($stamp) || $stamp > $now || $now-$stamp > 5) return $state;
    $bridges = asrStandardTimingBridges($config);
    $observed = [];
    foreach($state['history'] as $row) {
        if(!is_array($row) || !in_array($row['timing_provenance'] ?? '',
            ['asr_standard_bridge_pending','asr_standard_bridge_final'], true)) continue;
        $key = (string)($row['node'] ?? '') . '|' . ($row['started_epoch'] ?? '');
        $observed[$key] = ($observed[$key] ?? 0) + 1;
    }
    foreach($state['history'] as $i => $row) {
        if(!is_array($row) || ($row['timing_provenance'] ?? '') !== 'asr_standard_bridge_pending') continue;
        $node = (string)($row['node'] ?? '');
        $mode = (string)($row['source'] ?? '');
        $call = asrBridgeIdentityText($row['info'] ?? '');
        $start = $row['started_epoch'] ?? null;
        $bridge = $bridges[$node] ?? null;
        if(!is_array($bridge) || $bridge['mode'] !== $mode
            || ($row['identity_provenance'] ?? '') !== 'bridge_runtime'
            || !preg_match('/^[A-Z0-9][A-Z0-9 \/-]{0,19}$/D', $call)
            || !is_int($start) || $start <= 0 || $start > $now
            || ($observed[$node . '|' . $start] ?? 0) !== 1) continue;
        $entry = $runtime['bridges'][$bridge['id']] ?? null;
        if(!is_array($entry) || (string)($entry['node'] ?? '') !== $node) continue;
        $matches = [];
        foreach((array)($entry['tx_events'] ?? []) as $event) {
            if(is_array($event) && ($event['start_epoch'] ?? null) === $start
                && ($event['event'] ?? '') === 'transmit'
                && ($event['direction'] ?? '') === 'incoming'
                && ($event['source_protocol'] ?? '') === $mode) $matches[] = $event;
        }
        if(count($matches) !== 1) continue;
        $event = $matches[0];
        $end = $event['epoch'] ?? null;
        $duration = $event['duration_seconds'] ?? null;
        if(asrBridgeIdentityText($event['callsign'] ?? '') !== $call
            || ($event['identity_available'] ?? null) !== true
            || !is_int($end) || $end < $start || $end > $now
            || (!is_int($duration) && !is_float($duration)) || !is_finite((float)$duration)
            || $duration < 0 || $duration > 300 || abs($duration-($end-$start)) > 2) continue;
        $row['event_epoch'] = $end;
        // Preserve the producer's fractional elapsed seconds; UI formatting
        // can round for display but never replace the underlying evidence.
        $row['duration'] = $duration;
        $row['timing_provenance'] = 'asr_standard_bridge_final';
        $state['history'][$i] = $row;
        $state['history_changed'] = true;
        $state['standard_finalized'][] = $row;
    }
    return $state;
}

function asrAdvanceTalkerState($current, $next, $history, $now = null, $historyLimit = ASR_TALKER_HISTORY_LIMIT) {
	$now = is_int($now) ? $now : time();
	$history = array_values(array_filter((array)$history, 'is_array'));
	$previousNode = (string)($current['node'] ?? '');
	$nextNode = (string)($next['node'] ?? '');
	$nativeRekey = is_array($current) && is_array($next) && $previousNode === $nextNode
		&& ($current['identity_authority'] ?? '') === 'asr_m17_ingress_v1'
		&& ($next['identity_authority'] ?? '') === 'asr_m17_ingress_v1'
		&& (int)($next['started_epoch'] ?? 0) > (int)($current['started_epoch'] ?? 0);
    $standardRekey = is_array($current) && is_array($next) && $previousNode === $nextNode
        && ($current['timing_provenance'] ?? '') === 'asr_standard_bridge_start'
        && ((($next['timing_provenance'] ?? '') === 'asr_standard_bridge_start'
            && (int)($next['started_epoch'] ?? 0) > (int)($current['started_epoch'] ?? 0))
            || (($next['timing_provenance'] ?? '') !== 'asr_standard_bridge_start'
            && ($next['identity_provenance'] ?? '') === 'bridge_runtime'
            && asrBridgeIdentityText($next['info'] ?? '') !== asrBridgeIdentityText($current['info'] ?? '')));
	$changed = is_array($current) && $previousNode !== '' && ($previousNode !== $nextNode || $nativeRekey || $standardRekey);
	if($changed) {
		$finished = $current;
		$finished['event_epoch'] = ($nativeRekey || ($standardRekey && ($next['timing_provenance'] ?? '') === 'asr_standard_bridge_start')) ? min($now, (int)$next['started_epoch']) : $now;
		$finished['duration'] = max(0, $finished['event_epoch'] - (int)($finished['started_epoch'] ?? $now));
        if(($finished['timing_provenance'] ?? '') === 'asr_m17_managed_start')
            $finished['timing_provenance'] = 'asr_m17_completion_pending';
        if(($finished['timing_provenance'] ?? '') === 'asr_standard_bridge_start')
            $finished['timing_provenance'] = 'asr_standard_bridge_pending';
		array_unshift($history, $finished);
		$history = array_slice($history, 0, max(0, (int)$historyLimit));
	}
	// Each observed release ends a distinct transmission.
	if(is_array($next)) {
		if((($next['identity_authority'] ?? '') === 'asr_m17_ingress_v1'
            || ($next['timing_provenance'] ?? '') === 'asr_standard_bridge_start') && is_int($next['started_epoch'] ?? null)) {
			// Native ingress timestamp is authoritative.
		} elseif(!is_array($current) || $previousNode !== $nextNode || $standardRekey)
			$next['started_epoch'] = $now;
		else
			$next['started_epoch'] = $current['started_epoch'] ?? $now;
	}
	return ['current'=>$next, 'history'=>$history, 'history_changed'=>$changed];
}

function asrEnrichBridgeTalker($row, $events, $astdbPath = '/var/lib/asterisk/astdb.txt', $bridgeEvidence = []) {
	if(!is_array($row)) return $row;
	$transportNode = (string)($row['node'] ?? '');
	$bridgeNode = is_array($bridgeEvidence['nodes'][$transportNode] ?? null)
		? $bridgeEvidence['nodes'][$transportNode] : null;
	$isLegacyPrivateTransport = in_array($transportNode, ['1001', '1999'], true);
	if($bridgeNode === null && !$isLegacyPrivateTransport) return $row;
	$source = strtoupper(trim((string)($row['source'] ?? '')));
	$info = strtoupper(trim((string)($row['info'] ?? '')));
	$hasRealIdentity = $source !== '' && $source !== 'ALLSTAR'
		&& asrBridgeIdentityText($info) !== '';
	if(($bridgeNode['mode'] ?? '') === 'BEACON' || $source === 'BEACON')
		$hasRealIdentity = $source === 'BEACON' && asrBeaconStationIdentity($info) !== '';
	$best = $hasRealIdentity ? [
		'callsign'=>$info,
		'mode'=>$source,
		'title'=>(string)($bridgeNode['title'] ?? 'Multi-Mode Bridge'),
		'transport'=>(string)($bridgeNode['title'] ?? ($transportNode === '1999' ? 'Net Bridge' : 'Bridge')),
	] : null;
	$originalDescription = '';
	if(!$hasRealIdentity) {
		$originalInfo = trim((string)($row['info'] ?? ''));
		$originalDescription = trim((string)preg_replace('/^[A-Z0-9]{3,10}\s*/i', '', $originalInfo));
		$rowStart = (int)($row['started_epoch'] ?? 0);
		$rowEnd = (int)($row['event_epoch'] ?? $rowStart);
		if($rowStart <= 0) return null;
		if($rowEnd <= 0) $rowEnd = $rowStart;
		$bestDistance = PHP_INT_MAX;
		$bestOverlap = -1;
		$candidates = [];
		foreach((array)($bridgeEvidence['transmissions'] ?? []) as $tx) {
			if(is_array($tx) && (string)($tx['node'] ?? '') === $transportNode) $candidates[] = $tx;
		}
		foreach($candidates as $tx) {
			$txStart = (int)($tx['start_epoch'] ?? 0);
			$txEnd = (int)($tx['event_epoch'] ?? 0);
			if($txStart <= 0) continue;
			if($txEnd <= 0) $txEnd = max($rowEnd, $txStart);
			$overlap = min($rowEnd, $txEnd) - max($rowStart, $txStart);
			$distance = $overlap >= 0 ? 0 : min(abs($rowStart - $txEnd), abs($rowEnd - $txStart));
			if($distance > 3) continue;
			if($overlap > $bestOverlap || ($overlap === $bestOverlap && $distance < $bestDistance)) {
				$best = $tx;
				$bestOverlap = $overlap;
				$bestDistance = $distance;
			}
		}
	}
	// A private transport is never a station identity. If we cannot prove the
	// actual caller, suppress the transport row instead of persisting a fake
	// transport talker into Last Talkers.
	if(!is_array($best)) return null;
	$row['info'] = (string)$best['callsign'];
	$row['source'] = (string)$best['mode'];
	$row['transport'] = (string)($best['transport'] ?? $best['title'] ?? ($transportNode === '1999' ? 'Net Bridge' : 'Bridge'));
	if(($row['identity_authority'] ?? '') !== 'asr_m17_ingress_v1' || $source !== 'M17')
		$row['identity_provenance'] = 'bridge_runtime';
	$description = trim((string)($row['description'] ?? ''));
	if($description === '' || strtoupper($description) === 'BRIDGE') {
		$row['description'] = trim((string)($best['title'] ?? '')) !== ''
			? (string)$best['title']
			: ($originalDescription !== '' ? $originalDescription : 'Multi-Mode Bridge');
	}
	if(trim((string)($row['location'] ?? '')) === '') {
		$location = asrTalkerCallsignLocation((string)$best['callsign'], $astdbPath);
		if($location !== '') $row['location'] = $location;
	}
	return $row;
}

function asrEnrichBridgeTalkers($rows, $events, $astdbPath = '/var/lib/asterisk/astdb.txt', $bridgeEvidence = []) {
	$enriched = array_map(static fn($row) => asrEnrichBridgeTalker($row, $events, $astdbPath, $bridgeEvidence), (array)$rows);
	return array_values(array_filter($enriched, static fn($row) => is_array($row)));
}

function asrSanitizeTalkerFeed($current, $events, $astdbPath = '/var/lib/asterisk/astdb.txt', $bridgeEvidence = []) {
	if(!is_array($current)) return [];
	foreach($current as $node => $entry) {
		if(!is_array($entry)) continue;
		if(array_key_exists('current_talker', $entry))
			$entry['current_talker'] = asrEnrichBridgeTalker($entry['current_talker'], $events, $astdbPath, $bridgeEvidence);
		if(array_key_exists('last_talkers', $entry))
			$entry['last_talkers'] = asrEnrichBridgeTalkers($entry['last_talkers'], $events, $astdbPath, $bridgeEvidence);
		$current[$node] = $entry;
	}
	return $current;
}



// Candidate local M17 authority: consume the native ASR standard bridge
// producer. Never replace another independently observed ingress.
function asrM17IncomingCurrent($next, $rows, $config, $runtime, $now) {
    $stamp = $runtime['updated_epoch'] ?? null;
    if(!is_int($stamp) || $stamp > $now || $now-$stamp > 5) return $next;
    $candidates = [];
    foreach((array)($config['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge) || strtolower((string)($bridge['mode'] ?? '')) !== 'm17') continue;
        $id = (string)($bridge['id'] ?? '');
        $node = (string)($bridge['node'] ?? '');
        if($id === '' || !preg_match('/^[0-9]{3,10}$/D', $node)) continue;
        $entry = $runtime['bridges'][$id] ?? null;
        if(!is_array($entry) || (string)($entry['node'] ?? '') !== $node
            || ($entry['role'] ?? '') !== 'source' || ($entry['active'] ?? null) !== true
            || ($entry['online'] ?? null) !== true || ($entry['linked'] ?? null) !== true) continue;
        $start = $entry['active_start_epoch'] ?? null;
        if(!is_int($start) || $start <= 0 || $start > $now || $now-$start > 86400) continue;
        $call = preg_replace('/-(?:[0-9]{1,2}|[A-Z])$/D', '', asrBridgeIdentityText($entry['current_user'] ?? ''));
        if(!preg_match('/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/D', $call)) continue;
        $established = array_filter((array)$rows, static fn($r) => is_array($r)
            && (string)($r['node'] ?? '') === $node && strcasecmp((string)($r['link'] ?? ''), 'Established') === 0);
        if(count($established) !== 1) continue;
        $candidates[] = ['node'=>$node,'network_node'=>$node,'source'=>'M17','info'=>$call,'callsign'=>$call,
            'description'=>'M17 Bridge','location'=>'','started_epoch'=>$start,'duration'=>$now-$start,
            'identity_authority'=>'asr_m17_ingress_v1','identity_provenance'=>'asr_incoming'];
        if(($bridge['backendMode'] ?? '') === 'managed')
            $candidates[count($candidates)-1]['timing_provenance'] = 'asr_m17_managed_start';
    }
    if(count($candidates) !== 1) return $next;
    $candidate = $candidates[0];
    if(is_array($next) && (string)($next['node'] ?? '') !== $candidate['node']) return $next;
    return $candidate;
}


// Read the root-owned standard producer once for both current and completed
// managed M17 evidence. The same trust rules as the EchoLink feed apply.
function asrM17TrustedRuntime() {
    $raw = asrEchoLinkTrustedRead('/run/allscan-reimagined-standard-bridge-status/bridge-live.json', 2097152);
    $data = is_string($raw) ? json_decode($raw, true) : null;
    return is_array($data) ? $data : [];
}

// A polling observation is not an end timestamp. Match only a previously
// observed native ingress against one exact completed connector interval.
// Keep pending rows repairable after late publication or a process restart;
// never revise a finalized row, infer an end from another caller, or replay
// an unobserved transmission. Duration is the connector's truncated elapsed
// seconds, which may differ by one from the difference of integer epochs.
function asrM17ManagedHistoryState($state, $config, $runtime, $now) {
    $state['m17_finalized'] = [];
    $stamp = $runtime['updated_epoch'] ?? null;
    if(!is_int($stamp) || $stamp > $now || $now-$stamp > 5) return $state;
    $bridges = [];
    foreach((array)($config['bridges'] ?? []) as $bridge) {
        if(!is_array($bridge) || strtolower((string)($bridge['mode'] ?? '')) !== 'm17'
            || ($bridge['backendMode'] ?? '') !== 'managed') continue;
        $node = (string)($bridge['node'] ?? '');
        $id = (string)($bridge['id'] ?? '');
        if($id !== '' && preg_match('/^[0-9]{3,10}$/D', $node)) $bridges[$node][] = $id;
    }
    $observed = [];
    foreach($state['history'] as $row) {
        if(is_array($row) && ($row['identity_authority'] ?? '') === 'asr_m17_ingress_v1'
            && is_int($row['started_epoch'] ?? null)) {
            $key = (string)($row['node'] ?? '') . '|' . $row['started_epoch'];
            $observed[$key] = ($observed[$key] ?? 0) + 1;
        }
    }
    foreach($state['history'] as $i => $row) {
        if(!is_array($row) || ($row['source'] ?? '') !== 'M17'
            || ($row['identity_authority'] ?? '') !== 'asr_m17_ingress_v1'
            || ($row['timing_provenance'] ?? '') !== 'asr_m17_completion_pending') continue;
        $node = (string)($row['node'] ?? '');
        $call = $row['callsign'] ?? null;
        $start = $row['started_epoch'] ?? null;
        if(count($bridges[$node] ?? []) !== 1 || !is_string($call) || $call !== ($row['info'] ?? null)
            || !preg_match('/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/D', $call)
            || !is_int($start) || $start <= 0 || $start > $now
            || ($observed[$node . '|' . $start] ?? 0) !== 1) continue;
        $entry = $runtime['bridges'][$bridges[$node][0]] ?? null;
        if(!is_array($entry) || (string)($entry['node'] ?? '') !== $node) continue;
        // A same-second rekey or conflicting evidence must not be resolved by
        // choosing the first plausible row; require a unique start and caller.
        $matches = [];
        foreach((array)($entry['tx_events'] ?? []) as $event) {
            if(!is_array($event) || ($event['start_epoch'] ?? null) !== $start
                || ($event['event'] ?? '') !== 'transmit'
                || ($event['direction'] ?? '') !== 'incoming'
                || ($event['source_protocol'] ?? '') !== 'M17') continue;
            $matches[] = $event;
        }
        if(count($matches) !== 1) continue;
        $event = $matches[0];
        $end = $event['epoch'] ?? null;
        $duration = $event['duration_seconds'] ?? null;
        if(($event['callsign'] ?? null) !== $call || ($event['identity_available'] ?? null) !== true
            || !is_int($end) || $end < $start || $end > $now
            || (!is_int($duration) && !is_float($duration)) || !is_finite((float)$duration)
            || $duration < 0 || floor($duration) != $duration || abs($duration-($end-$start)) > 1) continue;
        $row['event_epoch'] = $end;
        $row['duration'] = (int)$duration;
        $row['timing_provenance'] = 'asr_m17_connector_final';
        $state['history'][$i] = $row;
        $state['history_changed'] = true;
        $state['m17_finalized'][] = $row;
    }
    return $state;
}


// Pending poll estimates are retained privately for late reconciliation, not
// published as completed Last Talkers with invented end times.
function asrM17VisibleHistory($rows) {
    return array_values(array_filter($rows, static fn($row) =>
        !in_array($row['timing_provenance'] ?? '', ['asr_m17_completion_pending','asr_standard_bridge_pending'], true)));
}


// Existing restricted SSH receiver is the only authorized writer for this
// deployment-specific origin feed. Trust neither arbitrary paths nor browser
// input. The root-owned activation file is checked independently.
function asrM17ExternalOriginFeed() {
    static $second = null, $feed = [];
    $now = time();
    if($second === $now) return $feed;
    $second = $now;
    $feed = [];
    if(!function_exists('posix_getpwnam')) return $feed;
    $account = posix_getpwnam('asr-m17-origin');
    if(!is_array($account) || !is_int($account['uid'] ?? null) || $account['uid'] <= 0) return $feed;
    $uid = $account['uid'];
    $dir = '/var/lib/asrplus-origin';
    $path = $dir . '/m17-53430.json';
    clearstatcache(true, $dir);
    clearstatcache(true, $path);
    $trusted = static function($st, $type) use ($uid) {
        return is_array($st) && ($st['uid'] ?? -1) === $uid
            && (($st['mode'] ?? 0) & 0170000) === $type && (($st['mode'] ?? 0) & 0022) === 0;
    };
    if(!asrEchoLinkTrustedMetadata(@lstat('/var/lib'), true) || !$trusted(@lstat($dir), 0040000)) return $feed;
    $before = @lstat($path);
    if(!$trusted($before, 0100000) || $before['size'] > 32768) return $feed;
    $handle = @fopen($path, 'rb');
    if($handle === false) return $feed;
    $opened = @fstat($handle);
    if(!$trusted($opened, 0100000) || $opened['dev'] !== $before['dev'] || $opened['ino'] !== $before['ino']) {
        fclose($handle); return $feed;
    }
    $raw = stream_get_contents($handle, 32769);
    fclose($handle);
    if(!is_string($raw) || strlen($raw) > 32768) return $feed;
    $decoded = json_decode($raw, true);
    return $feed = is_array($decoded) ? $decoded : [];
}

// This deployment's authenticated 641890 -> 53430 -> 674982 route.
// Keep the actual observed transport node and the upstream origin separate.
function asrM17ExternalOrigin($row, $current, $feed, $localNode, $rows, $now) {
    if(!is_array($row) || (string)$localNode !== '674982' || (string)($row['node'] ?? '') !== '53430'
        || ($row['source'] ?? '') !== 'AllStar' || ($row['originated_locally'] ?? false) === true
        || !is_array($feed) || ($feed['schema'] ?? null) !== 1
        || ($feed['origin'] ?? '') !== '641890' || ($feed['bridge'] ?? '') !== '1005' || ($feed['relay'] ?? '') !== '53430') return $row;
    $stamp = $feed['generated'] ?? null;
    if(!is_int($stamp) || $stamp > $now+2 || $now-$stamp > 8) return $row;
    $events = $feed['events'] ?? null;
    if(!is_array($events) || count($events)>51 || array_values($events) !== $events) return $row;
    $links = array_filter((array)$rows, static fn($r) => is_array($r) && (string)($r['node'] ?? '') === '53430'
        && strcasecmp((string)($r['link'] ?? ''), 'Established') === 0);
    if(count($links) !== 1) return $row;
    $bs = $row['started_epoch'] ?? null;
    $be = $row['event_epoch'] ?? null;
    if(!is_int($bs) || $bs <= 0 || $bs > $now) return $row;
    $matches = [];
    $activeCount = 0;
    foreach($events as $e) {
        if(!is_array($e) || !is_bool($e['current'] ?? null)) return $row;
        $activeCount += (int)$e['current'];
        $call = $e['callsign'] ?? null;
        if(!is_string($call) || !preg_match('/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/D', $call)) return $row;
        $s=$e['start'] ?? null; $end=$e['end'] ?? null; $rs=$e['relayStart'] ?? null; $re=$e['relayEnd'] ?? null;
        if(!is_int($s)||!is_int($end)||!is_int($rs)||!is_int($re)||$s<=0||$rs<=0||$s>$now+2||$rs>$now+2
            || $now-$s>43200 || abs($s-$rs)>2) return $row;
        if($e['current'] ? ($end!==0 || $re!==0) : ($s >= $end || $rs >= $re || $end > $now+2 || $re > $now+2 || abs($end-$re)>2)) return $row;
        if($e['current'] !== $current || abs($bs-$rs)>2) continue;
        if(!$current && (!is_int($be) || abs($be-$re)>2 || min($be,$re)<=max($bs,$rs))) continue;
        $matches[]=$e;
    }
    if($activeCount>1 || count($matches)!==1) return $row;
    $e=$matches[0];
    $row['info']=$row['callsign']=$e['callsign'];
    $row['source']='M17';
    $row['description']='M17 Bridge · Virtual Node';
    $row['location']='';
    $row['identity_authority']='asr_m17_external_v1';
    $row['identity_provenance']='authenticated_external_m17';
    $row['origin_node']='641890';
    $row['origin_bridge']='1005';
    return $row;
}


// Only independently corroborated completed intervals are retained. A current
// projection never acquires this marker and cannot become durable history.
function asrM17FinalExternalRow($row) {
    return is_array($row) && ($row['identity_authority'] ?? '') === 'asr_m17_external_v1'
        && ($row['identity_provenance'] ?? '') === 'authenticated_external_m17_final'
        && ($row['source'] ?? '') === 'M17' && ($row['node'] ?? '') === '53430'
        && ($row['origin_node'] ?? '') === '641890' && ($row['origin_bridge'] ?? '') === '1005'
        && ($row['originated_locally'] ?? false) !== true
        && is_string($row['callsign'] ?? null) && ($row['info'] ?? '') === $row['callsign']
        && preg_match('/^[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}$/D', $row['callsign'])
        && is_int($row['started_epoch'] ?? null) && is_int($row['event_epoch'] ?? null)
        && $row['started_epoch'] > 0 && $row['event_epoch'] > $row['started_epoch'];
}

function asrM17ExternalHistoryState($state, $feed, $localNode, $rows, $now) {
    if((string)$localNode !== '674982') return $state;
    $history = $state['history'];
    foreach($history as $i => $row) {
        if(asrM17FinalExternalRow($row)) continue;
        $resolved = asrM17ExternalOrigin($row, false, $feed, $localNode, $rows, $now);
        if(($resolved['identity_provenance'] ?? '') === 'authenticated_external_m17') {
            $resolved['identity_provenance'] = 'authenticated_external_m17_final';
            if(asrM17FinalExternalRow($resolved)) $history[$i] = $resolved;
        }
    }
    $state['history_changed'] = $state['history_changed'] || $history !== $state['history'];
    $state['history'] = $history;
    return $state;
}
