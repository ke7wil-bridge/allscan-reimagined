#!/usr/bin/php
<?php
require_once(__DIR__ . '/../compat/allscan-v1.06/include/scheduleUtils.php');
function must($condition, $message) { if(!$condition) throw new RuntimeException($message); }

$error = '';
$entry = schedValidate([
	'action'=>'connect','node'=>'12345','time'=>'08:30','days'=>'1,3,5',
	'perm'=>'','autodisc'=>'','duration'=>'45'
], $error);
must(is_array($entry) && $entry['duration'] === 45 && $entry['days'] === [1,3,5], 'duration/day validation failed');
$error = '';
must(schedValidate(['action'=>'connect','node'=>'1','time'=>'08:30','days'=>'','perm'=>'true','duration'=>'10'], $error) === false, 'permanent duration accepted');
$error = '';
must(schedValidate(['action'=>'disconnect','node'=>'1','time'=>'08:30','days'=>'','duration'=>'10'], $error) === false, 'disconnect duration accepted');

date_default_timezone_set('America/New_York');
$first = (new DateTimeImmutable('2026-11-01T01:30:00-04:00'))->getTimestamp();
$second = (new DateTimeImmutable('2026-11-01T01:30:00-05:00'))->getTimestamp();
must(schedWallMinute($first) === schedWallMinute($second), 'fall DST duplicate key differs');
$beforeSpring = (new DateTimeImmutable('2026-03-08 01:59:00', new DateTimeZone('America/New_York')))->modify('+1 minute');
must($beforeSpring->format('H:i') === '03:00', 'spring DST transition assumption changed');

// #874: 24-hour preview lists only enabled schedules due in the window.
date_default_timezone_set('America/Phoenix');
$base = (new DateTimeImmutable('2026-12-28 10:00:30', new DateTimeZone('America/Phoenix')))->getTimestamp(); // Monday
$daily = ['id'=>'aaaaaaa1','action'=>'connect','node'=>'123','time'=>'12:15','days'=>[0,1,2,3,4,5,6],'enabled'=>true];
$off = ['id'=>'aaaaaaa2','action'=>'connect','node'=>'456','time'=>'11:00','days'=>[0,1,2,3,4,5,6],'enabled'=>false];
$tue = ['id'=>'aaaaaaa3','action'=>'disconnect','node'=>'123','time'=>'09:00','days'=>[2],'enabled'=>true];
$up = schedUpcoming([$daily, $off, $tue], $base, 1440);
must(count($up) === 2, 'preview should list the daily run and the Tuesday 09:00 run, got ' . count($up));
must(date('D H:i', $up[0]['ts']) === 'Mon 12:15' && date('D H:i', $up[1]['ts']) === 'Tue 09:00', 'preview order/time wrong');
must(count(schedUpcoming([$off], $base, 1440)) === 0, 'disabled schedule previewed');
must(count(schedUpcoming([$tue], $base, 600)) === 0, 'run beyond the window previewed');
must(count(schedUpcoming([[ 'time'=>'10:01','days'=>[1],'enabled'=>true ]], $base, 5)) === 1, 'next minute should be included');
must(count(schedUpcoming([[ 'time'=>'10:00','days'=>[1],'enabled'=>true ]], $base, 5)) === 0, 'current minute must not be previewed');

$connect = ['id'=>'00000001','action'=>'connect','node'=>'123','enabled'=>true];
$disconnect = ['id'=>'ffffffff','action'=>'disconnect','node'=>'123','enabled'=>true];
$resolved = schedResolveConflicts([$connect, $disconnect], false);
must(count($resolved) === 1 && $resolved[0]['action'] === 'disconnect', 'disconnect did not win conflict');

// Favorites: the node comes from the cmd[] line, not the first digit of the
// label (which turned "N0ECT ... 45479" into node 0).
$favorites = schedFavoritesFromLines([
	'label[] = " === SELECT ==="', 'cmd[] = " "',
	'label[] = "N0ECT HUB/Server, Glenwood Springs, Colorado 45479"', 'cmd[] = "rpt cmd %node% ilink 3 45479"',
	'label[] = "N1YKT Mid South Multimode"', 'cmd[] = "rpt cmd %node% ilink 3 623122"',
	'label[] = "Status only"', 'cmd[] = "rpt cmd %node% status 11"',
	'label[] = "Duplicate"', 'cmd[] = "rpt cmd %node% ilink 13 45479"',
]);
must(array_keys($favorites) === [45479, 623122], 'favorite nodes not taken from commands: ' . json_encode(array_keys($favorites)));
must($favorites[45479] === 'N0ECT HUB/Server, Glenwood Springs, Colorado 45479', 'favorite label lost');


