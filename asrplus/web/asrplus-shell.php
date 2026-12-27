<?php
declare(strict_types=1);
// One header and one grouped menu for every ASRPlus page, laid out like
// ASR's own menu: groups open in place, the page you are on is marked, and
// pages with sections show the same items as a row of chips.

if (realpath((string) ($_SERVER['SCRIPT_FILENAME'] ?? '')) === __FILE__) {
    http_response_code(404);
    exit;
}

// The menu, one line each: a group as "key Label", then its items indented
// as "href Label". Hrefs are relative to the dashboard; an item with a
// #fragment is a section of a page. A trailing "@file" on a line shows that
// group or item only when that page is installed (so the menu never has a
// dead link): ASR Assist and Nodes come with their own pages.
const ASRPLUS_MENU = <<<'MENU'
nodes Nodes @nodes/index.php
  nodes/#join Join a node
  nodes/#approve Approve nodes
  nodes/#remove Remove a node
  nodes/#bridges Bridges
reports Reports
  reports/#latest Today so far
  reports/#daily Daily reports
  reports/#analytics Graphs
  reports/#station Station history
  reports/#activity Who pressed what (activity log)
  reports/#export Download
rules Who can connect
  capacity/ Station limit
  idle/ Idle disconnect
  exempt/ Always allowed
  bans/ Bans
shared Shared with every node
  dtmf/ Keypad (DTMF) buttons
  favorites/ Shared Favorites
  schedules/ Schedules
  fast/ Live talker updates
alerts Alerts & email
  alerts/ Alerts
  alerts/#channels-title Where to send
  alerts/#reports-title Report email
  alerts/#drift-title Settings change check
  alerts/#history-title Recent messages
updates Updates & backups
  updates/ Update all nodes
  settings-backups/ Settings backups
look Appearance
  branding/ Logo & name
MENU;

// Top-level items that are not groups: [href, label, file that must exist or ''].
const ASRPLUS_MENU_TOP = [['', 'Dashboard', ''], ['assist/', 'ASR Assist', 'assist/index.php']];

// [key => [label, [[href, label], ...]]], without the items whose page is not installed.
function asrplus_menu_groups(): array {
    $groups = [];
    $key = '';
    $skip = false;
    foreach (explode("\n", ASRPLUS_MENU) as $line) {
        $text = trim($line);
        $needs = '';
        if (preg_match('/^(.*) @(\S+)$/', $text, $m)) [$text, $needs] = [$m[1], $m[2]];
        [$first, $label] = explode(' ', $text, 2);
        $present = $needs === '' || is_file(__DIR__ . '/' . $needs);
        if ($line[0] !== ' ') {
            $key = $first;
            $skip = !$present;
            if (!$skip) $groups[$key] = [$label, []];
        } elseif (!$skip && $present) {
            $groups[$key][1][] = [$first, $label];
        }
    }
    return $groups;
}

