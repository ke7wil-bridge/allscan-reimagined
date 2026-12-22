<?php
declare(strict_types=1);
// Schedules page: ASR administrators only, same-site requests only.
// Every request goes to one fixed root helper through one exact sudo rule;
// the helper decides and checks everything again.
require dirname(__DIR__) . '/asrplus-common.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store, private');
header('X-Content-Type-Options: nosniff');
header('X-Robots-Tag: noindex, nofollow');

function schedules_json(array $payload, int $status = 200): never {
    http_response_code($status);
    echo json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

$method = strtoupper((string) ($_SERVER['REQUEST_METHOD'] ?? 'GET'));
if (!in_array($method, ['GET', 'POST'], true)) {
    header('Allow: GET, POST');
    schedules_json(['ok' => false, 'error' => 'Method not allowed.'], 405);
}
if (!asrplus_signed_in()) schedules_json(['ok' => false, 'signIn' => true, 'error' => 'Sign in to ASR with an administrator account.'], 403);
if (!asrplus_allowed()) schedules_json(['ok' => false, 'error' => 'The Schedules page needs an ASR administrator account.'], 403);
$network = asrplus_network();
if ($network['state'] !== 'ok') schedules_json(['ok' => false, 'error' => asrplus_setup_message($network['state'])]);

$request = ['action' => 'overview'];
if ($method === 'POST') {
    $origin = parse_url((string) ($_SERVER['HTTP_ORIGIN'] ?? ''));
    $host = is_array($origin) ? strtolower((string) ($origin['host'] ?? '') . (isset($origin['port']) ? ':' . $origin['port'] : '')) : '';
    if ($host === '' || $host !== strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''))
        || !in_array($origin['scheme'] ?? '', ['http', 'https'], true)
        || ($_SERVER['HTTP_X_ASRPLUS_REQUESTED_WITH'] ?? '') !== 'control') {
        schedules_json(['ok' => false, 'error' => 'Invalid request. Reload the page and try again.'], 403);
    }
    $raw = file_get_contents('php://input', false, null, 0, 4097);
    $body = is_string($raw) && strlen($raw) <= 4096 ? json_decode($raw, true) : null;
    $actions = ['save', 'act'];
    if (!is_array($body) || array_is_list($body) || array_diff(array_keys($body), ['action', 'on', 'node', 'kind', 'name', 'op'])
        || !in_array($body['action'] ?? null, $actions, true)) {
        schedules_json(['ok' => false, 'error' => 'Invalid request.'], 400);
    }
    global $user;
    $body['actor'] = substr((string) preg_replace('/[^A-Za-z0-9_.@-]/', '', (string) ($user->name ?? '')), 0, 80);
    $request = $body;
}

$helper = asrplus_path('ASRPLUS_SCHEDULES_HELPER', '/usr/local/sbin/asrplus-schedules');
if (!is_file($helper)) schedules_json(['ok' => false, 'error' => 'Schedule control is not installed on this node. Reinstall the ASRPlus package.'], 503);
$command = asrplus_path('ASRPLUS_CONTROL_NO_SUDO', '') === '1' ? [$helper, '--web'] : ['sudo', '-n', $helper, '--web'];
$process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
if (!is_resource($process)) schedules_json(['ok' => false, 'error' => 'The schedules helper could not be started.'], 503);
fwrite($pipes[0], (string) json_encode($request, JSON_UNESCAPED_SLASHES));
fclose($pipes[0]);
$stdout = stream_get_contents($pipes[1]); fclose($pipes[1]);
stream_get_contents($pipes[2]); fclose($pipes[2]);
proc_close($process);
$result = json_decode((string) $stdout, true);
if (!is_array($result)) schedules_json(['ok' => false, 'error' => 'The schedules helper gave no answer.'], 502);
schedules_json($result, !empty($result['ok']) ? 200 : 409);
