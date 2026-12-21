#!/usr/bin/env python3
"""Static guards for EchoLink setup wiring (#160): API auth, secret handling,
sudoers scope, packaging and the admin-only UI entry point."""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(rel: str) -> str:
    return (ROOT / rel).read_text()


def block(text: str, start: str) -> str:
    i = text.index(start)
    j = text.find("\nif ($action === '", i + len(start))
    return text[i:j if j != -1 else len(text)]


api = read("asr-api.php")
assert api == read("server/asr-api.php"), "server/asr-api.php must match asr-api.php"

status = block(api, "if ($action === 'echolink-setup') {")
assert "asr_require_admin();" in status, "status is admin-only (it shows name/email)"
assert "['status', 'diagnose']" in status

control = block(api, "if ($action === 'echolink-control') {")
for guard in ("asr_require_post();", "asr_require_same_origin();", "asr_require_admin();",
              "!== 'echolink-control') asr_error('Invalid EchoLink request.', 403);"):
    assert guard in control, guard
assert control.index("asr_require_admin();") < control.index("asr_echolink_setup_command("), "auth before helper"

helper_fn = api[api.index("function asr_echolink_setup_command("):api.index("function asr_echolink_setup_request(")]
assert "proc_open($argv" in helper_fn and "fwrite($pipes[0]" in helper_fn, "request goes to helper on stdin"
assert "exec(" not in helper_fn and "shell_exec" not in helper_fn and "escapeshellarg" not in helper_fn
argv_lines = [line for line in helper_fn.splitlines() if "$argv" in line]
assert not any("request" in line or "pwd" in line for line in argv_lines), "no request data in argv"
assert "error_log" not in helper_fn and "file_put_contents" not in helper_fn, "nothing logged"
# Docker installs relay through the host-service client: no sudo, socket required.
assert "$container = is_file('/.dockerenv');" in helper_fn, "Docker install detected"
assert "@filetype('/run/allscan-reimagined-host/bridge-setup.sock') !== 'socket'" in helper_fn, "host service required on Docker"
assert "$argv = $container ? [ASR_ECHOLINK_SETUP_HELPER, $verb] : ['sudo', '-n', ASR_ECHOLINK_SETUP_HELPER, $verb];" in helper_fn, \
    "native path keeps sudo; Docker path never uses sudo"
assert "requires a native ASL3 installation" not in helper_fn, "Docker installs no longer refused"
layered = read("docker/layered-reapply.sh")
helpers = layered[layered.index("for control_helper in"):layered.index("done", layered.index("for control_helper in"))]
assert "allscan-reimagined-echolink-setup" in helpers, "Docker web tier gets the host-service client"
host_install = read("scripts/asr-container-host-install.py")
assert '"asr-echolink-setup.py",' in host_install, "host installer ships the EchoLink helper"
dialog = read("src/components/EchoLinkSetupDialog.tsx")
assert "status?.config.origin === 'hand-made'" in dialog, "hand-made setup needs confirm in the UI"

request_fn = api[api.index("function asr_echolink_setup_request("):]
request_fn = request_fn[:request_fn.index("\n}\n") + 3]
assert "'gain' => ['node', 'rx', 'tx']" in request_fn, "gain request allow-list"
assert "is_scalar($value)" in request_fn, "nested values rejected"
assert "error_log" not in request_fn

reapply = read("scripts/asr-reapply.sh")
assert 'scripts/asr-echolink-setup.py" /usr/local/sbin/allscan-reimagined-echolink-setup' in reapply
rules = re.findall(r"^\$WEB_GROUP ALL=\(root\) NOPASSWD: /usr/local/sbin/allscan-reimagined-echolink-setup (.*)$", reapply, re.M)
assert sorted(rules) == sorted(["status", "diagnose"] + [f"{v} --actor [A-Za-z0-9_.@+-]*" for v in
                                                      ("apply", "gain", "enable", "disable", "rollback")]), rules
assert not any("*" in r.split("--actor")[0] for r in rules), "no wildcard verbs in sudoers"

