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
foreach(['1.06','1.07','1.08','1.09','1.10','1.11','1.12'] as $version) {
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

echo "ASR schedule integration self-test: ok\n";
