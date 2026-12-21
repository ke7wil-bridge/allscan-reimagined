<?php
declare(strict_types=1);
require __DIR__ . '/reports-common.php';
reports_require_admin();
reports_headers();

const REPORTS_NOT_YET = 'Reports start after the first full hour of recording. Daily reports start after the first full day.';

$db = reports_database();
$zone = reports_timezone($db);
$action = (string) ($_GET['action'] ?? 'dates');
$send = static function (array $payload): never {
    echo json_encode(['ok' => true] + $payload, JSON_UNESCAPED_SLASHES);
    exit;
};
$rows = static function (string $sql, array $args = []) use ($db): array {
    $stmt = $db->prepare($sql);
    $stmt->execute($args);
    return $stmt->fetchAll(PDO::FETCH_ASSOC);
};

if ($action === 'dates') {
    $dates = $db ? $rows('SELECT day,generated_at,timezone,coverage_complete,unique_connections,peak,keyups,airtime_seconds,critical_errors FROM reports ORDER BY day DESC') : [];
    $today = (new DateTimeImmutable('now', new DateTimeZone($zone)))->format('Y-m-d');
    $send(['dates' => $dates, 'timezone' => $zone, 'today' => $today, 'recording' => $db !== null,
           'message' => $dates ? '' : REPORTS_NOT_YET]);
}

if ($action === 'live') {
    $latest = $db ? $db->query('SELECT day,generated_at FROM reports ORDER BY day DESC LIMIT 1')->fetch(PDO::FETCH_ASSOC) : false;
    $report = null;
    if (is_file(ASRPLUS_REPORTS_LIVE) && is_readable(ASRPLUS_REPORTS_LIVE) && filesize(ASRPLUS_REPORTS_LIVE) < 16 * 1024 * 1024) {
        $report = json_decode((string) file_get_contents(ASRPLUS_REPORTS_LIVE), true);
    }
    // Never show a snapshot of a day that already has its daily report
    // (left over from before the midnight roll-over).
    if (!is_array($report) || !is_string($report['day'] ?? null) || !is_array($report['summary'] ?? null)
        || ($latest && $report['day'] <= $latest['day'])) {
        $report = null;
    }
    $send(['ready' => $report !== null, 'report' => $report, 'timezone' => $zone,
           'previous_report_day' => $latest ? $latest['day'] : null]);
}

if ($action === 'report') {
    $day = reports_date($_GET['date'] ?? '');
    $raw = null;
    if ($db) {
        $stmt = $db->prepare('SELECT raw_json FROM reports WHERE day=?');
        $stmt->execute([$day]);
        $raw = $stmt->fetchColumn();
    }
    if (!is_string($raw)) reports_error('There is no report for that date.', 404);
    $send(['report' => json_decode($raw, true)]);
}

if ($action === 'analytics') {
    [$from, $to] = reports_range();
    if (!$db) $send(['ready' => false, 'message' => REPORTS_NOT_YET, 'daily' => [], 'hubs' => [], 'digital' => [], 'stations' => []]);
    $daily = $rows('SELECT r.day,r.coverage_complete,r.unique_connections,r.peak,r.keyups,r.airtime_seconds,r.critical_errors,COALESCE(SUM(s.connected_seconds),0) AS connected_seconds FROM reports r LEFT JOIN stations s ON s.day=r.day WHERE r.day BETWEEN ? AND ? GROUP BY r.day ORDER BY r.day', [$from, $to]);
    $hubs = $rows("SELECT h.day,h.name,h.node,h.available,h.coverage_complete,h.peak,h.keyups,h.airtime_seconds,COALESCE(SUM(s.connected_seconds),0) AS connected_seconds,COUNT(DISTINCT CASE WHEN s.callsign<>'' THEN s.callsign||'|'||s.node_id END) AS connections FROM hubs h LEFT JOIN stations s ON s.day=h.day AND s.hub=h.name WHERE h.day BETWEEN ? AND ? GROUP BY h.day,h.node ORDER BY h.day,h.node", [$from, $to]);
    $digital = $rows('SELECT day,mode,coverage,unique_stations,keyups,airtime_seconds FROM digital WHERE day BETWEEN ? AND ? ORDER BY day,mode', [$from, $to]);
    $stations = $rows("SELECT callsign,COUNT(DISTINCT day) AS days,SUM(COALESCE(keyups,0)) AS keyups,SUM(COALESCE(airtime_seconds,0)) AS airtime_seconds,SUM(COALESCE(connected_seconds,0)) AS connected_seconds FROM stations WHERE day BETWEEN ? AND ? AND callsign<>'' AND callsign NOT LIKE 'Unidentified%' GROUP BY callsign ORDER BY callsign LIMIT 2000", [$from, $to]);
    $send(['ready' => count($daily) > 0, 'daily' => $daily, 'hubs' => $hubs, 'digital' => $digital, 'stations' => $stations]);
}

