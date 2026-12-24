"""Issue #140: scoped layout transformation of a reviewed native/passkey menu.

No authorization, cron, logout, or update execution changes. Apply only to
reviewed input; reject unexpected markup rather than drop existing controls.
"""
import re


def organize_menu(source: str) -> str:
    navs = list(re.finditer(r'<nav class="system-access menu-wrap"[^>]*>.*?</nav>', source, re.S))
    if len(navs) != 1:
        raise ValueError('unexpected menu count')
    old = navs[0].group()
    def one(pattern):
        found = re.findall(pattern, old, re.S)
        if len(found) != 1:
            raise ValueError('unexpected menu structure: ' + pattern)
        return found[0]
    preferences = one(r'<button id="preferences-menu"[^>]*>Preferences</button>')
    favorites = one(r'<button id="favorites-toggle"[^>]*>[^<]*</button>')
    cron = one(r'<div id="cron-menu-controls"[^>]*>.*?</div>') if 'id="cron-menu-controls"' in old else ""
    reports = one(r'<a id="reports-portal"[^>]*>Reports Portal</a>')
    security = one(r'<a id="security-menu"[^>]*>Security</a>')
    group = preferences + favorites + cron + reports + security
    if old.count(group) != 1:
        raise ValueError('existing menu order or adjacent controls changed')
    admin = ('<details id="admin-menu" class="admin-menu"><summary>Admin</summary>'
             '<div class="admin-menu-items">' + preferences.replace('>Preferences</button>', '>Show Preferences</button>')
             + cron + reports + security
             + '<button id="update-manager-menu" type="button" aria-haspopup="dialog" hidden>Update Manager<span class="asrplus-update-dot" id="update-manager-indicator" hidden aria-hidden="true"></span></button></div></details>')
    new = old.replace(group, favorites + admin, 1)
    new, count = re.subn(r'(<button id="menu-toggle"[^>]*>.*?)(</button>)',r'\1<span id="update-menu-indicator" class="asrplus-update-dot" hidden aria-hidden="true"></span>\2',new,count=1,flags=re.S)
    if count!=1: raise ValueError('missing menu button')
    result=source[:navs[0].start()] + new + source[navs[0].end():]
    anchor='</header>'
    if anchor in result:
        result=result.replace(anchor,anchor+UPDATE_DIALOG,1)
    return result


UPDATE_DIALOG = '\n<dialog id="update-manager-dialog" class="ban-dialog asrplus-update-dialog um" aria-labelledby="update-manager-title"><div class="um-head"><h2 id="update-manager-title">Update Manager</h2><form method="dialog"><button class="um-close" type="submit" aria-label="Close Update Manager">Close</button></form></div><section id="um-bar" class="um-bar" data-tone="unknown" role="status" aria-live="polite"><strong id="um-headline">Reading hub status…</strong><span id="um-detail"></span><div class="um-progress" role="progressbar" aria-label="Install progress" aria-valuemin="0" aria-valuemax="100" hidden><div id="um-progress-fill"></div></div></section><p id="um-feedback" class="um-feedback" role="alert" hidden></p><div id="um-confirm" class="um-confirm" hidden><p id="um-confirm-text"></p><div class="um-actions"><button id="um-confirm-yes" type="button" class="um-main">Confirm</button><button id="um-confirm-no" type="button">Back</button></div></div><div class="um-actions"><button id="um-primary" type="button" class="um-main" hidden></button><button id="um-secondary" type="button" hidden></button><button id="update-check-button" type="button">Check for updates</button></div><ul id="update-manager-nodes" class="um-hubs" aria-label="Hubs"></ul></dialog>\n'