// Exercise the actual controller's weekday picker normalization in each
// supported scheduler overlay without writing any live schedules.
foreach(['1.06','1.07','1.08','1.09','1.10','1.14'] as $version) {
    $controller = file_get_contents(__DIR__ . '/../compat/allscan-v'.$version.'/asr-settings/settings-controller.php');
    $begin = strpos($controller, '// Retain scalar days for older clients');
    $end = strpos($controller, 'if($asrEntry !== false)', $begin);
    must($begin !== false && $end !== false, 'Missing weekday picker validation '.$version);
    $fragment = substr($controller, $begin, $end-$begin);
    foreach([
        [['scheduleDaysPresent'=>'1','scheduleDays'=>['1','3','5']], [1,3,5]],
        [['scheduleDaysPresent'=>'1','scheduleDays'=>['0','1','2','3','4','5','6']], [0,1,2,3,4,5,6]],
        [[], [2,4]],
        [['scheduleDaysPresent'=>'1'], false],
        [['scheduleDaysPresent'=>'1','scheduleDays'=>['7']], false],
        [['scheduleDaysPresent'=>'1','scheduleDays'=>[['1']]], false],
        [['scheduleDaysPresent'=>'1','scheduleDays'=>'1'], false],
    ] as [$posted,$expected]) {
        $_POST = $posted;
        $asrInput = ['action'=>'connect','node'=>'12345','time'=>'08:30','days'=>'2,4'];
        $asrScheduleError = '';
        eval($fragment);
        must($expected === false ? $asrEntry === false && $asrScheduleError !== '' : $asrEntry['days'] === $expected, 'weekday picker validation failed '.$version);
    }
}

// #609: blocking-link check before a scheduled connect.
class AsrFakeSchedAmi {
	public $sent = []; public $nodes; public $lstats;
	function __construct($nodes, $lstats) { $this->nodes = $nodes; $this->lstats = $lstats; }
	function command($fp, $cmd) {
		$this->sent[] = $cmd;
		if(str_starts_with($cmd, 'rpt nodes ')) return $this->nodes;
		if(str_starts_with($cmd, 'rpt lstats ')) return $this->lstats;
		return 'OK';
	}
}
$nodesOut = "\n************************* CONNECTED NODES *************************\n\nT2000, T45479, T55553, T623122\n";
$lstatsOut = "NODE      PEER                                   RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n----      ----                                   ----------  ---------  ------------        -------------\n2000      127.0.0.1                              0           OUT        00:10:00            ESTABLISHED\n55553     203.0.113.5                            0           IN         01:00:00            ESTABLISHED\n";
must(schedParseLinkedNodes($nodesOut) === ['2000','45479','55553','623122'], 'linked node parse failed');
must(schedParseLinkedNodes("\n*** CONNECTED NODES ***\n\n<NONE>\n") === [], 'NONE parse failed');
must(schedParseDirectLinks($lstatsOut) === ['2000','55553'], 'direct link parse failed: ' . json_encode(schedParseDirectLinks($lstatsOut)));
$stats = function($node) { return $node === '623122' ? ['55553', '99999'] : null; };
$noStats = function($node) { return null; };
$base = ['id'=>'00000001','action'=>'connect','node'=>'623122','time'=>'07:00','days'=>[1],'perm'=>false,'autodisc'=>false,'duration'=>0,'enabled'=>true];

// Not in the tree: connect is sent, no stats lookup needed.
$ami = new AsrFakeSchedAmi("T2000\n", $lstatsOut);
schedExecute($ami, null, '641890', array_merge($base, ['node'=>'12345']), function() { throw new RuntimeException('stats must not be queried'); });
must(end($ami->sent) === 'rpt cmd 641890 ilink 3 12345', 'unblocked connect not sent');
// Already a direct link: left to app_rpt (mode change).
$ami = new AsrFakeSchedAmi($nodesOut, $lstatsOut);
schedExecute($ami, null, '641890', array_merge($base, ['node'=>'55553']), $stats);
must(end($ami->sent) === 'rpt cmd 641890 ilink 3 55553', 'direct-link connect not sent');
// Blocked, no opt-in: refused with the blocker named, nothing disconnected.
$ami = new AsrFakeSchedAmi($nodesOut, $lstatsOut);
try { schedExecute($ami, null, '641890', $base, $stats); must(false, 'blocked connect sent'); }
catch(RuntimeException $error) { must(str_contains($error->getMessage(), 'Blocked: node 623122 is already reachable through link 55553'), $error->getMessage()); }
must(!preg_grep('/ilink/', $ami->sent), 'blocked schedule sent an ilink command');
// Blocked, opted in: only the identified blocker is disconnected, then connect.
$ami = new AsrFakeSchedAmi($nodesOut, $lstatsOut);
$result = schedExecute($ami, null, '641890', array_merge($base, ['clearblock'=>true]), $stats);
must(array_values(preg_grep('/ilink/', $ami->sent)) === ['rpt cmd 641890 ilink 11 55553', 'rpt cmd 641890 ilink 3 623122'], json_encode($ami->sent));
must(str_contains($result, 'Disconnected blocking link 55553.'), 'clear result missing');
// Opted in but the blocker can't be identified: nothing is disconnected.
$ami = new AsrFakeSchedAmi($nodesOut, $lstatsOut);
try { schedExecute($ami, null, '641890', array_merge($base, ['clearblock'=>true]), $noStats); must(false, 'unidentified block connect sent'); }
catch(RuntimeException $error) { must(str_contains($error->getMessage(), 'could not be identified'), $error->getMessage()); }
must(!preg_grep('/ilink/', $ami->sent), 'unidentified block disconnected something');
// Validation: opt-in stored for connect, refused for disconnect.
$error = '';
$entry = schedValidate(['action'=>'monitor','node'=>'623122','time'=>'07:00','days'=>'','clearblock'=>'true'], $error);
must(is_array($entry) && $entry['clearblock'] === true && str_contains(schedDescribe($entry), '(clear blocking link)'), 'clearblock not stored');
$error = '';
must(schedValidate(['action'=>'disconnect','node'=>'1','time'=>'07:00','days'=>'','clearblock'=>'true'], $error) === false, 'disconnect clearblock accepted');

echo "ASR schedule integration self-test: ok\n";
