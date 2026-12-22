<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');

require __DIR__ . '/asrplus-common.php';

function asrplus_json(array $payload, int $status = 200): never {
    http_response_code($status);
    echo json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

function asrplus_run_helper(array $command, array $input): array {
    $process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
    if (!is_resource($process)) return [1, [], 'The ASRPlus control helper could not be started.'];
    fwrite($pipes[0], json_encode($input, JSON_UNESCAPED_SLASHES));
    fclose($pipes[0]);
    $stdout = stream_get_contents($pipes[1]); fclose($pipes[1]);
    $stderr = stream_get_contents($pipes[2]); fclose($pipes[2]);
    $status = proc_close($process);
    $payload = json_decode((string) $stdout, true);
    return [$status, is_array($payload) ? $payload : [], trim((string) $stderr)];
}

function asrplus_same_origin(): bool {
    $origin = parse_url((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
    if (!is_array($origin) || !in_array($origin['scheme'] ?? '', ['http', 'https'], true)) return false;
    $host = strtolower((string) ($origin['host'] ?? '') . (isset($origin['port']) ? ':' . $origin['port'] : ''));
    return $host !== '' && $host === strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''));
}

$method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? 'GET'));
if (!in_array($method, ['GET', 'POST'], true)) {
    header('Allow: GET, POST');
    asrplus_json(['ok' => false, 'error' => 'Method not allowed.'], 405);
}

// ASR's own sign-in decides access. Nobody else gets network data or controls.
if (!asrplus_signed_in()) {
    asrplus_json(['ok' => false, 'signIn' => true,
        'error' => 'Sign in to ASR with an administrator account to use ASRPlus.'], 403);
}
if (!asrplus_allowed()) {
    asrplus_json(['ok' => false,
        'error' => 'ASRPlus needs an ASR administrator account. Ask the node owner to raise your permission.'], 403);
}

$network = asrplus_network();
if ($network['state'] !== 'ok') {
    asrplus_json(['ok' => false, 'setup' => $network['state'], 'error' => asrplus_setup_message($network['state'])]);
}

if ($method === 'GET') {
    if (!is_file(ASRPLUS_STATUS_PATH) || !is_readable(ASRPLUS_STATUS_PATH)) {
        asrplus_json(['ok' => false, 'error' => 'Network status is not ready yet. The ASRPlus status service may still be starting.'], 503);
    }
    $raw = file_get_contents(ASRPLUS_STATUS_PATH, false, null, 0, 4 * 1024 * 1024);
    $status = is_string($raw) ? json_decode($raw, true) : null;
    if (!is_array($status) || !is_array($status['hubs'] ?? null)) {
        asrplus_json(['ok' => false, 'error' => 'Network status could not be read.'], 503);
    }
    // A stopped status service must not keep serving old data as live.
    $generated = $status['generatedEpoch'] ?? null;
    if (!is_int($generated) || $generated <= 0 || time() - $generated > 10 || $generated - time() > 2) {
        asrplus_json(['ok' => false, 'error' => 'Network status is out of date. The ASRPlus status service may have stopped.'], 503);
    }
    // Only hubs in this node's network file are shown, in that file's order,
    // with the names given there.
    $byId = [];
    foreach ($status['hubs'] as $candidate) {
        if (is_array($candidate) && is_string($candidate['id'] ?? null)) $byId[$candidate['id']] = $candidate;
    }
    $hubs = [];
    foreach ($network['hubs'] as $id => $definition) {
        $hub = $byId[$id] ?? null;
        if (!is_array($hub) || (string) ($hub['node'] ?? '') !== $definition['node']) {
            $hub = ['id' => $id, 'node' => $definition['node'], 'available' => false, 'stale' => true,
                'txState' => 'unknown', 'txLabel' => 'Unavailable', 'connections' => [], 'talkers' => []];
        }
        unset($hub['admissionCapacity'], $hub['capacity']);
        $hub['name'] = $definition['label'];
        $hub['controller'] = $definition['controller'];
        $hub['controls'] = $definition['controls'];
        if (!is_array($hub['connections'] ?? null)) $hub['connections'] = [];
        $hubs[] = $hub;
    }
    $talkers = [];
    foreach (is_array($status['talkers'] ?? null) ? $status['talkers'] : [] as $talker) {
        if (!is_array($talker)) continue;
        $hubId = $talker['hubId'] ?? null;
        if ($hubId !== null && !isset($network['hubs'][(string) $hubId])) continue;
        if ($hubId !== null) $talker['heardOn'] = $network['hubs'][(string) $hubId]['label'];
        $talkers[] = $talker;
    }
    $payload = ['ok' => !empty($status['ok']), 'generatedEpoch' => $generated,
        'network' => ['name' => $network['name']], 'hubs' => $hubs, 'talkers' => $talkers,
        'asrplusVersion' => is_string($status['asrplusVersion'] ?? null)
            && preg_match('/^[0-9][0-9A-Za-z.+-]{0,31}$/', $status['asrplusVersion']) ? $status['asrplusVersion'] : ''];
    $body = (string) json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    if ($payload['ok']) {
        $revision = hash('sha256', $body);
        header('X-ASRPlus-Revision: ' . $revision);
        if (hash_equals($revision, (string) ($_SERVER['HTTP_X_ASRPLUS_KNOWN_REVISION'] ?? ''))) {
            http_response_code(204);
            exit;
        }
    }
    http_response_code($payload['ok'] ? 200 : 503);
    echo $body;
    exit;
}

