<?php
// Exercise the actual shipped helpers without starting a collector or touching live paths.
function verifyHistory($ok, $message) {
    if(!$ok) throw new RuntimeException($message);
}
$root = dirname(__DIR__);
$shared = null;
foreach(glob("$root/compat/*/astapi/server.php") as $file) {
    $text = file_get_contents($file);
    $a = strpos($text, 'function asrPersistentTalkerHistoryPath(');
    $b = strpos($text, 'function writeSharedStatus(', $a);
    verifyHistory($a !== false && $b !== false, "Missing history helpers: $file");
    $body = substr($text, $a, $b-$a);
    if($shared === null) $shared = $body;
    verifyHistory($shared === $body, "Compatibility drift: $file");
}
verifyHistory($shared !== null, 'No compatibility variants');
define('ASR_TALKER_HISTORY_LIMIT', 12);
eval($shared);
$dir = sys_get_temp_dir().'/asr-history-'.bin2hex(random_bytes(8));
mkdir($dir,0700);
try {
    $old = "$dir/volatile.json";
    $new = asrPersistentTalkerHistoryPath('641890',$dir);
    $row = ['node'=>'3939269','source'=>'EchoLink','info'=>'N0TEST','started_epoch'=>100,'event_epoch'=>112,'duration'=>12];
    file_put_contents($old,json_encode(['last_talkers'=>[$row]]));
    verifyHistory(asrRestoreTalkerHistory($new,$old) === [$row], 'Legacy migration');
    unlink($old); // simulate loss of /run on reboot
    verifyHistory(asrRestoreTalkerHistory($new,$old) === [$row], 'Reboot history/timestamp');
    $next = array_merge($row,['info'=>'N1TEST','started_epoch'=>200,'event_epoch'=>214,'duration'=>14]);
    verifyHistory(writeTalkerHistory($new,[$next,$row]), 'New transmission');
    verifyHistory(asrRestoreTalkerHistory($new,$old) === [$next,$row], 'New event becomes last talker');
    verifyHistory(count(loadTalkerHistory($new))===2,'History count');
    verifyHistory(writeTalkerHistory($new,array_fill(0,20,$next)) && count(loadTalkerHistory($new))===12,'Bounded history');
    try { asrPersistentTalkerHistoryPath('../bad',$dir); throw new LogicException('Unsafe node accepted'); }
    catch(RuntimeException $expected) {}
    symlink($new,"$dir/link");
    verifyHistory(loadTalkerHistory("$dir/link") === [],'Symlink read refused');
    verifyHistory(!writeTalkerHistory("$dir/link",[$row]),'Symlink write refused');
    verifyHistory(count(loadTalkerHistory($new))===12,'Target unchanged');
    echo "ASR durable talker history migration, reboot simulation, original timestamp, bounded history and symlink checks: PASS\n";
} finally {
    foreach(glob("$dir/*") as $file) unlink($file);
    rmdir($dir);
}
