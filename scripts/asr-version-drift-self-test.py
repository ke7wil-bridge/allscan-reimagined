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
