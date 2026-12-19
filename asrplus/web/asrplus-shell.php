<?php
declare(strict_types=1);
// One header and one grouped menu for every ASRPlus page, laid out like
// ASR's own menu: groups open in place, the page you are on is marked, and
// pages with sections show the same items as a row of chips.

if (realpath((string) ($_SERVER['SCRIPT_FILENAME'] ?? '')) === __FILE__) {
    http_response_code(404);
    exit;
}

// [key => [label, [[href, label], ...]]]; hrefs are relative to the
// dashboard. An item with a #fragment is a section of the page before it.
function asrplus_menu_groups(): array {
    return [
        'reports' => ['Reports', [
            ['reports/#latest', 'Today so far'],
            ['reports/#daily', 'Daily reports'],
            ['reports/#analytics', 'Graphs'],
            ['reports/#station', 'Station history'],
            ['reports/#export', 'Download'],
        ]],
        'rules' => ['Rules', [
            ['capacity/', 'Capacity limit'],
            ['capacity/#idle-title', 'Idle disconnect'],
            ['capacity/#exempt-title', 'Whitelist & exemptions'],
            ['bans/', 'Bans'],
        ]],
        'alerts' => ['Alerts & email', [
            ['alerts/', 'Alerts'],
            ['alerts/#channels-title', 'Where to send'],
            ['alerts/#reports-title', 'Report email'],
            ['alerts/#history-title', 'Recent messages'],
        ]],
        'updates' => ['Updates', [
            ['updates/', 'Rolling updates'],
            ['updates/#log-title', 'Recent activity'],
        ]],
    ];
}

function asrplus_menu_themes(): array {
    return ['standard' => 'Standard', 'dark' => 'Dark Side', 'light' => 'Bright Side', 'ocean' => 'Deep Ocean', 'matrix' => 'Matrix'];
}

function asrplus_shell_escape(string $value): string {
    return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

// $base: path from this page to the dashboard ('' or '../').
// $page: this page's path from the dashboard ('' for the dashboard, 'capacity/').
function asrplus_menu(string $base, string $page): string {
    $e = 'asrplus_shell_escape';
    $row = static fn(string $href, string $label, string $extra = ''): string =>
        '<a class="menu-row" role="menuitem" data-menu-item href="' . $e(($base . $href) ?: './') . '"' . $extra . '>' . $e($label) . '</a>';
    $html = '<nav class="menu-wrap" aria-label="ASRPlus menu">'
        . '<button id="menu-toggle" class="menu-toggle" type="button" aria-label="Menu" aria-expanded="false" aria-controls="menu-panel">'
        . '<span class="menu-icon" aria-hidden="true">☰</span> <span class="menu-label">Menu</span></button>'
        . '<div id="menu-panel" class="menu-panel" role="menu" hidden>'
        . $row('', 'Dashboard', $page === '' ? ' aria-current="page"' : '');
    foreach (asrplus_menu_groups() as $key => [$label, $items]) {
        $open = false;
        $sub = '';
        foreach ($items as [$href, $itemLabel]) {
            $path = strtok($href, '#');
            if ($path === $page) $open = true;
            $sub .= $row($href, $itemLabel, ' data-menu-page="' . $e($path) . '"');
        }
        $html .= '<div class="menu-group">'
            . '<button class="menu-row menu-group-toggle" type="button" aria-expanded="' . ($open ? 'true' : 'false') . '" aria-controls="menu-group-' . $key . '">'
            . '<span>' . $e($label) . '</span><span class="menu-chevron" aria-hidden="true"></span></button>'
            . '<div id="menu-group-' . $key . '" class="menu-sub" role="group" aria-label="' . $e($label) . '"' . ($open ? '' : ' hidden') . '>' . $sub . '</div></div>';
    }
    $themes = '';
    foreach (asrplus_menu_themes() as $value => $themeLabel) {
        $themes .= '<button class="menu-row" type="button" role="menuitemradio" aria-checked="false" data-theme-choice="' . $value . '">' . $e($themeLabel) . '</button>';
    }
    $preferences = $page === ''
        ? '<button id="preferences-menu" class="menu-row" type="button" role="menuitem" aria-haspopup="dialog">Preferences</button>'
        : $row('#preferences', 'Preferences');
    return $html
        . '<div class="menu-divider" role="separator"></div>'
        . '<div class="menu-group"><button class="menu-row menu-group-toggle" type="button" aria-expanded="false" aria-controls="menu-group-theme">'
        . '<span>Theme</span><span class="menu-chevron" aria-hidden="true"></span></button>'
        . '<div id="menu-group-theme" class="menu-sub" role="group" aria-label="Theme" hidden>' . $themes . '</div></div>'
        . $preferences
        . '<div class="menu-divider" role="separator"></div>'
        . '<a class="menu-row" role="menuitem" href="/asr/">Open ASR</a>'
        . '</div></nav>';
}

// The header every page except the dashboard uses: logo back to the
// dashboard, where you are, the network name, the menu, and the chips for
// the sections of this group.
function asrplus_page_header(string $page, string $network, string $title, string $about, bool $chips = true): string {
    $e = 'asrplus_shell_escape';
    $base = '../';
    $groupLabel = '';
    $chipHtml = '';
    foreach (asrplus_menu_groups() as [$label, $items]) {
        $paths = array_map(static fn(array $item): string => strtok($item[0], '#'), $items);
        if (!in_array($page, $paths, true)) continue;
        $groupLabel = $label;
        foreach ($items as [$href, $itemLabel]) {
            $chipHtml .= '<a class="chip" data-menu-item data-menu-page="' . $e((string) strtok($href, '#')) . '" href="' . $e($base . $href) . '">' . $e($itemLabel) . '</a>';
        }
        $chipHtml = '<nav id="nav" class="chips" aria-label="' . $e($label) . ' sections">' . $chipHtml . '</nav>';
        break;
    }
    return '<header class="topbar page-header" data-page="' . $e($page) . '">'
        . '<a class="page-logo" href="' . $base . '"><img src="/asr/asr-logo-bright-r-tight.png" alt="ASRPlus dashboard"></a>'
        . '<div class="page-title">'
        . '<div class="page-crumb">' . ($groupLabel !== '' ? $e($groupLabel) . ' <span aria-hidden="true">›</span> ' : '') . '<span id="page-crumb-current">' . $e($title) . '</span></div>'
        . '<h1>' . $e($network) . '</h1>'
        . ($about !== '' ? '<p>' . $e($about) . '</p>' : '')
        . '</div>'
        . asrplus_menu($base, $page)
        . ($chips ? $chipHtml : '')
        . '</header>';
}