# Execute the actual capability-selection and sudoers generation fragments
# against synthetic release trees. Stub only host filesystem operations.
selection = reapply[reapply.index('echolink_setup_supported=0'):reapply.index('[ -f "$MASTER_DIR/scripts/asr-zello-session-patch.py" ]')]
grants = reapply[reapply.index('echolink_setup_sudoers=""'):reapply.index('cat > /etc/sudoers.d/allscan-reimagined <<EOF')]
with tempfile.TemporaryDirectory(prefix="asr-echolink-rollback-") as directory:
    root = Path(directory)
    (root / "scripts").mkdir()
    (root / "server").mkdir()
    api_fixture = root / "server/asr-api.php"
    helper_fixture = root / "scripts/asr-echolink-setup.py"
    for has_helper, needs_helper, rollback, expected in (
        (True, True, False, "install"),
        (True, True, True, "install"),
        (False, False, True, "retire"),
        (False, True, True, "fail"),
        (False, False, False, "fail"),
    ):
        api_fixture.write_text("ASR_ECHOLINK_SETUP_HELPER" if needs_helper else "legacy API")
        if has_helper:
            helper_fixture.write_text("fixture")
        else:
            helper_fixture.unlink(missing_ok=True)
        shell = 'set -Eeuo pipefail\nMASTER_DIR="$1"; ROLLBACK_MODE="$2"; WEB_GROUP=www-data\ninstall(){ echo install; }\nrm(){ echo retire; }\n' + selection + grants + '\nprintf "%s\\n" "$echolink_setup_sudoers"\n'
        result = subprocess.run(["bash", "-c", shell, "fixture", str(root), str(int(rollback))], capture_output=True, text=True, timeout=5)
        if expected == "fail":
            assert result.returncode != 0 and not result.stdout, result
        else:
            assert result.returncode == 0 and result.stdout.splitlines()[0] == expected, result
            assert result.stdout.count("NOPASSWD:") == (7 if expected == "install" else 0), result
    # Later scheduled reapply runs on a rolled-back release (no ROLLBACK_MODE).
    restored = root / "releases/1.0.0-beta.8.9.1.rollback-20261216-001220"
    (restored / "server").mkdir(parents=True)
    (restored / "scripts").mkdir()
    (restored / "server/asr-api.php").write_text("legacy API")
    shell = 'set -Eeuo pipefail\nMASTER_DIR="$1"; ROLLBACK_MODE=0; WEB_GROUP=www-data\ninstall(){ echo install; }\nrm(){ echo retire; }\n' + selection
    result = subprocess.run(["bash", "-c", shell, "fixture", str(restored)], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0 and result.stdout.strip() == "retire", result
assert reapply.count('$echolink_setup_sudoers\n') == 1

integrity = read("scripts/asr-integrity-check.sh")
assert "allscan-reimagined-echolink-setup status" in integrity

release = read("build-release.sh")
for needle in ('scripts/asr-echolink-setup.py "$STAGE/payload/scripts/asr-echolink-setup.py"',
               'python3 "$ROOT/scripts/asr-echolink-setup-self-test.py"',
               'python3 "$STAGE/payload/scripts/asr-echolink-setup-self-test.py"',
               '"asr-echolink-setup.py").is_file()'):
    assert needle in release, needle

helper = read("scripts/asr-echolink-setup.py")
assert not re.search(r"print\([^)]*pwd", helper), "helper never prints pwd"
assert "SECRET_KEYS" in helper and "confirmDisrupt" in helper

app = read("src/App.tsx")
# EchoLink Setup opens from Settings > Bridges (?echolink=setup), admins only,
# and is not a main-menu item.
assert "EchoLink Setup</button>" not in app, "EchoLink Setup is not in the main menu"
assert "if (echoLinkParamHandled.current || !authStatus.isAdmin) return" in app, "settings link is admin-only"
assert "params.get('echolink') !== 'setup'" in app
settings_js = read("public/js/asr-settings-modern.js")
assert "base + '/?echolink=setup'" in settings_js and 'data-settings-section="bridge-diagnostics"' in settings_js, "Settings > Bridges links to EchoLink Setup"
assert "{echoLinkSetupOpen && authStatus.isAdmin ? <SectionErrorBoundary section=\"EchoLink Setup\" onClose={() => setEchoLinkSetupOpen(false)}><EchoLinkSetupDialog" in app

dialog = read("src/components/EchoLinkSetupDialog.tsx")
lib = read("src/lib/echolinkSetup.ts")
assert 'type="password"' in dialog and 'autoComplete="new-password"' in dialog
assert "console." not in dialog and "console." not in lib, "no console logging of form data"
assert "localStorage" not in dialog and "sessionStorage" not in dialog, "password never persisted in browser"
assert "setPassword('')" in dialog, "password cleared after save"
assert "confirmDisrupt: true" in dialog, "disruptive changes are confirmed"
assert "'Content-Type': 'application/json'" in lib and "method: 'POST'" in lib
assert "EchoLink → AllStar" in dialog and "AllStar → EchoLink" in dialog, "RX/TX labelled by direction"
# Regression: a new onClose each dashboard render re-ran the focus effect and
# jumped the dialog back to the top on every value change.
assert "onCloseRef.current()" in dialog and "if (returnFocus?.isConnected) returnFocus.focus() }\n  }, [])" in dialog, "focus effect runs once"
assert 'role="dialog"' in dialog and 'aria-modal="true"' in dialog and "Escape" in dialog

# Two save buttons must not look alike: the Station one is named for what it
# saves, and the gain section says it saves separately.
assert "'Save station details'" in dialog and "'Save settings'" not in dialog, "station save button is named"
assert ">Save gain</button>" in dialog and "Save gain button below" in dialog, "gain save is explained"

print("EchoLink UI/API wiring self-test: PASS")
