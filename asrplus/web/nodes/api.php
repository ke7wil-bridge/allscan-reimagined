<?php
declare(strict_types=1);
// Nodes: ASR administrators only, same-site requests only.
// Every request goes to one fixed root helper through one exact sudo rule;
// the helper decides and checks everything again.
require dirname(__DIR__) . '/asrplus-common.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');

function nodes_json(array $payload, int $status = 200): never {
    http_response_code($status);
    echo json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

$method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? 'GET'));
if (!in_array($method, ['GET', 'POST'], true)) {
    header('Allow: GET, POST');
    nodes_json(['ok' => false, 'error' => 'Method not allowed.'], 405);
}
if (!asrplus_signed_in()) nodes_json(['ok' => false, 'signIn' => true, 'error' => 'Sign in to ASR with an administrator account.'], 403);
if (!asrplus_allowed()) nodes_json(['ok' => false, 'error' => 'Nodes need an ASR administrator account.'], 403);

$request = ['action' => 'overview'];
if ($method === 'POST') {
    $origin = parse_url((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
    $host = is_array($origin) ? strtolower((string) ($origin['host'] ?? '') . (isset($origin['port']) ? ':' . $origin['port'] : '')) : '';
    if ($host === '' || $host !== strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''))
        || !in_array($origin['scheme'] ?? '', ['http', 'https'], true)
        || ($_SERVER['HTTP_X_ASRPLUS_REQUESTED_WITH'] ?? '') !== 'control') {
        nodes_json(['ok' => false, 'error' => 'Invalid request. Reload the page and try again.'], 403);
    }
    $raw = file_get_contents('php://input', false, null, 0, 8193);
    $body = is_string($raw) && strlen($raw) <= 8192 ? json_decode($raw, true) : null;
    $allowed = ['action' => 'string', 'id' => 'string', 'fingerprint' => 'string', 'code' => 'string', 'node' => 'string',
        'confirm' => 'string', 'address' => 'string', 'label' => 'string', 'allowBridgeControl' => 'boolean', 'masterFingerprint' => 'string', 'turnOffLimit' => 'boolean'];
    $actions = ['submit', 'approve', 'dismiss', 'remove', 'join-start', 'finish-preview', 'finish', 'leave', 'cancel-join'];
    $valid = is_array($body) && !array_is_list($body) && in_array($body['action'] ?? null, $actions, true);
    if ($valid) foreach ($body as $key => $value) if (!isset($allowed[$key]) || gettype($value) !== $allowed[$key]) $valid = false;
    if (!$valid) {
        nodes_json(['ok' => false, 'error' => 'Invalid request.'], 400);
    }
    global $user;
    $body['actor'] = substr((string) preg_replace('/[^A-Za-z0-9_.@-]/', '', (string) ($user->name ?? '')), 0, 80);
    $request = $body;
}

$helper = asrplus_path('ASRPLUS_NODES_HELPER', '/usr/local/sbin/asrplus-nodes');
if (!is_file($helper)) nodes_json(['ok' => false, 'error' => 'Nodes are not installed on this node. Reinstall the ASRPlus package.'], 503);
$command = asrplus_path('ASRPLUS_CONTROL_NO_SUDO', '') === '1' ? [$helper, '--web'] : ['sudo', '-n', $helper, '--web'];
$process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
if (!is_resource($process)) nodes_json(['ok' => false, 'error' => 'The nodes helper could not be started.'], 503);
fwrite($pipes[0], (string) json_encode($request, JSON_UNESCAPED_SLASHES));
fclose($pipes[0]);
$stdout = stream_get_contents($pipes[1]); fclose($pipes[1]);
stream_get_contents($pipes[2]); fclose($pipes[2]);
proc_close($process);
$result = json_decode((string) $stdout, true);
if (!is_array($result)) nodes_json(['ok' => false, 'error' => 'The nodes helper gave no answer.'], 502);
nodes_json($result, !empty($result['ok']) ? 200 : 409);