// Control requests: same-site page only, never a cross-site form.
if (!asrplus_same_origin() || ($_SERVER['HTTP_X_ASRPLUS_REQUESTED_WITH'] ?? '') !== 'control') {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Invalid control request. Reload the page and try again.'], 403);
}
$raw = file_get_contents('php://input', false, null, 0, 4097);
$request = is_string($raw) && strlen($raw) <= 4096 ? json_decode($raw, true) : null;
if (!is_array($request) || array_is_list($request)
    || array_diff(array_keys($request), ['hub', 'action', 'node', 'permanent',
        'operation', 'bridgeId', 'destination', 'client', 'clientId', 'bridgeMode', 'linkMode', 'id'])) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Invalid control request.'], 400);
}
if (($request['action'] ?? null) === 'link-result') {
    // Read-only receipt check for a command this dashboard queued earlier.
    $rid = $request['id'] ?? null;
    $rhub = is_string($request['hub'] ?? null) ? ($network['hubs'][$request['hub']] ?? null) : null;
    if (!$rhub || !is_string($rid) || !preg_match('/^[a-f0-9]{32}$/D', $rid)
        || array_diff(array_keys($request), ['hub', 'action', 'id'])) {
        asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Invalid receipt request.'], 400);
    }
    if (!is_file(ASRPLUS_CONTROL_HELPER)) {
        asrplus_json(['ok' => false, 'error' => 'Remote control is not installed on this node.'], 503);
    }
    $rcommand = asrplus_path('ASRPLUS_CONTROL_NO_SUDO', '') === '1'
        ? [ASRPLUS_CONTROL_HELPER] : ['sudo', '-n', ASRPLUS_CONTROL_HELPER];
    [$rcode, $rresult] = asrplus_run_helper($rcommand, ['hub' => $request['hub'], 'action' => 'link-result', 'id' => $rid]);
    if ($rcode !== 0 || ($rresult['ok'] ?? false) !== true) {
        asrplus_json(['ok' => false, 'state' => 'not-confirmed',
            'message' => 'Could not check the node\'s receipt; check live status.'], 502);
    }
    asrplus_json(array_intersect_key($rresult, array_flip(['ok', 'state', 'message'])));
}
if (array_key_exists('id', $request)) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Invalid control request.'], 400);
}
$hubId = $request['hub'] ?? null;
$action = $request['action'] ?? null;
$node = $request['node'] ?? null;
$permanent = $request['permanent'] ?? false;
$linkMode = $request['linkMode'] ?? '';
$hub = is_string($hubId) ? ($network['hubs'][$hubId] ?? null) : null;
if (!$hub || !is_string($action) || !in_array($action, ASRPLUS_CONTROL_ACTIONS, true)
    || !is_string($node) || !is_bool($permanent)
    || !is_string($linkMode) || !in_array($linkMode, ['', 'transceive', 'monitor', 'local-monitor'], true)
    || ($linkMode !== '' && $linkMode !== 'transceive' && $action !== 'connect')) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Unknown hub or action.'], 400);
}
$allowed = ['connect' => 'connect', 'disconnect' => 'disconnect', 'drop-client' => 'dropClient',
    'bridge-control' => 'bridgeControl'][$action];
