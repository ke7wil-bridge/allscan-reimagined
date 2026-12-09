<?php

function asrEchoLinkNodeNumber($node) {
	$text = trim((string)$node);
	if(!preg_match('/^3([0-9]{6})$/D', $text, $match))
		return '';
	$number = (int)$match[1];
	return $number > 0 ? (string)$number : '';
}

function asrEchoLinkConnectedCallsigns($output) {
	$rows = [];
	foreach(preg_split('/\R/', (string)$output) as $line) {
		if(!preg_match('/^\s*([0-9]{1,6})\s+([A-Z0-9*][A-Z0-9*\/-]{1,10})\s+\S+(?:\s+.*)?$/i', $line, $match))
			continue;
		$number = (int)$match[1];
		$callsign = strtoupper($match[2]);
		if($number <= 0 || !preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,10}$/D', $callsign))
			continue;
		$rows[(string)$number] = $callsign;
	}
	return $rows;
}

function asrEchoLinkConnectedLabel($rows, $node) {
	$number = asrEchoLinkNodeNumber($node);
	if($number === '' || !is_array($rows) || !isset($rows[$number]))
		return '';
	return $rows[$number] . ' [EchoLink ' . $number . ']';
}

function asrEchoLinkOfficialCallsignFromHtml($html, $number) {
	$number = trim((string)$number);
	if(!preg_match('/^[0-9]{1,6}$/D', $number) || !is_string($html)) return '';
	$pattern = '~<tr[^>]*>\s*<td[^>]*>\s*([A-Z0-9*][A-Z0-9*\/-]{1,10})\s*</td>\s*<td[^>]*>\s*' . preg_quote($number, '~') . '\s*</td>\s*</tr>~i';
	if(preg_match($pattern, $html, $match) !== 1) return '';
	$callsign = strtoupper($match[1]);
	return preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,10}$/D', $callsign) ? $callsign : '';
}

function asrEchoLinkOfficialLookup($number) {
	$number = trim((string)$number);
	if(!preg_match('/^[0-9]{1,6}$/D', $number)) return '';
	$context = stream_context_create([
		'http' => ['method' => 'POST', 'header' => "Content-Type: application/x-www-form-urlencoded\r\nConnection: close\r\n", 'content' => http_build_query(['call' => $number], '', '&', PHP_QUERY_RFC3986), 'timeout' => 2, 'ignore_errors' => true],
		'ssl' => ['verify_peer' => true, 'verify_peer_name' => true],
	]);
	$html = @file_get_contents('https://www.echolink.org/validation/node_lookup.jsp', false, $context);
	return asrEchoLinkOfficialCallsignFromHtml($html, $number);
}

function asrEchoLinkOfficialLabelCached(&$cache, $node, $loader=null, $now=null) {
	$number = asrEchoLinkNodeNumber($node);
	if($number === '') return '';
	$checkTime = $now === null ? microtime(true) : (float)$now;
	if(isset($cache[$number]) && is_array($cache[$number]) && (float)($cache[$number]['expires'] ?? 0) > $checkTime) {
		$callsign = (string)($cache[$number]['callsign'] ?? '');
	} else {
		$lookup = is_callable($loader) ? $loader : 'asrEchoLinkOfficialLookup';
		$callsign = (string)call_user_func($lookup, $number);
		$cache[$number] = ['expires' => $checkTime + ($callsign !== '' ? 3600.0 : 60.0), 'callsign' => $callsign];
	}
	return $callsign === '' ? '' : $callsign . ' [EchoLink ' . $number . ']';
}

function asrEchoLinkConnectedOutput($amiOutput, $fallbackLoader, &$fallbackCache, $now = null) {
	$output = is_string($amiOutput) ? $amiOutput : '';
	if(count(asrEchoLinkConnectedCallsigns($output)) > 0)
		return $output;
	$checkTime = $now === null ? microtime(true) : (float)$now;
	if(is_array($fallbackCache)
		&& (float)($fallbackCache['expires'] ?? 0) > $checkTime
		&& is_string($fallbackCache['output'] ?? null)) {
		return $fallbackCache['output'];
	}
	$fallback = is_callable($fallbackLoader) ? call_user_func($fallbackLoader) : '';
	$output = is_string($fallback) ? $fallback : '';
	$fallbackCache = ['expires' => $checkTime + 10.0, 'output' => $output];
	return $output;
}

function asrEchoLinkCliOutput() {
	$lines = [];
	$status = 1;
	exec(
		'/usr/bin/sudo -n /usr/local/sbin/allscan-reimagined-asterisk-read echolink-nodes 2>/dev/null',
		$lines,
		$status
	);
	return $status === 0 ? implode("\n", $lines) : '';
}

