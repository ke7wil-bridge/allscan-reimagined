#!/usr/bin/env python3
"""Guard against rendering protected dashboard before auth resolution (#111),
plus the pre-release UX audit gate (2026-12-16 audit, #589-#605)."""
from pathlib import Path

source = (Path(__file__).resolve().parents[1] / 'src/App.tsx').read_text()
assert 'const [authChecked, setAuthChecked] = useState(false)' in source
assert 'setAuthChecked(true)' in source
assert 'setAuthChecked(false)' in source
assert 'window.setTimeout(() => void refreshAuthStatus(), consecutiveFailures === 1 ? 1000 : 10000)' in source
assert 'if (cancelled || inFlight) return' in source
assert "window.addEventListener('online', refreshAuthStatus)" in source
assert "document.addEventListener('visibilitychange', onVisibilityChange)" in source
assert 'inFlight = false' in source
api = (Path(__file__).resolve().parents[1] / 'src/lib/allscanLive.ts').read_text()
auth = api.split('export async function fetchAuthStatus()', 1)[1].split('export type TgifUserStatus', 1)[0]
assert 'AbortSignal.timeout(10000)' in auth
assert 'payload?.ok !== true' in auth
assert 'typeof value !== \'boolean\'' in auth
assert 'consecutiveFailures = 0' in source
assert 'requestSequence' not in source.split('const refreshAuthStatus = async () => {', 1)[1].split('const onVisibilityChange', 1)[0]
assert 'if (!authChecked || !authStatus.canRead)' in source
assert 'role="status" aria-live="polite" aria-busy="true"' in source
assert 'Verifying dashboard access…' in source
assert 'Redirecting to login…' in source
assert source.index('if (!authChecked || !authStatus.canRead)') < source.rindex('return (\n    <div className="allscan-app')
assert "window.location.assign(asrPath('user/'))" in source
print('ASR dashboard authentication gate contract: PASS')

# ---------------------------------------------------------------------------
# Pre-release UX audit gate (2026-12-16 audit, issues #589-#605).
# Mechanical findings that must never come back. Each failure names the rule.
# ---------------------------------------------------------------------------
import re
import json
import subprocess

root = Path(__file__).resolve().parents[1]
ux_errors = []

# 1. Only Restart Asterisk asks first (#589). Disconnect, Kick and Drop run on
# one click, and Ban runs as soon as a duration is picked, with no extra
# confirmation (Josh, 2026-12-18; supersedes the #593 confirmations).
assert 'function confirmDestructive(message: string) {\n  return window.confirm(message)\n}' in source
restart_at = source.index('const restartAsterisk = () => {')
restart_handler = source[restart_at:source.index('restartAsteriskCommand(config.node)', restart_at)]
if 'confirmDestructive(' not in restart_handler:
    ux_errors.append('Restart Asterisk must ask first (#589)')
confirm_calls = [m.start() for m in re.finditer(r'confirmDestructive\(', source)
                 if not source[max(0, m.start() - 9):m.start()].endswith('function ')]
if len(confirm_calls) != 1:
    ux_errors.append(f'confirmDestructive() must guard only Restart Asterisk; found {len(confirm_calls)} calls')
for banned in ('Disconnect ${row.node}?', 'Kick ${', 'Drop ${label', 'Ban ${callsign} (', 'Ban Zello user'):
    if banned in source:
        ux_errors.append(f'Unexpected confirmation text {banned!r}: Disconnect, Kick, Drop and Ban are immediate')
if 'submitParticipantBan(duration.value)' not in source:
    ux_errors.append('Ban dialog must apply the ban from the duration buttons in one click')
asrplus_js = (root / 'ops/asrplus/asrplus.js').read_text()
if 'window.confirm(' in asrplus_js:
    ux_errors.append('ASRPlus connect/disconnect must not ask for confirmation')

# 2. Favorites never show a blank or "," name (#600).
for api_path in ('asr-api.php', 'server/asr-api.php'):
    api_source = (root / api_path).read_text()
    if "if (!preg_match('/[A-Za-z0-9]/', $name)) $name = $node;" not in api_source \
            or "if (!preg_match('/[A-Za-z0-9]/', $prefix)) $prefix = $node;" not in api_source:
        ux_errors.append(f'{api_path}: blank Favorite names no longer fall back to the node number (#600)')
if "disabled={busy || !favoriteDescription.trim()}" not in source or 'if (!favoriteDescription.trim()) return' not in source:
    ux_errors.append('src/App.tsx: Favorite description editor accepts a blank name (#600)')

