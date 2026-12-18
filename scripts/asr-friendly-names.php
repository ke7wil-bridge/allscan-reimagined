#!/usr/bin/env php
<?php
const ASR_CONFIG_FILE = '/etc/allscan-reimagined/config.json';
const ASR_LOCAL_DB_FILE = '/etc/allscan/asdb.txt';
// Names this helper wrote last time.  A removed bridge's line is deleted only
// while it is still byte-for-byte the line ASR wrote (#612); anything else in
// the node databases is never touched.
const ASR_FRIENDLY_NAME_STATE = '/var/lib/allscan-reimagined/friendly-names-owned.json';
const ASR_FRIENDLY_NAME_FILES = [
    ASR_LOCAL_DB_FILE,
    '/var/www/html/asr/astdb.txt',
    '/srv/http/asr/astdb.txt',
    '/var/www/html/supermon/astdb.txt',
    '/var/log/asterisk/astdb.txt',
];

if (($argv[1] ?? '') === '--self-test') {
    foreach (ASR_FRIENDLY_NAME_FILES as $file) {
        if (strpos($file, '/var/www/html/allscan/') === 0 || strpos($file, '/srv/http/allscan/') === 0) {
            throw new RuntimeException('Friendly-name helper targets the stock AllScan web root.');
        }
    }
    if (!in_array('/var/www/html/asr/astdb.txt', ASR_FRIENDLY_NAME_FILES, true)) {
        throw new RuntimeException('Friendly-name helper does not target the ASR web root.');
    }
    $sample = [
        '100|Existing||',
        '200|Old name||',
        '300|Unmanaged||',
        '200|Duplicate||',
    ];
    $merged = asrMergeFriendlyNameLines($sample, [
        '200' => 'New name',
        '400' => 'Added name',
    ]);
    $expected = [
        '100|Existing||',
        '200|New name||',
        '300|Unmanaged||',
        '400|Added name||',
    ];
    if ($merged !== $expected || asrMergeFriendlyNameLines($merged, [
        '200' => 'New name',
        '400' => 'Added name',
    ]) !== $expected) {
        throw new RuntimeException('Friendly-name merge is not stable and idempotent.');
    }
    $fixture = sys_get_temp_dir() . '/asr-friendly-link-' . bin2hex(random_bytes(8));
    mkdir($fixture);
    try {
        file_put_contents($fixture . '/canonical', "674984|KN4EWT|Current|Texas\n");
        symlink($fixture . '/canonical', $fixture . '/linked');
        symlink($fixture . '/missing', $fixture . '/dangling');
        if (!asrPreservePublicDbLink($fixture . '/linked')
            || !asrPreservePublicDbLink($fixture . '/dangling')
            || asrPreservePublicDbLink($fixture . '/canonical')) {
            throw new RuntimeException('Public directory link protection failed.');
        }
    } finally {
        unlink($fixture . '/linked');
        unlink($fixture . '/dangling');
        unlink($fixture . '/canonical');
        rmdir($fixture);
    }
    $fixture = sys_get_temp_dir() . '/asr-friendly-local-' . bin2hex(random_bytes(8));
    mkdir($fixture);
    try {
        file_put_contents($fixture . '/private', "1|Private||\n");
        chmod($fixture . '/private', 0600);
        symlink($fixture . '/private', $fixture . '/asdb.txt');
        symlink($fixture . '/created', $fixture . '/dangling.txt');
        clearstatcache();
        if (asrUpdateFriendlyNameFile($fixture . '/asdb.txt', ['2000' => 'Bridge'], true)
            || !is_link($fixture . '/asdb.txt')
            || file_get_contents($fixture . '/private') !== "1|Private||\n"
            || (fileperms($fixture . '/private') & 0777) !== 0600) {
            throw new RuntimeException('Local friendly-name override followed a symlink.');
        }
        if (asrUpdateFriendlyNameFile($fixture . '/dangling.txt', ['2000' => 'Bridge'], true)
            || file_exists($fixture . '/created')) {
            throw new RuntimeException('Local friendly-name override wrote through a dangling symlink.');
        }
        file_put_contents($fixture . '/regular.txt', "100|Existing||\n");
        chmod($fixture . '/regular.txt', 0600);
        clearstatcache();
        if (!asrUpdateFriendlyNameFile($fixture . '/regular.txt', ['2000' => 'Bridge'], true)
            || file_get_contents($fixture . '/regular.txt') !== "100|Existing||" . PHP_EOL . "2000|Bridge||" . PHP_EOL
            || (fileperms($fixture . '/regular.txt') & 0777) !== 0664
            || glob($fixture . '/*.asr-tmp.*')) {
            throw new RuntimeException('Local friendly-name override was not replaced atomically.');
        }
    } finally {
        foreach (array_merge(glob($fixture . '/*') ?: [], glob($fixture . '/.[!.]*') ?: []) as $path) unlink($path);
        rmdir($fixture);
    }
    // #612: a removed bridge's name leaves only while it is still ASR's exact line.
    $retiredSample = ['100|Existing||', '1001|DMR Node/Bridge||', '1002|Operator renamed||', '1003|Zello||', '1003|Zello||'];
    $retiredExpected = ['100|Existing||', '1002|Operator renamed||', '1004|Kept bridge||'];
    $retired = asrMergeFriendlyNameLines($retiredSample, ['1004' => 'Kept bridge'], [
        '1001' => 'DMR Node/Bridge', '1002' => 'Old bridge', '1003' => 'Zello',
    ]);
    if ($retired !== $retiredExpected
        || asrMergeFriendlyNameLines($retired, ['1004' => 'Kept bridge'], ['1001' => 'DMR Node/Bridge']) !== $retiredExpected) {
        throw new RuntimeException('Removed bridge names were not retired exactly.');
    }
    if (asrRetiredFriendlyNames(['1001' => 'A', '1002' => 'B'], ['1002' => 'B2']) !== ['1001' => 'A']
        || asrRetiredFriendlyNames(null, ['1002' => 'B']) !== []) {
        throw new RuntimeException('Friendly-name ownership did not select only removed bridges.');
    }
    $stateFixture = sys_get_temp_dir() . '/asr-friendly-state-' . bin2hex(random_bytes(8));
    mkdir($stateFixture);
    try {
        $statePath = $stateFixture . '/owned.json';
        if (asrReadOwnedFriendlyNames($statePath) !== null) throw new RuntimeException('Missing ownership record was not treated as unknown.');
        if (!asrWriteOwnedFriendlyNames($statePath, ['1001' => 'DMR Node/Bridge'])
            || asrReadOwnedFriendlyNames($statePath) !== ['1001' => 'DMR Node/Bridge']
            || !asrWriteOwnedFriendlyNames($statePath, [])
            || asrReadOwnedFriendlyNames($statePath) !== []) {
            throw new RuntimeException('Friendly-name ownership record did not round-trip.');
        }
        file_put_contents($stateFixture . '/forged.json', '{"1001":"x"}');
        symlink($stateFixture . '/forged.json', $stateFixture . '/linked.json');
        file_put_contents($stateFixture . '/bad.json', '{"../1001":"x"}');
        if (asrReadOwnedFriendlyNames($stateFixture . '/linked.json') !== null
            || asrReadOwnedFriendlyNames($stateFixture . '/bad.json') !== null) {
            throw new RuntimeException('Unsafe friendly-name ownership record was trusted.');
        }
    } finally {
        foreach (glob($stateFixture . '/*') ?: [] as $path) unlink($path);
        rmdir($stateFixture);
    }
    echo "friendly-name stock-isolation self-test: ok" . PHP_EOL;
    exit(0);
}

