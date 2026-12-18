<?php
// Exercise the shipped compatibility code, without Asterisk or production paths.
function checkReload($ok, $message) {
    if(!$ok) throw new RuntimeException($message);
}
$root = dirname(__DIR__);
$versions = glob("$root/compat/*", GLOB_ONLYDIR);
$helper = null;
$loop = null;
foreach($versions as $version) {
    $common = file_get_contents("$version/include/common.php");
    $server = file_get_contents("$version/astapi/server.php");
    checkReload(str_contains($server, 'if((string) $node !== (string) $amicfg->node) {') && !str_contains($server, '$node != $amicfg->node'), "Loose node match in $version");
    $start = strpos($common, 'function asrRefreshAstDb(');
    $end = strpos($common, '// Below reads a local database file', $start);
    checkReload($start !== false && $end !== false, "Missing reload in $version");
    $code = substr($common, $start, $end - $start);
    $start = strpos($server, "\t// Refresh only directory metadata");
    $end = strpos($server, "\t\$nodeResult = getNode(", $start);
    checkReload($start !== false && $end !== false, "Missing live-loop reload in $version");
    $block = substr($server, $start, $end - $start);
    if($helper === null) { $helper = $code; $loop = $block; }
    checkReload($helper === $code && $loop === $block, "Compatibility drift: $version");
}
eval($helper);
require "$root/compat/allscan-v1.06/astapi/asrTalkerIdentity.php";
$dir = sys_get_temp_dir().'/asr-db-reload-'.bin2hex(random_bytes(8));
mkdir($dir);
$base = "$dir/public"; $link = "$dir/link"; $local = "$dir/local";
function fixtureDb($description, $location) {
    $s = "674984|KN4EWT|$description|$location\n";
    for($i=20000;$i<20060;$i++) $s .= "$i|N0TEST|Repeater test directory filler|Example location\n";
    return $s;
}
try {
    file_put_contents($base, fixtureDb('Netoholics!', 'Carthage, TN'));
    symlink($base, $link);
    $paths = [$link, $base];
    $db = []; $state = [];
    checkReload(asrRefreshAstDb($db,$state,$paths,$local,1), 'Initial snapshot');
    checkReload($db[674984][3] === 'Carthage, TN', 'Initial location');
    $talker = ['node'=>'674984','info'=>'KN4EWT','source'=>'AllStar','started_epoch'=>10,'event_epoch'=>25,'duration'=>15];
    $digital = ['node'=>'674984','source'=>'DMR','info'=>'KQ6K','duration'=>5];
    $history = [$talker, $digital, $talker];
    $before = $state;
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,2) && $state===$before,'Throttled fast path');
    $mtime = filemtime($base);
    file_put_contents("$base.new", fixtureDb('Netoholics TX Hub', 'Mineral Wells, Texas'));
    touch("$base.new", $mtime);
    rename("$base.new",$base);
    checkReload(asrRefreshAstDb($db,$state,$paths,$local,6),'Atomic replacement with same mtime');
    checkReload($db[674984][2]==='Netoholics TX Hub' && $db[674984][3]==='Mineral Wells, Texas','New public identity');
    // Exercise the real collector loop on a new override; stub only history persistence.
    function writeTalkerHistory($path,$rows) { file_put_contents($path,json_encode($rows)); }
    $astdb=$db; $asrAstDbState=[]; $astdbtxt=$paths; $asdbfile2=$local;
    $asrTalkerHistory=$history; $asrCurrentTalker=$talker; $talkerHistoryPath="$dir/history";
    file_put_contents($local,"674984|KN4EWT|Local label|Mineral Wells, Texas\n");
    eval($loop);
    checkReload($astdb[674984][2]==='Local label','Local override');
    checkReload($asrTalkerHistory[0]['description']==='Local label' && $asrTalkerHistory[0]['duration']===15 && $asrTalkerHistory[0]['event_epoch']===25,'History metadata/timing');
    checkReload($asrTalkerHistory[1]===$digital && count($asrTalkerHistory)===3 && $asrCurrentTalker['started_epoch']===10 && $asrCurrentTalker['description']==='Local label','Digital identity/current clock preserved');
    checkReload(json_decode(file_get_contents($talkerHistoryPath),true)===$asrTalkerHistory,'History persisted');
    // Separate deterministic clock for invalid-read and recovery cases.
    checkReload(asrRefreshAstDb($db,$state,$paths,$local,11),'Override addition');
    $good=$db;
    file_put_contents($base,str_repeat("invalid garbage\n",150));
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,16) && $db===$good,'Malformed public snapshot rejected');
    file_put_contents($base,'');
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,21) && $db===$good,'Truncated snapshot rejected');
    file_put_contents($base,fixtureDb('Netoholics TX Hub','Mineral Wells, Texas'));
    file_put_contents($local,"bad override\n");
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,26) && $db===$good,'Malformed override rejected');
    unlink($local);
    checkReload(asrRefreshAstDb($db,$state,$paths,$local,31) && $db[674984][2]==='Netoholics TX Hub','Override removal and recovery');
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,36),'Unchanged snapshot');
    checkReload(!asrRefreshAstDb($db,$state,$paths,$local,331),'Periodic identical rescan');
    $private=[]; $privateState=[];
    file_put_contents($local,"1234|PRIVATE|Local|Test\n");
    checkReload(asrRefreshAstDb($private,$privateState,["$dir/missing"],$local,1) && isset($private[1234]),'Private-only directory');
    echo "PASS: ASTDB live reload, all ".count($versions)." compatibility variants, atomic replacement, history/timing, overrides, invalid data, recovery and private-only mode\n";
} finally {
    foreach(glob("$dir/*") as $file) unlink($file);
    rmdir($dir);
}