// The group a page belongs to: [key, label, items], or null for the dashboard and unlisted pages.
function asrplus_menu_group_of(string $page): ?array {
    foreach (asrplus_menu_groups() as $key => [$label, $items]) {
        foreach ($items as [$href]) if (strtok($href, '#') === $page) return [$key, $label, $items];
    }
    return null;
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
        . '<div id="menu-panel" class="menu-panel" role="menu" hidden>';
    foreach (ASRPLUS_MENU_TOP as [$href, $label, $needs]) {
        if ($needs !== '' && !is_file(__DIR__ . '/' . $needs)) continue;
        $html .= $row($href, $label, $page === $href ? ' aria-current="page"' : '');
    }
    $themes = '';
    foreach (asrplus_menu_themes() as $value => $themeLabel) {
        $themes .= '<button class="menu-row" type="button" role="menuitemradio" aria-checked="false" data-theme-choice="' . $value . '">' . $e($themeLabel) . '</button>';
    }
    $preferences = $page === ''
        ? '<button id="preferences-menu" class="menu-row" type="button" role="menuitem" aria-haspopup="dialog">Preferences</button>'
        : $row('#preferences', 'Preferences');
    foreach (asrplus_menu_groups() as $key => [$label, $items]) {
        $open = false;
        $sub = '';
        foreach ($items as [$href, $itemLabel]) {
            $path = strtok($href, '#');
            if ($path === $page) $open = true;
            $sub .= $row($href, $itemLabel, ' data-menu-page="' . $e($path) . '"' . ($href === $page ? ' aria-current="page"' : ''));
        }
        if ($key === 'look') { // Theme (five choices), then Logo & name, then Preferences
            $sub = '<div class="menu-caption" role="presentation">Theme</div>' . $themes . $sub . $preferences;
        }
        $html .= '<div class="menu-group">'
            . '<button class="menu-row menu-group-toggle" type="button" aria-expanded="' . ($open ? 'true' : 'false') . '" aria-controls="menu-group-' . $key . '">'
            . '<span>' . $e($label) . '</span><span class="menu-chevron" aria-hidden="true"></span></button>'
            . '<div id="menu-group-' . $key . '" class="menu-sub" role="group" aria-label="' . $e($label) . '"' . ($open ? '' : ' hidden') . '>' . $sub . '</div></div>';
    }
    return $html
        . '<div class="menu-divider" role="separator"></div>'
        . '<a class="menu-row" role="menuitem" href="/asr/">Open ASR</a>'
        . '</div></nav>';
}

// The header logo: the network's own (Logo & name page) when that is on,
// otherwise ASR's. $base: path from the page to the dashboard; $alt for
// ASR's logo, $customAlt (default: the same) for the network's.
function asrplus_logo_img(string $base, string $alt, ?string $customAlt = null): string {
    $brand = asrplus_branding();
    $logo = $brand['logo'] ?? null;
    if ($logo === null) return '<img src="/asr/asr-logo-bright-r-tight.png" alt="' . asrplus_shell_escape($alt) . '">';
    return '<img class="custom-logo" src="' . asrplus_shell_escape($base . 'logo.php?v=' . substr($logo['sha256'], 0, 16))
        . '" width="' . $logo['width'] . '" height="' . $logo['height'] . '" alt="' . asrplus_shell_escape($customAlt ?? $alt) . '">';
}

// The header every page except the dashboard uses: logo back to the
// dashboard, "Network > Group" above the page's own name, the menu, a chip
// for each sibling page of the group, and an "On this page" row of the
// page's sections when the menu lists three or more of them.
function asrplus_page_header(string $page, string $network, string $title, string $about, bool $chips = true): string {
    $e = 'asrplus_shell_escape';
    $base = '../';
    $group = asrplus_menu_group_of($page);
    $groupLabel = $group[1] ?? '';
    $pageChips = [];
    $sectionChips = [];
    foreach ($group[2] ?? [] as [$href, $itemLabel]) {
        $path = (string) strtok($href, '#');
        if (!isset($pageChips[$path])) $pageChips[$path] = $itemLabel;
        if ($path === $page) $sectionChips[] = [$href, $itemLabel];
    }
    $chipHtml = '';
    if ($chips && count($pageChips) >= 2) {
        foreach ($pageChips as $path => $itemLabel) {
            $chipHtml .= '<a class="chip" data-menu-item data-menu-page="' . $e($path) . '" href="' . $e($base . $path) . '">' . $e($itemLabel) . '</a>';
        }
        $chipHtml = '<nav id="nav" class="chips" aria-label="' . $e($groupLabel) . ' pages">' . $chipHtml . '</nav>';
    }
    if ($chips && count($sectionChips) >= 3) {
        $sections = '';
        foreach ($sectionChips as [$href, $itemLabel]) {
            $sections .= '<a class="chip" data-menu-item data-menu-page="' . $e($page) . '" href="' . $e($base . $href) . '">' . $e($itemLabel) . '</a>';
        }
        $chipHtml .= '<nav id="nav-sections" class="chips chips-sections" aria-label="On this page"><span class="chips-label">On this page</span>' . $sections . '</nav>';
    }
    return '<header class="topbar page-header" data-page="' . $e($page) . '">'
        . '<a class="page-logo" href="' . $base . '">' . asrplus_logo_img($base, 'ASRPlus dashboard') . '</a>'
        . '<div class="page-title">'
        . '<div class="page-crumb">' . $e(asrplus_display_name($network)) . ($groupLabel !== '' ? ' <span aria-hidden="true">›</span> ' . $e($groupLabel) : '') . '</div>'
        . '<h1>' . $e($title) . '</h1>'
        . ($about !== '' ? '<p>' . $e($about) . '</p>' : '')
        . '</div>'
        . asrplus_menu($base, $page)
        . $chipHtml
        . '</header>';
}