$config = is_readable(ASR_CONFIG_FILE)
    ? json_decode((string) file_get_contents(ASR_CONFIG_FILE), true)
    : null;
if (!is_array($config) || (empty($config['maintainFriendlyNames']) && (($argv[1] ?? '') !== '--once'))) {
    exit(0);
}

$bridges = [];
$unifiedNetCardTypes = ['dmr_net', 'ysf_net', 'p25_net', 'nxdn_net', 'm17_net'];
foreach ((array) ($config['bridges'] ?? []) as $bridge) {
    if (!is_array($bridge)) continue;
    $node = trim((string) ($bridge['node'] ?? ''));
    if ($node === '1999' && in_array((string) ($bridge['cardType'] ?? ''), $unifiedNetCardTypes, true)) {
        // Node 1999 is a transport shared by mutually exclusive Net Bridge
        // backends.  Its Asterisk identity must not inherit whichever mode
        // happens to appear last in the configuration array.
        $bridges[$node] = 'Unified Net Bridge';
        continue;
    }
    $title = trim((string) ($bridge['friendlyName'] ?? ''));
    if ($title === '') $title = trim((string) ($bridge['title'] ?? ''));
    if (!preg_match('/^[0-9]{3,10}$/', $node) || $title === '') continue;
    $title = preg_replace('/[\x00-\x1F\x7F|]/', ' ', $title);
    $title = trim(preg_replace('/\s+/', ' ', $title));
    if ($title === '') continue;
    $bridges[$node] = $title;
}

