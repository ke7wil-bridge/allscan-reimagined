<?php
declare(strict_types=1);
// Shared start-up for the ASRPlus dashboard pages: ASR's own sign-in, the
// network definition and the file paths. Every page includes this first.

if (realpath((string) ($_SERVER['SCRIPT_FILENAME'] ?? '')) === __FILE__) {
    http_response_code(404);
    exit;
}

// Paths can be redirected only by the PHP command-line tools used for the
// offline tests (php-cli and `php -S`). A web server always uses the defaults.
function asrplus_path(string $name, string $default): string {
    if (in_array(PHP_SAPI, ['cli', 'cli-server'], true)) {
        $value = getenv($name);
        if (is_string($value) && $value !== '') return $value;
    }
    return $default;
}

define('ASRPLUS_ASR_COMMON', asrplus_path('ASRPLUS_ASR_COMMON', '/var/www/html/asr/include/common.php'));
define('ASRPLUS_NETWORK_PATH', asrplus_path('ASRPLUS_NETWORK_PATH', '/etc/allscan-reimagined/asrplus-network.json'));
define('ASRPLUS_STATUS_PATH', asrplus_path('ASRPLUS_STATUS_PATH', '/run/allscan-reimagined/asrplus-status.json'));
define('ASRPLUS_CONTROL_HELPER', asrplus_path('ASRPLUS_CONTROL_HELPER', '/usr/local/sbin/asrplus-control'));
define('ASRPLUS_CONTROL_ACTIONS', ['connect', 'disconnect', 'drop-client']);

if (!is_readable(ASRPLUS_ASR_COMMON)) {
    http_response_code(503);
    header('Content-Type: text/plain; charset=utf-8');
    echo "ASRPlus needs ASR (AllScan Reimagined) installed on this node.\n";
    exit;
}

require_once ASRPLUS_ASR_COMMON;
$_SERVER['DOCUMENT_ROOT'] = dirname(ASRPLUS_ASR_COMMON, 3);
$msg = [];
// ASR derives its URL base (/asr) and cookie path from the script name.
$asrplusScriptName = $_SERVER['SCRIPT_NAME'] ?? '';
$_SERVER['SCRIPT_NAME'] = '/asr/index.php';
asInit($msg);
$_SERVER['SCRIPT_NAME'] = $asrplusScriptName;
$db = dbInit();
checkTables($db, $msg);
$cfgModel = new CfgModel($db);
$userModel = new UserModel($db);
$user = $userModel->validate();
if (session_status() === PHP_SESSION_ACTIVE) session_write_close();

function asrplus_signed_in(): bool {
    global $user;
    return isset($user->user_id) && validDbID($user->user_id);
}

/** The headers every ASRPlus page sends (new pages call this; older pages still carry their own copy). */
function asrplus_page_headers(): void
{
    header('Content-Type: text/html; charset=UTF-8');
    header('Cache-Control: no-store, private');
    header('X-Content-Type-Options: nosniff');
    header('X-Frame-Options: SAMEORIGIN');
    header('Referrer-Policy: same-origin');
    header('X-Robots-Tag: noindex, nofollow');
    header("Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'");
}

// The dashboard and its controls are for a signed-in ASR administrator only.
function asrplus_allowed(): bool {
    return asrplus_signed_in() && adminUser() && modifyOk();
}

// Reads the network definition written by the `asrplus` setup tool.
// Returns state ok, missing, unreadable or invalid; never throws.
function asrplus_network(): array {
    $path = ASRPLUS_NETWORK_PATH;
    if (!file_exists($path)) return ['state' => 'missing'];
    if (!is_file($path) || !is_readable($path) || filesize($path) > 65536) return ['state' => 'unreadable'];
    $payload = json_decode((string) file_get_contents($path), true);
    $label = '/^[^\x00-\x1f\x7f]{1,48}$/uD';
    if (!is_array($payload) || ($payload['schema'] ?? null) !== 1) return ['state' => 'invalid'];
    $networkId = $payload['networkId'] ?? null;
    if (!is_string($networkId) || !preg_match('/^[a-z0-9][a-z0-9-]{1,47}$/D', $networkId)) return ['state' => 'invalid'];
    $name = $payload['name'] ?? $networkId;
    if (!is_string($name) || !preg_match($label, $name)) return ['state' => 'invalid'];
    $entries = $payload['hubs'] ?? null;
    if (!is_array($entries) || !array_is_list($entries) || !$entries || count($entries) > 64) return ['state' => 'invalid'];
    $hubs = [];
    $nodes = [];
    $controllers = 0;
    foreach ($entries as $entry) {
        if (!is_array($entry)) return ['state' => 'invalid'];
        $id = $entry['id'] ?? null;
        $node = $entry['node'] ?? null;
        $hubLabel = $entry['label'] ?? $id;
        $controller = $entry['controller'] ?? false;
        $permanent = $entry['permanentLinks'] ?? true;
        $actions = $entry['actions'] ?? ['connect', 'disconnect', 'drop-client', 'ban', 'unban', 'ban-list'];
        if (!is_string($id) || !preg_match('/^[a-z][a-z0-9-]{1,31}$/D', $id) || isset($hubs[$id])
            || !is_string($node) || !preg_match('/^[0-9]{3,10}$/D', $node) || isset($nodes[$node])
            || !is_string($hubLabel) || !preg_match($label, $hubLabel)
            || !is_bool($controller) || !is_bool($permanent)
            || !is_array($actions) || !array_is_list($actions)) {
            return ['state' => 'invalid'];
        }
        foreach ($actions as $action) if (!is_string($action)) return ['state' => 'invalid'];
        $controllers += $controller ? 1 : 0;
        $nodes[$node] = true;
        $hubs[$id] = [
            'id' => $id, 'node' => $node, 'label' => $hubLabel, 'controller' => $controller,
            'controls' => [
                'connect' => in_array('connect', $actions, true),
                'disconnect' => in_array('disconnect', $actions, true),
                'dropClient' => in_array('drop-client', $actions, true),
                'permanent' => $permanent && in_array('connect', $actions, true),
            ],
        ];
    }
    if ($controllers !== 1) return ['state' => 'invalid'];
    return ['state' => 'ok', 'name' => $name, 'hubs' => $hubs];
}

// Plain-language text for a network that is not ready.
function asrplus_setup_message(string $state): string {
    return match ($state) {
        'missing' => 'ASRPlus is not set up on this node yet. On the node that runs your network, sign in over SSH and run: sudo asrplus create --node <your node number> --name "My Network". Then reload this page.',
        'unreadable' => 'ASRPlus is set up, but the web server cannot read the network file. Run: sudo asrplus check',
        default => 'The ASRPlus network file on this node is not valid. Run: sudo asrplus check',
    };
}

// Small per-node cache for public AllStarLink lookups. Uses /var/cache when
// the web server can write there, otherwise the web server's temp folder.
function asrplus_cache_dir(): string {
    $preferred = asrplus_path('ASRPLUS_CACHE_DIR', '/var/cache/asrplus-web');
    if (is_dir($preferred) && is_writable($preferred)) return $preferred;
    $fallback = rtrim(sys_get_temp_dir(), '/') . '/asrplus-web';
    if (!is_dir($fallback)) @mkdir($fallback, 0700, true);
    return $fallback;
}
