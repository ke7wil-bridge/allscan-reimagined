<?php
declare(strict_types=1);
// Capacity limit panel: ASR administrators only, same-site requests only.
// Every request goes to one fixed root helper through one exact sudo rule;
// the helper decides and checks everything again.
require dirname(__DIR__) . '/asrplus-common.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');

function capacity_json(array $payload, int $status = 200): never {
    http_response_code($status);
    echo json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

$method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? 'GET'));
if (!in_array($method, ['GET', 'POST'], true)) {
    header('Allow: GET, POST');
    capacity_json(['ok' => false, 'error' => 'Method not allowed.'], 405);
}
if (!asrplus_signed_in()) capacity_json(['ok' => false, 'signIn' => true, 'error' => 'Sign in to ASR with an administrator account.'], 403);
if (!asrplus_allowed()) capacity_json(['ok' => false, 'error' => 'The capacity limit needs an ASR administrator account.'], 403);
$network = asrplus_network();
if ($network['state'] !== 'ok') capacity_json(['ok' => false, 'error' => asrplus_setup_message($network['state'])]);

$request = ['action' => 'overview'];
if ($method === 'POST') {
    $origin = parse_url((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
    $host = is_array($origin) ? strtolower((string) ($origin['host'] ?? '') . (isset($origin['port']) ? ':' . $origin['port'] : '')) : '';
    if ($host === '' || $host !== strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''))
        || !in_array($origin['scheme'] ?? '', ['http', 'https'], true)
        || ($_SERVER['HTTP_X_ASRPLUS_REQUESTED_WITH'] ?? '') !== 'control') {
        capacity_json(['ok' => false, 'error' => 'Invalid request. Reload the page and try again.'], 403);
    }
    $raw = file_get_contents('php://input', false, null, 0, 4200001);
    $body = is_string($raw) && strlen($raw) <= 4200000 ? json_decode($raw, true) : null;
    // Only an uploaded recording may be large; everything else stays small.
    if (is_array($body) && ($body['action'] ?? null) !== 'recording-upload' && strlen((string) $raw) > 4096) $body = null;
    $actions = ['save', 'restart', 'recording-text', 'recording-upload', 'recording-off', 'recording-on', 'recording-preview', 'idle-save', 'exempt-save'];
    if (!is_array($body) || array_is_list($body) || array_diff(array_keys($body), ['action', 'enforce', 'limit', 'nodes', 'node', 'text', 'voice', 'name', 'data', 'idle', 'exempt'])
        || !in_array($body['action'] ?? null, $actions, true)) {
        capacity_json(['ok' => false, 'error' => 'Invalid request.'], 400);
    }
    global $user;
    $body['actor'] = substr((string) preg_replace('/[^A-Za-z0-9_.@-]/', '', (string) ($user->name ?? '')), 0, 80);
    $request = $body;
}

$helper = asrplus_path('ASRPLUS_CAPACITY_HELPER', '/usr/local/sbin/asrplus-capacity');
if (!is_file($helper)) capacity_json(['ok' => false, 'error' => 'The capacity limit is not installed on this node. Reinstall the ASRPlus package.'], 503);
$command = asrplus_path('ASRPLUS_CONTROL_NO_SUDO', '') === '1' ? [$helper, '--web'] : ['sudo', '-n', $helper, '--web'];
$process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
if (!is_resource($process)) capacity_json(['ok' => false, 'error' => 'The capacity helper could not be started.'], 503);
fwrite($pipes[0], (string) json_encode($request, JSON_UNESCAPED_SLASHES));
fclose($pipes[0]);
$stdout = stream_get_contents($pipes[1]); fclose($pipes[1]);
stream_get_contents($pipes[2]); fclose($pipes[2]);
proc_close($process);
$result = json_decode((string) $stdout, true);
if (!is_array($result)) capacity_json(['ok' => false, 'error' => 'The capacity helper gave no answer.'], 502);
capacity_json($result, !empty($result['ok']) ? 200 : 409);