if (!$hub['controls'][$allowed]) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'That action is turned off for ' . $hub['label'] . '.'], 403);
}
if ($permanent && ($action !== 'connect' || !$hub['controls']['permanent'])) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Permanent links are turned off for ' . $hub['label'] . '.'], 403);
}
if ($action === 'bridge-control') {
    $operation = $request['operation'] ?? null;
    $bridgeId = $request['bridgeId'] ?? null;
    $destination = $request['destination'] ?? '';
    $client = $request['client'] ?? '';
    $bridgeMode = $request['bridgeMode'] ?? '';
    $clientId = $request['clientId'] ?? '';
    if (!is_string($operation) || !in_array($operation, ['connect', 'disconnect', 'kick', 'mode'], true)
        || !is_string($bridgeId) || !preg_match('/^[a-z][a-z0-9_-]{1,31}$/D', $bridgeId)
        || !is_string($destination) || !is_string($client) || !is_string($bridgeMode) || !is_string($clientId)
        || ($operation === 'connect' && !preg_match('/^[A-Za-z0-9][A-Za-z0-9 ._#:\/+\-]{0,79}$/D', $destination))
        || ($operation !== 'connect' && $destination !== '')
        || ($operation === 'kick' && !preg_match('/^[A-Za-z0-9][A-Za-z0-9 @._#\/+:\-]{0,47}$/D', $client))
        || ($operation !== 'kick' && $client !== '')
        || ($clientId !== '' && ($operation !== 'kick' || !preg_match('/^[1-9][0-9]{0,8}$/D', $clientId)))
        || ($operation === 'mode' && !in_array($bridgeMode, ['dmr', 'ysf', 'p25', 'nxdn', 'm17'], true))
        || ($operation !== 'mode' && $bridgeMode !== '')) {
        asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Invalid bridge control request.'], 400);
    }
} elseif ($action === 'drop-client') {
    if (!preg_match('/^[A-Za-z0-9]{1,3}[0-9][A-Za-z0-9]{1,7}(?:-[LR])?$/D', $node) || !preg_match('/[A-Za-z]/', $node)) {
        asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'That is not a web client callsign.'], 400);
    }
} elseif (!preg_match('/^[0-9]{3,10}$/D', $node) || $node === $hub['node']) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected', 'error' => 'Enter a node number (3 to 10 digits) other than the hub itself.'], 400);
}
if (!is_file(ASRPLUS_CONTROL_HELPER)) {
    asrplus_json(['ok' => false, 'outcome' => 'rejected',
        'error' => 'Remote control is not installed on this node. Reinstall the ASRPlus package, then run: sudo asrplus check'], 503);
}

global $user;
$actor = substr((string) preg_replace('/[^A-Za-z0-9_.@-]/', '', (string) ($user->name ?? '')), 0, 80);
$command = asrplus_path('ASRPLUS_CONTROL_NO_SUDO', '') === '1'
    ? [ASRPLUS_CONTROL_HELPER] : ['sudo', '-n', ASRPLUS_CONTROL_HELPER];
$helperRequest = ['hub' => $hubId, 'action' => $action, 'node' => $node,
    'permanent' => $permanent, 'actor' => $actor];
if ($linkMode !== '' && $linkMode !== 'transceive') $helperRequest['linkMode'] = $linkMode;
if ($action === 'bridge-control') {
    $helperRequest += ['operation' => $operation, 'bridgeId' => $bridgeId,
        'destination' => $destination, 'client' => $client, 'clientId' => $clientId, 'bridgeMode' => $bridgeMode];
}
[$exitCode, $result, $stderr] = asrplus_run_helper($command, $helperRequest);
if (!$result) {
    // A lost answer may follow a command that did run: never claim it failed.
    asrplus_json(['ok' => false, 'outcome' => 'uncertain',
        'error' => 'No answer from the control helper; check live status before retrying.'], 502);
}
// The helper refuses a request before it runs anything and then returns no id.
if ($exitCode !== 0 && ($result['ok'] ?? null) === false && !isset($result['outcome']) && !isset($result['id'])) {
    $result['outcome'] = 'rejected';
}
$response = array_intersect_key($result, array_flip(['ok', 'queued', 'id', 'outcome', 'message', 'error']));
asrplus_json($response, $exitCode === 0 && ($result['ok'] ?? false) === true ? 200 : 400);
