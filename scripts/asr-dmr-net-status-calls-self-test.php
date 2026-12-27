<?php
declare(strict_types=1);
// The dashboard gives up on bridge-status after 5 s. Host-broker calls per poll
// must not grow with the number of DMR Net rows (issue #895).
$source = file_get_contents(dirname(__DIR__) . '/asr-api.php');
function grab(string $source, string $name): string {
    if (!preg_match('/^function ' . preg_quote($name, '/') . '\(.*?^}\n/ms', $source, $m)) { fwrite(STDERR, "missing $name\n"); exit(1); }
    return $m[0];
}
function check(bool $ok, string $message): void { if (!$ok) { fwrite(STDERR, "FAIL: $message\n"); exit(1); } }
const ASR_NET_BRIDGE_DMR_NETWORKS = ['tgif', 'freedmr', 'dmrplus', 'systemx', 'amcomm', 'vkdmr', 'custom'];
$configFile = tempnam(sys_get_temp_dir(), 'asr-net-cfg');
define('ASR_RUNTIME_CONFIG', $configFile);
$calls = [];
function asr_dmr_network(array $b): string { return (string) ($b['dmrNetwork'] ?? 'tgif'); }
function asr_valid_dmr_net_paths(array $b): bool { return true; }
function asr_bridge_permission_is_confirmed(array $b): bool { return true; }
function asr_dmr_net_current_tg(...$a): string { return ''; }
function asr_dmr_net_live_statuses(): array { return $GLOBALS['live'] ?? []; }
function asr_managed_dmr_net_status(string $id): ?array {
    $GLOBALS['calls'][] = $id;
    if (($GLOBALS['failBroker'] ?? false)) return null;
    return ['ok' => true, 'currentTg' => '', 'linked' => false, 'digitalLinked' => false, 'allstarLinked' => false,
            'ready' => $id === ($GLOBALS['runningId'] ?? ''), 'error' => 'managed DMR runtime is not ready'];
}
function load_functions(string $code): void {
    // Load extracted functions from a temporary file; no dynamic evaluation.
    $file = tempnam(sys_get_temp_dir(), 'asr-net-fn');
    file_put_contents($file, "<?php\n" . $code);
    require $file;
    unlink($file);
}
$loaded = '';
foreach (['asr_net_bridge_mode_key', 'asr_net_bridge_selected_key', 'asr_managed_dmr_net_status_cached',
          'asr_dmr_net_is_unselected', 'asr_dmr_net_control_statuses'] as $name) $loaded .= grab($source, $name) . "\n";
// Tests run without the executable helper; make the helper check pass.
$helperCheck = "is_executable('/usr/local/sbin/allscan-reimagined-managed-dmr-net-control')";
check(str_contains(grab($source, 'asr_dmr_net_control_statuses'), $helperCheck), 'helper check moved; update the test');

function rows(array $networks): array {
    $out = [];
    foreach ($networks as $n) $out[] = ['id' => "dmr_{$n}_net", 'cardType' => 'dmr_net', 'dmrNetwork' => $n,
        'managedNetControl' => true, 'managedTargetFile' => '/x'];
    return $out;
}
function run(array $networks, string $mode, string $selected): array {
    global $configFile, $calls;
    file_put_contents($configFile, json_encode(['netBridgeMode' => $mode, 'netBridgeDmrNetwork' => $selected,
        'bridges' => rows($networks)]));
    clearstatcache();
    $calls = [];
    foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
    return asr_dmr_net_control_statuses();
}
$helperExists = is_executable('/usr/local/sbin/allscan-reimagined-managed-dmr-net-control');
if ($helperExists) load_functions($loaded);
if (!$helperExists) { echo "ASR DMR Net status call-count self-test: skipped (helper absent on this host)\n"; /* logic below needs it */
    // Re-evaluate the function without the helper path check so the test is portable.
    $loaded = str_replace($helperCheck, 'true', $loaded);
    load_functions(str_replace('function asr_dmr_net_control_statuses', 'function asr_dmr_net_control_statuses_portable', $loaded));
}
$fn = $helperExists ? 'asr_dmr_net_control_statuses' : 'asr_dmr_net_control_statuses_portable';
$all = ['tgif', 'freedmr', 'dmrplus', 'systemx', 'amcomm', 'vkdmr', 'custom'];
foreach ([1, 3, 7] as $count) {
    file_put_contents($configFile, json_encode(['netBridgeMode' => 'dmr', 'netBridgeDmrNetwork' => 'tgif', 'bridges' => rows(array_slice($all, 0, $count))]));
    $calls = [];
    foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
    $GLOBALS['runningId'] = 'dmr_tgif_net';
    $statuses = $fn();
    check(count($calls) === 1 && $calls[0] === 'dmr_tgif_net', "broker calls grew with $count Net rows: " . implode(',', $calls));
    check($statuses['dmr_tgif_net']['ready'] === true, 'selected network is not ready');
    foreach (array_slice($all, 1, $count - 1) as $n) check($statuses["dmr_{$n}_net"]['ready'] === false, "$n should be idle, not ready");
}
// A non-TGIF selection is the one asked for its real status.
file_put_contents($configFile, json_encode(['netBridgeMode' => 'dmr', 'netBridgeDmrNetwork' => 'freedmr', 'bridges' => rows($all)]));
$calls = []; foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
$GLOBALS['runningId'] = 'dmr_freedmr_net';
$statuses = $fn();
check($calls === ['dmr_freedmr_net'], 'selected FreeDMR was not asked: ' . implode(',', $calls));
check($statuses['dmr_freedmr_net']['ready'] === true && $statuses['dmr_tgif_net']['ready'] === false, 'FreeDMR selection statuses wrong');
// Another protocol selected: no DMR Net row is asked.
file_put_contents($configFile, json_encode(['netBridgeMode' => 'ysf', 'bridges' => rows($all)]));
$calls = []; foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
$fn();
check($calls === [], 'YSF selected but DMR Net rows were asked: ' . implode(',', $calls));
// An unselected network that shows live activity is still asked directly.
file_put_contents($configFile, json_encode(['netBridgeMode' => 'dmr', 'netBridgeDmrNetwork' => 'tgif', 'bridges' => rows($all)]));
$calls = []; foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
$GLOBALS['live'] = ['dmr_vkdmr_net' => ['active' => true]];
$fn();
check(in_array('dmr_vkdmr_net', $calls, true) && count($calls) === 2, 'active unselected network was not asked: ' . implode(',', $calls));
$GLOBALS['live'] = [];
// Cache: a second poll inside the window makes no broker call; a mode switch asks the new network at once.
$calls = []; foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
$fn(); $first = count($calls); $fn();
check(count($calls) === $first, 'second poll inside the cache window called the broker again');
file_put_contents($configFile, json_encode(['netBridgeMode' => 'dmr', 'netBridgeDmrNetwork' => 'freedmr', 'bridges' => rows($all)]));
touch($configFile, time() + 5); clearstatcache();
$calls = []; $fn();
check($calls === ['dmr_freedmr_net'], 'mode switch did not ask the new network at once: ' . implode(',', $calls));
// A failed refresh is unavailable, never old data.
$GLOBALS['failBroker'] = true; $calls = []; foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
$statuses = $fn();
check($statuses['dmr_freedmr_net']['ready'] === false, 'failed broker call was reported ready');
unlink($configFile);
foreach (glob(sys_get_temp_dir() . '/asr-dmr-net-status-*.json') ?: [] as $f) @unlink($f);
echo "ASR DMR Net status call-count self-test passed\n";