if ($action === 'hourly') {
    [$from, $to] = reports_range();
    if (!$db) $send(['ready' => false, 'message' => REPORTS_NOT_YET, 'timezone' => $zone, 'hours' => [], 'hubs' => [], 'digital' => [], 'stations' => []]);
    // Day boundaries in the recorder's time zone; rows are keyed by UTC hour.
    $local = new DateTimeZone($zone);
    $utc = new DateTimeZone('UTC');
    $start = (new DateTimeImmutable($from . ' 00:00:00', $local))->setTimezone($utc)->format('Y-m-d\TH:i:s\Z');
    $end = (new DateTimeImmutable($to . ' 00:00:00', $local))->modify('+1 day')->setTimezone($utc)->format('Y-m-d\TH:i:s\Z');
    $range = [$start, $end];
    $hours = $rows('SELECT hour_start,hour_local,timezone,coverage_complete,unique_connections,peak,keyups,airtime_seconds,connected_seconds,collected_at FROM hourly_network WHERE hour_start>=? AND hour_start<? ORDER BY hour_start', $range);
    $hubs = $rows('SELECT hour_start,name,node,available,coverage_complete,unique_connections,peak,keyups,airtime_seconds,connected_seconds FROM hourly_hubs WHERE hour_start>=? AND hour_start<? ORDER BY hour_start,node', $range);
    $digital = $rows('SELECT hour_start,mode,coverage,unique_stations,keyups,airtime_seconds FROM hourly_digital WHERE hour_start>=? AND hour_start<? ORDER BY hour_start,mode', $range);
    $stations = $rows("SELECT callsign,COUNT(DISTINCT hour_start) AS hours,SUM(COALESCE(keyups,0)) AS keyups,SUM(COALESCE(airtime_seconds,0)) AS airtime_seconds,SUM(COALESCE(connected_seconds,0)) AS connected_seconds FROM hourly_stations WHERE hour_start>=? AND hour_start<? AND callsign<>'' AND callsign NOT LIKE 'Unidentified%' GROUP BY callsign ORDER BY callsign LIMIT 2000", $range);
    $send(['ready' => count($hours) > 0, 'timezone' => $zone, 'hours' => $hours, 'hubs' => $hubs, 'digital' => $digital, 'stations' => $stations]);
}

if ($action === 'station') {
    $query = trim((string) ($_GET['q'] ?? ''));
    if ($query === '' || strlen($query) > 32 || preg_match('/[^A-Za-z0-9*\-\/ ]/', $query)) reports_error('Enter a callsign or node number (letters, digits, - and / only).');
    [$from, $to] = reports_range();
    if (!$db) $send(['rows' => [], 'message' => REPORTS_NOT_YET]);
    $like = '%' . str_replace(['\\', '%', '_'], ['\\\\', '\\%', '\\_'], $query) . '%';
    $send(['rows' => $rows("SELECT day,hub,callsign,node_id,mode,direction,location,connected_seconds,keyups,airtime_seconds FROM stations WHERE day BETWEEN ? AND ? AND (callsign LIKE ? ESCAPE '\\' OR node_id LIKE ? ESCAPE '\\') ORDER BY day DESC,keyups DESC LIMIT 1000", [$from, $to, $like, $like])]);
}

if ($action === 'activity') {
    [$from, $to] = reports_range();
    $query = trim((string) ($_GET['q'] ?? ''));
    if (strlen($query) > 40 || preg_match('/[\x00-\x1f\x7f]/', $query)) reports_error('Search for up to 40 letters or digits.');
    // Dates follow this node's time zone; entries are stored in UTC.
    $local = new DateTimeZone($zone);
    $utc = new DateTimeZone('UTC');
    $start = (new DateTimeImmutable($from . ' 00:00:00', $local))->setTimezone($utc)->format('Y-m-d\TH:i:s\Z');
    $end = (new DateTimeImmutable($to . ' 00:00:00', $local))->modify('+1 day')->setTimezone($utc)->format('Y-m-d\TH:i:s\Z');
    $found = reports_activity($start, $end, $query);
    $messages = ['none' => 'No buttons have been pressed since the activity log started.',
                 'unreadable' => 'The web server cannot read the activity log. Run: sudo asrplus check'];
    $send($found + ['timezone' => $zone, 'message' => $messages[$found['state']] ?? '']);
}

reports_error('Unknown request.', 404);
