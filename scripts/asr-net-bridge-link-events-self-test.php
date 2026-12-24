<?php
// Net Bridge cards record connect/disconnect (digital link up/down) in Recent Activity (#777).
$src = file_get_contents(__DIR__ . '/../asr-api.php');
if (!preg_match('/\nfunction asr_net_bridge_link_events\(.*?\n}\n/s', $src, $m)) { fwrite(STDERR, "function missing\n"); exit(1); }
eval($m[0]);
$dir = sys_get_temp_dir() . '/asr-nb-test-' . getmypid();
mkdir($dir, 0700);
$tmp = $dir . '/net-bridge-link-events.json';
define('ASR_NET_BRIDGE_LINK_EVENTS', $tmp);
$cards = [];
foreach (['dmr', 'ysf', 'p25', 'nxdn', 'm17'] as $mode) $cards[] = ['id' => $mode . '_net', 'cardType' => $mode . '_net', 'node' => '1999'];
$cards[] = ['id' => 'std', 'cardType' => 'standard'];
$step = function (bool $up) use ($cards) {
    $controls = [];
    foreach ($cards as $c) $controls[$c['id']] = ['digitalLinked' => $up];
    return asr_net_bridge_link_events($cards, $controls);
};
$first = $step(true);
foreach ($first as $id => $events) if ($events) { fwrite(STDERR, "$id invented an event on first sighting\n"); exit(1); }
$step(true);
$step(false);
$out = $step(true);
foreach (['dmr', 'ysf', 'p25', 'nxdn', 'm17'] as $mode) {
    $kinds = array_column($out[$mode . '_net'] ?? [], 'event');
    sort($kinds);
    if ($kinds !== ['connect', 'disconnect']) { fwrite(STDERR, "$mode Net Bridge events: " . json_encode($kinds) . "\n"); exit(1); }
}
if (isset($out['std'])) { fwrite(STDERR, "standard card got net events\n"); exit(1); }
@unlink($tmp);
@rmdir($dir);
echo "Net Bridge connect/disconnect events self-test: ok\n";