// Without an ownership record (first run after upgrade) nothing is retired;
// the current bridge names become the record for later removals.
$owned = asrReadOwnedFriendlyNames(ASR_FRIENDLY_NAME_STATE);
$retired = asrRetiredFriendlyNames($owned, $bridges);
if (!$bridges && !$retired) {
    if ($owned === null) asrWriteOwnedFriendlyNames(ASR_FRIENDLY_NAME_STATE, []);
    exit(0);
}

foreach (ASR_FRIENDLY_NAME_FILES as $file) {
    // Public directory symlinks must remain attached to the ASL updater.
    // Bridge names already live in the local override; replacing a symlink
    // with a merged copy freezes the public directory (especially in Docker).
    if (asrPreservePublicDbLink($file)) continue;
    asrUpdateFriendlyNameFile($file, $bridges, $file === ASR_LOCAL_DB_FILE, $retired);
}
asrWriteOwnedFriendlyNames(ASR_FRIENDLY_NAME_STATE, $bridges);

/** Bridges whose name ASR wrote before but which are no longer configured. */
function asrRetiredFriendlyNames(?array $owned, array $bridges): array
{
    $retired = [];
    foreach ((array) $owned as $node => $title) {
        $node = (string) $node;
        if (!isset($bridges[$node])) $retired[$node] = $title;
    }
    return $retired;
}

function asrReadOwnedFriendlyNames(string $path): ?array
{
    $before = @lstat($path);
    if ($before === false || ($before['mode'] & 0170000) !== 0100000 || $before['size'] > 65536) return null;
    $data = json_decode((string) @file_get_contents($path), true);
    if (!is_array($data)) return null;
    $owned = [];
    foreach ($data as $node => $title) {
        if (!preg_match('/^[0-9]{3,10}$/D', (string) $node) || !is_string($title)
            || $title === '' || preg_match('/[\x00-\x1F\x7F|]/', $title)) return null;
        $owned[(string) $node] = $title;
    }
    return $owned;
}