// Cache-busting address for one of this package's files: $file is its path
// under web/, $base the path from the page to web/.
function asrplus_asset(string $base, string $file): string {
    $hash = substr(hash_file('sha256', __DIR__ . '/' . $file) ?: '', 0, 16);
    return asrplus_shell_escape($base . $file . '?v=' . $hash);
}

// Start of a settings page (Rules, Alerts & email, Updates): security
// headers, <head>, the shared header and, when the visitor may not use it,
// the sign-in notice. Returns true when the page's own content may follow.
function asrplus_settings_page_begin(string $page, string $title, string $about, string $adminNeeded, bool $allowUnsetup = false): bool {
    header('Content-Type: text/html; charset=UTF-8');
    header('Cache-Control: no-store, private');
    header('X-Content-Type-Options: nosniff');
    header('X-Frame-Options: SAMEORIGIN');
    header('Referrer-Policy: same-origin');
    header('X-Robots-Tag: noindex, nofollow');
    header("Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'");
    $allowed = asrplus_allowed();
    if (!$allowed) http_response_code(403);
    $network = $allowed ? asrplus_network() : ['state' => 'blocked'];
    $ok = $allowed && ($network['state'] === 'ok' || ($allowUnsetup && $network['state'] === 'missing'));
    $name = $network['state'] === 'ok' ? asrplus_display_name((string) $network['name']) : 'ASRPlus';
    $e = 'asrplus_shell_escape';
    echo '<!doctype html>', "\n", '<html lang="en">', "\n<head>\n",
        '  <meta charset="utf-8">', "\n",
        '  <meta name="viewport" content="width=device-width,initial-scale=1">', "\n",
        '  <meta name="robots" content="noindex,nofollow">', "\n",
        '  <title>', $e($name . ' ' . $title), "</title>\n",
        '  <link rel="icon" type="image/png" href="/asr/favicon-bolt-r-c.png">', "\n";
    foreach (['reports/reports.css', 'updates/updates.css', 'shell.css'] as $css) {
        echo '  <link rel="stylesheet" href="', asrplus_asset('../', $css), '">', "\n";
    }
    echo '  <script src="', asrplus_asset('../', 'shell.js'), '"></script>', "\n</head>\n",
        '<body class="asrp-page">', "\n", asrplus_page_header($page, $name, $title, $about), "\n<main>\n";
    if (!$ok) {
        $message = asrplus_signed_in() ? $adminNeeded : 'Sign in to ASR with an administrator account, then come back to this page.';
        echo '  <section class="panel" role="status">', "\n    <h2>Sign in needed</h2>\n",
            '    <p>', $e($message), "</p>\n", '    <p><a href="/asr/">Open ASR</a></p>', "\n  </section>\n";
    } else {
        echo '  <div id="notice" role="status" aria-live="polite"></div>', "\n";
    }
    return $ok;
}

// End of a settings page; its script loads only when its content is there.
function asrplus_settings_page_end(string $page, string $script, bool $ok): void {
    if ($ok) echo '  <script src="', asrplus_asset('../', $page . $script), '"></script>', "\n";
    echo "</main>\n</body>\n</html>\n";
}
