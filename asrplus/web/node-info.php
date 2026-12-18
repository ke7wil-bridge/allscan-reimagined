<?php
declare(strict_types=1);
// Public AllStarLink details for one node, for the network map. Cached and
// rate-limited: at most 12 lookups a minute, shared with network-graph.php.
require __DIR__ . '/asrplus-common.php';
if (!asrplus_allowed()) { http_response_code(403); exit; }
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');
$node = $_GET['node'] ?? '';
if (!is_string($node) || !preg_match('/^[0-9]{3,7}$/D', $node)) { http_response_code(400); echo '{}'; exit; }
// Rebuild from an integer so no request text reaches a path or URL.
$node = (string) (int) $node;
$dir = asrplus_cache_dir();
$file = $dir . '/info-' . $node . '.json';
$now = time();
$cacheVersion = 2;
$cached = is_file($file) ? @file_get_contents($file) : false;
if ($cached !== false && $now - filemtime($file) < 300
    && (json_decode($cached, true)['cache_version'] ?? 0) === $cacheVersion) { echo $cached; exit; }
$lock = @fopen($dir . '/throttle.lock', 'c+');
if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) {
    echo $cached !== false ? $cached : json_encode(['node' => $node, 'status' => 'busy', 'links' => []]);
    exit;
}
$stateFile = $dir . '/throttle.json';
$state = json_decode(@file_get_contents($stateFile) ?: '[]', true);
if (!is_array($state)) $state = [];
$state = array_values(array_filter($state, fn($t) => is_numeric($t) && $t > $now - 60));
if (count($state) >= 12) {
    flock($lock, LOCK_UN); fclose($lock);
    echo $cached !== false ? $cached : json_encode(['node' => $node, 'status' => 'rate-limited', 'links' => []]);
    exit;
}
$state[] = $now;
@file_put_contents($stateFile, json_encode($state), LOCK_EX);
flock($lock, LOCK_UN);
fclose($lock);
$context = stream_context_create(['http' => ['timeout' => 4, 'ignore_errors' => true,
    'header' => "User-Agent: ASRPlus-NodeInfo/1.0\r\nAccept: application/json\r\n"]]);
$raw = @file_get_contents('https://stats.allstarlink.org/api/stats/' . $node, false, $context);
$code = 0;
foreach ($http_response_header ?? [] as $header) {
    if (preg_match('/^HTTP\/\S+\s+(\d+)/', $header, $match)) $code = (int) $match[1];
}
$data = $raw !== false ? json_decode($raw, true) : null;
if ($code === 429 || $code >= 500 || !is_array($data)) {
    echo $cached !== false ? $cached : json_encode(['node' => $node, 'status' => 'unavailable', 'links' => []]);
    exit;
}
$stats = $data['stats']['data'] ?? [];
if (!is_array($stats)) $stats = [];
$links = $stats['links'] ?? [];
if (!is_array($links)) $links = [];
$links = array_values(array_unique(array_filter(array_map('strval', $links),
    fn($n) => preg_match('/^[0-9]{3,7}$/D', $n))));
// Only a fixed set of public fields is passed on.
$out = ['node' => $node, 'status' => 'ok', 'reported' => is_array($data['stats'] ?? null),
    'links' => array_slice($links, 0, 250), 'cache_version' => $cacheVersion,
    'updated' => gmdate('c'), 'source' => 'AllStarLink stats API'];
foreach (['callsign', 'description', 'location', 'name', 'node', 'uptime', 'version'] as $key) {
    if (isset($stats[$key]) && is_scalar($stats[$key])) $out[$key] = mb_substr((string) $stats[$key], 0, 250);
}
$identity = $data['node'] ?? [];
if (is_array($identity)) {
    foreach (['callsign' => 'callsign', 'User_ID' => 'callsign', 'node_frequency' => 'description',
              'node_tone' => 'tone', 'SiteName' => 'location'] as $from => $to) {
        if (empty($out[$to]) && isset($identity[$from]) && is_scalar($identity[$from])) {
            $out[$to] = mb_substr((string) $identity[$from], 0, 250);
        }
    }
    if (empty($out['name']) && !empty($identity['node_frequency'])) {
        $out['name'] = mb_substr((string) $identity['node_frequency'], 0, 250);
    }
    if (empty($out['location']) && isset($identity['server']) && is_array($identity['server'])) {
        foreach (['SiteName', 'Server_Name'] as $key) {
            if (!empty($identity['server'][$key])) { $out['location'] = mb_substr((string) $identity['server'][$key], 0, 250); break; }
        }
    }
}
if (empty($out['uptime']) && isset($stats['apprptuptime'])) $out['uptime'] = (string) $stats['apprptuptime'] . ' seconds';
if (empty($out['version']) && isset($stats['apprptvers'])) $out['version'] = mb_substr((string) $stats['apprptvers'], 0, 250);
$json = json_encode($out, JSON_INVALID_UTF8_SUBSTITUTE);
@file_put_contents($file, $json, LOCK_EX);
echo $json;
