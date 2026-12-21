#!/usr/bin/env python3
"""Read-only drift regression cases for #132."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location("asr_version_drift", Path(__file__).with_name("asr-version-drift.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    master, web = root / "release", root / "installed"
    (master / "server").mkdir(parents=True)
    (master / "web/assets").mkdir(parents=True)
    (web / "assets").mkdir(parents=True)
    (master / "package.json").write_text(json.dumps({"version": "1.0.0-beta.8.4"}))
    api = "<?php const ASR_VERSION = '1.0.0-beta.8.4';"
    (master / "server/asr-api.php").write_text(api)
    (web / "asr-api.php").write_text(api)
    (web / "index.html").write_text('<script src="/assets/index.js"></script><link href="/assets/index.css">')
    for name in ("index.js", "index.css"):
        (master / "web/assets" / name).write_text("correct")
        (web / "assets" / name).write_text("correct")
    assert module.audit(master, web)["ok"]
    (web / "assets/index.js").write_text("stale!!")
    result = module.audit(master, web)
    assert not result["ok"] and any(not x["ok"] and x["name"] == "asset-content" for x in result["checks"])
    (web / "assets/index.js").write_text("correct")
    (web / "asr-api.php").write_text("<?php const ASR_VERSION = '1.0.0-beta.8.3';")
    assert not module.audit(master, web)["ok"]
    (web / "asr-api.php").write_text(api)
    (web / "assets/index.css").unlink()
    assert not module.audit(master, web)["ok"]
    assert (master / "web/assets/index.css").read_text() == "correct"
import subprocess
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    master, web = root / "release", root / "installed"
    (master / "server").mkdir(parents=True); (master / "web/assets").mkdir(parents=True); (web / "assets").mkdir(parents=True)
    (master / "package.json").write_text(json.dumps({"version": "1.0.0-beta.8.4"}))
    api = "<?php const ASR_VERSION = '1.0.0-beta.8.4';"
    (master / "server/asr-api.php").write_text(api); (web / "asr-api.php").write_text(api)
    (web / "index.html").write_text('<script src="/assets/index.js"></script>')
    (master / "web/assets/index.js").write_text("x"); (web / "assets/index.js").write_text("x")
    def enabled(cmd, **kw):
        assert cmd[:2] == ["systemctl", "is-enabled"], cmd
        return subprocess.CompletedProcess(cmd, 0, "enabled\n", "")
    result = module.audit(master, web, enabled)
    assert result["ok"] and sum(c["name"] == "runtime-timer" for c in result["checks"]) == len(module.ASR_TIMERS)
    def one_missing(cmd, **kw):
        if cmd[2] == "allscan-reimagined-post-reboot-health.timer":
            return subprocess.CompletedProcess(cmd, 1, "not-found\n", "")
        return enabled(cmd, **kw)
    result = module.audit(master, web, one_missing)
    bad = [c for c in result["checks"] if not c["ok"]]
    assert not result["ok"] and len(bad) == 1 and "not-found" in bad[0]["detail"] and bad[0]["action"]
    assert module.audit(master, web)["ok"], "timer checks are optional (runner=None)"
    target = root / "run" / "version-drift.json"
    module.write_report(result, target)
    assert json.loads(target.read_text())["ok"] is False and oct(target.stat().st_mode & 0o777) == "0o644"
# Installed release layout: no package.json, assets under a base path.
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    master, web = root / "release", root / "installed"
    (master / "server").mkdir(parents=True); (master / "web/assets").mkdir(parents=True); (web / "assets").mkdir(parents=True)
    api = "<?php\nconst ASR_VERSION = '1.0.0-beta.8.8.1';\nconst ASR_VERSION_LABEL = 'v1.0.0 Beta 8.8.1';"
    (master / "server/asr-api.php").write_text(api); (web / "asr-api.php").write_text(api)
    (web / "index.html").write_text('<script src="/asr/assets/index-A.js"></script><link href="/asr/assets/index-B.css">')
    for n in ("index-A.js", "index-B.css"):
        (master / "web/assets" / n).write_text(n); (web / "assets" / n).write_text(n)
    result = module.audit(master, web)
    assert result["ok"], [c for c in result["checks"] if not c["ok"]]
    assert sum(c["name"] == "asset-content" for c in result["checks"]) == 2
    (web / "assets/index-B.css").write_text("old")
    assert not module.audit(master, web)["ok"], "stale asset under base path must be detected"
    (web / "index.html").write_text('<script src="/asr/../etc/passwd/assets/x.js"></script>')
    assert all(".." not in c.get("detail", "") or not c["ok"] for c in module.audit(master, web)["checks"])
print("ASR read-only version drift self-test: PASS")

# Offline approval safety tests. Never touches the installed configuration.
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("drift", HERE / "asr-version-drift.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
actor = "a" * 64
other = "b" * 64

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    config = root / "config"
    config.mkdir(mode=0o750)
    state = root / "review"
    file = config / "config.json"
    baseline = config / "health-config.sha256"
    value = {"node": "641893", "requireLogin": True, "password": "SECRET_NEVER_RETURN",
             "bridges": [{"id": "dmr", "mode": "dmr", "node": "1001", "backendMode": "managed",
                          "token": "SECRET_NEVER_RETURN"}]}
    raw = json.dumps(value).encode()
    file.write_bytes(raw)
    def call(verb, data, now=1000):
        return module.review_settings(config, state, HERE / "asr-config-export.py", verb, data, now=now, uid=os.getuid())
    def preview():
        return call("preview", {"session": actor})
    def approve(ticket, session=actor, confirm=True, now=1001):
        return call("approve", {"session": session, "ticket": ticket, "confirm": confirm}, now)
    def fails(fn):
        try:
            fn()
        except (ValueError, OSError):
            return
        raise AssertionError("unsafe approval succeeded")
    first = preview()
    assert first["firstApproval"] and not baseline.exists()
    assert first["node"] == "641893" and first["bridges"][0]["node"] == "1001"
    assert "SECRET_NEVER_RETURN" not in json.dumps(first) and hashlib.sha256(raw).hexdigest() not in json.dumps(first)
    fails(lambda: approve(first["ticket"], confirm=False))
    fails(lambda: approve(first["ticket"], session=other))
    fails(lambda: approve(first["ticket"], now=1601))
    file.write_bytes(raw + b" ")
    fails(lambda: approve(first["ticket"]))
    assert not baseline.exists()
    file.write_bytes(raw)
    second = preview()
    fails(lambda: approve(first["ticket"]))
    assert approve(second["ticket"])["approved"]
    assert baseline.read_text().strip() == hashlib.sha256(raw).hexdigest()
    assert baseline.stat().st_mode & 0o777 == 0o600 and file.read_bytes() == raw
    fails(lambda: approve(second["ticket"]))
    assert preview() == {"ok": True, "alreadyApproved": True}
    file.write_bytes(raw + b" ")
    changed = preview()
    assert not changed["firstApproval"]
    prior = baseline.read_bytes()
    baseline.write_text("f" * 64)
    fails(lambda: approve(changed["ticket"]))
    baseline.write_bytes(prior)
    new = preview()
    assert approve(new["ticket"])["approved"]
    assert file.read_bytes() == raw + b" "
    baseline.unlink()
    baseline.symlink_to(file)
    fails(preview)
    baseline.unlink()
    file.write_text('{"node":"641893","node":"641894"}')
    fails(preview)
    file.write_text('{"node":"641893","bridges":[{"id":"x","node":"641893"}]}')
    fails(preview)
    assert not baseline.exists()
print("Health settings review: PASS (approval, expiry, identity, changed bytes, prior approval, replay, redaction, symlink, invalid config)")

# A normal PHP Settings save replaces the file as the web user. Do not
# classify that supported ownership as unsafe, or accept it for private records.
from types import SimpleNamespace
from unittest.mock import patch
import fcntl
with patch.object(module.grp, "getgrgid", return_value=SimpleNamespace(gr_name="www-data")), \
     patch.object(module.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=33, pw_gid=33)):
    directory = SimpleNamespace(st_uid=0, st_gid=33, st_mode=0o40775)
    assert module.trusted_config_owner(SimpleNamespace(st_uid=33, st_gid=33), directory)
    assert not module.trusted_config_owner(SimpleNamespace(st_uid=1234, st_gid=33), directory)
    assert not module.trusted_config_owner(SimpleNamespace(st_uid=33, st_gid=1234), directory)
    assert not module.trusted_config_owner(SimpleNamespace(st_uid=33, st_gid=33), SimpleNamespace(st_uid=33, st_gid=33, st_mode=0o40775))
    assert not module.trusted_config_owner(SimpleNamespace(st_uid=33, st_gid=33), SimpleNamespace(st_uid=0, st_gid=33, st_mode=0o40777))
with tempfile.TemporaryDirectory() as temp:
    config = Path(temp) / "settings"
    config.mkdir()
    file = config / "config.json"
    file.write_text('{"node":"641893","bridges":[]}')
    baseline = config / "health-config.sha256"
    fd = os.open(config, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        result = module.config_baseline_checks(file, baseline, os.getuid())[0]
        assert result["state"] == "settings-save-in-progress" and not result["ok"]
        assert not baseline.exists()
    finally:
        os.close(fd)
    if os.geteuid() == 0:
        try:
            account = module.pwd.getpwnam("www-data")
        except KeyError:
            account = None
        if account:
            os.chown(config, 0, account.pw_gid)
            config.chmod(0o775)
            os.chown(file, account.pw_uid, account.pw_gid)
            file.chmod(0o664)
            assert module.config_baseline_checks(file, baseline)[0]["state"] == "not-enrolled"
            state = Path(temp) / "review"
            def review(verb, payload):
                return module.review_settings(config, state, HERE / "asr-config-export.py", verb, payload)
            ticket = review("preview", {"session": actor})["ticket"]
            assert review("approve", {"session": actor, "ticket": ticket, "confirm": True})["approved"]
            assert baseline.stat().st_uid == 0 and baseline.stat().st_mode & 0o777 == 0o600
            assert file.stat().st_uid == account.pw_uid
            assert module.config_baseline_checks(file, baseline)[0]["ok"]
            os.chown(baseline, account.pw_uid, account.pw_gid)
            assert not module.config_baseline_checks(file, baseline)[0]["ok"]
            try:
                review("preview", {"session": actor})
            except ValueError:
                pass
            else:
                raise AssertionError("Web-owned approval record was accepted")
            print("Actual root/web-service ownership and private baseline: PASS")
print("Settings writer ownership and active-save lock: PASS")

# Verify the source and extracted package both retain exact, admin-only wiring.
root = HERE.parent
api = (root / "server/asr-api.php").read_text()
start = api.index("if (in_array($action, ['health-settings-preview', 'health-settings-approve'], true))")
route = api[start:api.index("if ($action === 'release-status')", start)]
for marker in ("asr_require_post();", "asr_require_admin();", "HTTP_ORIGIN", "HTTP_X_ASR_REQUESTED_WITH",
               "HTTP_AUTHORIZATION", "cpass", "confirm", "--review-preview", "--review-approve"):
    assert marker in route, marker
assert route.index("asr_require_admin();") < route.index("proc_open(")
policy = (root / "scripts/asr-reapply.sh").read_text()
for verb in ("--review-preview", "--review-approve"):
    line = "$WEB_GROUP ALL=(root) NOPASSWD: /usr/local/sbin/allscan-reimagined-version-drift " + verb
    assert line in policy.splitlines()
    assert policy.count(line) == 1
print("Health settings review API and least-privilege wiring: PASS")

# Approval re-runs the audit at once so the health item does not stay yellow
# until the 30-minute timer (Josh, 2026-12-19).
import io
import sys
calls = []
class Done:
    def __init__(self, code): self.returncode = code
def fake_run(cmd, **kw):
    calls.append(cmd); return Done(0)
assert module.refresh_report(fake_run) is True and calls[-1] == ["systemctl", "start", module.DRIFT_SERVICE]
assert module.refresh_report(lambda *a, **k: Done(1)) is False
def slow(*a, **k): raise subprocess.TimeoutExpired("systemctl", 10)
assert module.refresh_report(slow) is False
saved = (module.review_settings, os.geteuid, sys.stdin, sys.stdout)
try:
    for reply, expect in (({"ok": True, "approved": True}, True), ({"ok": True, "alreadyApproved": True}, True),
                          ({"ok": True, "ticket": "t"}, False)):
        calls.clear()
        module.review_settings = lambda *a, **k: dict(reply)
        os.geteuid = lambda: 0
        sys.stdin = io.TextIOWrapper(io.BytesIO(b'{"session": "x"}'))
        sys.stdout = io.StringIO()
        assert module.review_command("approve", fake_run) == 0
        out = json.loads(sys.stdout.getvalue())
        assert bool(calls) is expect and (out.get("refreshed") is True) is expect, out
finally:
    module.review_settings, os.geteuid, sys.stdin, sys.stdout = saved
print("Approval refreshes the drift report: PASS")
