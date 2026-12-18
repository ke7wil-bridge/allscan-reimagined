<?php
declare(strict_types=1);
// Public AllStarLink link list for one node, for the network map. Cached and
// rate-limited: at most 12 lookups a minute, shared with node-info.php.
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
$cacheFile = $dir . '/graph-' . $node . '.json';
if (is_file($cacheFile) && time() - filemtime($cacheFile) < 300) { readfile($cacheFile); exit; }
$fallback = static function () use ($cacheFile, $node): never {
    if (is_file($cacheFile)) readfile($cacheFile);
    else echo json_encode(['node' => $node, 'links' => [], 'reported' => false]);
    exit;
};
$lock = @fopen($dir . '/throttle.lock', 'c+');
if (!$lock || !flock($lock, LOCK_EX | LOCK_NB)) $fallback();
$now = time();
$budgetFile = $dir . '/throttle.json';
$times = json_decode(@file_get_contents($budgetFile) ?: '[]', true);
if (!is_array($times)) $times = [];
$times = array_values(array_filter($times, fn($t) => is_numeric($t) && $t > $now - 60));
if (count($times) >= 12) { flock($lock, LOCK_UN); fclose($lock); $fallback(); }
$times[] = $now;
@file_put_contents($budgetFile, json_encode($times), LOCK_EX);
flock($lock, LOCK_UN);
fclose($lock);
$context = stream_context_create(['http' => ['timeout' => 4, 'ignore_errors' => true,
    'header' => "User-Agent: ASRPlus-Graph/1.0\r\n"]]);
$raw = @file_get_contents('https://stats.allstarlink.org/api/stats/' . $node, false, $context);
$data = $raw === false ? null : json_decode($raw, true);
$links = $data['stats']['data']['links'] ?? [];
if (!is_array($links)) $links = [];
$links = array_values(array_unique(array_filter(array_map('strval', $links),
    fn($n) => preg_match('/^[0-9]{3,7}$/D', $n))));
$out = json_encode(['node' => $node, 'links' => array_slice($links, 0, 250),
    'reported' => is_array($data['stats'] ?? null), 'source' => 'AllStarLink stats API']);
if ($raw !== false && is_array($data)) @file_put_contents($cacheFile, $out, LOCK_EX);
echo $out;