ADMIN_CSS = '''\n/* #140: disclosure preserves existing menu handlers and header geometry. */
.menu-panel .admin-menu { min-width: 0; }
.menu-panel .admin-menu > summary { background: var(--asrp-control-bg); color: var(--asrp-control-text); cursor: pointer; list-style: none; padding: 7px 9px; font-size: 13px; line-height: 1.2; font-weight: 750; border: 1px solid var(--asrp-control-border); border-radius: 6px; }
.menu-panel .admin-menu > summary::-webkit-details-marker { display: none; }
.menu-panel .admin-menu > summary::after { content: '▸'; float: right; }
.menu-panel .admin-menu[open] > summary::after { content: '▾'; }
.menu-panel .admin-menu-items { display: grid; gap: 5px; padding: 5px 0 0 6px; }
.menu-panel .admin-menu:not([open]) > .admin-menu-items { display: none; }
#menu-toggle, #update-manager-menu { position: relative; }
.asrplus-update-dot { position: absolute; inset-block-start: 3px; inset-inline-end: 3px; width: 9px; height: 9px; border-radius: 50%; background: #ffbe42; border: 1px solid #835100; pointer-events: none; }
#menu-toggle .asrplus-update-dot { inset-inline-end: 14px; }
.asrplus-update-dot[hidden], #update-manager-menu[hidden], .menu-panel [hidden] { display: none!important; }
/* #263: Update Manager redesign. Status colors are fixed so they read the same in every theme. */
.asrplus-update-dialog { width: min(600px, calc(100vw - 24px)); max-height: 88dvh; overflow: auto; }
.um [hidden] { display: none !important; }
.um-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
.um-head h2 { margin: 0; }
.um-head form { margin: 0; }
.um-bar { display: grid; gap: 4px; padding: 12px 14px; border-radius: 8px; color: #f3f4f6; background: #374151; border-inline-start: 6px solid #9ca3af; }
.um-bar strong { font-size: 1.05em; line-height: 1.3; }
.um-bar span { font-size: .88em; line-height: 1.35; opacity: .95; }
.um-bar[data-tone="ok"] { background: #14432d; border-color: #34d399; }
.um-bar[data-tone="ready"] { background: #4a3408; border-color: #fbbf24; }
.um-bar[data-tone="busy"] { background: #17375e; border-color: #60a5fa; }
.um-bar[data-tone="warn"] { background: #5a3205; border-color: #fb923c; }
.um-bar[data-tone="bad"] { background: #5f1717; border-color: #f87171; }
.um-progress { height: 10px; margin-top: 6px; border-radius: 5px; background: rgba(255,255,255,.18); overflow: hidden; }
.um-progress > div { height: 100%; width: 3%; border-radius: 5px; background: #f3f4f6; transition: width .6s ease; }
.um-progress[data-indeterminate="1"] > div { width: 35%; animation: um-slide 1.2s ease-in-out infinite; }
@keyframes um-slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
@media (prefers-reduced-motion: reduce) { .um-progress[data-indeterminate="1"] > div { animation: none; width: 100%; opacity: .5; } }
.um-feedback { margin: 10px 0 0; padding: 9px 12px; border-radius: 6px; font-weight: 600; color: #e5e7eb; background: #1f2937; }
.um-feedback[data-tone="ok"] { color: #d1fae5; background: #064e3b; }
.um-feedback[data-tone="error"] { color: #fee2e2; background: #7f1d1d; }
.um-confirm { margin: 10px 0 0; padding: 12px; border-radius: 8px; border: 2px solid #fbbf24; }
.um-confirm p { margin: 0 0 10px; font-weight: 600; line-height: 1.4; }
.um-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.um-actions button, .um-close { min-height: 42px; padding: 8px 14px; font-weight: 700; border-radius: 6px; cursor: pointer; }
.um-actions button.um-main { background: #2563eb; color: #fff; border: 1px solid #1d4ed8; }
.um-confirm .um-actions button.um-main { background: #d97706; border-color: #b45309; }
.um button[disabled] { opacity: .55; cursor: not-allowed; }
.um button[aria-busy="true"] { cursor: progress; opacity: .8; }
.um button[aria-busy="true"]::before { content: ''; display: inline-block; width: .8em; height: .8em; margin-inline-end: .45em; vertical-align: -1px; border: 2px solid currentColor; border-right-color: transparent; border-radius: 50%; animation: um-spin .8s linear infinite; }
@keyframes um-spin { to { transform: rotate(360deg); } }
.um-hubs { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
.um-hub { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 8px 10px; border: 1px solid var(--asrp-control-border); border-radius: 6px; border-inline-start: 5px solid #6b7280; }
.um-hub-name { display: flex; align-items: center; gap: 8px; }
.um-hub-name input { width: 20px; height: 20px; margin: 0; }
.um-dot { width: 10px; height: 10px; border-radius: 50%; background: #6b7280; flex: none; }
.um-hub-status { font-size: .9em; overflow-wrap: anywhere; }
.um-hub[data-tone="ok"] { border-inline-start-color: #34d399; } .um-hub[data-tone="ok"] .um-dot { background: #34d399; }
.um-hub[data-tone="ready"] { border-inline-start-color: #fbbf24; } .um-hub[data-tone="ready"] .um-dot { background: #fbbf24; }
.um-hub[data-tone="busy"] { border-inline-start-color: #60a5fa; } .um-hub[data-tone="busy"] .um-dot { background: #60a5fa; }
.um-hub[data-tone="bad"] { border-inline-start-color: #f87171; } .um-hub[data-tone="bad"] .um-dot { background: #f87171; }
@media (max-width: 760px) { .menu-panel .admin-menu > summary { min-height: 44px; display: flex; align-items: center; justify-content: space-between; } }
'''


def organize_css(source: str) -> str:
    if '/* #140: disclosure' in source:
        raise ValueError('menu CSS already applied')
    return source + ADMIN_CSS