function asrWriteOwnedFriendlyNames(string $path, array $bridges): bool
{
    $dir = dirname($path);
    if (is_link($path) || (!is_dir($dir) && !@mkdir($dir, 0755, true))) return false;
    $data = json_encode((object) array_map('strval', $bridges), JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    if (!is_string($data)) return false;
    $tmp = $path . '.asr-tmp.' . bin2hex(random_bytes(8));
    $mask = umask(0077);
    $handle = @fopen($tmp, 'xb');
    umask($mask);
    if ($handle === false) return false;
    $written = fwrite($handle, $data . "\n") === strlen($data) + 1 && fflush($handle);
    fclose($handle);
    if (!$written || !@rename($tmp, $path)) {
        @unlink($tmp);
        return false;
    }
    return true;
}

// The local override lives in a web-group writable directory. Never read or
// write through a link there, read only the regular file that was checked,
// and stage the replacement exclusively with its final metadata before rename.
function asrUpdateFriendlyNameFile(string $file, array $bridges, bool $local, array $retired = []): bool
{
    if (is_link($file)) return false;
    $mode = 0664;
    if (!file_exists($file)) {
        if (!$local) return false;
        if (!is_dir(dirname($file)) && !@mkdir(dirname($file), 0775, true)) return false;
        $raw = [];
    } else {
        if (!is_readable($file)) return false;
        $raw = asrReadRegularLines($file, $mode);
        if ($raw === null) return false;
        if ($local) $mode = 0664;
    }

    $lines = asrMergeFriendlyNameLines($raw, $bridges, $retired);
    $data = implode(PHP_EOL, $lines) . PHP_EOL;
    $existing = $raw ? implode(PHP_EOL, $raw) . PHP_EOL : '';
    if ($data === $existing) return false;
    $tmp = $file . '.asr-tmp.' . bin2hex(random_bytes(8));
    $mask = umask(0777 & ~$mode);
    $handle = @fopen($tmp, 'xb');
    umask($mask);
    if ($handle === false) return false;
    $written = fwrite($handle, $data) === strlen($data) && fflush($handle);
    fclose($handle);
    if ($written && $local) {
        @lchown($tmp, 'root');
        @lchgrp($tmp, webGroup());
    }
    if (!$written || !@rename($tmp, $file)) {
        @unlink($tmp);
        return false;
    }
    return true;
}

function asrReadRegularLines(string $file, int &$mode): ?array
{
    $before = @lstat($file);
    if ($before === false || ($before['mode'] & 0170000) !== 0100000) return null;
    $handle = @fopen($file, 'rb');
    if ($handle === false) return null;
    $opened = fstat($handle);
    if ($opened === false || $opened['dev'] !== $before['dev'] || $opened['ino'] !== $before['ino']) {
        fclose($handle);
        return null;
    }
    $mode = $opened['mode'] & 0777;
    $raw = [];
    while (($line = fgets($handle)) !== false) {
        if (substr($line, -1) === "\n") {
            $line = substr($line, 0, -1);
            if (substr($line, -1) === "\r") $line = substr($line, 0, -1);
        }
        $raw[] = $line;
    }
    fclose($handle);
    return $raw;
}

function asrPreservePublicDbLink(string $file): bool
{
    return $file !== ASR_LOCAL_DB_FILE && is_link($file);
}

function asrMergeFriendlyNameLines(array $raw, array $bridges, array $retired = []): array
{
    $lines = [];
    $seen = [];
    foreach ($raw as $line) {
        $node = strtok($line, '|');
        if ($node !== false && !isset($bridges[$node]) && isset($retired[$node])
            && $line === "{$node}|{$retired[$node]}||") continue;
        if ($node === false || !isset($bridges[$node])) {
            $lines[] = $line;
            continue;
        }
        if (isset($seen[$node])) continue;
        $lines[] = "{$node}|{$bridges[$node]}||";
        $seen[$node] = true;
    }
    foreach ($bridges as $node => $title) {
        if (isset($seen[$node])) continue;
        $lines[] = "{$node}|{$title}||";
    }
    return $lines;
}

function webGroup(): string
{
    foreach (['www-data', 'apache', 'http'] as $group) {
        if (function_exists('posix_getgrnam') && posix_getgrnam($group) !== false) {
            return $group;
        }
    }
    return 'root';
}
