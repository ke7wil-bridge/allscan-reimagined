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
define('ASRPLUS_CONTROL_ACTIONS', ['connect', 'disconnect', 'drop-client', 'bridge-control']);
define('ASRPLUS_ASSIST_PANEL', asrplus_path('ASRPLUS_ASSIST_PANEL', '/var/lib/asrplus/assist/panel.json'));
define('ASRPLUS_BRANDING_DIR', asrplus_path('ASRPLUS_BRANDING_DIR', '/var/lib/asrplus/branding'));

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
        $actions = $entry['actions'] ?? ($controller === true
            ? ['connect', 'disconnect', 'drop-client', 'bridge-control', 'ban', 'unban', 'ban-list']
            : ['connect', 'disconnect', 'drop-client', 'ban', 'unban', 'ban-list']);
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
                'bridgeControl' => in_array('bridge-control', $actions, true),
                'permanent' => $permanent && in_array('connect', $actions, true),
            ],
        ];
    }
    if ($controllers !== 1) return ['state' => 'invalid'];
    return ['state' => 'ok', 'name' => $name, 'hubs' => $hubs];
}

// The Logo & name page's settings, whether on or off, or null when they are
// not set up or the visitor may not use ASRPlus. Written by the
// asrplus-branding helper; never throws. Returns ['on' => bool, 'name' =>
// string ('' = the network's name), 'logo' => null or ['sha256', 'width',
// 'height']].
function asrplus_branding_settings(): ?array {
    static $cached = false;
    if ($cached !== false) return $cached;
    $cached = null;
    if (!asrplus_allowed()) return null;
    $path = ASRPLUS_BRANDING_DIR . '/branding.json';
    if (!is_file($path) || !is_readable($path) || filesize($path) > 4096) return null;
    $raw = json_decode((string) file_get_contents($path), true);
    if (!is_array($raw) || ($raw['schema'] ?? null) !== 1) return null;
    $name = $raw['name'] ?? '';
    if (!is_string($name) || !preg_match('/^[^\x00-\x1f\x7f]{0,48}$/uD', $name)) $name = '';
    $logo = $raw['logo'] ?? null;
    if (!is_array($logo) || !is_string($logo['sha256'] ?? null) || !preg_match('/^[0-9a-f]{64}$/D', $logo['sha256'])
        || !is_int($logo['width'] ?? null) || !is_int($logo['height'] ?? null)
        || $logo['width'] < 1 || $logo['width'] > 1536 || $logo['height'] < 1 || $logo['height'] > 512
        || !is_file(ASRPLUS_BRANDING_DIR . '/logo.png')) {
        $logo = null;
    } else {
        $logo = ['sha256' => $logo['sha256'], 'width' => $logo['width'], 'height' => $logo['height']];
    }
    return $cached = ['on' => ($raw['on'] ?? false) === true, 'name' => $name, 'logo' => $logo];
}

// The logo and name for the page headers, or null while they are off.
function asrplus_branding(): ?array {
    $settings = asrplus_branding_settings();
    return $settings !== null && $settings['on'] ? $settings : null;
}

// What ASR Assist may do on the dashboard (the ASR Assist page's choices,
// written by the asrplus-assist helper). Without a file: its defaults, with
// commands for every node at once off.
function asrplus_assist_panel(): array {
    $panel = ['on' => true, 'links' => true, 'bridges' => true, 'bans' => true, 'schedules' => true, 'allNodes' => false];
    $path = ASRPLUS_ASSIST_PANEL;
    if (!is_file($path)) return $panel;
    $raw = is_readable($path) && filesize($path) <= 4096 ? json_decode((string) file_get_contents($path), true) : null;
    // Choices that cannot be read must not switch anything back on.
    foreach ($panel as $name => $_) $panel[$name] = is_array($raw) && ($raw[$name] ?? false) === true;
    return $panel;
}

// The name shown in the headers: the Logo & name page's name when that is
// on and set, otherwise the network's own name.
function asrplus_display_name(string $networkName): string {
    $brand = asrplus_branding();
    return $brand !== null && $brand['name'] !== '' ? $brand['name'] : $networkName;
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