function asrEchoLinkConnectedRowsCached(&$cache, $loader, $now = null) {
	$checkTime = $now === null ? microtime(true) : (float)$now;
	if(is_array($cache)
		&& (float)($cache['expires'] ?? 0) > $checkTime
		&& is_array($cache['rows'] ?? null)) {
		return $cache['rows'];
	}
	$output = is_callable($loader) ? call_user_func($loader) : '';
	$refreshedAt = $now === null ? microtime(true) : $checkTime;
	$cache = [
		'expires' => $refreshedAt + 2.0,
		'rows' => asrEchoLinkConnectedCallsigns(is_string($output) ? $output : ''),
	];
	return $cache['rows'];
}


// Stage 2 of #451: the ASR-owned session producer supplies evidence, not a
// directory label. Keep the transport number separate from the actual caller.
function asrEchoLinkSessionCall($feed, $localNode, $row, $current, $now) {
    if(!is_array($feed) || !is_array($row) || ($feed['schema'] ?? null) !== 1
        || ($feed['authority'] ?? '') !== 'asr_echolink_session'
        || ($feed['node'] ?? '') !== (string)$localNode
        || !is_int($feed['generated'] ?? null) || $feed['generated'] > $now
        || $now - $feed['generated'] > 4) return '';
    $node = (string)($row['node'] ?? '');
    if(asrEchoLinkNodeNumber($node) === '') return '';
    $start = $row['started_epoch'] ?? $row['keyed_started_epoch'] ?? null;
    $end = $row['event_epoch'] ?? null;
    if(!is_int($start) || $start <= 0 || $start > $now) return '';
    $valid = static function($entry) use ($node, $start, $now) {
        if(!is_array($entry) || ($entry['node'] ?? '') !== $node
            || !is_string($entry['uid'] ?? null) || !preg_match('/^([0-9]+)\.[0-9]+$/D', $entry['uid'], $m)
            || !is_int($entry['start'] ?? null) || $entry['start'] !== (int)$m[1]
            || $entry['start'] <= 0 || $entry['start'] > $start
            || !is_int($entry['last'] ?? null) || $entry['last'] < $entry['start']
            || $entry['last'] > $now + 1) return false;
        $call = $entry['call'] ?? null;
        return is_string($call) && preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,11}$/D', $call)
            && preg_match('/[A-Z]/D', $call)
            && !in_array($call, ['OUTBOUND','INBOUND','UNKNOWN','RELAY'], true);
    };
    if($current) {
        $entry = $feed['current'][$node] ?? null;
        return $valid($entry) && $now - $entry['last'] <= 4 ? $entry['call'] : '';
    }
    if(!is_int($end) || $end < $start || $end > $now) return '';
    $matches = [];
    foreach((array)($feed['sessions'] ?? []) as $entry) {
        if(!$valid($entry)) continue;
        $starts = $entry['talkStarts'] ?? [];
        if($end <= $entry['last'] || (is_array($starts) && in_array($start, $starts, true) && $end <= $entry['last'] + 2))
            $matches[] = $entry['call'];
    }
    return count($matches) === 1 ? $matches[0] : '';
}

// A connection label is not a historical talker. Use only a fresh active
// session for an established direct link with a matching connection age.
// A recycled transport number must never inherit a previous station.
function asrEchoLinkSessionConnectionLabel($row, $feed, $localNode, $now) {
    $node = (string)($row['node'] ?? '');
    $number = asrEchoLinkNodeNumber($node);
    if($number === '') return '';
    $unknown = 'Unknown EchoLink [EchoLink ' . $number . ']';
    if(strcasecmp((string)($row['link'] ?? ''), 'Established') !== 0) return $unknown;
    // The current feed proves incoming sessions only; outgoing peers need
    // independent corroboration and must remain unknown until then.
    if(strtoupper(trim((string)($row['direction'] ?? ''))) !== 'IN') return $unknown;
    $elapsed = $row['elapsed'] ?? null;
    if(!is_string($elapsed) || !preg_match('/^([0-9]{1,6}):([0-5][0-9]):([0-5][0-9])$/D', $elapsed, $m)) return $unknown;
    $age = (int)$m[1]*3600 + (int)$m[2]*60 + (int)$m[3];
    $entry = $feed['current'][$node] ?? null;
    if(!is_array($entry) || !is_int($entry['start'] ?? null)
        || abs(($now - $age) - $entry['start']) > 4) return $unknown;
    $call = asrEchoLinkSessionCall($feed, $localNode, ['node'=>$node,'started_epoch'=>$now], true, $now);
    return $call !== '' ? $call . ' [EchoLink ' . $number . ']' : $unknown;
}

