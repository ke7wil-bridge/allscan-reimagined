#!/usr/bin/env python3
"""Regression checks for the native ASR Global Ban policy store (#177)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORE = "/var/lib/allscan-reimagined/admin"


def load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


with tempfile.TemporaryDirectory() as temporary:
    os.environ["ASR_GLOBAL_BAN_ROOT"] = temporary
    try:
        # Every policy consumer resolves the same store and list name.
        for index, relative in enumerate(("scripts/asr-global-ban.py", "scripts/asr-asl-ban.py",
                                          "scripts/asr-standalone-admin.py")):
            module = load(f"asr_global_ban_storage_{index}", relative)
            assert str(module.GLOBAL_BAN_ROOT) == temporary, f"{relative} ignored the policy store root"
        ban = sys.modules["asr_global_ban_storage_0"]
        assert ban.BLACKLIST == str(Path(temporary) / "global-bans.list")
        assert sys.modules["asr_global_ban_storage_1"].GLOBAL == Path(temporary) / "global-bans.list"
        assert sys.modules["asr_global_ban_storage_2"].BLACKLIST == Path(temporary) / "global-bans.list"
        ban.write_rules(["KE7WIL", "N0*", "KE7WIL"])
        assert ban.read_rules() == ["KE7WIL", "N0*"]
        assert (Path(temporary) / "global-bans.list").read_text().startswith("# Managed by AllScan Reimagined Global Ban\n")
        timed = ban.set_ban_expiration({}, "KE7WIL", "1h", now=1000)
        ban.write_timed_bans(timed)
        assert ban.read_timed_bans() == {"KE7WIL": {"createdAt": 1000, "expiresAt": 4600}}
        try:
            ban.assert_ban_allowed("RFCKRD0")
            raise AssertionError("protected service identity was bannable")
        except ValueError:
            pass
        # The local node, bridge nodes and Net node 1999 are never bannable,
        # directly or through a covering prefix rule.
        config = Path(temporary) / "config.json"
        config.write_text(json.dumps({"node": "674982", "callsign": "KN4EWT",
                                      "bridges": [{"id": "dmr", "node": "1001"}, {"id": "zello", "node": "1006"}]}))
        ban.CONFIG = str(config)
        for rule in ("674982", "6749*", "1001", "1006", "1999", "1*", "KN4EWT", "KN4E*"):
            try:
                ban.assert_ban_allowed(rule)
                raise AssertionError(f"protected infrastructure identity was bannable: {rule}")
            except ValueError:
                pass
        for rule in ("N0ASRT", "674983", "2*"):
            ban.assert_ban_allowed(rule)
        # Linked ban uses one canonical radio policy, never an inferred call.
        proxy = load("asr_linked_zello_proxy", "scripts/asr-zello-channel-proxy.py")
        beacon = load("asr_linked_beacon", "scripts/asr-beacon-global-ban.py")
        ban.write_rules([])
        token = ban.ZELLO_KICK_TOKEN_PREFIX + b"JOSH_N0QA".hex().upper()
        linked = ban.confirmed_zello_alias({}, token, "N0QA")
        ban.write_rules(["N0QA"], linked)
        assert ban.read_rules() == ["N0QA"] and ban.read_zello_aliases() == {"JOSH_N0QA": "N0QA"}
        p = proxy.Policy(Path(temporary))
        p.refresh()
        assert p.valid and p.blocked("Josh_N0QA") and p.blocked("N0QA") and not p.blocked("OTHER_N0QA")
        actual = {"N0EXT"}
        def vendor(args):
            if args[0] == "ban": actual.add(args[1])
            if args[0] == "unban": actual.discard(args[1])
            return {"ok": True, "banned": sorted(actual)}
        def sync():
            return beacon.reconcile(Path(temporary)/"beacon-owned.json", "fixture-room", ban.read_rules(), set(), vendor, lambda:None)
        assert sync()["verified"] and actual == {"N0QA", "N0EXT"}
        for bad in ("KN4EWT", "NOT_A_CALL", "N0OTHER"):
            try: ban.confirmed_zello_alias(linked, token, bad)
            except ValueError: pass
            else: raise AssertionError("unsafe/conflicting link accepted")
        ban.write_rules(["N0QA", "N0OTHER"])
        assert ban.read_zello_aliases() == linked
        ban.write_rules(["N0OTHER"])
        p.refresh()
        assert not p.blocked("JOSH_N0QA") and not p.blocked("N0QA") and p.blocked("N0OTHER")
        assert ban.read_zello_aliases() == {} and sync()["verified"] and actual == {"N0EXT", "N0OTHER"}
        ban.AUDIT_LOG = str(Path(temporary)/"audit.jsonl")
        ban.write_rules(["N0QA"], linked)
        rules, timed, expired = ban.expire_timed_bans(["N0QA"], {"N0QA":{"createdAt":1,"expiresAt":2}})
        p.refresh()
        assert rules == [] and expired == ["N0QA"] and not p.blocked("JOSH_N0QA") and ban.read_zello_aliases() == {}
        assert sync()["verified"] and actual == {"N0EXT"}
        print("Confirmed Zello alias / Beacon canonical ban, unban and expiry PASS")
    finally:
        os.environ.pop("ASR_GLOBAL_BAN_ROOT", None)

udp_admin = (ROOT / "scripts/asr-native-udp-admin.py").read_text(encoding="utf-8")
assert f'"ASR_GLOBAL_POLICY_DIR", "{STORE}"' in udp_admin and 'POLICY_DIR / "global-bans.list"' in udp_admin
unit = (ROOT / "ops/native-udp-admin/allscan-reimagined-native-admin@.service").read_text(encoding="utf-8")
assert f"ReadOnlyPaths={STORE}" in unit and "urf" not in unit.lower()
# The runtime directory must survive a reboot clearing /run (#134 Kentucky deploy).
assert "RuntimeDirectory=asr-standalone-admin/%i" in unit and "ReadWritePaths=/run/asr-standalone-admin" not in unit

reapply = (ROOT / "scripts/asr-reapply.sh").read_text(encoding="utf-8")
assert 'GLOBAL_BAN_DIR="$DATA_DIR/admin"' in reapply
assert 'ln -sfn global-bans.list' not in reapply
assert 'L+ /run/' not in reapply or 'allscan-reimagined-global-ban.conf' not in reapply.split("L+ /run/",1)[1].splitlines()[0]
assert "/usr/local/sbin/allscan-reimagined-global-ban" in reapply
assert "allscan-reimagined-urf-admin " not in reapply
# Timed bans expire on a schedule, not only when the dashboard polls (#179).
assert "ExecStart=/usr/local/sbin/allscan-reimagined-global-ban expire --actor system" in reapply
assert "Description=Expire timed ASR Global Bans every minute\n[Timer]\nOnCalendar=minutely" in reapply
assert "systemctl enable allscan-reimagined-global-ban-expire.timer" in reapply
assert "systemctl restart allscan-reimagined-global-ban-expire.timer" in reapply
# An upgraded DMR admin adapter is restarted so its new manifest takes effect.
assert "*asr-dmr-standalone-admin-adapter.py*" in reapply and 'systemctl try-restart "$unit"' in reapply

docker_reapply = (ROOT / "docker/layered-reapply.sh").read_text(encoding="utf-8")
assert "install_helper asr-global-ban.py allscan-reimagined-global-ban" in docker_reapply
assert "GLOBAL_BAN_DIR=/var/lib/allscan-reimagined/admin" in docker_reapply

api = (ROOT / "asr-api.php").read_text(encoding="utf-8")
assert f"const ASR_GLOBAL_BAN_ROOT = '{STORE}';" in api
assert "ASR_GLOBAL_BAN_ROOT . '/global-bans.list'" in api
assert "urf-wil-config" not in api

zello = (ROOT / "scripts/asr-bridge-setup-zello-install.py").read_text(encoding="utf-8")
assert "- /var/lib/allscan-reimagined/admin:/run/asr-global:ro" in zello
assert 'ZELLO_GLOBAL_BANS: "/run/asr-global/global-bans.list"' in zello
assert 'ZELLO_SESSION_KICKS: "/run/asr-global/asr-zello-kicks.json"' in zello
assert f"ExecStartPre=/usr/bin/test -f {STORE}/global-bans.list" in zello

admin = sys.modules["asr_global_ban_storage_0"]
assert admin.global_enforcement_verified({"status": "applied"}, {"verified": True, "applied": [], "skipped": []})
assert not admin.global_enforcement_verified(
    {"status": "applied", "applied": {"unmappedGlobalRules": ["N0MISSING"]}},
    {"verified": True, "applied": [], "skipped": []})
for native in ({"verified": False, "skipped": ["p25"]}, {"verified": False, "unavailable": True}, {"verified": True, "skipped": ["nxdn"]}):
    assert not admin.global_enforcement_verified({"status": "applied"}, native)
assert not admin.global_enforcement_verified({"status": "pending"}, {"verified": True, "skipped": []})

# #129: wizard YSF/P25/NXDN bridges without a native-admin proxy are skipped by
# reconcile-all. That must report partial enforcement, not fail list/ban/expire.
with tempfile.TemporaryDirectory() as helper_dir:
    helper = Path(helper_dir) / "standalone-admin"
    original_helper = admin.STANDALONE_ADMIN_HELPER
    admin.STANDALONE_ADMIN_HELPER = str(helper)
    try:
        def fake(stdout: str, code: int = 0) -> None:
            helper.write_text(f"#!/bin/sh\nprintf '%s\\n' '{stdout}'\nexit {code}\n", encoding="utf-8")
            helper.chmod(0o755)

        fake(json.dumps({"ok": True, "verified": False, "action": "reconcile-all",
                         "applied": [], "skipped": ["nxdn", "p25", "ysf"]}))
        partial = admin.reconcile_standalone_bans()
        assert partial["verified"] is False and partial["skipped"] == ["nxdn", "p25", "ysf"]
        assert not admin.global_enforcement_verified({"status": "applied"}, partial)
        fake(json.dumps({"ok": True, "verified": True, "applied": [{"bridgeId": "dmr"}], "skipped": []}))
        assert admin.reconcile_standalone_bans()["verified"] is True
        for bad, code in ((json.dumps({"ok": False, "error": "adapter failed"}), 1),
                          (json.dumps({"ok": True, "verified": False, "skipped": []}), 0),
                          (json.dumps({"ok": True, "verified": False}), 0),
                          ("not json", 0)):
            fake(bad, code)
            try:
                admin.reconcile_standalone_bans()
            except RuntimeError:
                pass
            else:
                raise AssertionError(f"reconcile accepted an unverified result: {bad}")
    finally:
        admin.STANDALONE_ADMIN_HELPER = original_helper
assert json.loads(json.dumps(admin.ban_payload(["KE7WIL"], {}, now=1))) == [
    {"rule": "KE7WIL", "createdAt": 0, "expiresAt": 0, "remainingSeconds": 0}]

# The dashboard must name skipped bridges instead of hiding them (#129).
live = (ROOT / "src/lib/allscanLive.ts").read_text(encoding="utf-8")
app = (ROOT / "src/App.tsx").read_text(encoding="utf-8")
assert "skippedBridges: Array.isArray(payload.standalone?.skipped)" in live
assert "native ban enforcement unavailable or unverified" in live
assert app.count("globalBanPendingReason(result,") >= 3
assert "globalBanScope(globalBanEnforcement)" in app
assert "Global policy applied everywhere" not in app
assert "Everywhere ·" not in app
assert " · BANNED" not in app
assert "setGlobalBanEnforcement(result)" in app
assert "verified=verified, enforcement=enforcement" in (ROOT / "scripts/asr-global-ban.py").read_text()

print("global ban storage self-test: ok")

# #410: each healthy backend keeps running during an outage; timer retries
# and alerts are separate from policy state.
from unittest.mock import patch
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    with patch.object(admin, "GLOBAL_BAN_ROOT", root), patch.object(admin, "OUTAGE_STATE", root / "outages.json"), \
         patch.object(admin, "reconcile_global_backends") as native, \
         patch.object(admin, "reconcile_asl_bans", return_value={"status": "applied"}) as asl, \
         patch.object(admin, "reconcile_tgif_bans") as tgif:
        native.return_value = {"verified": False, "skipped": ["dmr"],
                               "failures": {"dmr": {"transient": True}}}
        tgif.return_value = {"status": "failed", "reason": "timeout"}
        first = admin.expiration_reconciliation(["N0TEST"], "system", None, now=1000)
        assert first[3]["pending"] == ["native:dmr", "tgif"] and not first[3]["alert"]
        second = admin.expiration_reconciliation(["N0TEST"], "system", None, now=1010)
        assert second[2]["status"] == "pending" and tgif.call_count == 1
        for now in (1060, 1120, 1240, 1300):
            result = admin.expiration_reconciliation(["N0TEST"], "system", None, now=now)
        assert result[3]["alert"] == ["native:dmr", "tgif"]
        assert not admin.expiration_reconciliation(["N0TEST"], "system", None, now=1360)[3]["alert"]
        assert asl.call_count == native.call_count
        native.return_value = {"verified": True, "skipped": [], "failures": {},
                               "applied": [{"bridgeId": "dmr"}]}
        tgif.return_value = {"status": "applied"}
        recovered = admin.expiration_reconciliation(["N0TEST"], "system", None, now=1600)
        assert recovered[3]["recovered"] == ["native:dmr", "tgif"]
        assert not recovered[3]["pending"]
        native.return_value = {"verified": False, "skipped": ["dmr"],
                               "failures": {"dmr": {"transient": False}}}
        assert admin.expiration_reconciliation([], "system", None, now=1660)[3]["alert"] == ["native:dmr"]
        native.side_effect = RuntimeError("helper failed")
        with patch.object(admin, "reconcile_beacon_bans", return_value={"verified": True}):
            failed = admin.expiration_reconciliation([], "system", None, now=1670)
        assert failed[3]["pending"] == ["native:dmr", "native:helper"]
        assert "native:dmr" not in failed[3]["recovered"]
        native.side_effect = None
        native.return_value = {"verified": True, "skipped": [], "failures": {},
                               "applied": [{"bridgeId": "dmr"}]}
        assert admin.expiration_reconciliation([], "system", None, now=1680)[3]["recovered"] == ["native:dmr", "native:helper"]
print("global ban outage self-test: ok")

# A missing/malformed TGIF result, or contradictory nonzero exit, cannot
# certify synchronization. No real helpers are executed.
from subprocess import CompletedProcess, TimeoutExpired
with patch.object(admin.os.path, "isfile", return_value=True), \
     patch.object(admin.os, "access", return_value=True), \
     patch.object(admin.subprocess, "run") as run:
    for output, code in (("", 1), ("not json", 0), ("[]", 0),
                         ('{"ok":true,"verified":true,"configured":true}', 1),
                         ('{"ok":true,"verified":true}', 0)):
        run.return_value = CompletedProcess([], code, output, "private diagnostic")
        result = admin.reconcile_tgif_bans()
        assert result["status"] == "failed" and "private diagnostic" not in str(result)
    run.side_effect = TimeoutExpired([], 60)
    assert admin.reconcile_tgif_bans()["reason"] == "timeout"
    run.side_effect = None
    run.return_value = CompletedProcess([], 0, '{"ok":true,"verified":true,"configured":true}', "")
    assert admin.reconcile_tgif_bans()["status"] == "applied"
print("TGIF helper diagnostics self-test: ok")

# Exercise the real expiry entry point with isolated on-disk policy and fake
# helper processes. The test never touches a deployed policy or network.
import contextlib
import io
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    module_name = "expiry_fixture"
    with patch.dict(os.environ, {"ASR_GLOBAL_BAN_ROOT": str(root)}):
        entry = load(module_name, "scripts/asr-global-ban.py")
    config = root / "config.json"
    config.write_text('{"bridges":[]}')
    entry.CONFIG = str(config)
    now = 100000
    active = {"createdAt": now - 100, "expiresAt": now + 3600}
    entry.write_rules(["N0ACTIVE", "N0OLD"])
    entry.write_timed_bans({"N0ACTIVE": active, "N0OLD": {"createdAt": now - 200, "expiresAt": now - 1}})
    def fixture_helper(name, payload, code=0):
        path = root / name
        path.write_text("#!/bin/sh\nprintf '%s\\n' '" + json.dumps(payload) + "'\nexit " + str(code) + "\n")
        path.chmod(0o700)
        return str(path)
    def native_unhealthy():
        return fixture_helper("native", {"ok": True, "verified": False, "skipped": ["dmr"],
            "applied": [{"bridgeId": "ysf"}], "failures": {"dmr": {"reason": "adapter_unavailable", "transient": True}}})
    entry.STANDALONE_ADMIN_HELPER = native_unhealthy()
    entry.ASL_BAN_HELPER = fixture_helper("asl", {"ok": True, "applied": {}})
    entry.TGIF_SESSION_HELPER = fixture_helper("tgif", {"ok": False, "configured": True,
        "verified": False, "reason": "timeout"}, 1)
    def invoke(at, expected_exit=0):
        stream = io.StringIO()
        exit_code = 0
        with patch.object(sys, "argv", ["global-ban", "expire", "--actor", "system"]), \
             patch.object(entry.time, "time", return_value=at), contextlib.redirect_stdout(stream):
            try:
                with entry.admin_lock():
                    entry.main()
            except SystemExit as exc:
                exit_code = exc.code
        assert exit_code == expected_exit
        assert entry.read_rules() == ["N0ACTIVE"]
        assert entry.read_timed_bans() == {"N0ACTIVE": active}
        return json.loads(stream.getvalue())
    first = invoke(now)
    assert first["expired"] == ["N0OLD"] and not first["verified"]
    assert first["standalone"]["applied"] == [{"bridgeId": "ysf"}]
    assert first["asl"]["status"] == "applied" and first["tgif"]["status"] == "failed"
    assert invoke(now + 10)["tgif"]["status"] == "pending"
    prolonged = invoke(now + 360, 1)
    assert prolonged["outages"]["alert"] == ["native:dmr", "tgif"]
    assert not invoke(now + 370)["outages"]["alert"]
    entry.STANDALONE_ADMIN_HELPER = fixture_helper("native", {"ok": True, "verified": True,
        "skipped": [], "applied": [{"bridgeId": "dmr"}, {"bridgeId": "ysf"}]})
    entry.TGIF_SESSION_HELPER = fixture_helper("tgif", {"ok": True, "configured": True, "verified": True})
    recovered = invoke(now + 700)
    assert recovered["verified"] and recovered["tgif"]["status"] == "applied"
    assert recovered["outages"]["recovered"] == ["native:dmr", "tgif"]
    assert not recovered["outages"]["pending"]
print("global ban expiry entry-point integration: ok")
