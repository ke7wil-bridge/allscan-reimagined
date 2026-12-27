#!/usr/bin/php
<?php
// Native AllScan minute runner, extended by ASR for bounded durations,
// execution history, DST duplicate protection, and conflict serialization.
$dryRun = in_array('--dry-run', $argv, true);
$preview = in_array('--preview', $argv, true);
$testId = '';
foreach($argv as $arg) if(strpos($arg, '--test-id=') === 0) $testId = substr($arg, 10);
$asRoot = realpath(__DIR__ . '/..');
$_SERVER['DOCUMENT_ROOT'] = dirname($asRoot);
$_SERVER['SCRIPT_NAME'] = '/' . basename($asRoot) . '/_tools/' . basename(__FILE__);
chdir(__DIR__);
require_once('../include/common.php');
require_once('../include/scheduleUtils.php');
require_once('../astapi/AMI.php');

$msg = [];
asInit($msg);
$asdir = basename($asRoot);
$db = dbInit();
checkTables($db, $msg);
$cfgModel = new CfgModel($db);

schedSetTimezone();
$now = time();
$stamp = date('Y-m-d H:i:s');
if($preview) {
	// #874: list what will fire in the next 24 hours; sends nothing, claims nothing.
	$rows = schedLoad();
	$enabledRows = array_filter($rows, function($e) { return is_array($e) && !empty($e['enabled']); });
	$tz = date_default_timezone_get();
	$up = schedUpcoming($rows, $now, 1440);
	if(!schedEnabled()) echo "Note: the scheduler is turned off, so nothing will actually run until you enable it.\n";
	if($up) {
		foreach($up as $item) {
			$mins = (int)(($item['ts'] - $now) / 60);
			$in = $mins >= 60 ? intdiv($mins, 60) . 'h ' . ($mins % 60) . 'm' : $mins . 'm';
			echo date('D H:i', $item['ts']) . " (in $in) - " . schedDescribe($item['entry']) . "\n";
		}
		echo "Times are in the node's timezone ($tz).\n";
	} elseif(!count($rows)) {
		echo "Nothing is scheduled in the next 24 hours because there are no schedules yet. Add one below.\n";
	} elseif(!count($enabledRows)) {
		echo "Nothing is scheduled in the next 24 hours because every schedule is disabled. Enable one below.\n";
	} else {
		$later = schedUpcoming($enabledRows, $now + 86400, 8 * 1440);
		if($later) echo "Nothing is scheduled in the next 24 hours. The next run is " . date('D j M H:i', $later[0]['ts']) . " ($tz): " . schedDescribe($later[0]['entry']) . "\n";
		else echo "Nothing is scheduled in the next 24 hours, and none of the enabled schedules fire in the next week.\n";
	}
	exit(0);
}
$lock = schedRunnerLock(true);
if(!$lock) {
	if($dryRun || $testId !== '') echo "$stamp DRY RUN: scheduler is already running\n";
	exit(0);
}
if(!$dryRun && $testId === '') schedWrite(SCHED_HEARTBEAT, date('c'));
// A dry run previews the current minute even while the scheduler is
// disabled (the default), so schedules can be checked before enabling.
$disabled = !schedEnabled();
if($disabled && !$dryRun && $testId === '') exit(0);
$note = $disabled ? ' (scheduler is disabled; this is what would run if it were enabled)' : '';

$pending = schedPendingLoad();
$expired = [];
$remaining = [];
foreach($pending as $item) {
	if(!is_array($item) || !isset($item['due'], $item['node']) || !ctype_digit((string)$item['node'])) continue;
	if((int)$item['due'] <= $now) $expired[] = [
		'id' => (string)($item['id'] ?? ''), 'action' => 'disconnect', 'node' => (string)$item['node'],
		'time' => date('H:i', $now), 'days' => [(int)date('w', $now)], 'perm' => false,
		'autodisc' => false, 'duration' => 0, 'enabled' => true
	];
	else $remaining[] = $item;
}
if($testId !== '') {
	// #874: real test-fire of one saved schedule, right now, whatever its time or enabled state.
	$expired = [];
	$due = [];
	foreach(schedLoad() as $entry) {
		if(!is_array($entry) || (string)($entry['id'] ?? '') !== $testId) continue;
		if(($entry['node'] ?? '') === '0' || !empty($entry['autodisc'])) exit("Unsafe upstream schedule cannot be test-fired in ASR.\n");
		$due[] = $entry;
	}
	if(!$due) exit("Schedule not found.\n");
} else $due = schedResolveConflicts(array_merge($expired, schedClaimDue(schedLoad(), $now, !$dryRun)));
if(!count($due)) {
	if($dryRun) echo "$stamp DRY RUN: no schedules are due in this minute$note\n";
	exit(0);
}

if($dryRun) {
	foreach($due as $entry) echo "$stamp DRY RUN: " . schedDescribe($entry) . "$note\n";
	exit(0);
}

function schedRunnerFail($stamp, $text, $entries=[]) {
	schedActivity("ERROR: $text");
	foreach($entries as $entry) schedHistory('execution', $entry, false, $text);
	exit("$stamp $text\n");
}
if(!getAmiCfg($msg) || !$amicfg->host) schedRunnerFail($stamp, 'AMI credentials not found', $due);
$ami = new AMI();
$fp = $ami->connect($amicfg->host, $amicfg->port);
if($fp === false) schedRunnerFail($stamp, 'Could not connect to Asterisk Manager', $due);
if($ami->login($fp, $amicfg->user, $amicfg->pass) === false) schedRunnerFail($stamp, 'Could not login to Asterisk Manager', $due);

$expiredIds = array_fill_keys(array_map(function($entry) { return (string)$entry['id']; }, $expired), true);
foreach($due as $entry) {
	try {
		$result = schedExecute($ami, $fp, $amicfg->node, $entry);
		$line = schedDescribe($entry) . ': ' . $result;
		echo "$stamp $line\n";
		schedActivity($line);
		schedHistory(isset($expiredIds[(string)$entry['id']]) ? 'automatic-disconnect' : 'execution', $entry, true, $result);
		if(!empty($entry['duration']) && in_array($entry['action'], ['connect','monitor','localmonitor'], true)) {
			$remaining = array_values(array_filter($remaining, function($item) use ($entry) {
				return !is_array($item) || (string)($item['id'] ?? '') !== (string)$entry['id'] || (string)($item['node'] ?? '') !== (string)$entry['node'];
			}));
			$remaining[] = [
				'id' => (string)$entry['id'], 'node' => (string)$entry['node'],
				'due' => $now + ((int)$entry['duration'] * 60), 'created' => date('c', $now)
			];
			schedPendingSave($remaining);
		}
	} catch(Throwable $error) {
		schedHistory('execution', $entry, false, $error->getMessage());
		schedActivity('ERROR: ' . schedDescribe($entry) . ': ' . $error->getMessage());
	}
}
schedPendingSave($remaining);
fclose($fp);
