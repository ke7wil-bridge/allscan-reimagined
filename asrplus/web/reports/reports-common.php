<?php
declare(strict_types=1);
// Shared start-up for the ASRPlus Reports pages. Uses the dashboard's
// start-up (ASR's own sign-in, network file) and adds the report database.

if (realpath((string) ($_SERVER['SCRIPT_FILENAME'] ?? '')) === __FILE__) {
    http_response_code(404);
    exit;
}

require dirname(__DIR__) . '/asrplus-common.php';

// Written by asrplus-report-recorder. Readable by the web server group.
define('ASRPLUS_REPORTS_DIR', asrplus_path('ASRPLUS_REPORTS_DIR', '/var/lib/asrplus/reports'));
define('ASRPLUS_REPORTS_DB', ASRPLUS_REPORTS_DIR . '/analytics.sqlite3');
define('ASRPLUS_REPORTS_LIVE', ASRPLUS_REPORTS_DIR . '/live-report.json');
// Written by the ASRPlus control helpers (root), one JSON line per button
// press; 0640 root:www-data. The older half is kept as activity.jsonl.1.
define('ASRPLUS_ACTIVITY_LOG', asrplus_path('ASRPLUS_ACTIVITY_LOG', '/var/lib/asrplus/activity/activity.jsonl'));

function reports_headers(string $type = 'application/json; charset=UTF-8'): void {
    header('Content-Type: ' . $type);
    header('Cache-Control: no-store, private');
    header('X-Content-Type-Options: nosniff');
    header('X-Frame-Options: SAMEORIGIN');
    header('Referrer-Policy: same-origin');
    header('X-Robots-Tag: noindex, nofollow');
    header("Content-Security-Policy: default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'");
}

function reports_error(string $message, int $status = 400, array $extra = []): never {
    http_response_code($status);
    reports_headers();
    echo json_encode(['ok' => false, 'error' => $message] + $extra, JSON_UNESCAPED_SLASHES);
    exit;
}

// API and export: ASR administrator only, same rule as the dashboard.
function reports_require_admin(): void {
    if (!asrplus_signed_in()) reports_error('Sign in to ASR with an administrator account to see reports.', 403, ['signIn' => true]);
    if (!asrplus_allowed()) reports_error('Reports need an ASR administrator account.', 403);
}

// The report database, opened read-only. It changes while open (the recorder
// writes every hour), so it is not opened as immutable. Null when there is
// no database yet (recording has not finished its first hour).
function reports_database(): ?PDO {
    static $db = false;
    if ($db !== false) return $db;
    if (!is_file(ASRPLUS_REPORTS_DB)) return $db = null;
    if (!is_readable(ASRPLUS_REPORTS_DB)) reports_error('The web server cannot read the report database. Run: sudo asrplus check', 503);
    try {
        $db = new PDO('sqlite:file:' . ASRPLUS_REPORTS_DB . '?mode=ro', null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
        $db->setAttribute(PDO::ATTR_TIMEOUT, 5);
        $db->exec('PRAGMA query_only=ON');
        $tables = $db->query("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('reports','hourly_network')")->fetchColumn();
        if ((int) $tables < 2) return $db = null;
    } catch (PDOException $e) {
        reports_error('The report database could not be opened.', 503);
    }
    return $db;
}

function reports_valid_zone(mixed $zone): ?string {
    return is_string($zone) && $zone !== '' && in_array($zone, DateTimeZone::listIdentifiers(DateTimeZone::ALL_WITH_BC), true) ? $zone : null;
}

// Time zone the recorder used (stored with each row), else this node's.
function reports_timezone(?PDO $db): string {
    if ($db) {
        foreach (['SELECT timezone FROM hourly_network ORDER BY hour_start DESC LIMIT 1',
                  'SELECT timezone FROM reports ORDER BY day DESC LIMIT 1'] as $sql) {
            $zone = reports_valid_zone($db->query($sql)->fetchColumn());
            if ($zone) return $zone;
        }
    }
    $link = @readlink('/etc/localtime');
    if (is_string($link) && str_contains($link, 'zoneinfo/')) {
        $zone = reports_valid_zone(substr($link, strpos($link, 'zoneinfo/') + 9));
        if ($zone) return $zone;
    }
    return date_default_timezone_get();
}

function reports_date(mixed $value): string {
    $value = is_string($value) ? $value : '';
    $parsed = DateTimeImmutable::createFromFormat('!Y-m-d', $value);
    if (!$parsed || $parsed->format('Y-m-d') !== $value) reports_error('That is not a valid date.');
    return $value;
}

function reports_range(): array {
    $from = reports_date($_GET['from'] ?? '');
    $to = reports_date($_GET['to'] ?? '');
    if ($from > $to) reports_error('The start date must not be after the end date.');
    return [$from, $to];
}

function reports_days(mixed $value): array {
    $raw = is_string($value) ? explode(',', $value) : [];
    $days = array_values(array_unique(array_map(fn($day) => reports_date(trim($day)), $raw)));
    if (!$days || count($days) > 366) reports_error('Choose between 1 and 366 report dates.');
    sort($days);
    return $days;
}

function reports_network_name(): string {
    $network = asrplus_network();
    return $network['state'] === 'ok' ? $network['name'] : 'ASRPlus';
}

// Activity log entries whose time falls in [$start, $end) (UTC, ISO), newest
// first, at most $limit. $query matches account, place, target or summary.
// State: ok, none (nothing pressed yet) or unreadable.
function reports_activity(string $start, string $end, string $query, int $limit = 1000): array {
    $files = [ASRPLUS_ACTIVITY_LOG . '.1', ASRPLUS_ACTIVITY_LOG];
    $present = array_values(array_filter($files, 'is_file'));
    if (!$present) return ['state' => 'none', 'rows' => [], 'more' => false];
    $rows = [];
    $fields = ['utc', 'account', 'page', 'action', 'summary', 'outcome', 'hub', 'node', 'target', 'detail'];
    foreach ($present as $file) {
        if (!is_readable($file)) return ['state' => 'unreadable', 'rows' => [], 'more' => false];
        $text = file_get_contents($file, false, null, 0, 4 * 1024 * 1024);
        if (!is_string($text)) return ['state' => 'unreadable', 'rows' => [], 'more' => false];
        foreach (explode("\n", $text) as $line) {
            if ($line === '') continue;
            $entry = json_decode($line, true);
            if (!is_array($entry) || !is_string($entry['utc'] ?? null)
                || !preg_match('/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/D', $entry['utc'])
                || $entry['utc'] < $start || $entry['utc'] >= $end) continue;
            $row = [];
            foreach ($fields as $field) $row[$field] = is_scalar($entry[$field] ?? null) ? (string) $entry[$field] : '';
            if ($query !== '') {
                $haystack = implode(' ', [$row['account'], $row['hub'], $row['node'], $row['target'], $row['summary']]);
                if (stripos($haystack, $query) === false) continue;
            }
            $rows[] = $row;
        }
    }
    // Lines are written in time order; the rotated file is older.
    $rows = array_reverse($rows);
    return ['state' => 'ok', 'rows' => array_slice($rows, 0, $limit), 'more' => count($rows) > $limit];
}