// Explicit row-level authority lets consumers distinguish verified identity
// from authoritative Unknown, without interpreting the display string.
function asrEchoLinkSessionConnectionRow($row, $feed, $localNode, $now) {
    $label = asrEchoLinkSessionConnectionLabel($row, $feed, $localNode, $now);
    if($label === '') return $row;
    $number = asrEchoLinkNodeNumber($row['node']);
    $unknown = 'Unknown EchoLink [EchoLink ' . $number . ']';
    $row['info'] = $label;
    $row['source'] = 'EchoLink';
    $row['network_node'] = $number;
    $row['callsign'] = $label === $unknown ? '' : substr($label, 0, strpos($label, ' [EchoLink '));
    $row['identity_authority'] = 'asr_echolink_session_v1';
    $row['identity_provenance'] = $row['callsign'] !== '' ? 'asr_echolink_session' : 'echolink_transport';
    return $row;
}

function asrEchoLinkSessionTalker($row, $feed, $localNode, $current, $now) {
    if(!is_array($row) || strcasecmp((string)($row['source'] ?? ''), 'EchoLink') !== 0
        || asrEchoLinkNodeNumber($row['node'] ?? '') === '') return $row;
    $call = asrEchoLinkSessionCall($feed, $localNode, $row, $current, $now);
    $row['info'] = $call !== '' ? $call : 'Unknown EchoLink';
    $row['callsign'] = $call;
    $row['identity_provenance'] = $call !== '' ? 'asr_echolink_session' : 'echolink_transport';
    $row['identity_authority'] = 'asr_echolink_session_v1';
    $row['network_node'] = asrEchoLinkNodeNumber($row['node']);
    $row['description'] = 'EchoLink ' . $row['network_node'];
    $row['location'] = '';
    return $row;
}


// Only root-owned non-writable regular files in a trusted directory may
// activate or supply session authority. The producer is deliberately opt-in
// until installed-service and latency qualification is complete.
function asrEchoLinkTrustedMetadata($stat, $directory = false) {
    return is_array($stat) && ($stat['uid'] ?? -1) === 0
        && (($stat['mode'] ?? 0) & 0170000) === ($directory ? 0040000 : 0100000)
        && (($stat['mode'] ?? 0) & 0022) === 0;
}

function asrEchoLinkTrustedRead($path, $limit) {
    clearstatcache(true, $path);
    $parent = dirname($path);
    if(!asrEchoLinkTrustedMetadata(@lstat($parent), true)) return null;
    $before = @lstat($path);
    if(!asrEchoLinkTrustedMetadata($before) || $before['size'] > $limit) return null;
    $handle = @fopen($path, 'rb');
    if($handle === false) return null;
    $opened = @fstat($handle);
    if(!asrEchoLinkTrustedMetadata($opened) || $opened['dev'] !== $before['dev']
        || $opened['ino'] !== $before['ino'] || $opened['size'] > $limit) {
        fclose($handle); return null;
    }
    $raw = stream_get_contents($handle, $limit + 1);
    fclose($handle);
    return is_string($raw) && strlen($raw) <= $limit ? $raw : null;
}

function asrEchoLinkSessionAuthorityEnabled() {
    return asrEchoLinkTrustedRead('/etc/asr-talker-authority/echolink-session-authority-enabled', 16) === "1\n";
}

function asrEchoLinkSessionFeed() {
    static $second = null, $feed = [];
    $now = time();
    if($second === $now) return $feed;
    $second = $now;
    $raw = asrEchoLinkTrustedRead('/run/asr-echolink-identity/sessions.json', 2097152);
    $decoded = is_string($raw) ? json_decode($raw, true) : null;
    return $feed = is_array($decoded) ? $decoded : [];
}

// Resolve after state advancement so the stable original TX start, not the
// polling time, is used. Closed events are frozen only after exact interval
// corroboration; an unresolved event may be repaired by late evidence.
function asrEchoLinkSessionState($state, $feed, $localNode, $now) {
    $history = $state['history'];
    $state['current'] = asrEchoLinkSessionTalker($state['current'], $feed, $localNode, true, $now);
    foreach($history as $index => $row) {
        if(!is_array($row) || strcasecmp((string)($row['source'] ?? ''), 'EchoLink') !== 0) continue;
        if(($row['identity_provenance'] ?? '') === 'asr_echolink_session_final'
            && ($row['callsign'] ?? '') === ($row['info'] ?? '')
            && is_string($row['info'] ?? null) && preg_match('/^[A-Z0-9*][A-Z0-9*\/-]{1,11}$/D', $row['info'])
            && preg_match('/[A-Z]/D', $row['info'])
            && !in_array($row['info'], ['OUTBOUND','INBOUND','UNKNOWN','RELAY'], true)) continue;
        $resolved = asrEchoLinkSessionTalker($row, $feed, $localNode, false, $now);
        if(($resolved['identity_provenance'] ?? '') === 'asr_echolink_session'
            && $now - (int)($row['event_epoch'] ?? $now) >= 4)
            $resolved['identity_provenance'] = 'asr_echolink_session_final';
        $history[$index] = $resolved;
    }
    $state['history_changed'] = $state['history_changed'] || $history !== $state['history'];
    $state['history'] = $history;
    return $state;
}