# 3. No hard-coded http:// links to outside sites in shipped UI (#603).
# Local addresses are allowed; node links are built at runtime and stay http.
# Scheme built from parts so scanners don't read the pattern itself as an insecure URL.
HTTP_LITERAL = re.compile('http' + r':' + r'//(?!localhost\b|127\.0\.0\.1\b|\[::1\])[A-Za-z0-9.-]+')
for folder in ('src', 'public', 'ops/asrplus'):
    for path in sorted((root / folder).rglob('*')):
        if path.suffix not in {'.ts', '.tsx', '.js', '.mjs', '.html', '.php', '.json'} or not path.is_file():
            continue
        for number, text in enumerate(path.read_text(errors='replace').splitlines(), 1):
            if HTTP_LITERAL.search(text):
                ux_errors.append(f'{path.relative_to(root)}:{number}: hard-coded http:// link; use https (#603)')

# 4. Legacy login cookies are Secure over HTTPS only (#598), in every compat layer.
secure_flag = "'secure'=>strtolower((string)($_SERVER['HTTPS'] ?? '')) === 'on'"
for model in sorted(root.glob('compat/*/include/UserModel.php')):
    body = model.read_text()
    writer = body[body.find('function setLoginCookies('):body.find('function logout(')]
    if secure_flag not in writer or "=== 'on' ? '; Secure' : ''" not in writer or "'secure'=>true" in writer:
        ux_errors.append(f'{model.relative_to(root)}: setLoginCookies must set Secure only over HTTPS (#598)')

# 5. Control POSTs need a matching Origin or ASR's request header (#597).
# Behavioural check against the real function, not a text match.
php = r'''
$s = file_get_contents($argv[1]);
foreach (['asr_request_host', 'asr_origin_host', 'asr_require_same_origin'] as $fn) {
    if (!preg_match('/^function ' . $fn . '\(.*?^}\n/ms', $s, $m)) { echo "missing $fn\n"; exit(2); }
    eval($m[0]);
}
function asr_error($message, $code = 400) { throw new RuntimeException((string) $code); }
function probe(array $server) { $_SERVER = $server + ['HTTP_HOST' => 'node.example']; try { asr_require_same_origin(); return 'ok'; } catch (RuntimeException $e) { return 'blocked'; } }
echo json_encode([
    'post_no_proof' => probe(['REQUEST_METHOD' => 'POST']),
    'post_origin' => probe(['REQUEST_METHOD' => 'POST', 'HTTP_ORIGIN' => 'http://node.example']),
    'post_header' => probe(['REQUEST_METHOD' => 'POST', 'HTTP_X_ASR_REQUESTED_WITH' => 'tool']),
    'post_cross' => probe(['REQUEST_METHOD' => 'POST', 'HTTP_ORIGIN' => 'https://attacker.example', 'HTTP_X_ASR_REQUESTED_WITH' => 'tool']),
    'get_plain' => probe(['REQUEST_METHOD' => 'GET']),
]);
'''
for api_path in ('asr-api.php', 'server/asr-api.php'):
    result = subprocess.run(['php', '-r', php, '--', str(root / api_path)], capture_output=True, text=True)
    expected = {'post_no_proof': 'blocked', 'post_origin': 'ok', 'post_header': 'ok', 'post_cross': 'blocked', 'get_plain': 'ok'}
    try:
        observed = json.loads(result.stdout)
    except ValueError:
        observed = result.stdout.strip() or result.stderr.strip()
    if observed != expected:
        ux_errors.append(f'{api_path}: control POST origin rule broken (#597): {observed}')

# 6. A render error is contained to one section, not a blank page (#590).
boundary = (root / 'src/components/SectionErrorBoundary.tsx').read_text()
main = (root / 'src/main.tsx').read_text()
if 'static getDerivedStateFromError()' not in boundary or 'role="alert"' not in boundary:
    ux_errors.append('src/components/SectionErrorBoundary.tsx: error boundary fallback missing (#590)')
if '<SectionErrorBoundary section="The dashboard">\n      <RuntimeBootstrap />' not in main:
    ux_errors.append('src/main.tsx: dashboard root is not inside SectionErrorBoundary (#590)')
for dialog in ('SystemHealthPanel', 'UpdateAsrDialog', 'AllStarBubbleDialog', 'SupportFeedbackDialog',
               'SupportAsrDialog', 'EchoLinkSetupDialog', 'PasskeyManagerDialog'):
    if not re.search(r'<SectionErrorBoundary section="[^"]+" onClose=\{[^}]+\}><' + dialog + r'\b', source):
        ux_errors.append(f'src/App.tsx: {dialog} is not wrapped in SectionErrorBoundary (#590)')

if ux_errors:
    print('FAIL: pre-release UX audit gate')
    for error in ux_errors:
        print(' - ' + error)
    raise SystemExit(1)
print('Pre-release UX audit gate: PASS')
