<?php
declare(strict_types=1);
// CSV download of daily reports, built straight from the report database.
require __DIR__ . '/reports-common.php';
reports_require_admin();

$kind = (string) ($_GET['kind'] ?? 'summary');
if (!in_array($kind, ['summary', 'stations'], true)) reports_error('Choose daily totals or station activity.');
$days = reports_days($_GET['dates'] ?? '');
$db = reports_database();
if (!$db) reports_error('There are no daily reports yet.', 404);

$marks = implode(',', array_fill(0, count($days), '?'));
if ($kind === 'summary') {
    $header = ['day', 'timezone', 'coverage_complete', 'unique_connections', 'peak', 'keyups', 'airtime_seconds', 'critical_errors', 'generated_at'];
    $sql = "SELECT day,timezone,coverage_complete,unique_connections,peak,keyups,airtime_seconds,critical_errors,generated_at FROM reports WHERE day IN ($marks) ORDER BY day";
} else {
    $header = ['day', 'hub', 'callsign', 'node_id', 'mode', 'direction', 'location', 'connected_seconds', 'keyups', 'airtime_seconds'];
    $sql = "SELECT day,hub,callsign,node_id,mode,direction,location,connected_seconds,keyups,airtime_seconds FROM stations WHERE day IN ($marks) ORDER BY day,hub,callsign,node_id";
}
$stmt = $db->prepare($sql);
$stmt->execute($days);
$rows = $stmt->fetchAll(PDO::FETCH_NUM);
if ($kind === 'summary' && !$rows) reports_error('There are no reports for the chosen dates.', 404);

// A cell that starts with = + - @ could run as a formula in a spreadsheet.
$cell = static fn($value) => is_string($value) && preg_match('/^[=+\-@\t\r]/', $value) ? "'" . $value : $value;
$out = fopen('php://temp', 'w+');
fputcsv($out, $header, ',', '"', '');
foreach ($rows as $row) fputcsv($out, array_map($cell, $row), ',', '"', '');
rewind($out);
$csv = (string) stream_get_contents($out);
fclose($out);

$label = count($days) === 1 ? $days[0] : $days[0] . '-to-' . end($days);
reports_headers('text/csv; charset=UTF-8');
header('Content-Disposition: attachment; filename="network-' . ($kind === 'summary' ? 'daily-totals' : 'station-activity') . '-' . $label . '.csv"');
header('Content-Length: ' . strlen($csv));
echo $csv;
